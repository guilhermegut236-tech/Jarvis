"""Entrada e saída de áudio em tempo real (sounddevice / PortAudio).

- Microfone : PCM 16-bit mono, 16 kHz  -> blocos de 50 ms enviados ao Gemini Live.
- Alto-falante: PCM 16-bit mono, 24 kHz <- chunks de áudio recebidos do Gemini.

O player usa callback (latência baixa) e permite `flush()` imediato para o
barge-in (quando o usuário interrompe o Jarvis falando).
"""
from __future__ import annotations

import asyncio
import logging
import threading
import time
from typing import Callable

import sounddevice as sd

log = logging.getLogger("jarvis.audio")


def _norm(text: str) -> str:
    import unicodedata

    text = unicodedata.normalize("NFKD", text or "")
    return "".join(c for c in text if not unicodedata.combining(c)).lower()


def list_audio_devices() -> dict:
    """Lista dispositivos de entrada e saída disponíveis (para diagnóstico)."""
    info = {"inputs": [], "outputs": [], "default_input": None, "default_output": None}
    try:
        devices = sd.query_devices()
        default_in, default_out = sd.default.device
    except Exception as exc:  # pragma: no cover
        info["error"] = str(exc)
        return info
    for idx, dev in enumerate(devices):
        if dev.get("max_input_channels", 0) > 0:
            info["inputs"].append({"index": idx, "name": dev["name"], "hostapi": sd.query_hostapis(dev["hostapi"])["name"], "default": idx == default_in})
        if dev.get("max_output_channels", 0) > 0:
            info["outputs"].append({"index": idx, "name": dev["name"], "hostapi": sd.query_hostapis(dev["hostapi"])["name"], "default": idx == default_out})
    info["default_input"] = default_in
    info["default_output"] = default_out
    return info


def unique_device_names() -> dict[str, list[str]]:
    """Nomes únicos de microfones e saídas (remove duplicatas entre MME/DirectSound/WASAPI)."""
    info = list_audio_devices()
    out: dict[str, list[str]] = {"inputs": [], "outputs": []}
    for key in ("inputs", "outputs"):
        seen: set[str] = set()
        for dev in info.get(key, []):
            name = str(dev.get("name") or "").strip()
            norm = _norm(name).strip()
            if name and norm not in seen:
                seen.add(norm)
                out[key].append(name)
    return out


def find_device(match: str, kind: str) -> int | None:
    """Resolve um dispositivo por parte do nome; vazio = padrão do sistema."""
    want_input = kind == "input"
    try:
        devices = sd.query_devices()
        default = sd.default.device[0 if want_input else 1]
    except Exception:
        return None
    key = _norm(match).strip()
    channels_key = "max_input_channels" if want_input else "max_output_channels"
    if key:
        # prefere WASAPI (menor latência) e, depois, qualquer correspondência
        candidates = []
        for idx, dev in enumerate(devices):
            if dev.get(channels_key, 0) <= 0:
                continue
            if key in _norm(dev["name"]):
                try:
                    host = sd.query_hostapis(dev["hostapi"])["name"]
                except Exception:
                    host = ""
                candidates.append((0 if "WASAPI" in host else 1, idx))
        if candidates:
            candidates.sort()
            return candidates[0][1]
        log.warning("dispositivo de %s '%s' não encontrado; usando o padrão", kind, match)
    if default is not None and int(default) >= 0:
        return int(default)
    for idx, dev in enumerate(devices):
        if dev.get(channels_key, 0) > 0:
            return idx
    return None


