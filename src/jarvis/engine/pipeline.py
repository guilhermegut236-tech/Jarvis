"""Modo pipeline: conversa por voz com a voz clonada local (XTTS-v2 em CPU).

Fluxo:
  microfone (16 kHz PCM) -> VAD local -> WAV
      -> transcrição (Gemini STT) -> texto do usuário
      -> cérebro de texto (Gemini com as mesmas 50 ferramentas + memória)
      -> resposta em texto -> TTS (voz clonada local)
      -> alto-falante (24 kHz PCM), com barge-in (interrompa falando)

Tem a mesma interface do `LiveBrain` para o runtime/HUD:
  start/stop, activate/deactivate, interrupt, send_text, proactive,
  send_video_frame, propriedades state / is_active / has_session.
Eventos no EventBus: state, transcript, transcript_commit, tool_*, interrupted,
turn_complete, session_started, error, warning, info, proactive.
"""
from __future__ import annotations

import asyncio
import io
import logging
import time
import wave

from ..voice.stt import GeminiSTT
from ..voice.tts import (
    TTSEngine,
    build_tts_engine,
    chunk_for_speech,
    clean_text_for_speech,
)
from ..voice.vad import SpeechDetector
from .text import TextBrain

log = logging.getLogger("jarvis.pipeline")

PROACTIVE_PREFIX = (
    "[MENSAGEM DO SISTEMA — isto NÃO é o usuário. Avise o usuário agora, em voz alta, "
    "em uma frase curta e natural, em português do Brasil] "
)

# Quando um agente roda e não há nada relevante, ele responde com este token e
# o turno fica em silêncio (nada é falado nem vira legenda).
SILENT_TOKEN = "NADA_RELEVANTE"


def _friendly_error(exc: Exception) -> str:
    text = f"{type(exc).__name__}: {exc}"
    low = text.lower()
    if any(k in low for k in ("api key", "api_key", "401", "403", "unauthenticated", "permission", "inválida")):
        return "Chave de API inválida ou sem permissão. Confira GEMINI_API_KEY no .env."
    if any(k in low for k in ("429", "resource_exhausted", "quota", "rate limit", "limite de requisições")):
        return "Limite de uso atingido. Aguarde alguns instantes e tente de novo."
    if any(k in low for k in ("timeout", "timed out", "tempo esgotado", "connect", "network", "getaddrinfo", "dns", "ssl")):
        return "Sem conexão (ou tempo esgotado) com o serviço de voz/IA. Verifique sua internet."
    return f"Erro no modo voz: {text[:220]}"


