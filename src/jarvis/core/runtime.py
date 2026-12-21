"""Runtime do Jarvis: orquestra cérebro (Live ou pipeline), voz, ferramentas, memória e automações.

Roda dentro de um event loop asyncio (thread própria quando usado pela HUD).
A HUD conversa com o runtime apenas pelo EventBus e por métodos thread-safe.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime

from ..config import ensure_dirs
from ..engine.live import LiveBrain
from ..engine.pipeline import PipelineBrain
from ..memory.vault import ObsidianVault, human_date
from ..tools import make_context, build_registry
from ..tools.agents import AgentStore
from ..tools.registry import ToolRegistry  # noqa: F401 (reexport para testes)
from ..tools.timers import ReminderStore
from ..voice.audio_io import AudioPlayer, MicStream

log = logging.getLogger("jarvis.runtime")


class JarvisRuntime:
    def __init__(self, config, *, enable_audio: bool = True) -> None:
        ensure_dirs(config)
        self.config = config
        self.enable_audio = enable_audio

        self.vault = ObsidianVault(config.vault_dir)
        self.vault.ensure_structure(config.assistant.user_name)

        from ..core.bus import EventBus

        self.bus = EventBus()
        self.ctx = make_context(config, self.vault, self.bus)
        self.reminders = ReminderStore(config.reminders_file)
        self.ctx.reminders = self.reminders
        self.agents = AgentStore(config.agents_file)
        self.ctx.agents = self.agents
        self.registry = build_registry(self.ctx)
        self.ctx.runtime = self

        self.player: AudioPlayer | None = None
        self.mic: MicStream | None = None
        self.brain: LiveBrain | None = None

        self._loop: asyncio.AbstractEventLoop | None = None
        self._tasks: list[asyncio.Task] = []
        self._muted = not bool(config.ui.listen_on_start)
        self._running = False
        self._pending_announcements: list[str] = []
        self._last_brief_date = None
        self._started_at: datetime | None = None

        # eventos internos
        self.bus.subscribe("transcript_commit", self._on_transcript_commit)
        self.bus.subscribe("reminder_due", self._on_reminder_due)
        self.bus.subscribe("session_started", self._on_session_started)
        self.bus.subscribe("session_idle", self._on_session_idle)

    # ================================================================ propriedades
    @property
    def muted(self) -> bool:
        return self._muted

    @property
    def state(self) -> str:
        return self.brain.state if self.brain is not None else "standby"

    # ================================================================ ciclo de vida
    async def start(self) -> None:
        if self._running:
            return
        self._loop = asyncio.get_running_loop()
        self.bus.bind_loop(self._loop)
        self._running = True
        self._started_at = datetime.now()

        mode = (self.config.brain.mode or "live").strip().lower()
        if mode not in ("live", "pipeline"):
            self.bus.emit(
                "error",
                source="runtime",
                message="O modo 'text' não usa a HUD por voz. Use `jarvis chat` no terminal ou mude mode para \"live\" ou \"pipeline\" no config/jarvis.toml.",
            )
        if self.enable_audio:
            self._start_audio()

        if mode == "pipeline":
            self.brain = PipelineBrain(self.config, self.registry, self.bus, player=self.player, mic=self.mic)
        elif mode == "live":
            self.brain = LiveBrain(self.config, self.registry, self.bus, player=self.player, mic=self.mic)
        if self.brain is not None:
            await self.brain.start()
            if not self._muted:
                await self.brain.activate()

        self._tasks = [
            asyncio.create_task(self._reminder_loop(), name="runtime-reminders"),
            asyncio.create_task(self._automation_loop(), name="runtime-automation"),
            asyncio.create_task(self._agent_loop(), name="runtime-agents"),
        ]
        self.bus.emit("runtime_started", muted=self._muted)

    def _start_audio(self) -> None:
        cfg = self.config
        player = AudioPlayer(device=cfg.voice.output_device)
        if player.start():
            self.player = player
        else:
            self.bus.emit("warning", message=f"Saída de áudio indisponível ({player.last_error}). O Jarvis vai responder só por texto.")
        mic = MicStream(self._loop, device=cfg.voice.input_device)
        if mic.start():
            self.mic = mic
        else:
            self.bus.emit("warning", message=f"Microfone indisponível ({mic.last_error}). Use o campo de texto ou o atalho de digitação.")

    async def stop(self) -> None:
        if not self._running:
            return
        self._running = False
        for task in self._tasks:
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks = []
        if self.brain is not None:
            await self.brain.stop()
        if self.mic is not None:
            self.mic.stop()
        if self.player is not None:
            self.player.stop()
        self.bus.emit("runtime_stopped")

    # ================================================================ comandos (thread-safe via loop)
    async def set_muted(self, muted: bool) -> None:
        if self.brain is None:
            return
        muted = bool(muted)
        changed = muted != self._muted
        self._muted = muted
        if changed:
            self.bus.emit("mute_changed", muted=muted)
        if muted:
            await self.brain.deactivate()
        else:
            await self.brain.activate()

    async def toggle_mute(self) -> None:
        await self.set_muted(not self._muted)

    async def set_input_device(self, device: str) -> bool:
        """Troca o microfone em tempo real e salva a escolha no config."""
        name = str(device or "").strip()
        if self.mic is not None and not self.mic.switch_device(name):
            msg = f"Não consegui abrir o microfone '{name or 'padrão do Windows'}': {self.mic.last_error}"
            log.warning(msg)
            self.bus.emit("warning", message=msg)
            return False
        self.config.voice.input_device = name
        self._save_voice_setting("input_device", name)
        suffix = "" if self.mic is not None else " (vale no próximo início)"
        self.bus.emit("info", message=f"Microfone: {name or 'padrão do Windows'}{suffix}.")
        return True

    async def set_output_device(self, device: str) -> bool:
        """Troca a saída de áudio em tempo real e salva a escolha no config."""
        name = str(device or "").strip()
        if self.player is not None and not self.player.switch_device(name):
            msg = f"Não consegui abrir a saída '{name or 'padrão do Windows'}': {self.player.last_error}"
            log.warning(msg)
            self.bus.emit("warning", message=msg)
            return False
        self.config.voice.output_device = name
        self._save_voice_setting("output_device", name)
        suffix = "" if self.player is not None else " (vale no próximo início)"
        self.bus.emit("info", message=f"Saída de áudio: {name or 'padrão do Windows'}{suffix}.")
        return True

    def _save_voice_setting(self, key: str, value: str) -> None:
        try:
            from .. import config as config_module

            config_module.set_toml_value("voice", key, value)
        except Exception as exc:
            log.warning("não consegui salvar %s no config: %s", key, exc)
            self.bus.emit("warning", message=f"Não consegui salvar a configuração de áudio: {exc}")

    async def send_text(self, text: str) -> bool:
        if self.brain is None:
            return False
        if self._muted:
            await self.set_muted(False)
        ok = await self.brain.send_text(text)
        if not ok:
            # a sessão pode estar conectando; espera um pouco
            for _ in range(50):
                await asyncio.sleep(0.2)
                if await self.brain.send_text(text):
                    ok = True
                    break
        if not ok:
            self.bus.emit("error", source="runtime", message="Não consegui enviar a mensagem: a sessão Live não está conectada.")
        return ok

    async def interrupt(self) -> None:
        if self.brain is not None:
            self.brain.interrupt()

    async def announce(self, text: str) -> bool:
        """Faz o Jarvis falar algo por iniciativa própria (se estiver ouvindo)."""
        if self.brain is not None and self.brain.has_session and not self._muted:
            return await self.brain.proactive(text)
        self._pending_announcements.append(text)
        return False

    # ================================================================ eventos
    def _on_transcript_commit(self, event: dict) -> None:
        try:
            self.vault.append_conversation(str(event.get("role", "model")), str(event.get("text", "")))
        except Exception:
            log.debug("falha ao registrar conversa no cofre", exc_info=True)

    def _on_reminder_due(self, event: dict) -> None:
        if self._loop is None:
            return
        text = str(event.get("text", ""))
        kind = event.get("kind", "reminder")
        message = f"Lembrete: {text}" if kind == "reminder" else text
        if self.brain is not None and self.brain.has_session and not self._muted:
            asyncio.run_coroutine_threadsafe(self.brain.proactive(message), self._loop)
        else:
            self._pending_announcements.append(message)

    def _on_session_started(self, event: dict) -> None:
        if self._loop is None or self._muted:
            return
        if self._pending_announcements:
            asyncio.run_coroutine_threadsafe(self._announce_pending(), self._loop)

    def _on_session_idle(self, event: dict) -> None:
        # sem microfone e ocioso: runtime passa a ficar "pausado" para não reconectar em loop
        if self._muted:
            return
        self._muted = True
        self.bus.emit("mute_changed", muted=True)

    async def _announce_pending(self) -> None:
        await asyncio.sleep(1.5)
        while self._pending_announcements and self.brain is not None and self.brain.has_session and not self._muted:
            message = self._pending_announcements.pop(0)
            if not await self.brain.proactive(message):
                self._pending_announcements.insert(0, message)
                break
            await asyncio.sleep(1.0)

    # ================================================================ automações
    async def _reminder_loop(self) -> None:
        while True:
            await asyncio.sleep(1.0)
            try:
                due = self.reminders.pop_due()
            except Exception:
                log.exception("falha ao verificar lembretes")
                continue
            for reminder in due:
                log.info("lembrete disparado: %s", reminder.text)
                self.bus.emit("reminder_due", id=reminder.id, text=reminder.text, kind=reminder.kind, due=reminder.due)

    async def _agent_loop(self) -> None:
        """Verifica os agentes persistentes e roda os vencidos como turnos de pensamento."""
        while True:
            await asyncio.sleep(5.0)
            try:
                due = self.agents.pop_due()
            except Exception:
                log.exception("falha ao verificar agentes")
                continue
            for agent in due:
                log.info("agente disparado: %s", agent.name)
                self.bus.emit("agent_due", id=agent.id, name=agent.name, task=agent.task)
                prompt = (
                    f"[AGENTE AUTOMÁTICO \"{agent.name}\"] {agent.task} "
                    "Esta é a execução recorrente do agente. Faça a verificação pedida, usando ferramentas se precisar. "
                    "Se houver algo relevante para o usuário, avise em uma frase curta e natural, em português do Brasil. "
                    "Se nada relevante, responda exatamente: NADA_RELEVANTE."
                )
                await self.announce(prompt)

    async def _automation_loop(self) -> None:
        at = str(self.config.automation.morning_brief_at or "").strip()
        if not at or ":" not in at:
            return
        try:
            hour, minute = (int(part) for part in at.split(":", 1))
        except ValueError:
            log.warning("morning_brief_at inválido: %s", at)
            return
        while True:
            await asyncio.sleep(15.0)
            now = datetime.now()
            if now.hour == hour and now.minute == minute and self._last_brief_date != now.date():
                self._last_brief_date = now.date()
                prompt = (
                    f"Briefing matinal ({human_date(now.date())}): dê bom dia ao usuário pelo nome, "
                    "informe em poucas frases as tarefas abertas de hoje e as atrasadas (se houver), os "
                    "lembretes das próximas horas e, se fizer sentido, uma informação útil do dia. Seja breve."
                )
                await self.announce(prompt)
