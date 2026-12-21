"""Controle de navegador via Playwright: abrir, ler, clicar, digitar, capturar.

O navegador fica aberto entre chamadas (uma página só), para o Jarvis poder
navegar como uma pessoa: abrir uma URL, ler o texto da página, clicar em
elementos, preencher formulários e tirar capturas. Se o Playwright não estiver
instalado, as ferramentas devolvem o passo a passo de instalação.
"""
from __future__ import annotations

from datetime import datetime

from .registry import ToolRegistry

_INSTALL_HINT = (
    "Playwright não instalado. Rode no terminal:  "
    ".venv\\Scripts\\python -m pip install playwright  e depois  "
    ".venv\\Scripts\\python -m playwright install chromium"
)

_state: dict = {"pw": None, "browser": None, "page": None}


def _normalize_url(url: str) -> str:
    raw = str(url or "").strip()
    if "://" not in raw:
        raw = "https://" + raw
    return raw


async def _close_browser() -> None:
    try:
        if _state["page"] is not None:
            await _state["page"].close()
    except Exception:
        pass
    try:
        if _state["browser"] is not None:
            await _state["browser"].close()
    except Exception:
        pass
    try:
        if _state["pw"] is not None:
            await _state["pw"].stop()
    except Exception:
        pass
    _state.update({"pw": None, "browser": None, "page": None})


async def _ensure_page(show: bool = False):
    """Abre (uma vez) o navegador e devolve a página; None se não instalado."""
    try:
        from playwright.async_api import async_playwright
    except ImportError:
        return None
    page = _state["page"]
    browser = _state["browser"]
    if page is not None and browser is not None and browser.is_connected():
        return page
    await _close_browser()
    pw = await async_playwright().start()
    browser = await pw.chromium.launch(headless=not show)
    _state["pw"], _state["browser"] = pw, browser
    _state["page"] = await browser.new_page()
    return _state["page"]


def register(registry: ToolRegistry) -> None:
    tmp_dir = registry.ctx.config.data_dir / "tmp"

    @registry.tool(
        description=(
            "Abre uma URL no navegador controlado pelo Jarvis (Chromium via Playwright). "
            "'show' = true abre a janela visível ao usuário. Use para páginas que a busca "
            "Google não resolve: sites, formulários, painéis, downloads."
        ),
        parameters={
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "URL (sem esquema, assume https://)."},
                "show": {"type": "boolean", "description": "true abre a janela visível (padrão: oculto)."},
            },
            "required": ["url"],
        },
    )
    async def browser_open(url: str, show: bool = False, **_) -> dict:
        page = await _ensure_page(show=show)
        if page is None:
            return {"status": "error", "error": _INSTALL_HINT}
        target = _normalize_url(url)
        try:
            await page.goto(target, wait_until="domcontentloaded", timeout=30000)
        except Exception as exc:
            return {"status": "error", "error": f"não consegui abrir {target}: {str(exc)[:160]}"}
        title = ""
        try:
            title = await page.title()
        except Exception:
            pass
        return {
            "status": "ok",
            "summary": f"Página aberta: {title or page.url}",
            "url": page.url,
            "title": title,
        }

    @registry.tool(
        description=(
            "Lê o texto visível da página aberta (título, URL e conteúdo). "
            "Use depois de browser_open para responder sobre a página."
        ),
        parameters={
            "type": "object",
            "properties": {
                "max_chars": {"type": "integer", "description": "Máximo de caracteres lidos (padrão 4000)."},
            },
            "required": [],
        },
    )
    async def browser_read(max_chars: int = 4000, **_) -> dict:
        page = _state["page"]
        if page is None:
            return {"status": "error", "error": "nenhuma página aberta — use browser_open primeiro"}
        try:
            body = await page.inner_text("body", timeout=15000)
        except Exception as exc:
            return {"status": "error", "error": f"não consegui ler a página: {str(exc)[:160]}"}
        limit = max(500, min(int(max_chars or 4000), 12000))
        body = " ".join(str(body or "").split())
        truncated = len(body) > limit
        return {
            "status": "ok",
            "url": page.url,
            "title": await page.title(),
            "text": body[:limit],
            "truncated": truncated,
        }

    @registry.tool(
        description=(
            "Clica em um elemento da página aberta: seletor CSS ('#botao', '.item') ou o texto "
            "visível do botão/link ('Entrar'). Use browser_read para ver a página antes."
        ),
        parameters={
            "type": "object",
            "properties": {"target": {"type": "string", "description": "Seletor CSS ou texto visível."}},
            "required": ["target"],
        },
    )
    async def browser_click(target: str, **_) -> dict:
        page = _state["page"]
        if page is None:
            return {"status": "error", "error": "nenhuma página aberta — use browser_open primeiro"}
        raw = str(target or "").strip()
        if not raw:
            return {"status": "error", "error": "alvo vazio"}
        try:
            try:
                await page.click(raw, timeout=10000)
            except Exception:
                await page.get_by_text(raw).first.click(timeout=10000)
        except Exception as exc:
            return {"status": "error", "error": f"não consegui clicar em '{raw}': {str(exc)[:160]}"}
        return {"status": "ok", "summary": f"Cliquei em '{raw}'", "url": page.url}

    @registry.tool(
        description=(
            "Digita texto em um campo da página aberta ('target' = seletor CSS ou texto do campo) "
            "e opcionalmente envia (submit = true aperta Enter)."
        ),
        parameters={
            "type": "object",
            "properties": {
                "target": {"type": "string", "description": "Seletor CSS ou texto do campo."},
                "text": {"type": "string", "description": "Texto a digitar."},
                "submit": {"type": "boolean", "description": "true aperta Enter depois."},
            },
            "required": ["target", "text"],
        },
    )
    async def browser_type(target: str, text: str, submit: bool = False, **_) -> dict:
        page = _state["page"]
        if page is None:
            return {"status": "error", "error": "nenhuma página aberta — use browser_open primeiro"}
        raw = str(target or "").strip()
        body = str(text or "")
        try:
            try:
                await page.fill(raw, body, timeout=10000)
            except Exception:
                await page.get_by_text(raw).first.click(timeout=10000)
                await page.keyboard.type(body)
            if submit:
                await page.keyboard.press("Enter")
        except Exception as exc:
            return {"status": "error", "error": f"não consegui digitar em '{raw}': {str(exc)[:160]}"}
        return {"status": "ok", "summary": f"Digita{'' if submit else ' (sem enviar)'} em '{raw}'", "url": page.url}

    @registry.tool(
        description="Tira uma captura da página aberta e salva como PNG na pasta data do Jarvis.",
        parameters={"type": "object", "properties": {}, "required": []},
    )
    async def browser_screenshot(**_) -> dict:
        page = _state["page"]
        if page is None:
            return {"status": "error", "error": "nenhuma página aberta — use browser_open primeiro"}
        tmp_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        path = tmp_dir / f"browser-{stamp}.png"
        try:
            await page.screenshot(path=str(path), full_page=False)
        except Exception as exc:
            return {"status": "error", "error": f"falha na captura: {str(exc)[:160]}"}
        return {"status": "ok", "summary": f"Captura da página salva: {path.name}", "path": str(path)}

    @registry.tool(
        description="Fecha o navegador controlado pelo Jarvis (libera memória).",
        parameters={"type": "object", "properties": {}, "required": []},
    )
    async def browser_close(**_) -> dict:
        if _state["page"] is None and _state["browser"] is None:
            return {"status": "ok", "summary": "O navegador já estava fechado."}
        await _close_browser()
        return {"status": "ok", "summary": "Navegador fechado."}