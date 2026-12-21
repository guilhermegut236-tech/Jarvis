"""Worker de voz clonada local (XTTS-v2 em CPU).

Roda no Python do ambiente pesado (ex.: D:\\JarvisVoice\\venv), separado do
ambiente principal do Jarvis. O Jarvis conversa por linhas JSON no stdin/stdout.

Protocolo (JSON por linha, UTF-8):
  Jarvis -> worker:  {"id": 1, "text": "Olá, senhor."}
  Jarvis -> worker:  {"id": 1, "cancel": true}
  worker -> Jarvis:  {"ready": true, "model": "xtts_v2", "sample_rate": 24000}
  worker -> Jarvis:  {"id": 1, "audio": "<pcm16 24 kHz em base64>", "sample_rate": 24000, "gen_ms": 1234}
  worker -> Jarvis:  {"id": 1, "error": "..."}

Todo log vai para stderr; stdout é só o protocolo.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import queue
import sys
import threading
import time
from pathlib import Path


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--reference", required=True, help="WAV de referência (10-30 s, um só falante)")
    ap.add_argument("--language", default="pt")
    ap.add_argument("--threads", type=int, default=4)
    ap.add_argument("--speed", type=float, default=1.0)
    ap.add_argument("--tts-home", default=None, help="Cache do modelo (padrão: <raiz do venv>/tts_home)")
    args = ap.parse_args()

    venv_root = Path(sys.executable).resolve().parents[2]
    # Sempre ao lado do ambiente da voz (um HF_HOME global faria baixar tudo de novo).
    os.environ["TTS_HOME"] = args.tts_home or str(venv_root / "tts_home")
    os.environ["HF_HOME"] = str(venv_root / "hf")
    os.environ["COQUI_TOS_AGREED"] = "1"  # licença CPML (não comercial) do XTTS-v2

    proto_out = sys.stdout
    sys.stdout = sys.stderr  # bibliotecas não podem sujar o protocolo

    def emit(payload: dict) -> None:
        proto_out.write(json.dumps(payload, ensure_ascii=False) + "\n")
        proto_out.flush()

    def log(message: str) -> None:
        print(f"[local-voice] {message}", file=sys.stderr, flush=True)

    requests: "queue.Queue[tuple[dict, threading.Event] | None]" = queue.Queue()
    cancels: dict[str, threading.Event] = {}

    def reader() -> None:
        for raw in sys.stdin:
            raw = raw.strip()
            if not raw:
                continue
            try:
                msg = json.loads(raw)
            except Exception:
                continue
            rid = str(msg.get("id", ""))
            if msg.get("cancel"):
                event = cancels.get(rid)
                if event is not None:
                    event.set()
                continue
            if msg.get("shutdown"):
                requests.put(None)
                return
            event = threading.Event()
            cancels[rid] = event
            requests.put((msg, event))
        requests.put(None)

    reference = str(Path(args.reference).expanduser())
    log(f"carregando XTTS-v2 (threads={args.threads}, ref={reference})…")
    t0 = time.perf_counter()
    try:
        log("importando numpy/torch/soundfile…")
        import numpy as np
        import soundfile as sf
        import torch
        import torchaudio

        log(f"bibliotecas importadas em {time.perf_counter() - t0:.1f}s; ajustando threads…")
        torch.set_num_threads(max(1, int(args.threads)))
        try:
            torch.set_num_interop_threads(1)
        except Exception:
            pass
        try:
            # ganho real na CPU (evita lentidão com números denormais no vocoder)
            torch.set_flush_denormal(True)
        except Exception:
            pass

        # torchaudio >= 2.9 só carrega áudio via torchcodec (que no Windows exige
        # FFmpeg shared DLLs). Como a referência é um WAV simples, lemos com
        # soundfile (já é dependência do coqui-tts) e evitamos o torchcodec.
        log("importando módulos do TTS…")
        import TTS.tts.models.xtts as _xtts

        def _load_audio(audiopath, sampling_rate):
            data, sr = sf.read(str(audiopath), dtype="float32", always_2d=True)
            audio = torch.from_numpy(data.T.copy())
            if audio.size(0) != 1:
                audio = torch.mean(audio, dim=0, keepdim=True)
            if sr != sampling_rate:
                audio = torchaudio.functional.resample(audio, sr, sampling_rate)
            return audio.clip_(-1, 1)

        _xtts.load_audio = _load_audio

        log(f"módulos do TTS importados em {time.perf_counter() - t0:.1f}s; carregando o modelo do disco…")
        from TTS.api import TTS

        tts = TTS("tts_models/multilingual/multi-dataset/xtts_v2").to("cpu")
        log(f"modelo carregado em {time.perf_counter() - t0:.1f}s; calculando latentes da voz de referência…")
        xtts_model = tts.synthesizer.tts_model
        # Os latentes da referência não mudam entre pedidos: calcula uma vez só
        # (evita recompilar o encoder da voz a cada frase).
        gpt_cond_latent, speaker_embedding = xtts_model.get_conditioning_latents(audio_path=reference)
    except Exception as exc:  # pragma: no cover
        log(f"falha ao carregar o modelo: {type(exc).__name__}: {exc}")
        emit({"ready": False, "error": f"{type(exc).__name__}: {exc}"})
        return 1

    log(f"modelo pronto em {time.perf_counter() - t0:.1f}s")
    # Só agora a thread lê o stdin: uma leitura bloqueante de pipe antes dos
    # imports pesados (numpy/torch) travava o carregamento no Windows.
    threading.Thread(target=reader, name="stdin-reader", daemon=True).start()
    emit({"ready": True, "model": "xtts_v2", "sample_rate": 24000})

    while True:
        item = requests.get()
        if item is None:
            break
        msg, cancel = item
        rid = str(msg.get("id", ""))
        text = " ".join(str(msg.get("text", "")).split())
        if not text:
            emit({"id": rid, "error": "texto vazio"})
            continue
        if cancel.is_set():
            log(f"pedido {rid} cancelado antes de começar")
            continue
        started = time.perf_counter()
        try:
            # inference() inteiro (e não inference_stream): o decoder do XTTS
            # reprocessa todo o prefixo a cada trecho no streaming, o que na CPU
            # deixa a frase várias vezes mais lenta.
            result = xtts_model.inference(
                text=text,
                language=args.language,
                gpt_cond_latent=gpt_cond_latent,
                speaker_embedding=speaker_embedding,
                speed=float(args.speed),
                enable_text_splitting=False,
            )
            wav = result["wav"]
            if cancel.is_set():
                log(f"pedido {rid} cancelado durante a geração")
                continue
            samples = np.asarray(wav, dtype=np.float32).reshape(-1)
            pcm = np.clip(samples * 32767.0, -32768.0, 32767.0).astype("<i2").tobytes()
            gen_ms = int((time.perf_counter() - started) * 1000)
            emit(
                {
                    "id": rid,
                    "audio": base64.b64encode(pcm).decode("ascii"),
                    "sample_rate": 24000,
                    "gen_ms": gen_ms,
                    "audio_sec": round(len(pcm) / 48000.0, 2),
                }
            )
            log(f"pedido {rid}: {len(text)} chars -> {len(pcm) / 48000.0:.2f}s de áudio em {gen_ms} ms")
        except Exception as exc:
            log(f"erro no pedido {rid}: {type(exc).__name__}: {exc}")
            emit({"id": rid, "error": f"{type(exc).__name__}: {str(exc)[:240]}"})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
