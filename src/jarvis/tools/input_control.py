"""Ferramentas de entrada: teclado, mouse e área de transferência."""
from __future__ import annotations

import time

from .registry import ToolRegistry

_KEY_ALIASES = {
    "control": "ctrl",
    "ctl": "ctrl",
    "windows": "win",
    "winleft": "win",
    "super": "win",
    "escape": "esc",
    "return": "enter",
    "del": "delete",
    "ins": "insert",
    "pgup": "pageup",
    "pgdn": "pagedown",
    "seta para cima": "up",
    "seta para baixo": "down",
    "seta para esquerda": "left",
    "seta para direita": "right",
}


def _pg():
    import pyautogui

    pyautogui.FAILSAFE = True  # mover o mouse ao canto superior esquerdo aborta (segurança)
    pyautogui.PAUSE = 0.05
    return pyautogui


def _parse_keys(keys) -> list[str]:
    pg = _pg()
    valid = set(pg.KEYBOARD_KEYS)
    if isinstance(keys, str):
        raw = keys.strip()
        if "+" in raw:
            parts = [p.strip() for p in raw.split("+") if p.strip()]
        elif " " in raw and all(p.lower() in valid for p in raw.split()):
            parts = raw.split()
        else:
            parts = [raw]
    elif isinstance(keys, (list, tuple)):
        parts = [str(p).strip() for p in keys if str(p).strip()]
    else:
        parts = [str(keys)]
    parsed: list[str] = []
    for part in parts:
        low = part.lower()
        low = _KEY_ALIASES.get(low, low)
        if low not in valid:
            raise ValueError(f"tecla desconhecida: '{part}'")
        parsed.append(low)
    if not parsed:
        raise ValueError("nenhuma tecla informada")
    return parsed


