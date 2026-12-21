"""Detecção local de fala (VAD) para o modo pipeline.

Recebe blocos PCM 16-bit mono 16 kHz do microfone e devolve eventos:
    ("start", b"")       começo de fala (já com pré-roll de 300 ms)
    ("end", pcm_bytes)   fim de fala (WAV pronto para transcrição)
    ("discard", b"")     ruído curto que não virou fala

Usa `webrtcvad` quando disponível (mais preciso); se não, energia (RMS).
"""
from __future__ import annotations

import logging
from collections import deque

log = logging.getLogger("jarvis.vad")


class SpeechDetector:
    def __init__(
        self,
        *,
        sample_rate: int = 16000,
        aggressiveness: int = 2,
        silence_ms: int = 650,
        min_speech_ms: int = 180,
        preroll_ms: int = 300,
        max_utterance_ms: int = 30000,
        frame_ms: int = 30,
        energy_threshold: float = 180.0,
    ) -> None:
        self.sample_rate = int(sample_rate)
        self.frame_ms = int(frame_ms)
        self.frame_bytes = self.sample_rate * self.frame_ms // 1000 * 2  # 960 bytes @ 16 kHz
        self.silence_ms = int(silence_ms)
        self.min_speech_ms = int(min_speech_ms)
        self.preroll_frames = max(1, int(preroll_ms) // self.frame_ms)
        self.max_utterance_ms = int(max_utterance_ms)
        self.energy_threshold = float(energy_threshold)

        self._vad = None
        try:
            import webrtcvad

            self._vad = webrtcvad.Vad(int(aggressiveness))
        except Exception as exc:  # pragma: no cover - fallback sem a biblioteca
            log.info("webrtcvad indisponível (%s); usando VAD por energia", exc)

        self._pending = bytearray()
        self._recent_rms: deque[float] = deque(maxlen=200)  # ~6 s para estimar o ruído de fundo
        self._check_frames = max(1, -(-self.min_speech_ms // self.frame_ms))
        # precisa guardar o pré-roll + os frames de confirmação de fala
        self._preroll: deque[bytes] = deque(maxlen=self.preroll_frames + self._check_frames)
        self._voiced_run = 0
        self._in_speech = False
        self._buffer = bytearray()
        self._silence_ms = 0
        self._speech_ms = 0
        self._total_ms = 0

    @property
    def in_speech(self) -> bool:
        return self._in_speech

    def reset(self) -> None:
        self._pending.clear()
        self._preroll.clear()
        self._buffer.clear()
        self._voiced_run = 0
        self._in_speech = False
        self._silence_ms = 0
        self._speech_ms = 0
        self._total_ms = 0

    # ------------------------------------------------------------------ detecção
    def _is_speech(self, frame: bytes) -> bool:
        """Fala = webrtcvad acha voz E energia acima do piso (fixo + ruído ambiente).

        Sozinho o webrtcvad marca rajadas curtas de ruído do microfone como fala;
        o portão de energia (adaptado ao ruído dos últimos segundos) evita que
        ventoinha/teclado disparem o gravador.
        """
        import numpy as np

        samples = np.frombuffer(frame, dtype="<i2").astype(np.float32)
        if samples.size == 0:
            return False
        rms = float(np.sqrt(float(np.mean(samples * samples))))
        self._recent_rms.append(rms)
        noise = 0.0
        if len(self._recent_rms) >= 30:
            noise = float(np.percentile(np.fromiter(self._recent_rms, dtype=np.float32), 15))
        threshold = max(self.energy_threshold, noise * 3.0)
        if rms < threshold:
            return False
        if self._vad is not None:
            try:
                return bool(self._vad.is_speech(frame, self.sample_rate))
            except Exception:
                pass
        return True

    def feed(self, pcm: bytes) -> list[tuple[str, bytes]]:
        events: list[tuple[str, bytes]] = []
        if not pcm:
            return events
        self._pending.extend(pcm)
        while len(self._pending) >= self.frame_bytes:
            frame = bytes(self._pending[: self.frame_bytes])
            del self._pending[: self.frame_bytes]
            speech = self._is_speech(frame)

            if not self._in_speech:
                self._preroll.append(frame)
                self._voiced_run = self._voiced_run + 1 if speech else 0
                if self._voiced_run * self.frame_ms >= self.min_speech_ms:
                    pre = list(self._preroll)
                    # os últimos `_voiced_run` frames são o começo da fala; o resto é pré-roll
                    start = max(0, len(pre) - self._voiced_run - self.preroll_frames)
                    self._buffer = bytearray(b"".join(pre[start:]))
                    self._in_speech = True
                    self._speech_ms = self._voiced_run * self.frame_ms
                    self._total_ms = (len(pre) - start) * self.frame_ms
                    self._silence_ms = 0
                    self._preroll.clear()
                    events.append(("start", b""))
                continue

            self._buffer.extend(frame)
            self._total_ms += self.frame_ms
            if speech:
                self._speech_ms += self.frame_ms
                self._silence_ms = 0
            else:
                self._silence_ms += self.frame_ms

            if self._silence_ms >= self.silence_ms or self._total_ms >= self.max_utterance_ms:
                data = bytes(self._buffer)
                # corta o excesso de silêncio no fim, mantendo ~150 ms
                trim_ms = max(0, self._silence_ms - 150)
                trim_bytes = trim_ms * self.sample_rate // 1000 * 2
                if 0 < trim_bytes < len(data):
                    data = data[:-trim_bytes]
                ok = self._speech_ms >= self.min_speech_ms
                self._reset_utterance()
                events.append(("end", data) if ok else ("discard", b""))
        return events

    def _reset_utterance(self) -> None:
        self._buffer.clear()
        self._preroll.clear()
        self._voiced_run = 0
        self._in_speech = False
        self._silence_ms = 0
        self._speech_ms = 0
        self._total_ms = 0