# ====================================================================== microfone
class MicStream:
    """Captura contínua do microfone (16 kHz mono int16) para uma fila asyncio."""

    def __init__(
        self,
        loop: asyncio.AbstractEventLoop,
        device: str = "",
        samplerate: int = 16000,
        blocksize: int = 1600,  # 50 ms
    ) -> None:
        self.loop = loop
        self.samplerate = samplerate
        self.blocksize = blocksize
        self.device_name = device
        self.queue: asyncio.Queue[bytes] = asyncio.Queue(maxsize=120)
        self._stream: sd.RawInputStream | None = None
        self.device_index: int | None = None
        self.last_error: str = ""
        self._level: float = 0.0  # RMS normalizado 0.0-1.0 do áudio capturado

    def start(self) -> bool:
        idx = find_device(self.device_name, "input")
        try:
            self._stream = sd.RawInputStream(
                samplerate=self.samplerate,
                channels=1,
                dtype="int16",
                blocksize=self.blocksize,
                device=idx,
                callback=self._callback,
            )
            self._stream.start()
            self.device_index = idx
            log.info("microfone iniciado: device=%s", idx)
            return True
        except Exception as exc:
            self.last_error = str(exc)
            log.warning("não consegui abrir o microfone: %s", exc)
            self._stream = None
            return False

    def _callback(self, indata, frames, time_info, status) -> None:  # thread do PortAudio
        if status:
            log.debug("mic status: %s", status)
        data = bytes(indata)
        # atualiza o nível de áudio (RMS normalizado) para a HUD animar o orbe
        try:
            import numpy as np

            samples = np.frombuffer(data, dtype="<i2").astype(np.float32) / 32768.0
            if samples.size:
                rms = float(np.sqrt(np.mean(samples * samples)))
                # compressão suave para destacar vozes baixas e saturar gritos
                self._level = min(1.0, rms * 6.0)
        except Exception:
            pass
        try:
            self.loop.call_soon_threadsafe(self._push, data)
        except RuntimeError:
            pass  # loop fechando

    @property
    def level(self) -> float:
        """Nível de áudio atual do microfone (0.0 = silêncio, 1.0 = voz alta)."""
        return self._level

    def _push(self, data: bytes) -> None:
        if self.queue.full():
            try:
                self.queue.get_nowait()
            except asyncio.QueueEmpty:
                pass
        try:
            self.queue.put_nowait(data)
        except asyncio.QueueFull:
            pass

    def drain(self) -> None:
        while True:
            try:
                self.queue.get_nowait()
            except asyncio.QueueEmpty:
                break

    async def get_chunk(self) -> bytes:
        return await self.queue.get()

    def switch_device(self, device: str) -> bool:
        """Troca o microfone em tempo real mantendo a mesma fila (o pipeline não percebe)."""
        idx = find_device(device, "input")
        try:
            stream = sd.RawInputStream(
                samplerate=self.samplerate,
                channels=1,
                dtype="int16",
                blocksize=self.blocksize,
                device=idx,
                callback=self._callback,
            )
            stream.start()
        except Exception as exc:
            self.last_error = str(exc)
            log.warning("não consegui abrir o microfone %r: %s", device, exc)
            return False
        old, self._stream = self._stream, stream
        if old is not None:
            try:
                old.stop()
                old.close()
            except Exception:
                pass
        self.device_name = device
        self.device_index = idx
        self.last_error = ""
        self.drain()
        self._level = 0.0
        log.info("microfone trocado: device=%s (%s)", idx, device or "padrão")
        return True

    def stop(self) -> None:
        stream, self._stream = self._stream, None
        if stream is not None:
            try:
                stream.stop()
                stream.close()
            except Exception:
                pass