class PipelineBrain:
    def __init__(self, config, registry, bus, player=None, mic=None) -> None:
        self.config = config
        self.registry = registry
        self.bus = bus
        self.player = player
        self.mic = mic
        self.model = config.brain.text_model

        self._loop: asyncio.AbstractEventLoop | None = None
        self._running = False
        self._active = False
        self._state = "standby"
        self._wake = asyncio.Event()
        self._supervisor: asyncio.Task | None = None
        self._supervisor_tasks: list[asyncio.Task] = []
        self._warmup_tasks: list[asyncio.Task] = []
        self._turn_task: asyncio.Task | None = None
        self._jobs: asyncio.Queue = asyncio.Queue(maxsize=8)
        self._detector = SpeechDetector(
            silence_ms=config.voice.vad_silence_ms,
            min_speech_ms=config.voice.vad_min_speech_ms,
            preroll_ms=config.voice.vad_preroll_ms,
            aggressiveness=config.voice.vad_aggressiveness,
            energy_threshold=config.voice.vad_energy_threshold,
        )

        self._text: TextBrain | None = None
        self._stt: GeminiSTT | None = None
        self._tts: TTSEngine | None = None
        self._backends_tried = False
        self._init_error = ""
        self._warned_no_player = False
        self._speaking_audio = False
        # modo "Alexa": acordado = escuta contínua; adormecido = só a palavra de ativação
        self._awake = True
        self._awake_deadline = 0.0

    # ================================================================ propriedades
    @property
    def state(self) -> str:
        return self._state

    @property
    def is_active(self) -> bool:
        return self._active

    @property
    def has_session(self) -> bool:
        return self._running and self._active

    @property
    def tts_label(self) -> str:
        return self._tts.label if self._tts is not None else "—"

    @property
    def stt_label(self) -> str:
        return self._stt.label if self._stt is not None else "—"

    @property
    def mic_level(self) -> float:
        """Nível de áudio do microfone (0.0-1.0) para animação da HUD."""
        if self.mic is not None:
            return self.mic.level
        return 0.0

    # ================================================================ ciclo de vida
    async def start(self) -> None:
        if self._running:
            return
        self._loop = asyncio.get_running_loop()
        self._running = True
        self.registry.ctx.brain = self
        self._supervisor = asyncio.create_task(self._supervise(), name="pipeline-supervisor")

    async def stop(self) -> None:
        self._running = False
        self._active = False
        self._wake.set()
        self._cancel_runtime_tasks()
        warmups = self._cancel_warmups()
        sup = self._supervisor
        if sup is not None and not sup.done():
            sup.cancel()
        pending = [t for t in [sup, *self._supervisor_tasks, *warmups, self._turn_task] if t is not None]
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        self._supervisor = None
        self._supervisor_tasks = []
        self._turn_task = None
        self._drop_jobs()
        if self.player is not None:
            self.player.flush()
        # encerra processos auxiliares de voz (ex.: worker XTTS local) para não
        # deixar o worker órfão nem pipes abertos ao sair
        if self._tts is not None:
            for provider in getattr(self._tts, "providers", []):
                closer = getattr(provider, "close", None)
                if callable(closer):
                    try:
                        await closer()
                    except Exception:
                        log.debug("falha ao fechar provedor de voz", exc_info=True)
        self._set_state("standby")

    async def activate(self) -> None:
        self._active = True
        self._wake.set()

    async def deactivate(self) -> None:
        self._active = False
        self._cancel_runtime_tasks()
        warmups = self._cancel_warmups()
        if warmups:
            await asyncio.gather(*warmups, return_exceptions=True)
        self._drop_jobs()
        if self.player is not None:
            self.player.flush()
        self._detector.reset()
        self._set_state("standby")

    def interrupt(self) -> None:
        """Interrupção manual (atalho/botão): para a fala e descarta o turno."""
        self._interrupt_turn(reset_capture=True, emit=True)

    # ================================================================ inicialização
    def _ensure_backends(self) -> None:
        if self._backends_tried:
            return
        self._backends_tried = True
        try:
            self._text = TextBrain(self.config, self.registry, self.bus)
        except Exception as exc:
            self._init_error = str(exc)
            log.warning("não consegui iniciar o cérebro de texto: %s", exc)
            return
        try:
            self._stt = GeminiSTT(
                self.config.brain.api_key,
                model=self.config.voice.stt_model,
                fallbacks=list(self.config.voice.stt_fallbacks or []),
            )
        except Exception as exc:
            self._init_error = str(exc)
            log.warning("não consegui iniciar a transcrição: %s", exc)
            return
        self._tts = build_tts_engine(self.config, notify=lambda msg: self.bus.emit("warning", message=msg))
        self.registry.ctx.brain = self._text

    def _cancel_warmups(self) -> list[asyncio.Task]:
        tasks = [task for task in self._warmup_tasks if not task.done()]
        for task in tasks:
            task.cancel()
        self._warmup_tasks = []
        return tasks

    def _start_warmup_for_current(self) -> None:
        if self._tts is None or not (self._active and self._running):
            return
        for provider in getattr(self._tts, "providers", []):
            warmup = getattr(provider, "warmup", None)
            if callable(warmup):
                self._warmup_tasks.append(
                    asyncio.create_task(self._warmup_loop(warmup), name="pipeline-tts-warmup")
                )
                break

    def _is_busy(self) -> bool:
        turn = self._turn_task
        if turn is not None and not turn.done():
            return True
        return self.player is not None and self.player.is_playing

    def _is_speaking(self) -> bool:
        """True só enquanto o áudio do Jarvis está de fato tocando (candidato a barge-in).

        Durante a síntese/chances de silêncio entre frases o player está parado:
        ruído ou fala do usuário nesse intervalo não pode cancelar o resto da resposta.
        """
        return self.player is not None and self.player.is_playing

    # ================================================================ wake word (modo Alexa)
    def _wake_word_norm(self) -> str:
        from ..memory.vault import normalize

        return normalize(str(self.config.wake_word.word or "jarvis")).strip()

    def _touch_awake(self) -> None:
        """Marca interação recente: reinicia a janela de escuta contínua."""
        self._awake = True
        self._awake_deadline = time.monotonic() + max(5, int(self.config.wake_word.window_seconds))

    async def _wake_watchdog(self) -> None:
        """Depois da janela sem interação, adormece até ouvir a palavra de ativação."""
        while self._active and self._running:
            await asyncio.sleep(1.0)
            if not self._awake:
                continue
            if self._is_busy() or self._is_speaking():
                continue
            if time.monotonic() >= self._awake_deadline:
                self._awake = False
                log.info("modo sono: aguardando a palavra de ativação '%s'", self.config.wake_word.word)
                self._set_state("sleep")

    async def _maybe_wake(self, pcm: bytes) -> None:
        """Transcreve um trecho falado durante o sono e desperta se houver a palavra."""
        assert self._stt is not None
        try:
            text = await self._stt.transcribe(self._audio_to_wav(pcm))
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.debug("falha ao transcrever a verificação da palavra de ativação: %s", exc)
            return
        import re

        from ..memory.vault import normalize

        word = self._wake_word_norm()
        if not word or word not in normalize(text or ""):
            return  # não era a palavra de ativação: continua adormecido
        self._touch_awake()
        self._set_state("listening")
        self.bus.emit("wake", word=word)
        log.info("palavra de ativação ouvida: '%s'", " ".join(str(text or "").split())[:80])
        rest = re.sub(re.escape(word), " ", str(text or ""), flags=re.IGNORECASE)
        rest = re.sub(r"^[\s,.;:!?\-–—]+", "", " ".join(rest.split()))
        if rest:
            # o usuário já emendou um comando: aproveita e processa
            self._enqueue_job(("text", rest))

    def _enqueue_job(self, job) -> bool:
        try:
            if self._jobs.full():
                try:
                    self._jobs.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            self._jobs.put_nowait(job)
            return True
        except Exception:
            return False

    def _drop_jobs(self) -> None:
        while True:
            try:
                self._jobs.get_nowait()
            except asyncio.QueueEmpty:
                break

    def _cancel_runtime_tasks(self) -> None:
        for task in list(self._supervisor_tasks):
            if not task.done():
                task.cancel()
        turn = self._turn_task
        if turn is not None and not turn.done():
            turn.cancel()

    def _interrupt_turn(self, *, reset_capture: bool, emit: bool) -> None:
        task = self._turn_task
        if task is not None and not task.done():
            task.cancel()
        if self.player is not None:
            self.player.flush()
        self._speaking_audio = False
        self._drop_jobs()
        if reset_capture:
            self._detector.reset()
        if self._active:
            self._set_state("listening")
        if emit:
            self.bus.emit("interrupted")

    # ================================================================ supervisão
    async def _supervise(self) -> None:
        while self._running:
            if not self._active:
                self._set_state("standby")
                self._wake.clear()
                await self._wake.wait()
                if not self._running:
                    break
            self._ensure_backends()
            if self._init_error or self._text is None or self._stt is None:
                self._set_state("error")
                self.bus.emit(
                    "error",
                    source="pipeline",
                    message=self._init_error
                    or "Transcrição/cérebro indisponíveis: confira a GEMINI_API_KEY no .env.",
                )
                await asyncio.sleep(4.0)
                continue
            if self._tts is None or not self._tts.available:
                self._set_state("error")
                self.bus.emit(
                    "error",
                    source="pipeline",
                    message=(
                        "Voz clonada local indisponível: rode scripts/setup_local_voice.py "
                        "e confira o bloco [voice] do config/jarvis.toml."
                    ),
                )
                await asyncio.sleep(4.0)
                continue

            self._detector.reset()
            if self.mic is not None:
                self.mic.drain()
            if self.player is not None:
                self.player.flush()
            self._touch_awake()
            self._set_state("listening")
            self.bus.emit("session_started", model=f"pipeline · {self._tts.label}")

            tasks = [asyncio.create_task(self._worker_loop(), name="pipeline-worker")]
            if self.mic is not None:
                tasks.append(asyncio.create_task(self._mic_loop(), name="pipeline-mic"))
            if self.config.wake_word.enabled:
                tasks.append(asyncio.create_task(self._wake_watchdog(), name="pipeline-wake-watchdog"))
            self._supervisor_tasks = tasks
            self._start_warmup_for_current()
            try:
                done, _pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    if task.cancelled():
                        continue
                    exc = task.exception()
                    if exc is not None:
                        raise exc
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.exception("erro no pipeline de voz")
                self.bus.emit("error", source="pipeline", message=_friendly_error(exc))
                self._set_state("error")
                await asyncio.sleep(1.0)
            finally:
                warmups = self._cancel_warmups()
                for task in tasks:
                    if not task.done():
                        task.cancel()
                await asyncio.gather(*tasks, *warmups, return_exceptions=True)
                self._supervisor_tasks = []
                self._turn_task = None
                self._drop_jobs()
                if self.player is not None:
                    self.player.flush()

    # ================================================================ voz local (pré-carga)
    async def _warmup_loop(self, warmup) -> None:
        """Carrega a voz clonada local em segundo plano para não atrasar a 1ª frase."""
        started = time.monotonic()
        self.bus.emit("info", message="Carregando a voz clonada local (demora só na primeira vez)…")
        while self._active and self._running:
            try:
                await warmup()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("não consegui pré-carregar a voz local: %s", exc)
                self.bus.emit("warning", message=f"Voz local não carregou: {str(exc)[:160]}")
                await asyncio.sleep(15.0)
                continue
            elapsed = time.monotonic() - started
            log.info("voz clonada local carregada em %.1f s", elapsed)
            self.bus.emit("info", message=f"Voz clonada local pronta ({elapsed:.0f} s).")
            break
        # continua vivo até a sessão terminar (o supervisor reinicia se esta tarefa acabar)
        await asyncio.Event().wait()

    # ================================================================ microfone/VAD
    async def _mic_loop(self) -> None:
        assert self.mic is not None
        half_duplex = self.config.voice.barge_in_mode == "half_duplex"
        while self._active and self._running:
            chunk = await self.mic.get_chunk()
            if not (self._active and self._running):
                break
            if half_duplex and self.player is not None and self.player.is_playing:
                # não escuta o próprio eco enquanto fala
                self._detector.reset()
                continue
            try:
                events = self._detector.feed(chunk)
            except Exception:
                log.exception("falha no detector de fala")
                self._detector.reset()
                continue
            for kind, data in events:
                if kind == "start":
                    if self._is_speaking():
                        if self.config.wake_word.enabled and not self._awake:
                            # adormecido: não interrompe a própria fala (eco/ruído de fundo)
                            self._detector.reset()
                            continue
                        # barge-in: o usuário começou a falar enquanto o Jarvis falava
                        log.info("barge-in: interrompendo a fala do Jarvis")
                        self._interrupt_turn(reset_capture=False, emit=True)
                    elif self._is_busy():
                        # ainda transcrevendo/pensando: NÃO cancela o turno (ruído ou
                        # o usuário repetindo não pode impedir a resposta de sair)
                        log.debug("som detectado durante o processamento; turno atual continua")
                elif kind == "end":
                    if self._is_busy():
                        # ocupado (pensando ou falando sem interrupção): descarta a captura
                        log.debug("captura ignorada: já existe um turno em andamento")
                        continue
                    if self.config.wake_word.enabled and not self._awake:
                        # adormecido: só procura a palavra de ativação
                        self._enqueue_job(("wake", data))
                        continue
                    self._enqueue_job(("audio", data))

    # ================================================================ worker
    async def _worker_loop(self) -> None:
        while self._active and self._running:
            job = await self._jobs.get()
            if not (self._active and self._running):
                break
            task = asyncio.create_task(self._run_job(job), name="pipeline-turn")
            self._turn_task = task
            try:
                await task
            except asyncio.CancelledError:
                current = asyncio.current_task()
                cancelling = getattr(current, "cancelling", None)
                externally = bool(cancelling is not None and cancelling() > 0)
                if externally:
                    if not task.done():
                        task.cancel()
                    raise
                # turno cancelado por barge-in / interrupção manual: segue ouvindo
                log.debug("turno interrompido")
            except Exception as exc:
                log.exception("erro ao processar turno")
                self.bus.emit("error", source="pipeline", message=_friendly_error(exc))
            finally:
                if self._turn_task is task:
                    self._turn_task = None
            asleep = self.config.wake_word.enabled and not self._awake
            if self._active and not asleep and (self.player is None or not self.player.is_playing):
                if self._state != "listening":
                    self._set_state("listening")

    @staticmethod
    def _audio_to_wav(pcm: bytes) -> bytes:
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(16000)
            wav.writeframes(pcm)
        return buf.getvalue()

    async def _run_job(self, job) -> None:
        kind, payload = job
        assert self._text is not None
        prompt = ""

        if kind in ("audio", "text"):
            # interação real: reinicia a janela de escuta contínua
            self._touch_awake()

        if kind == "wake":
            await self._maybe_wake(payload)
            return

        if kind == "audio":
            assert self._stt is not None
            try:
                text = await self._stt.transcribe(self._audio_to_wav(payload))
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("falha na transcrição: %s", exc)
                self.bus.emit("error", source="stt", message=_friendly_error(exc))
                return
            text = " ".join(str(text or "").split())
            if not text:
                log.info("transcrição vazia; ignorando")
                return
            log.info("usuário disse: %s", text[:200])
            self.bus.emit("transcript", role="user", text=text, final=True, interim=True)
            self.bus.emit("transcript_commit", role="user", text=text)
            prompt = text
        elif kind == "text":
            prompt = " ".join(str(payload or "").split())
            if not prompt:
                return
            log.info("usuário digitou: %s", prompt[:200])
            self.bus.emit("transcript_commit", role="user", text=prompt)
        elif kind == "proactive":
            body = str(payload or "").strip()
            if not body:
                return
            log.info("mensagem proativa: %s", body[:200])
            self.bus.emit("proactive", text=body)
            prompt = PROACTIVE_PREFIX + body
        else:
            return

        self._set_state("thinking")
        started = time.monotonic()
        try:
            answer = await self._text.ask(prompt)
        except asyncio.CancelledError:
            log.info("turno cancelado antes de responder (barge-in/interrupção)")
            raise
        except Exception as exc:
            log.warning("falha ao pensar/responder: %s", exc)
            self.bus.emit("error", source="text", message=_friendly_error(exc))
            return
        answer = " ".join(str(answer or "").split()) or "Desculpe, senhor, não consegui formular uma resposta."
        if answer.strip().upper() == SILENT_TOKEN:
            log.info("turno silencioso (nada relevante); não vou falar")
            self.bus.emit("turn_complete")
            return
        log.info("resposta pronta em %.1f s; falando (%d caracteres)", time.monotonic() - started, len(answer))
        await self._speak(answer)

    async def _speak(self, answer: str) -> None:
        speech = clean_text_for_speech(answer)
        # XTTS em CPU gera ~7x mais devagar que o tempo real: agrupa frases em
        # blocos (menos chamadas) e começa pelo primeiro bloco curto (primeiro som
        # mais cedo); os próximos são sintetizados enquanto o bloco atual toca.
        chunks = chunk_for_speech(speech, max_chars=160, first_max_chars=80) if speech else []
        spoken: list[str] = []
        failures = 0
        self._speaking_audio = False
        try:
            if self.player is None or self._tts is None or not self._tts.available or not chunks:
                if self.player is None and not self._warned_no_player:
                    self._warned_no_player = True
                    self.bus.emit("warning", message="Sem saída de áudio: as respostas aparecem só como texto.")
                self.bus.emit("transcript_commit", role="model", text=answer)
                self.bus.emit("turn_complete")
                return

            for index, chunk in enumerate(chunks):
                if not self.player.is_playing:
                    self._set_state("thinking")
                self.bus.emit("transcript", role="model", text=chunk + (" " if index + 1 < len(chunks) else ""), final=False)

                def _on_chunk(pcm: bytes) -> None:
                    if self.player is None or not pcm:
                        return
                    self.player.enqueue(pcm)
                    self._speaking_audio = True
                    self._set_state("speaking")

                audio = b""
                last_exc: Exception | None = None
                for attempt in range(2):
                    try:
                        audio = await self._tts.synthesize(chunk, _on_chunk)
                        last_exc = None
                        break
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        last_exc = exc
                        log.warning("voz falhou (tentativa %d) em %r: %s", attempt + 1, chunk[:40], exc)
                        if attempt == 0:
                            await asyncio.sleep(0.2)
                if last_exc is not None:
                    failures += 1
                    log.warning("voz falhou no trecho %d/%d: %s", index + 1, len(chunks), last_exc)
                    if failures == 1:
                        self.bus.emit("error", source="tts", message=_friendly_error(last_exc))
                    # falha de um trecho não pode cortar o restante da resposta
                    if failures >= 2:
                        break
                    continue
                failures = 0
                if audio:
                    spoken.append(chunk)

            committed = " ".join(spoken) if spoken else answer
            log.info("falando: %s", committed[:200])
            self.bus.emit("transcript_commit", role="model", text=committed)
            while self.player is not None and self.player.is_playing:
                await asyncio.sleep(0.04)
            self.bus.emit("turn_complete")
        except asyncio.CancelledError:
            if self.player is not None:
                self.player.flush()
            if spoken:
                self.bus.emit("transcript_commit", role="model", text=" ".join(spoken))
            raise
        finally:
            self._speaking_audio = False

    # ================================================================ API (runtime/HUD)
    async def send_text(self, text: str) -> bool:
        """Mensagem digitada pelo usuário (atalho Ctrl+Alt+T) como um turno."""
        text = " ".join(str(text or "").split())
        if not text or not self._running:
            return False
        if self._text is None:
            self._ensure_backends()
        if self._text is None:
            return False
        if self._is_busy():
            self._interrupt_turn(reset_capture=True, emit=True)
        return self._enqueue_job(("text", text))

    async def send_video_frame(self, jpeg: bytes) -> bool:
        """Repassa um frame de tela ao cérebro de texto (ferramenta look_at_screen)."""
        if self._text is None:
            self._ensure_backends()
        if self._text is None or not jpeg:
            return False
        return await self._text.send_video_frame(jpeg)

    async def proactive(self, text: str) -> bool:
        """Faz o Jarvis falar por iniciativa própria (lembrete, briefing)."""
        if not self._running or not self._active:
            return False
        if self._text is None:
            self._ensure_backends()
        if self._text is None:
            return False
        if self._is_busy():
            self._interrupt_turn(reset_capture=True, emit=True)
        return self._enqueue_job(("proactive", text))

    # ================================================================ estado
    def _set_state(self, state: str) -> None:
        if state != self._state:
            self._state = state
            self.bus.emit("state", state=state)
