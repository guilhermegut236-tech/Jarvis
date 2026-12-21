"""Síntese de voz do Jarvis: somente a voz clonada local (XTTS-v2 em CPU).

O áudio sai como PCM 16-bit mono 24 kHz (int16 little-endian), no formato que o
`AudioPlayer` reproduz. O modelo roda no ambiente separado da voz
(`scripts/local_voice_worker.py`), via `LocalCloneTTS`.
"""
from __future__ import annotations

import asyncio
import logging
import re
from typing import Any, Callable

log = logging.getLogger("jarvis.tts")

TARGET_RATE = 24000
ChunkCallback = Callable[[bytes], None]


class TTSError(RuntimeError):
    pass


# ====================================================================== texto -> fala
_IMAGE_MD = re.compile(r"!\[[^\]]*\]\([^)]+\)")
_LINK_MD = re.compile(r"\[([^\]]+)\]\((?:https?://|mailto:)[^)]+\)")
_BLOCK_MD = re.compile(r"```.*?```", re.S)


def clean_text_for_speech(text: str) -> str:
    """Tira marcação Markdown que atrapalharia a leitura em voz alta."""
    text = _IMAGE_MD.sub("", str(text or ""))
    text = _LINK_MD.sub(r"\1", text)
    text = _BLOCK_MD.sub(" ", text)
    text = re.sub(r"`([^`]*)`", r"\1", text)
    text = re.sub(r"^\s{0,3}#{1,6}\s*", "", text, flags=re.M)
    text = re.sub(r"^\s*[-+•*]\s+", "", text, flags=re.M)
    text = text.replace("**", "").replace("__", "")
    return " ".join(text.split()).strip()


def split_sentences(text: str, max_chars: int = 320) -> list[str]:
    """Divide a resposta em frases/trechos faláveis para reduzir a latência."""
    text = " ".join(str(text or "").split())
    if not text:
        return []
    parts = [p.strip() for p in re.split(r"(?<=[.!?…;:])\s+", text) if p.strip()]
    chunks: list[str] = []
    for part in parts:
        while len(part) > max_chars:
            # prefere cortar na última vírgula, depois no último espaço
            cut = part.rfind(", ", 0, max_chars)
            if cut < max_chars // 2:
                cut = part.rfind(" ", 0, max_chars)
            if cut <= 0:
                cut = max_chars
            head, part = part[: cut + 1].strip(), part[cut + 1 :].strip()
            if head:
                chunks.append(head)
        if part:
            chunks.append(part)
    return chunks


def chunk_for_speech(text: str, max_chars: int = 160, first_max_chars: int | None = None) -> list[str]:
    """Agrupa frases em blocos de até max_chars (menos chamadas ao TTS).

    Com first_max_chars, o primeiro bloco fica menor para o Jarvis começar a
    falar antes; os demais blocos são sintetizados enquanto o anterior toca.
    """
    chunks: list[str] = []
    current = ""
    for sentence in split_sentences(text, max_chars=max_chars):
        limit = first_max_chars if (first_max_chars and not chunks) else max_chars
        candidate = f"{current} {sentence}".strip()
        if current and len(candidate) > min(max_chars, limit):
            chunks.append(current)
            candidate = sentence
        current = candidate
    if current:
        chunks.append(current)
    return chunks


# ====================================================================== cadeia de voz
class TTSEngine:
    """Voz do Jarvis (um provedor: o clone local), com a mesma interface de antes."""

    def __init__(self, providers: list[Any] | None = None) -> None:
        self.providers = [p for p in (providers or []) if p is not None]
        self._index = 0

    @property
    def available(self) -> bool:
        return bool(self.providers)

    @property
    def active(self):
        return self.providers[self._index] if self.providers else None

    @property
    def label(self) -> str:
        active = self.active
        return active.label if active is not None else "voz clonada indisponível"

    async def synthesize(self, text: str, on_chunk: ChunkCallback | None = None) -> bytes:
        if not self.providers:
            raise TTSError("Voz clonada não instalada (rode scripts/setup_local_voice.py)")
        provider = self.providers[0]
        try:
            audio = await provider.synthesize(text, on_chunk)
        except asyncio.CancelledError:
            raise
        except TTSError:
            raise
        except Exception as exc:
            raise TTSError(f"{type(exc).__name__}: {exc}") from exc
        if not audio:
            raise TTSError("A voz clonada não produziu áudio")
        return audio

    async def close(self) -> None:
        for provider in self.providers:
            closer = getattr(provider, "close", None)
            if callable(closer):
                try:
                    await closer()
                except Exception:
                    log.debug("falha ao fechar a voz clonada", exc_info=True)


def build_tts_engine(config, notify: Callable[[str], None] | None = None) -> TTSEngine:
    """Monta a voz clonada local (XTTS-v2) a partir do config."""
    from .local_tts import LocalCloneTTS

    voice = config.voice
    local = LocalCloneTTS(
        voice.local_voice_python,
        voice.local_voice_script,
        voice.local_voice_reference,
        language=voice.local_voice_language,
        threads=voice.local_voice_threads,
        speed=voice.local_voice_speed,
        startup_timeout=voice.local_voice_startup_timeout,
        timeout=voice.local_voice_timeout,
    )
    if local.installed:
        return TTSEngine([local])
    if notify is not None:
        notify("Voz clonada não instalada: rode scripts/setup_local_voice.py")
    return TTSEngine([])