# ====================================================================== alto-falante
class AudioPlayer:
    """Reproduz PCM 24 kHz mono int16 recebido do Gemini, com fila e flush."""

    def __init__(
        self,
        device: str = "",
        samplerate: int = 24000,
        on_drained: Callable[[], None] | None = None,
    ) -> None:
        self.samplerate = samplerate
        self.device_name = device
        self.on_drained = on_drained
        self.device_index: int | None = None
        self.last_error: str = ""
        self._stream: sd.RawOutputStream | None = None
        self._buf = bytearray()
        self._lock = threading.Lock()
        self._sounding = False  # um bloco com áudio está tocando agora
        self._was_playing = False
        self._enqueue_time = 0.0
        self._blocksize = 1200  # 50 ms @ 24 kHz

    # ---------------------------------------------------------------- ciclo de vida
    def start(self) -> bool:
        idx = find_device(self.device_name, "output")
        try:
            self._stream = sd.RawOutputStream(
                samplerate=self.samplerate,
                channels=1,
                dtype="int16",
                blocksize=self._blocksize,
                device=idx,
                callback=self._callback,
            )
            self._stream.start()
            self.device_index = idx
            log.info("saída de áudio iniciada: device=%s", idx)
            return True
        except Exception as exc:
            self.last_error = str(exc)
            log.warning("não consegui abrir a saída de áudio: %s", exc)
            self._stream = None
            return False

    def switch_device(self, device: str) -> bool:
        """Troca a saída de áudio em tempo real (o que já está na fila continua tocando)."""
        idx = find_device(device, "output")
        try:
            stream = sd.RawOutputStream(
                samplerate=self.samplerate,
                channels=1,
                dtype="int16",
                blocksize=self._blocksize,
                device=idx,
                callback=self._callback,
            )
            stream.start()
        except Exception as exc:
            self.last_error = str(exc)
            log.warning("não consegui abrir a saída %r: %s", device, exc)
            return False
        old, self._stream = self._stream, stream
        if old is not None:
            try:
                old.stop()
                old.close()
            except Exception:
                pass
        self.device_name = device
        self.device_index = idx
        self.last_error = ""
        log.info("saída de áudio trocada: device=%s (%s)", idx, device or "padrão")
        return True

    def stop(self) -> None:
        stream, self._stream = self._stream, None
        if stream is not None:
            try:
                stream.stop()
                stream.close()
            except Exception:
                pass

    # ---------------------------------------------------------------- API
    def enqueue(self, pcm: bytes) -> None:
        if not pcm:
            return
        with self._lock:
            self._buf.extend(pcm)
            self._enqueue_time = time.monotonic()

    def flush(self) -> None:
        """Descarta todo o áudio ainda não reproduzido (barge-in)."""
        with self._lock:
            self._buf.clear()

    @property
    def is_playing(self) -> bool:
        with self._lock:
            return bool(self._buf) or self._sounding

    @property
    def buffered_seconds(self) -> float:
        with self._lock:
            return len(self._buf) / (self.samplerate * 2)

    # ---------------------------------------------------------------- callback
    def _callback(self, outdata, frames, time_info, status) -> None:  # thread do PortAudio
        if status:
            log.debug("player status: %s", status)
        need = frames * 2
        drained = False
        with self._lock:
            chunk = bytes(self._buf[:need])
            del self._buf[: len(chunk)]
            if len(chunk) == need:
                self._sounding = True
                self._was_playing = True
            elif chunk:
                # último bloco parcial: toca o que tem e completa com silêncio
                self._sounding = True
                self._was_playing = True
            else:
                self._sounding = False
                if self._was_playing:
                    self._was_playing = False
                    drained = True
        if chunk:
            outdata[: len(chunk)] = chunk
            if len(chunk) < need:
                outdata[len(chunk) :] = b"\x00" * (need - len(chunk))
        else:
            outdata[:] = b"\x00" * need
        if drained and self.on_drained is not None:
            try:
                self.on_drained()
            except Exception:
                log.debug("on_drained falhou", exc_info=True)


def chunk_rms(pcm: bytes) -> float:
    """RMS aproximado de um bloco PCM int16 (útil para diagnósticos)."""
    import numpy as np

    if not pcm:
        return 0.0
    samples = np.frombuffer(pcm[: len(pcm) - (len(pcm) % 2)], dtype=np.int16).astype(np.float32)
    return float(np.sqrt(np.mean(samples * samples))) if samples.size else 0.0
