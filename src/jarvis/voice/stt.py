"""Transcrição de fala (STT) para o modo pipeline.

Usa os modelos de transcrição do Gemini (`gemini-transcribe-1` e reservas).
Recebe um WAV (16-bit mono) da fala do usuário e devolve o texto em pt-BR.
"""
from __future__ import annotations

import asyncio
import logging
import re

from google import genai
from google.genai import types

from ..engine.text import _model_unavailable

log = logging.getLogger("jarvis.stt")

_STT_INSTRUCTION = (
    "Transcreva fielmente o que foi dito neste áudio em português do Brasil. "
    "Responda apenas com o texto transcrito, sem comentários, sem aspas e sem formatação."
)


class STTError(RuntimeError):
    pass


def _clean_transcript(text: str) -> str:
    text = " ".join(str(text or "").split()).strip()
    text = re.sub(r"^(transcrição|transcricao|texto|áudio transcrito)\s*:\s*", "", text, flags=re.I)
    if len(text) >= 2 and text[0] in "\"“'‘" and text[-1] in "\"”'’":
        text = text[1:-1].strip()
    return text


def _extract_gemini_text(response) -> str:
    """Lê só as partes de texto (evita o warning do SDK sobre partes de áudio)."""
    pieces: list[str] = []
    for cand in getattr(response, "candidates", None) or []:
        content = getattr(cand, "content", None)
        for part in getattr(content, "parts", None) or []:
            if getattr(part, "thought", False):
                continue
            text = getattr(part, "text", None)
            if text:
                pieces.append(str(text))
    if pieces:
        return " ".join(pieces)
    try:
        return getattr(response, "text", "") or ""
    except Exception:
        return ""


class GeminiSTT:
    def __init__(
        self,
        api_key: str,
        *,
        model: str = "gemini-transcribe-1",
        fallbacks: list[str] | tuple[str, ...] = (),
        timeout: float = 45.0,
    ) -> None:
        if not api_key:
            raise STTError("GEMINI_API_KEY ausente para a transcrição de voz")
        self._client = genai.Client(api_key=api_key, http_options={"api_version": "v1beta"})
        self.model = model
        self._active_model = model
        self._fallbacks = [m for m in (fallbacks or []) if m and m != model]
        self.timeout = float(timeout)

    @property
    def label(self) -> str:
        return f"Gemini STT ({self._active_model})"

    async def transcribe(self, audio: bytes, mime_type: str = "audio/wav") -> str:
        if not audio:
            return ""
        contents = [
            types.Part.from_bytes(data=audio, mime_type=mime_type),
            types.Part(text=_STT_INSTRUCTION),
        ]
        models: list[str] = []
        for model in [self._active_model, self.model, *self._fallbacks]:
            if model and model not in models:
                models.append(model)
        last_error = ""
        for model in models:
            try:
                response = await asyncio.wait_for(
                    self._client.aio.models.generate_content(
                        model=model,
                        contents=contents,
                        config=types.GenerateContentConfig(temperature=0.0, max_output_tokens=2048),
                    ),
                    timeout=self.timeout,
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if not _model_unavailable(exc):
                    raise STTError(f"Gemini STT: {type(exc).__name__}: {str(exc)[:200]}") from exc
                last_error = f"{model}: {type(exc).__name__}"
                log.warning("STT %s indisponível (%s); tentando o próximo", model, type(exc).__name__)
                continue
            if model != self._active_model:
                log.warning("STT: passando a usar %s", model)
                self._active_model = model
            return _clean_transcript(_extract_gemini_text(response))
        raise STTError(f"Gemini STT: nenhum modelo respondeu ({last_error or 'sem detalhes'})")
