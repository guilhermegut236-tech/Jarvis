"""Prepara o áudio de referência da voz clonada (XTTS-v2) a partir de qualquer áudio.

Converte para WAV mono 24 kHz/16-bit e corta o excesso (padrão: até 20 s),
salvando em data/voice/<perfil>.wav (perfil padrão: "reference").
"""
from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

from ..config import PROJECT_ROOT

REFERENCE_MAX_SECONDS = 20.0
REFERENCE_MIN_SECONDS = 4.0


class ReferenceError(RuntimeError):
    pass


def sanitize_voice_name(name: str) -> str:
    clean = re.sub(r"[^a-zA-Z0-9_-]+", "", str(name or "").strip().lower())
    return clean[:32]


def ffmpeg_exe() -> str:
    exe = shutil.which("ffmpeg")
    if not exe:
        raise ReferenceError("ffmpeg não encontrado no PATH (instale com: winget install Gyan.FFmpeg)")
    return exe


def _duration(path: Path) -> float:
    exe = shutil.which("ffprobe") or "ffprobe"
    try:
        proc = subprocess.run(
            [exe, "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", str(path)],
            capture_output=True,
            text=True,
        )
        return float(proc.stdout.strip())
    except Exception:
        return 0.0


def _run(cmd: list[str], log) -> None:
    log("  $ " + " ".join(str(c) for c in cmd))
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        detail = (proc.stderr or "").strip().splitlines()
        raise ReferenceError(f"ffmpeg falhou: {detail[-1] if detail else proc.returncode}")


def prepare_reference(
    audio: str | Path,
    *,
    trim: float | None = None,
    name: str | None = None,
    log=print,
) -> Path:
    """Converte `audio` na referência da voz clonada e devolve o caminho do WAV."""
    audio = Path(audio).expanduser()
    if not audio.is_file():
        raise ReferenceError(f"arquivo de áudio não encontrado: {audio}")
    profile = sanitize_voice_name(name) if name else "reference"
    if not profile:
        raise ReferenceError("nome de voz inválido (use letras, números, _ ou -)")
    ffmpeg = ffmpeg_exe()
    out_dir = PROJECT_ROOT / "data" / "voice"
    out_dir.mkdir(parents=True, exist_ok=True)
    ref = out_dir / f"{profile}.wav"
    log(f"Preparando voz '{profile}' a partir de {audio.name}…")
    _run(
        [ffmpeg, "-y", "-v", "error", "-i", str(audio), "-ac", "1", "-ar", "24000", "-sample_fmt", "s16", str(ref)],
        log,
    )
    duration = _duration(ref)
    if duration <= 0:
        raise ReferenceError("não consegui ler a duração do áudio convertido")
    if duration < REFERENCE_MIN_SECONDS:
        log(f"  [aviso] áudio curto ({duration:.1f}s); o ideal são 6–20 s de fala limpa de um só falante")
    limit = float(trim) if trim else min(duration, REFERENCE_MAX_SECONDS)
    limit = max(3.0, min(limit, duration, 30.0))
    if limit < duration - 0.05:
        clip = out_dir / f"{profile}_clip.wav"
        _run(
            [ffmpeg, "-y", "-v", "error", "-t", f"{limit:.2f}", "-i", str(ref), "-ac", "1", "-ar", "24000", "-sample_fmt", "s16", str(clip)],
            log,
        )
        clip.replace(ref)
        log(f"  referência: primeiros {limit:.1f}s de {duration:.1f}s → {ref}")
    else:
        log(f"  referência: {duration:.1f}s → {ref}")
    return ref
