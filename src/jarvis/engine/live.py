"""Engine Live: conversa contínua por voz com o Gemini Live 1.

Fluxo:
  microfone (16 kHz PCM) --send_realtime_input-->  Gemini Live (VAD, barge-in)
  Gemini Live --áudio 24 kHz / transcrições / tool calls-->  alto-falante + ferramentas

- Sessão persistente com reconexão automática (session resumption + compressão de contexto).
- Ferramentas executadas em paralelo à recepção do áudio (o áudio nunca trava).
- Interrupção manual (flush do player + descarte do áudio restante do turno).
- Pausar escuta = fechar a sessão; retomar = abrir nova sessão já com o contexto do cofre.
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from google import genai
from google.genai import types

from ..prompts import build_system_prompt

log = logging.getLogger("jarvis.live")

AUDIO_IN_MIME = "audio/pcm;rate=16000"


def _friendly_error(exc: Exception) -> str:
    text = f"{type(exc).__name__}: {exc}"
    low = text.lower()
    if "api key" in low or "api_key" in low or "permission" in low or "unauthenticated" in low or "401" in low or "403" in low:
        return "Chave da API inválida ou sem permissão. Confira o GEMINI_API_KEY no arquivo .env."
    if "resource_exhausted" in low or "429" in low or "quota" in low or "rate limit" in low:
        return "Limite de uso do Gemini atingido. Aguarde alguns instantes e tente de novo."
    if "not found" in low or "404" in low:
        return f"Modelo ou recurso não encontrado no Gemini ({text[:160]})."
    if any(k in low for k in ("connect", "network", "getaddrinfo", "timeout", "unavailable", "dns", "ssl")):
        return "Sem conexão com o Gemini. Verifique sua internet."
    return f"Erro na sessão Live: {text[:220]}"


class LiveBrain:
    def __init__(self, config, registry, bus, player=None, mic=None) -> None:
        self.config = config
        self.registry = registry
        self.bus = bus
        self.player = player
        self.mic = mic
        self.model = config.brain.live_model

        self._client: genai.Client | None = None
        if config.brain.api_key:
            self._client = genai.Client(
                api_key=config.brain.api_key,
                http_options={"api_version": "v1beta"},
            )

        self._loop: asyncio.AbstractEventLoop | None = None
        self._active = False
        self._running = False
        self._supervisor: asyncio.Task | None = None
        self._session_task: asyncio.Task | None = None
        self._session = None
        self._send_lock = asyncio.Lock()
        self._resumption_handle: str | None = None
        self._consecutive_failures = 0
        self._state = "standby"
        self._wake = asyncio.Event()
        self._user_buf = ""
        self._model_buf = ""
        self._drop_audio_until_turn = False
        self._last_activity = 0.0
        self._tool_tasks: set[asyncio.Task] = set()
        self._search_enabled = bool(config.brain.google_search)
        self._audio_chunks_in = 0

        if player is not None:
            player.on_drained = self._on_player_drained

    # ================================================================ propriedades
    @property
    def state(self) -> str:
        return self._state

    @property
    def is_active(self) -> bool:
        return self._active

    @property
    def has_session(self) -> bool:
        return self._session is not None

    # ================================================================ ciclo de vida
    async def start(self) -> None:
        if self._running:
            return
        self._loop = asyncio.get_running_loop()
        self._running = True
        self.registry.ctx.brain = self
        self._supervisor = asyncio.create_task(self._supervise(), name="live-supervisor")

    async def stop(self) -> None:
        self._running = False
        self._active = False
        self._wake.set()
        for task in (self._session_task, self._supervisor):
            if task is not None and not task.done():
                task.cancel()
        await asyncio.gather(
            *[t for t in (self._session_task, self._supervisor) if t is not None],
            return_exceptions=True,
        )
        self._session_task = None
        self._supervisor = None
        self._set_state("standby")

    async def activate(self) -> None:
        """Retoma a escuta (abre a sessão Live se necessário)."""
        self._active = True
        self._wake.set()

    async def deactivate(self) -> None:
        """Pausa a escuta: fecha a sessão Live e coloca em espera."""
        self._active = False
        task = self._session_task
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        if self.player is not None:
            self.player.flush()
        self._reset_buffers()
        self._set_state("standby")

    def interrupt(self) -> None:
        """Interrompe a fala do Jarvis agora (barge-in manual)."""
        if self.player is not None:
            self.player.flush()
        self._drop_audio_until_turn = True
        self._flush_model_buffer()
        if self._session is not None:
            self._set_state("listening")

    # ================================================================ supervisão
    async def _supervise(self) -> None:
        backoff = 1.0
        while self._running:
            if not self._active:
                self._set_state("standby")
                self._wake.clear()
                await self._wake.wait()
                backoff = 1.0
                if not self._running:
                    break
            if self._client is None:
                self._set_state("error")
                self.bus.emit(
                    "error",
                    source="live",
                    message="Chave do Gemini ausente. Abra o arquivo .env na pasta do Jarvis e cole a GEMINI_API_KEY.",
                )
                await asyncio.sleep(4)
                continue

            self._session_task = asyncio.create_task(self._run_session(), name="live-session")
            try:
                await self._session_task
                self._consecutive_failures = 0
                backoff = 1.0
                if self._running and self._active:
                    await asyncio.sleep(0.4)  # fim normal (go_away/servidor): reconecta
            except asyncio.CancelledError:
                if not self._running:
                    raise
                # cancelada por deactivate(): volta ao laço (standby)
                if self._active:
                    await asyncio.sleep(0.2)
            except Exception as exc:
                self._consecutive_failures += 1
                msg = _friendly_error(exc)
                log.warning("sessão Live caiu (%s): %s", self._consecutive_failures, exc)
                low = str(exc).lower()
                if self._search_enabled and ("google_search" in low or "search" in low) and "function" in low:
                    self._search_enabled = False
                    log.warning("desativando busca Google na sessão Live por incompatibilidade")
                if self._consecutive_failures >= 3:
                    self._resumption_handle = None
                self.bus.emit("error", source="live", message=msg)
                self._set_state("error")
                if self._running and self._active:
                    await asyncio.sleep(backoff)
                    backoff = min(backoff * 2, 30.0)
            finally:
                self._session_task = None
                self._session = None
                self._reset_buffers()

    # ================================================================ sessão
    def _declaration_behavior(self) -> str:
        level = (self.config.brain.thinking_level or "").strip().upper()
        return "BLOCKING" if level in ("", "MINIMAL") else "NON_BLOCKING"

    def _function_declarations(self) -> list[types.FunctionDeclaration]:
        behavior = self._declaration_behavior()
        decls: list[types.FunctionDeclaration] = []
        for item in self.registry.declarations():
            try:
                decls.append(
                    types.FunctionDeclaration(
                        name=item["name"],
                        description=item["description"],
                        parameters=item["parameters"],
                        behavior=behavior,
                    )
                )
            except Exception:
                log.exception("declaração inválida para a ferramenta %s", item.get("name"))
        return decls

    def _build_config(self) -> types.LiveConnectConfig:
        brain = self.config.brain
        voice = self.config.voice
        system_prompt = build_system_prompt(self.config, self.registry.ctx.vault)

        tools: list[types.Tool] = [types.Tool(function_declarations=self._function_declarations())]
        if self._search_enabled:
            tools.append(types.Tool(google_search=types.GoogleSearch()))

        StartS, EndS = types.StartSensitivity, types.EndSensitivity
        start_sens = StartS.START_SENSITIVITY_HIGH if str(voice.vad_start_sensitivity).lower().startswith("h") else StartS.START_SENSITIVITY_LOW
        end_sens = EndS.END_SENSITIVITY_HIGH if str(voice.vad_end_sensitivity).lower().startswith("h") else EndS.END_SENSITIVITY_LOW

        kwargs: dict[str, Any] = dict(
            response_modalities=["AUDIO"],
            system_instruction=types.Content(parts=[types.Part(text=system_prompt)]),
            tools=tools,
            speech_config=types.SpeechConfig(
                voice_config=types.VoiceConfig(
                    prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=voice.voice or "Kore")
                )
            ),
            input_audio_transcription=types.AudioTranscriptionConfig(),
            output_audio_transcription=types.AudioTranscriptionConfig(),
            realtime_input_config=types.RealtimeInputConfig(
                automatic_activity_detection=types.AutomaticActivityDetection(
                    disabled=False,
                    start_of_speech_sensitivity=start_sens,
                    end_of_speech_sensitivity=end_sens,
                    prefix_padding_ms=20,
                    silence_duration_ms=int(voice.vad_silence_ms),
                )
            ),
            context_window_compression=types.ContextWindowCompressionConfig(
                sliding_window=types.SlidingWindow()
            ),
            session_resumption=types.SessionResumptionConfig(handle=self._resumption_handle),
        )
        level = (brain.thinking_level or "").strip().upper()
        if level and level not in ("NONE", "OFF", "DEFAULT"):
            kwargs["thinking_config"] = types.ThinkingConfig(thinking_level=level)
        return types.LiveConnectConfig(**kwargs)

    async def _run_session(self) -> None:
        assert self._client is not None
        self._set_state("connecting")
        self._reset_buffers()
        self._drop_audio_until_turn = False
        config = self._build_config()

        async with self._client.aio.live.connect(model=self.model, config=config) as session:
            self._session = session
            self._last_activity = time.monotonic()
            if self.mic is not None:
                self.mic.drain()
            self._set_state("listening")
            self.bus.emit("session_started", model=self.model)

            tasks: list[asyncio.Task] = [
                asyncio.create_task(self._receive_loop(session), name="live-recv"),
                asyncio.create_task(self._watchdog_loop(), name="live-watchdog"),
            ]
            if self.mic is not None:
                tasks.append(asyncio.create_task(self._mic_loop(session), name="live-mic"))
            try:
                done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    if task.cancelled():
                        continue
                    exc = task.exception()
                    if exc is not None:
                        raise exc
            finally:
                for task in tasks:
                    if not task.done():
                        task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                for task in list(self._tool_tasks):
                    task.cancel()
                if self._tool_tasks:
                    await asyncio.gather(*list(self._tool_tasks), return_exceptions=True)
                self._tool_tasks.clear()
                self._session = None
                if self.player is not None:
                    self.player.flush()
                self._flush_user_buffer()
                self._flush_model_buffer()

    # ---------------------------------------------------------------- laços
    async def _mic_loop(self, session) -> None:
        assert self.mic is not None
        half_duplex = self.config.voice.barge_in_mode == "half_duplex"
        while True:
            chunk = await self.mic.get_chunk()
            if self._session is not session:
                return
            if half_duplex and self.player is not None and self.player.is_playing:
                continue  # não envia o próprio eco do Jarvis ao servidor
            try:
                async with self._send_lock:
                    await session.send_realtime_input(audio=types.Blob(data=chunk, mime_type=AUDIO_IN_MIME))
                self._last_activity = time.monotonic()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                # sessão caiu: deixa o receiver/supervisor cuidar da reconexão
                log.debug("falha ao enviar áudio: %s", exc)
                return

    async def _receive_loop(self, session) -> None:
        # No SDK atual, `session.receive()` entrega UM turno completo e encerra o
        # iterador. É preciso reabri-lo a cada turno para manter a conversa viva.
        while True:
            received_any = False
            async for message in session.receive():
                received_any = True
                if message.go_away is not None:
                    left = getattr(message.go_away, "time_left", None)
                    log.info("servidor enviou go_away (time_left=%s); vou reconectar", left)
                    self.bus.emit("live_go_away")
                    return
                try:
                    await self._handle_message(session, message)
                except Exception:
                    log.exception("erro ao processar mensagem do Live")
            if self._session is not session:
                return
            if not received_any:
                # stream encerrado sem mensagens: evita laço apertado; o supervisor reconecta
                await asyncio.sleep(0.1)
                if self._session is not session:
                    return

    async def _watchdog_loop(self) -> None:
        """Sem microfone, evita o timeout de inatividade de 120 s do servidor."""
        while True:
            await asyncio.sleep(5)
            if self.mic is not None:
                continue
            idle = time.monotonic() - self._last_activity
            if idle > 80:
                log.info("sessão ociosa sem microfone; colocando em espera")
                self._active = False
                self.bus.emit("session_idle")
                return

    # ---------------------------------------------------------------- mensagens
    async def _handle_message(self, session, message) -> None:
        if message.tool_call is not None:
            calls = list(message.tool_call.function_calls or [])
            if calls:
                task = asyncio.create_task(self._run_tool_calls(session, calls), name="live-tools")
                self._tool_tasks.add(task)
                task.add_done_callback(self._tool_tasks.discard)

        if message.tool_call_cancellation is not None:
            self.bus.emit("tool_cancelled", ids=list(getattr(message.tool_call_cancellation, "ids", []) or []))

        if message.session_resumption_update is not None:
            update = message.session_resumption_update
            if getattr(update, "resumable", False) and getattr(update, "new_handle", None):
                self._resumption_handle = update.new_handle

        content = message.server_content
        if content is None:
            return

        if content.interrupted:
            if self.player is not None:
                self.player.flush()
            self._drop_audio_until_turn = False
            self._flush_model_buffer()
            self._set_state("listening")
            self.bus.emit("interrupted")

        interim = getattr(content, "interim_input_transcription", None)
        if interim is not None and interim.text:
            self.bus.emit("transcript", role="user", text=interim.text, final=False, interim=True)

        if content.input_transcription is not None and content.input_transcription.text:
            text = content.input_transcription.text
            self._user_buf += text
            self.bus.emit("transcript", role="user", text=text, final=False)

        if content.output_transcription is not None and content.output_transcription.text:
            text = content.output_transcription.text
            if not self._model_buf:
                # o modelo começou a responder: fecha o turno do usuário no log
                self._flush_user_buffer()
            self._model_buf += text
            self.bus.emit("transcript", role="model", text=text, final=False)

        if content.model_turn is not None and content.model_turn.parts:
            for part in content.model_turn.parts:
                inline = part.inline_data
                if inline is None or not inline.data:
                    continue
                if self._drop_audio_until_turn:
                    continue
                if self.player is not None:
                    self.player.enqueue(inline.data)
                    self._audio_chunks_in += 1
                    if self._state != "speaking":
                        self._set_state("speaking")

        if content.turn_complete or content.generation_complete:
            self._flush_user_buffer()
            self._flush_model_buffer()
            self._drop_audio_until_turn = False
            self.bus.emit("turn_complete")
            if self._state == "speaking" and (self.player is None or not self.player.is_playing):
                self._set_state("listening")

        if message.usage_metadata is not None:
            usage = message.usage_metadata
            self.bus.emit(
                "usage",
                total_tokens=getattr(usage, "total_token_count", None),
            )

    # ---------------------------------------------------------------- buffers
    def _flush_user_buffer(self) -> None:
        text = " ".join(self._user_buf.split())
        self._user_buf = ""
        if text:
            self.bus.emit("transcript_commit", role="user", text=text)

    def _flush_model_buffer(self) -> None:
        text = " ".join(self._model_buf.split())
        self._model_buf = ""
        if text:
            self.bus.emit("transcript_commit", role="model", text=text)

    def _reset_buffers(self) -> None:
        self._user_buf = ""
        self._model_buf = ""

    # ---------------------------------------------------------------- ferramentas
    async def _run_tool_calls(self, session, calls) -> None:
        responses: list[types.FunctionResponse] = []
        scheduling = None
        if self._declaration_behavior() == "NON_BLOCKING":
            scheduling = getattr(types, "FunctionResponseScheduling", None)
            scheduling = getattr(scheduling, "WHEN_IDLE", "WHEN_IDLE") if scheduling is not None else "WHEN_IDLE"
        for fc in calls:
            name = fc.name or ""
            raw_args = dict(fc.args) if fc.args else {}
            self.bus.emit("tool_call", name=name, args=raw_args)
            try:
                result = await self.registry.execute(name, raw_args)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # execute já captura, mas garantimos dict sempre
                result = {"status": "error", "error": f"{type(exc).__name__}: {exc}"}
            kwargs: dict[str, Any] = {"id": fc.id, "name": name, "response": result}
            if scheduling is not None:
                kwargs["scheduling"] = scheduling
            try:
                responses.append(types.FunctionResponse(**kwargs))
            except Exception:
                responses.append(types.FunctionResponse(id=fc.id, name=name, response=result))
        if not responses or self._session is not session:
            return
        try:
            async with self._send_lock:
                await session.send_tool_response(function_responses=responses)
            self._last_activity = time.monotonic()
        except Exception as exc:
            if self._session is session:
                log.warning("falha ao enviar resposta de ferramenta: %s", exc)

    # ---------------------------------------------------------------- envios
    async def send_text(self, text: str) -> bool:
        """Envia uma mensagem digitada como turno do usuário."""
        session = self._session
        text = " ".join(str(text or "").split())
        if not text:
            return False
        if session is None:
            return False
        self._flush_user_buffer()
        self._drop_audio_until_turn = False
        try:
            async with self._send_lock:
                await session.send_client_content(
                    turns=types.Content(role="user", parts=[types.Part(text=text)]),
                    turn_complete=True,
                )
            self._last_activity = time.monotonic()
            self.bus.emit("transcript_commit", role="user", text=text)
            return True
        except Exception as exc:
            log.warning("falha ao enviar texto ao Live: %s", exc)
            return False

    async def send_video_frame(self, jpeg: bytes) -> bool:
        """Envia um frame de tela para o modelo ver (usado por look_at_screen)."""
        session = self._session
        if session is None or not jpeg:
            return False
        try:
            async with self._send_lock:
                await session.send_realtime_input(video=types.Blob(data=jpeg, mime_type="image/jpeg"))
            self._last_activity = time.monotonic()
            return True
        except Exception as exc:
            log.warning("falha ao enviar frame de tela: %s", exc)
            return False

    async def proactive(self, text: str) -> bool:
        """Faz o Jarvis falar algo por iniciativa própria (lembrete, briefing)."""
        session = self._session
        if session is None:
            return False
        prompt = (
            "[MENSAGEM DO SISTEMA — isto NÃO é o usuário. Avise o usuário agora, em voz alta, "
            "em uma frase curta e natural, em português do Brasil] " + str(text)
        )
        self._drop_audio_until_turn = False
        try:
            async with self._send_lock:
                await session.send_client_content(
                    turns=types.Content(role="user", parts=[types.Part(text=prompt)]),
                    turn_complete=True,
                )
            self._last_activity = time.monotonic()
            self.bus.emit("proactive", text=text)
            return True
        except Exception as exc:
            log.warning("falha ao enviar mensagem proativa: %s", exc)
            return False

    # ---------------------------------------------------------------- estado
    def _set_state(self, state: str) -> None:
        if state != self._state:
            self._state = state
            self.bus.emit("state", state=state)

    def _on_player_drained(self) -> None:
        loop = self._loop
        if loop is None or loop.is_closed():
            return

        def _after() -> None:
            if self._state == "speaking" and (self.player is None or not self.player.is_playing):
                self._set_state("listening")
            self.bus.emit("playback_drained")

        try:
            loop.call_soon_threadsafe(_after)
        except RuntimeError:
            pass


# ====================================================================== diagnóstico
async def test_live_connection(api_key: str, model: str = "gemini-live-1", timeout: float = 25.0) -> dict:
    """Testa a conexão com o Gemini Live (abre e fecha uma sessão mínima)."""
    if not api_key:
        return {"ok": False, "error": "GEMINI_API_KEY não definida"}
    client = genai.Client(api_key=api_key, http_options={"api_version": "v1beta"})

    async def _probe() -> None:
        async with client.aio.live.connect(model=model, config={"response_modalities": ["AUDIO"]}) as _session:
            return None

    started = time.perf_counter()
    try:
        await asyncio.wait_for(_probe(), timeout=timeout)
        return {"ok": True, "model": model, "latency_ms": int((time.perf_counter() - started) * 1000)}
    except asyncio.TimeoutError:
        return {"ok": False, "model": model, "error": "tempo esgotado ao conectar"}
    except Exception as exc:
        return {"ok": False, "model": model, "error": _friendly_error(exc), "detail": str(exc)[:300]}
