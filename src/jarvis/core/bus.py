"""Barramento de eventos simples (pub/sub assíncrono) entre o núcleo e a HUD.

Eventos são dicts com a chave "type". Assinantes podem ser síncronos ou
assíncronos; exceções em assinantes nunca derrubam o emissor.
"""
from __future__ import annotations

import asyncio
import inspect
import logging
from collections import defaultdict
from typing import Any, Awaitable, Callable

log = logging.getLogger("jarvis.bus")

Handler = Callable[[dict], Any | Awaitable[Any]]


class EventBus:
    def __init__(self) -> None:
        self._subs: dict[str, list[Handler]] = defaultdict(list)
        self._wildcard: list[Handler] = []
        self._loop: asyncio.AbstractEventLoop | None = None
        self.history: list[dict] = []

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def subscribe(self, event_type: str, handler: Handler) -> None:
        """event_type="*" recebe todos os eventos."""
        if event_type == "*":
            self._wildcard.append(handler)
        else:
            self._subs[event_type].append(handler)

    def emit(self, event_type: str, **data: Any) -> None:
        """Emite um evento (pode ser chamado de qualquer thread)."""
        event = {"type": event_type, **data}
        self.history.append(event)
        if len(self.history) > 400:
            self.history = self.history[-200:]
        handlers = [*self._subs.get(event_type, []), *self._wildcard]
        for handler in handlers:
            try:
                result = handler(event)
                if inspect.isawaitable(result):
                    self._schedule(result)
            except Exception:  # pragma: no cover - assinante com erro não derruba o resto
                log.exception("falha em assinante do evento %s", event_type)

    def _schedule(self, coro: Awaitable[Any]) -> None:
        try:
            loop = self._loop or asyncio.get_running_loop()
            asyncio.run_coroutine_threadsafe(coro, loop)  # type: ignore[arg-type]
        except Exception:
            log.debug("sem loop para agendar corrotina de assinante", exc_info=True)
