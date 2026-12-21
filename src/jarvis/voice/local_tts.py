"""Voz clonada local (XTTS-v2 em CPU) — a única voz do Jarvis.

O modelo roda em um ambiente Python separado (ex.: D:\\JarvisVoice\\venv) para
não misturar torch/transformers com as dependências do Jarvis. Este módulo é o
cliente: inicia `scripts/local_voice_worker.py` sob demanda, conversa por JSON
no stdin/stdout e devolve PCM 16-bit mono 24 kHz (o mesmo formato do player).
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable

from ..config import PROJECT_ROOT

log = logging.getLogger("jarvis.local_tts")

ChunkCallback = Callable[[bytes], None]


class LocalTTSError(RuntimeError):
    pass


class LocalCloneTTS:
    """Cliente TTS para o worker XTTS-v2 local."""

    name = "local"
    short = "Voz local"
    available = True

    def __init__(
        self,
        python: str,
        script: str,
        reference: str,
        *,
        language: str = "pt",
        threads: int = 4,
        speed: float = 1.0,
        startup_timeout: float = 420.0,
        timeout: float = 300.0,
        log_path: str | Path | None = None,
    ) -> None:
        self.python = Path(python).expanduser()
        self.script = Path(script).expanduser()
        self.reference = Path(reference).expanduser()
        if not self.script.is_absolute():
            self.script = PROJECT_ROOT / self.script
        if not self.reference.is_absolute():
            self.reference = PROJECT_ROOT / self.reference
        self.language = language or "pt"
        self.threads = max(1, int(threads))
        self.speed = float(speed)
        self.startup_timeout = float(startup_timeout)
        self.timeout = float(timeout)
        self.log_path = Path(log_path) if log_path else PROJECT_ROOT / "logs" / "local_voice.log"

        self._proc: asyncio.subprocess.Process | None = None
        self._reader_task: asyncio.Task | None = None
        self._log_file = None
        self._ready: asyncio.Event | None = None
        self._ready_msg: dict | None = None
        self._pending: dict[str, asyncio.Future] = {}
        self._start_lock: asyncio.Lock | None = None
        self._request_lock: asyncio.Lock | None = None
        self._counter = 0
        self._last_error = ""

    @property
    def label(self) -> str:
        return "Voz clonada local (XTTS-v2 · CPU)"

    @property
    def installed(self) -> bool:
        return self.python.is_file() and self.script.is_file() and self.reference.is_file()

    def _locks(self) -> None:
        if self._start_lock is None:
            self._start_lock = asyncio.Lock()
        if self._request_lock is None:
            self._request_lock = asyncio.Lock()

    async def _read_loop(self, proc: asyncio.subprocess.Process) -> None:
        assert proc.stdout is not None
        try:
            while True:
                raw = await proc.stdout.readline()
                if not raw:
                    break
                try:
                    msg = json.loads(raw.decode("utf-8", "replace"))
                except Exception:
                    log.debug("linha inválida do worker local: %r", raw[:120])
                    continue
                if "ready" in msg:
                    self._ready_msg = msg
                    if self._ready is not None:
                        self._ready.set()
                    continue
                rid = str(msg.get("id", ""))
                fut = self._pending.get(rid)
                if fut is not None and not fut.done():
                    fut.set_result(msg)
        except asyncio.CancelledError:
            pass
        except Exception as exc:  # pragma: no cover
            log.warning("leitor do worker local falhou: %s", exc)
            self._last_error = f"{type(exc).__name__}: {exc}"
        finally:
            if self._proc is proc:
                self._proc = None
            if self._ready is not None:
                self._ready.set()  # acorda quem espera (sem ready_msg => erro)
            detail = getattr(self, "_last_error", "")
            error = "a voz local encerrou inesperadamente (veja logs/local_voice.log)"
            if detail:
                error += f" [{detail}]"
            err = LocalTTSError(error)
            for fut in list(self._pending.values()):
                if not fut.done():
                    fut.set_exception(err)
            self._pending.clear()

    async def _shutdown_locked(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is not None and proc.returncode is None:
            try:
                if proc.stdin is not None:
                    proc.stdin.write(b'{"shutdown": true}\n')
                    await proc.stdin.drain()
            except Exception:
                pass
            try:
                await asyncio.wait_for(proc.wait(), timeout=3.0)
            except Exception:
                try:
                    proc.kill()
                    await proc.wait()
                except Exception:
                    pass
        if proc is not None:
            # fecha os pipes do subprocesso antes do event loop terminar (evita
            # "Event loop is closed"/"I/O operation on closed pipe" no fim do comando)
            transport = getattr(proc, "_transport", None)
            if transport is not None:
                try:
                    transport.close()
                except Exception:
                    pass
            await asyncio.sleep(0.05)
        reader = self._reader_task
        self._reader_task = None
        if reader is not None and not reader.done():
            reader.cancel()
            await asyncio.gather(reader, return_exceptions=True)
        if self._log_file is not None:
            try:
                self._log_file.close()
            except Exception:
                pass
            self._log_file = None

    async def _ensure_started(self) -> None:
        self._locks()
        assert self._start_lock is not None
        proc = self._proc
        if proc is not None and proc.returncode is None and self._ready_msg and self._ready_msg.get("ready"):
            return
        async with self._start_lock:
            proc = self._proc
            if proc is not None and proc.returncode is None and self._ready_msg and self._ready_msg.get("ready"):
                return
            if not self.installed:
                raise LocalTTSError(
                    f"voz local não instalada (python={self.python}, script={self.script}, ref={self.reference})"
                )
            await self._shutdown_locked()
            self._ready_msg = None
            self._last_error = ""
            self._ready = asyncio.Event()
            self._pending = {}
            try:
                self.log_path.parent.mkdir(parents=True, exist_ok=True)
                self._log_file = open(self.log_path, "a", encoding="utf-8", errors="replace")
            except Exception:
                self._log_file = None
            env = dict(os.environ)
            env["PYTHONUTF8"] = "1"
            env["PYTHONIOENCODING"] = "utf-8"
            env["HF_HUB_DISABLE_SYMLINKS_WARNING"] = "1"
            env["HF_HUB_DISABLE_PROGRESS_BARS"] = "1"
            env["COQUI_TOS_AGREED"] = "1"  # aceita a licença CPML não comercial do modelo
            # O modelo mora sempre junto do ambiente da voz (ignora um HF_HOME global,
            # que faria o worker baixar os 1.9 GB de novo em outro lugar).
            venv_root = self.python.resolve().parents[2]
            env["TTS_HOME"] = str(venv_root / "tts_home")
            env["HF_HOME"] = str(venv_root / "hf")
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
            cmd = [
                str(self.python),
                "-u",
                str(self.script),
                "--reference",
                str(self.reference),
                "--language",
                self.language,
                "--threads",
                str(self.threads),
                "--speed",
                str(self.speed),
            ]
            log.info("iniciando worker de voz local: %s %s", self.python, self.script)
            started = time.monotonic()
            try:
                proc = await asyncio.create_subprocess_exec(
                    *cmd,
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=self._log_file or asyncio.subprocess.DEVNULL,
                    env=env,
                    creationflags=creationflags,
                    # cada resposta traz o PCM em base64 numa linha só (alguns MB)
                    limit=32 * 1024 * 1024,
                )
            except Exception as exc:
                raise LocalTTSError(f"não consegui iniciar a voz local: {type(exc).__name__}: {exc}") from exc
            self._proc = proc
            self._reader_task = asyncio.create_task(self._read_loop(proc), name="local-voice-reader")
            try:
                await asyncio.wait_for(self._ready.wait(), timeout=self.startup_timeout)
            except asyncio.TimeoutError as exc:
                await self._shutdown_locked()
                raise LocalTTSError(
                    f"voz local: tempo esgotado ({self.startup_timeout:.0f}s) carregando o modelo "
                    "(veja logs/local_voice.log)"
                ) from exc
            msg = self._ready_msg
            if not msg or not msg.get("ready"):
                detail = (msg or {}).get("error") or "processo encerrou sem mensagem de pronto"
                await self._shutdown_locked()
                raise LocalTTSError(f"voz local não carregou: {detail} (veja logs/local_voice.log)")
            log.info("worker de voz local pronto (%.1f s de espera)", time.monotonic() - started)

    async def _send_cancel(self, rid: str) -> None:
        proc = self._proc
        if proc is None or proc.stdin is None or proc.returncode is not None:
            return
        try:
            proc.stdin.write((json.dumps({"id": rid, "cancel": True}) + "\n").encode("utf-8"))
            await proc.stdin.drain()
        except Exception:
            pass

    async def request(self, text: str, timeout: float | None = None) -> bytes:
        self._locks()
        assert self._request_lock is not None
        async with self._request_lock:
            await self._ensure_started()
            proc = self._proc
            assert proc is not None and proc.stdin is not None
            self._counter += 1
            rid = str(self._counter)
            fut = asyncio.get_running_loop().create_future()
            self._pending[rid] = fut
            payload = json.dumps({"id": rid, "text": text}, ensure_ascii=False) + "\n"
            try:
                proc.stdin.write(payload.encode("utf-8"))
                await proc.stdin.drain()
            except Exception as exc:
                self._pending.pop(rid, None)
                raise LocalTTSError(f"voz local: falha ao enviar texto ({type(exc).__name__})") from exc
            try:
                msg = await asyncio.wait_for(fut, timeout=float(timeout or self.timeout))
            except asyncio.CancelledError:
                self._pending.pop(rid, None)
                await self._send_cancel(rid)
                raise
            except asyncio.TimeoutError as exc:
                self._pending.pop(rid, None)
                await self._send_cancel(rid)
                raise LocalTTSError("voz local: tempo esgotado gerando o áudio") from exc
            self._pending.pop(rid, None)
            if msg.get("error"):
                raise LocalTTSError(f"voz local: {msg['error']}")
            audio = base64.b64decode(msg.get("audio") or "")
            if not audio:
                raise LocalTTSError("voz local: resposta sem áudio")
            return audio

    async def synthesize(self, text: str, on_chunk: ChunkCallback | None = None) -> bytes:
        text = " ".join(str(text or "").split())
        if not text:
            return b""
        pcm = await self.request(text)
        if on_chunk is not None:
            on_chunk(pcm)
        return pcm

    async def warmup(self) -> None:
        """Sobe o worker e carrega o modelo (para não atrasar a primeira frase)."""
        self._locks()
        assert self._start_lock is not None
        async with self._start_lock:
            if self._proc is not None and self._proc.returncode is None and self._ready_msg and self._ready_msg.get("ready"):
                return
        await self._ensure_started()

    async def close(self) -> None:
        self._locks()
        assert self._start_lock is not None
        async with self._start_lock:
            await self._shutdown_locked()