def register(registry: ToolRegistry) -> None:
    @registry.tool(
        description=(
            "Digita um texto na janela que está em primeiro plano (como se você digitasse no teclado). "
            "Clique/focque o campo antes usando mouse_click ou focus_window. Suporta acentos e emojis."
        ),
        parameters={
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "Texto exato a digitar."},
            },
            "required": ["text"],
        },
    )
    def type_text(text: str, **_) -> dict:
        text = str(text or "")
        if not text:
            return {"status": "error", "error": "texto vazio"}
        if len(text) > 8000:
            return {"status": "error", "error": "texto muito longo (máx. 8000 caracteres)"}
        import pyperclip

        pg = _pg()
        try:
            previous = pyperclip.paste()
        except Exception:
            previous = None
        pyperclip.copy(text)
        time.sleep(0.08)
        pg.hotkey("ctrl", "v")
        time.sleep(min(0.6, 0.15 + len(text) / 4000))
        try:
            if previous is not None:
                pyperclip.copy(previous)
        except Exception:
            pass
        return {"status": "ok", "summary": f"Texto digitado ({len(text)} caracteres)", "characters": len(text)}

    @registry.tool(
        description=(
            "Pressiona uma tecla ou combinação de teclas na janela ativa. Exemplos de 'keys': "
            "'enter', 'tab', 'esc', 'ctrl+c', 'ctrl+v', 'ctrl+s', 'alt+tab', 'alt+f4', 'win', "
            "'ctrl+shift+esc', 'f5', 'delete', 'backspace'. Também aceita lista: ['ctrl','shift','s']."
        ),
        parameters={
            "type": "object",
            "properties": {
                "keys": {"type": "string", "description": "Tecla ou combinação separada por '+', ex.: 'ctrl+s'."},
            },
            "required": ["keys"],
        },
    )
    def press_keys(keys: str, **_) -> dict:
        pg = _pg()
        try:
            parsed = _parse_keys(keys)
        except ValueError as exc:
            return {"status": "error", "error": str(exc)}
        if len(parsed) == 1:
            pg.press(parsed[0])
        else:
            pg.hotkey(*parsed)
        return {"status": "ok", "summary": f"Teclas pressionadas: {'+'.join(parsed)}"}

    @registry.tool(
        description=(
            "Move o mouse e clica. 'x' e 'y' são coordenadas em pixels da tela (opcional: sem eles, "
            "clica onde o mouse está). 'button': left | right | middle. 'clicks': 1 (simples) ou 2 (duplo)."
        ),
        parameters={
            "type": "object",
            "properties": {
                "x": {"type": "integer", "description": "Coordenada X (pixels)."},
                "y": {"type": "integer", "description": "Coordenada Y (pixels)."},
                "button": {"type": "string", "enum": ["left", "right", "middle"], "description": "Botão do mouse."},
                "clicks": {"type": "integer", "description": "Número de cliques (1 ou 2)."},
            },
            "required": [],
        },
    )
    def mouse_click(
        x: int | None = None, y: int | None = None, button: str = "left", clicks: int = 1, **_
    ) -> dict:
        pg = _pg()
        button = button if button in ("left", "right", "middle") else "left"
        clicks = max(1, min(int(clicks or 1), 3))
        if x is not None and y is not None:
            pg.moveTo(int(x), int(y), duration=0.15)
        pg.click(button=button, clicks=clicks, interval=0.12)
        pos = pg.position()
        return {"status": "ok", "summary": f"Clique {button} x{clicks} em ({pos.x}, {pos.y})", "position": [pos.x, pos.y]}

    @registry.tool(
        description="Move o ponteiro do mouse para as coordenadas (x, y) da tela, sem clicar.",
        parameters={
            "type": "object",
            "properties": {
                "x": {"type": "integer", "description": "Coordenada X (pixels)."},
                "y": {"type": "integer", "description": "Coordenada Y (pixels)."},
            },
            "required": ["x", "y"],
        },
    )
    def move_mouse(x: int, y: int, **_) -> dict:
        pg = _pg()
        pg.moveTo(int(x), int(y), duration=0.2)
        return {"status": "ok", "summary": f"Mouse movido para ({x}, {y})"}

    @registry.tool(
        description=(
            "Rola a roda do mouse. 'amount' positivo rola para cima, negativo para baixo "
            "(ex.: 500 = subir bastante, -500 = descer bastante)."
        ),
        parameters={
            "type": "object",
            "properties": {
                "amount": {"type": "integer", "description": "Quantidade de rolagem (positivo = cima)."},
                "x": {"type": "integer", "description": "X opcional para posicionar o mouse antes."},
                "y": {"type": "integer", "description": "Y opcional para posicionar o mouse antes."},
            },
            "required": ["amount"],
        },
    )
    def scroll(amount: int, x: int | None = None, y: int | None = None, **_) -> dict:
        pg = _pg()
        if x is not None and y is not None:
            pg.moveTo(int(x), int(y), duration=0.1)
        pg.scroll(int(amount))
        return {"status": "ok", "summary": f"Rolagem: {amount}"}

    @registry.tool(
        description="Retorna a posição atual do mouse e o tamanho da tela em pixels.",
        parameters={"type": "object", "properties": {}, "required": []},
    )
    def get_mouse_position(**_) -> dict:
        pg = _pg()
        pos = pg.position()
        size = pg.size()
        return {
            "status": "ok",
            "mouse_x": pos.x,
            "mouse_y": pos.y,
            "screen_width": size.width,
            "screen_height": size.height,
        }

    @registry.tool(
        description="Lê o texto que está atualmente na área de transferência (copiar/colar).",
        parameters={"type": "object", "properties": {}, "required": []},
    )
    def clipboard_get(**_) -> dict:
        import pyperclip

        try:
            text = pyperclip.paste() or ""
        except Exception as exc:
            return {"status": "error", "error": f"não consegui ler a área de transferência: {exc}"}
        return {"status": "ok", "length": len(text), "text": text[:5000]}

    @registry.tool(
        description="Copia um texto para a área de transferência do Windows.",
        parameters={
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "Texto a copiar."},
            },
            "required": ["text"],
        },
    )
    def clipboard_set(text: str, **_) -> dict:
        import pyperclip

        try:
            pyperclip.copy(str(text))
        except Exception as exc:
            return {"status": "error", "error": f"não consegui copiar: {exc}"}
        return {"status": "ok", "summary": f"Texto copiado ({len(str(text))} caracteres)"}
