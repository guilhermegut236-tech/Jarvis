"""Registro de ferramentas (Tools) do Jarvis.

Cada ferramenta é uma função Python com metadados: nome, descrição, esquema
JSON dos parâmetros e nível de risco ("safe" ou "confirm").

Ferramentas de risco "confirm" usam um protocolo de duas etapas:
  1. O modelo chama a ferramenta sem `confirmed=True` -> o registro guarda a
     ação como pendente e devolve {"status": "needs_confirmation", ...}.
  2. O modelo pergunta ao usuário; só depois de um "sim" explícito chama de
     novo com `confirmed=True` -> a ação é executada.

Toda chamada é registrada em logs/audit.jsonl.
"""
from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

log = logging.getLogger("jarvis.tools")

CONFIRM_TTL_SECONDS = 180
MAX_RESULT_CHARS = 7000

# Nomes de arquivos/pastas que o Jarvis nunca deve ler (segredos).
SENSITIVE_PATTERNS = (
    ".env",
    "id_rsa",
    "id_ed25519",
    "credentials",
    "login data",
    "cookies",
    "local state",
    "senhas",
    "passwords",
    "key4.db",
    "logins.json",
)


@dataclass
class Tool:
    name: str
    description: str
    parameters: dict
    handler: Callable[..., Any]
    risk: str = "safe"  # "safe" | "confirm"


@dataclass
class ToolContext:
    """Dependências compartilhadas pelas ferramentas."""

    config: Any
    vault: Any
    bus: Any
    brain: Any = None  # definido em runtime (LiveBrain/TextBrain)
    runtime: Any = None
    reminders: Any = None  # ReminderStore (definido em runtime/testes)
    agents: Any = None  # AgentStore (definido em runtime/testes)

    @property
    def emit(self):
        return self.bus.emit

    async def send_screen_frame(self, jpeg: bytes) -> bool:
        """Envia um frame JPEG ao cérebro ativo (Gemini Live ou agente de texto)."""
        if self.brain is None:
            return False
        sender = getattr(self.brain, "send_video_frame", None)
        if sender is None:
            return False
        try:
            return bool(await sender(jpeg))
        except Exception:
            log.exception("falha ao enviar frame de tela ao cérebro")
            return False


def _jsonable(value: Any) -> Any:
    try:
        json.dumps(value, ensure_ascii=False, default=str)
        return value
    except TypeError:
        return json.loads(json.dumps(value, ensure_ascii=False, default=str))


