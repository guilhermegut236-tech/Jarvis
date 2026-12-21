"""Agente de texto (modo reserva / terminal): Gemini texto ou Ollama local.

Usado por `jarvis ask`, `jarvis chat` e como alternativa ao modo Live quando
não há microfone ou o usuário prefere digitar. Tem o mesmo registro de
ferramentas e a mesma memória do cofre Obsidian.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time

import httpx
from google import genai
from google.genai import types

from ..prompts import build_system_prompt

log = logging.getLogger("jarvis.text")

MAX_TOOL_ROUNDS = 8


def _model_unavailable(exc: BaseException) -> bool:
    """Vale a pena tentar outro modelo? (sobrecarga, nome descontinuado, timeout)"""
    if isinstance(exc, (TimeoutError, asyncio.TimeoutError)):
        return True
    status = getattr(exc, "status_code", None) or getattr(exc, "code", None)
    try:
        status = int(status)  # type: ignore[arg-type]
    except Exception:
        status = None
    if status in (404, 408, 429, 500, 502, 503, 504):
        return True
    low = str(exc).lower()
    return any(
        key in low
        for key in (
            "unavailable",
            "high demand",
            "no longer available",
            "not_found",
            "not found",
            "resource_exhausted",
            "overloaded",
            "timeout",
            "timed out",
        )
    )


class TextBrain:
    def __init__(self, config, registry, bus) -> None:
        self.config = config
        self.registry = registry
        self.bus = bus
        self.provider = (config.brain.text_provider or "gemini").lower()
        self.model = config.brain.ollama_model if self.provider == "ollama" else config.brain.text_model
        self._active_model = self.model
        self._fallback_models = [
            m for m in (getattr(config.brain, "text_fallbacks", None) or []) if m and m != self.model
        ]
        self._client = None
        if self.provider == "gemini":
            if not config.brain.api_key:
                raise RuntimeError(
                    "GEMINI_API_KEY ausente. Cole sua chave no arquivo .env ou use o modo local "
                    "(text_provider = \"ollama\" no config/jarvis.toml)."
                )
            self._client = genai.Client(api_key=config.brain.api_key, http_options={"api_version": "v1beta"})
        self._history_gemini: list[types.Content] = []
        self._history_ollama: list[dict] = []
        self._pending_images: list[bytes] = []
        self._lock = asyncio.Lock()
        self.registry.ctx.brain = self

    # ------------------------------------------------------------------ visão
    async def send_video_frame(self, jpeg: bytes) -> bool:
        if self.provider != "gemini" or not jpeg:
            return False
        self._pending_images.append(jpeg)
        return True

    # ------------------------------------------------------------------ API
    def reset(self) -> None:
        self._history_gemini.clear()
        self._history_ollama.clear()
        self._pending_images.clear()

    async def ask(self, user_text: str) -> str:
        text = " ".join(str(user_text or "").split())
        if not text:
            return ""
        async with self._lock:
            if self.provider == "ollama":
                return await self._ask_ollama(text)
            return await self._ask_gemini(text)

    # ------------------------------------------------------------------ Gemini
    def _gemini_tools(self) -> list[types.Tool]:
        decls = [
            types.FunctionDeclaration(name=d["name"], description=d["description"], parameters=d["parameters"])
            for d in self.registry.declarations()
        ]
        return [types.Tool(function_declarations=decls)]

    async def _gemini_generate(self, **kwargs):
        """Chama o modelo de texto com fallback automático entre modelos."""
        assert self._client is not None
        models: list[str] = []
        for model in [self._active_model, *self._fallback_models]:
            if model and model not in models:
                models.append(model)
        last_exc: BaseException | None = None
        for model in models:
            try:
                response = await asyncio.wait_for(
                    self._client.aio.models.generate_content(model=model, **kwargs), timeout=90
                )
                if model != self._active_model:
                    log.warning(
                        "modelo de texto %s indisponível; passando a usar %s", self._active_model, model
                    )
                    self._active_model = model
                return response
            except Exception as exc:
                if not _model_unavailable(exc):
                    raise
                last_exc = exc
                log.warning(
                    "modelo de texto %s indisponível (%s); tentando o próximo", model, type(exc).__name__
                )
        raise RuntimeError(
            f"Nenhum modelo de texto respondeu (tentei: {', '.join(models)}). Último erro: {last_exc}"
        )

    async def _ask_gemini(self, user_text: str) -> str:
        assert self._client is not None
        system_prompt = build_system_prompt(self.config, self.registry.ctx.vault)
        self._history_gemini.append(types.Content(role="user", parts=[types.Part(text=user_text)]))
        answer = ""
        for _ in range(MAX_TOOL_ROUNDS):
            response = await self._gemini_generate(
                contents=self._history_gemini,
                config=types.GenerateContentConfig(
                    system_instruction=system_prompt,
                    tools=self._gemini_tools(),
                    automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
                ),
            )
            candidates = response.candidates or []
            content = candidates[0].content if candidates else None
            calls = list(response.function_calls or [])
            if calls and content is not None:
                self._history_gemini.append(content)
                parts: list[types.Part] = []
                for fc in calls:
                    name = fc.name or ""
                    args = dict(fc.args) if fc.args else {}
                    self.bus.emit("tool_call", name=name, args=args)
                    result = await self.registry.execute(name, args)
                    parts.append(types.Part.from_function_response(name=name, response=result, id=fc.id))
                if self._pending_images:
                    parts.append(types.Part(text="Captura(s) de tela atual(is) do computador do usuário:"))
                    for image in self._pending_images:
                        parts.append(types.Part.from_bytes(data=image, mime_type="image/jpeg"))
                    self._pending_images.clear()
                # A API Gemini só aceita os papéis "user"/"model" — a resposta da
                # função vai como "user" (com part function_response).
                self._history_gemini.append(types.Content(role="user", parts=parts))
                continue
            text_parts = []
            if content is not None and content.parts:
                for part in content.parts:
                    if getattr(part, "text", None) and not getattr(part, "thought", False):
                        text_parts.append(part.text)
            answer = "".join(text_parts).strip() or (getattr(response, "text", "") or "").strip()
            self._history_gemini.append(
                content if content is not None else types.Content(role="model", parts=[types.Part(text=answer)])
            )
            break
        else:
            answer = "Não consegui concluir: muitas etapas de ferramentas em sequência."
        # mantém o histórico enxuto, sem órfãos: corta sempre num turno
        # "user" com texto (nunca no meio de function_call/function_response)
        if len(self._history_gemini) > 40:
            trimmed = self._history_gemini[-30:]
            for i, c in enumerate(trimmed):
                role = getattr(c, "role", "") or ""
                has_text = any(getattr(p, "text", None) for p in (c.parts or []))
                if role == "user" and has_text:
                    trimmed = trimmed[i:]
                    break
            self._history_gemini = trimmed
        return answer

    # ------------------------------------------------------------------ Ollama
    async def _ask_ollama(self, user_text: str) -> str:
        cfg = self.config.brain
        system_prompt = build_system_prompt(self.config, self.registry.ctx.vault)
        messages: list[dict] = [{"role": "system", "content": system_prompt}]
        messages += self._history_ollama[-24:]
        messages.append({"role": "user", "content": user_text})
        tools = self.registry.openai_declarations()
        answer = ""
        url = cfg.ollama_url.rstrip("/") + "/api/chat"
        async with httpx.AsyncClient(timeout=240.0) as client:
            for _ in range(MAX_TOOL_ROUNDS):
                payload = {
                    "model": self.model,
                    "messages": messages,
                    "stream": False,
                    "tools": tools,
                    "options": {"num_ctx": 8192},
                }
                response = await client.post(url, json=payload)
                if response.status_code >= 400:
                    raise RuntimeError(
                        f"Ollama respondeu {response.status_code}: {response.text[:200]}. "
                        f"Verifique se `ollama serve` está rodando e se o modelo '{self.model}' foi baixado."
                    )
                data = response.json()
                message = data.get("message") or {}
                tool_calls = message.get("tool_calls") or []
                if tool_calls:
                    messages.append(
                        {"role": "assistant", "content": message.get("content") or "", "tool_calls": tool_calls}
                    )
                    for call in tool_calls:
                        fn = call.get("function") or {}
                        name = fn.get("name") or ""
                        args = fn.get("arguments") or {}
                        if not isinstance(args, dict):
                            args = {}
                        self.bus.emit("tool_call", name=name, args=args)
                        result = await self.registry.execute(name, args)
                        messages.append(
                            {"role": "tool", "name": name, "content": json.dumps(result, ensure_ascii=False)}
                        )
                    continue
                answer = (message.get("content") or "").strip()
                messages.append({"role": "assistant", "content": answer})
                break
            else:
                answer = "Não consegui concluir: muitas etapas de ferramentas em sequência."
        # guarda histórico sem o prompt de sistema
        self._history_ollama = messages[1:][-24:]
        return answer


async def probe_text_model(config, timeout: float = 20.0) -> dict:
    """Testa o modelo de texto principal e os reservas; devolve o primeiro que responder."""
    if not config.brain.api_key:
        return {"ok": False, "error": "GEMINI_API_KEY não definida"}
    client = genai.Client(api_key=config.brain.api_key, http_options={"api_version": "v1beta"})
    primary = config.brain.text_model
    models: list[str] = []
    for model in [primary, *(getattr(config.brain, "text_fallbacks", None) or [])]:
        if model and model not in models:
            models.append(model)
    last_error = ""
    for model in models:
        started = time.perf_counter()
        try:
            response = await asyncio.wait_for(
                client.aio.models.generate_content(
                    model=model,
                    contents="Responda apenas: ok",
                    config=types.GenerateContentConfig(max_output_tokens=32),
                ),
                timeout=timeout,
            )
            latency = int((time.perf_counter() - started) * 1000)
            text = (getattr(response, "text", "") or "").strip()
            if not text:
                last_error = f"{model}: resposta vazia"
                continue
            return {
                "ok": True,
                "model": model,
                "primary": primary,
                "latency_ms": latency,
                "text": text,
                "fallback": model != primary,
            }
        except Exception as exc:
            last_error = f"{model}: {type(exc).__name__}: {str(exc)[:140]}"
    return {"ok": False, "model": primary, "error": last_error or "nenhum modelo respondeu"}
