"""Instala a voz clonada local (XTTS-v2 em CPU) para o Jarvis.

O que faz:
  1. cria um ambiente Python separado (padrão: D:\\JarvisVoice\\venv) e instala
     torch/torchaudio (CPU) + coqui-tts — não mexe nas dependências do Jarvis;
  2. prepara o áudio de referência em data/voice/ (mono 24 kHz, trecho limpo);
  3. aponta o config/jarvis.toml para a voz local (o Jarvis só usa essa voz).

Uso:
    .venv\\Scripts\\python scripts\\setup_local_voice.py --audio "C:\\...\\amostra.mp3"
    .venv\\Scripts\\python scripts\\setup_local_voice.py --audio amostra.mp3 --trim 16 --threads 4

Requisitos: ffmpeg no PATH. Sem GPU o modelo roda em CPU (mais lento que nuvem).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "config" / "jarvis.toml"
DEFAULT_DIR = r"D:\JarvisVoice"
REFERENCE_MAX_SECONDS = 20.0

REQUIRED_PACKAGES = {
    "torch": ["torch", "torchaudio"],
    "torchcodec": ["torchcodec"],
    "TTS": ["coqui-tts"],
}


def _say(msg: str) -> None:
    print(msg, flush=True)


def _run(cmd: list[str], *, env: dict[str, str] | None = None, check: bool = True) -> int:
    _say("  $ " + " ".join(str(c) for c in cmd))
    proc = subprocess.run(cmd, env=env)
    if check and proc.returncode != 0:
        raise SystemExit(f"[erro] comando falhou (código {proc.returncode})")
    return proc.returncode


def _missing_packages(python: Path) -> list[str]:
    code = (
        "import importlib.util as u, json, sys\n"
        "mods = " + json.dumps(sorted({m for mods in REQUIRED_PACKAGES.values() for m in mods})) + "\n"
        "print(json.dumps([m for m in mods if u.find_spec(m) is None]))\n"
    )
    proc = subprocess.run([str(python), "-c", code], capture_output=True, text=True)
    if proc.returncode != 0:
        return ["?"]
    try:
        data = json.loads(proc.stdout.strip().splitlines()[-1])
    except Exception:
        return ["?"]
    return list(data)


def _ffmpeg() -> str:
    exe = shutil.which("ffmpeg")
    if not exe:
        raise SystemExit("[erro] ffmpeg não encontrado no PATH (instale com: winget install Gyan.FFmpeg)")
    return exe


def _duration(path: Path) -> float:
    exe = shutil.which("ffprobe") or "ffprobe"
    proc = subprocess.run(
        [exe, "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", str(path)],
        capture_output=True,
        text=True,
    )
    try:
        return float(proc.stdout.strip())
    except Exception:
        return 0.0


def _prepare_reference(audio: Path, trim: float | None) -> Path:
    ffmpeg = _ffmpeg()
    out_dir = ROOT / "data" / "voice"
    out_dir.mkdir(parents=True, exist_ok=True)
    full = out_dir / "reference.wav"
    _say(f"[2/3] Preparando referência a partir de {audio.name}…")
    _run([ffmpeg, "-y", "-v", "error", "-i", str(audio), "-ac", "1", "-ar", "24000", "-sample_fmt", "s16", str(full)])
    duration = _duration(full)
    limit = float(trim) if trim else min(duration, REFERENCE_MAX_SECONDS)
    limit = max(3.0, min(limit, duration, 30.0))
    ref = out_dir / "reference.wav"
    if limit < duration - 0.05:
        short = out_dir / "reference_clip.wav"
        _run([ffmpeg, "-y", "-v", "error", "-t", f"{limit:.2f}", "-i", str(full), "-ac", "1", "-ar", "24000", "-sample_fmt", "s16", str(short)])
        short.replace(ref)
        _say(f"  referência: primeiros {limit:.1f}s de {duration:.1f}s → {ref}")
    else:
        _say(f"  referência: {duration:.1f}s → {ref}")
    return ref


def _set_voice_key(path: Path, key: str, literal: str) -> None:
    with open(path, "r", encoding="utf-8", newline="") as fh:
        text = fh.read()
    newline = "\r\n" if "\r\n" in text else "\n"
    pattern = re.compile(rf'(?m)^([ \t]*{re.escape(key)}[ \t]*=[ \t]*)(?:"[^"\r\n]*"|[^\r\n#]+)')
    replaced, count = pattern.subn(lambda m: m.group(1) + literal, text, count=1)
    if count == 0:
        header = re.search(r"(?m)^\[voice\][ \t]*\r?\n", text)
        if not header:
            raise SystemExit(f"[erro] seção [voice] não encontrada em {path}")
        line = f"{key} = {literal}{newline}"
        replaced = text[: header.end()] + line + text[header.end() :]
    with open(path, "w", encoding="utf-8", newline="") as fh:
        fh.write(replaced)


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    ap = argparse.ArgumentParser(description="Instala a voz clonada local (XTTS-v2 em CPU) do Jarvis.")
    ap.add_argument("--audio", required=True, help="Áudio de referência (10–30 s de fala limpa de um só falante).")
    ap.add_argument("--dir", default=DEFAULT_DIR, help=f"Pasta do ambiente pesado (padrão: {DEFAULT_DIR}).")
    ap.add_argument("--trim", type=float, default=None, help="Usa só os primeiros N segundos do áudio (opcional).")
    ap.add_argument("--threads", type=int, default=4, help="Threads de CPU para a inferência (padrão: 4).")
    ap.add_argument("--no-deps", action="store_true", help="Não instala nada; só configura referência e config.")
    args = ap.parse_args()

    audio = Path(args.audio).expanduser()
    if not audio.is_file():
        _say(f"[erro] arquivo de áudio não encontrado: {audio}")
        return 1
    base = Path(args.dir).expanduser()
    if not args.no_deps and base.drive and not Path(base.drive + "\\").exists():
        _say(f"[aviso] unidade {base.drive} não existe; usando a pasta do usuário.")
        base = Path.home() / "JarvisVoice"
    venv = base / "venv"
    venv_python = venv / "Scripts" / "python.exe" if os.name == "nt" else venv / "bin" / "python"

    if not args.no_deps:
        _say(f"[1/3] Ambiente da voz em {venv}…")
        base.mkdir(parents=True, exist_ok=True)
        if not venv_python.is_file():
            _run([sys.executable, "-m", "venv", str(venv)])
        missing = _missing_packages(venv_python)
        if missing:
            env = dict(os.environ)
            env["PIP_CACHE_DIR"] = str(base / "pip-cache")
            _say(f"  instalando pacotes ausentes ({', '.join(missing)}) — pode demorar bastante no 1º download…")
            _run([str(venv_python), "-m", "pip", "install", "--upgrade", "pip", "--quiet"], env=env)
            if any(m in ("torch", "torchaudio") for m in missing):
                _run(
                    [str(venv_python), "-m", "pip", "install", "torch", "torchaudio",
                     "--index-url", "https://download.pytorch.org/whl/cpu", "--prefer-binary"],
                    env=env,
                )
            if "torchcodec" in missing:
                # torch >= 2.9 exige torchcodec para o áudio de entrada
                _run([str(venv_python), "-m", "pip", "install", "torchcodec", "--prefer-binary"], env=env)
            if "TTS" in missing:
                _run([str(venv_python), "-m", "pip", "install", "coqui-tts", "--prefer-binary"], env=env)
        else:
            _say("  pacotes já instalados.")
    else:
        _say(f"[1/3] --no-deps: mantendo o ambiente existente em {venv}")

    ref = _prepare_reference(audio, args.trim)

    _say(f"[3/3] Configurando {CONFIG}…")
    _set_voice_key(CONFIG, "local_voice_python", json.dumps(str(venv_python)))
    _set_voice_key(CONFIG, "local_voice_reference", json.dumps(ref.relative_to(ROOT).as_posix()))
    _set_voice_key(CONFIG, "local_voice_threads", str(max(1, min(8, int(args.threads)))))
    _say("  voz clonada local configurada (única voz do Jarvis)")

    _say("")
    _say("[OK] Voz local configurada. Próximos passos:")
    _say("  .venv\\Scripts\\jarvis doctor")
    _say('  .venv\\Scripts\\jarvis voice --say "Olá, senhor. Esta é a minha voz clonada."')
    _say("  (a primeira frase demora mais: o modelo é carregado do disco)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