class ToolRegistry:
    def __init__(self, ctx: ToolContext) -> None:
        self.ctx = ctx
        self._tools: dict[str, Tool] = {}
        self._pending: dict[str, float] = {}

    # ------------------------------------------------------------------ registro
    def tool(
        self,
        *,
        name: str | None = None,
        description: str = "",
        parameters: dict | None = None,
        risk: str = "safe",
    ):
        """Decorador para registrar uma função como ferramenta."""

        def decorator(fn: Callable[..., Any]) -> Callable[..., Any]:
            tool_name = name or fn.__name__
            params = parameters or {"type": "object", "properties": {}, "required": []}
            params = json.loads(json.dumps(params))  # cópia profunda
            if risk == "confirm":
                props = params.setdefault("properties", {})
                props.setdefault(
                    "confirmed",
                    {
                        "type": "boolean",
                        "description": (
                            "Use true SOMENTE depois que o usuário confirmar verbalmente "
                            "que quer executar esta ação. Na primeira chamada, omita ou use false."
                        ),
                    },
                )
            self._tools[tool_name] = Tool(
                name=tool_name,
                description=description.strip(),
                parameters=params,
                handler=fn,
                risk=risk,
            )
            return fn

        return decorator

    def register(self, tool: Tool) -> None:
        self._tools[tool.name] = tool

    @property
    def tools(self) -> dict[str, Tool]:
        return self._tools

    def names(self) -> list[str]:
        return sorted(self._tools)

    # ------------------------------------------------------------------ esquemas
    def declarations(self) -> list[dict]:
        """Declarações no formato aceito pelo Gemini (JSON Schema)."""
        out = []
        for tool in self._tools.values():
            out.append(
                {
                    "name": tool.name,
                    "description": tool.description,
                    "parameters": tool.parameters,
                }
            )
        return out

    def openai_declarations(self) -> list[dict]:
        """Declarações no formato do Ollama / OpenAI."""
        out = []
        for tool in self._tools.values():
            out.append(
                {
                    "type": "function",
                    "function": {
                        "name": tool.name,
                        "description": tool.description,
                        "parameters": tool.parameters,
                    },
                }
            )
        return out

    # ------------------------------------------------------------------ execução
    def _coerce_args(self, tool: Tool, args: dict) -> dict:
        props: dict = tool.parameters.get("properties", {})
        clean: dict[str, Any] = {}
        for key, value in (args or {}).items():
            if key not in props:
                continue
            schema = props[key] or {}
            expected = schema.get("type")
            try:
                if expected == "integer" and isinstance(value, str):
                    value = int(float(value))
                elif expected == "integer" and isinstance(value, float):
                    value = int(value)
                elif expected == "number" and isinstance(value, str):
                    value = float(value)
                elif expected == "boolean" and isinstance(value, str):
                    value = value.strip().lower() in ("true", "1", "sim", "yes")
                elif expected == "array" and not isinstance(value, list):
                    value = [value]
            except (TypeError, ValueError):
                pass
            clean[key] = value
        missing = [r for r in tool.parameters.get("required", []) if clean.get(r) in (None, "")]
        if missing:
            raise ValueError(f"parâmetros obrigatórios ausentes: {', '.join(missing)}")
        return clean

    def _pending_signature(self, name: str, args: dict) -> str:
        payload = {k: v for k, v in (args or {}).items() if k != "confirmed"}
        blob = json.dumps({"name": name, "args": payload}, sort_keys=True, ensure_ascii=False, default=str)
        return hashlib.sha1(blob.encode("utf-8")).hexdigest()

    def _cleanup_pending(self) -> None:
        now = time.time()
        self._pending = {k: v for k, v in self._pending.items() if now - v < CONFIRM_TTL_SECONDS}

    def _audit(self, name: str, args: dict, status: str, duration_ms: int, extra: str = "") -> None:
        try:
            path: Path = self.ctx.config.audit_file
            path.parent.mkdir(parents=True, exist_ok=True)
            safe_args = {
                k: (v if len(str(v)) <= 300 else str(v)[:300] + "…") for k, v in (args or {}).items()
            }
            line = {
                "ts": datetime.now().isoformat(timespec="seconds"),
                "tool": name,
                "args": safe_args,
                "status": status,
                "ms": duration_ms,
            }
            if extra:
                line["info"] = extra[:500]
            with path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(line, ensure_ascii=False, default=str) + "\n")
        except Exception:  # auditoria nunca deve quebrar a ferramenta
            log.debug("falha ao escrever auditoria", exc_info=True)

    @staticmethod
    def _truncate(result: dict) -> dict:
        try:
            encoded = json.dumps(result, ensure_ascii=False, default=str)
        except Exception:
            return {"status": "ok", "result": str(result)[:MAX_RESULT_CHARS]}
        if len(encoded) <= MAX_RESULT_CHARS:
            return result
        trimmed: dict[str, Any] = {}
        for key, value in result.items():
            if isinstance(value, str) and len(value) > 1200:
                trimmed[key] = value[:1200] + f"… [truncado, {len(value)} caracteres no total]"
            else:
                trimmed[key] = value
        encoded = json.dumps(trimmed, ensure_ascii=False, default=str)
        if len(encoded) > MAX_RESULT_CHARS:
            trimmed["_aviso"] = "Resultado muito grande; parte do conteúdo foi omitida."
            for key in list(trimmed):
                if key in ("_aviso", "status"):
                    continue
                if len(json.dumps(trimmed, ensure_ascii=False, default=str)) <= MAX_RESULT_CHARS:
                    break
                trimmed[key] = "[omitido]"
        return trimmed

    async def execute(self, name: str, args: dict | None = None) -> dict:
        """Executa uma ferramenta e devolve SEMPRE um dict JSON-serializável."""
        args = dict(args or {})
        bus = self.ctx.bus
        tool = self._tools.get(name)
        if tool is None:
            return {"status": "error", "error": f"ferramenta desconhecida: {name}"}

        try:
            clean = self._coerce_args(tool, args)
        except ValueError as exc:
            return {"status": "error", "error": str(exc)}

        # ---- protocolo de confirmação para ações de risco -------------------
        if tool.risk == "confirm":
            self._cleanup_pending()
            sig = self._pending_signature(name, clean)
            confirmed = clean.pop("confirmed", False) is True
            if not confirmed:
                self._pending[sig] = time.time()
                message = (
                    "AÇÃO PENDENTE DE CONFIRMAÇÃO. Explique brevemente ao usuário o que você "
                    "vai fazer e pergunte se ele autoriza. Se ele responder que sim, chame a "
                    "ferramenta novamente com os mesmos parâmetros e confirmed=true. Se ele "
                    "recusar, não chame de novo e diga que cancelou."
                )
                bus.emit("tool_pending", name=name, args=clean, message=message)
                self._audit(name, clean, "pending", 0)
                return {"status": "needs_confirmation", "message": message}
            if sig not in self._pending:
                self._audit(name, clean, "not_confirmed", 0)
                return {
                    "status": "not_confirmed",
                    "message": (
                        "Esta ação ainda não foi confirmada. Peça autorização ao usuário "
                        "primeiro (chame sem confirmed) e só repita com confirmed=true depois "
                        "de um 'sim' explícito."
                    ),
                }
            self._pending.pop(sig, None)

        # ---- execução -------------------------------------------------------
        bus.emit("tool_started", name=name, args=clean, risk=tool.risk)
        started = time.perf_counter()
        try:
            if inspect.iscoroutinefunction(tool.handler):
                raw = await tool.handler(**clean)
            else:
                raw = await asyncio.to_thread(tool.handler, **clean)
            if isinstance(raw, dict):
                result = dict(raw)
                result.setdefault("status", "ok")
            elif raw is None:
                result = {"status": "ok"}
            else:
                result = {"status": "ok", "result": str(raw)}
            result = _jsonable(result)
        except Exception as exc:  # devolve o erro ao modelo, nunca derruba a sessão
            log.exception("erro na ferramenta %s", name)
            result = {"status": "error", "error": f"{type(exc).__name__}: {exc}"}

        elapsed = int((time.perf_counter() - started) * 1000)
        result = self._truncate(result)
        status = str(result.get("status", "ok"))
        summary = str(result.get("summary") or result.get("message") or result.get("error") or "")[:200]
        self._audit(name, clean, status, elapsed, summary)
        bus.emit("tool_finished", name=name, args=clean, status=status, summary=summary, duration_ms=elapsed)
        return result
