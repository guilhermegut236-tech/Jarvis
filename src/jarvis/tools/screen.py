"""Ferramentas de tela: capturas e visão do computador."""
from __future__ import annotations

import io
import time
from datetime import datetime
from pathlib import Path

from ..memory.vault import SCREENSHOTS_DIR
from .registry import ToolRegistry


def _grab(monitor: int = 1):
    """Captura a tela. monitor: 0 = todos os monitores, 1 = principal, 2+ = outros."""
    import mss
    from PIL import Image

    factory = getattr(mss, "MSS", None) or mss.mss
    with factory() as sct:
        monitors = sct.monitors
        index = monitor if 0 <= monitor < len(monitors) else 1
        shot = sct.grab(monitors[index if index > 0 else 0])
        return Image.frombytes("RGB", shot.size, shot.rgb)


def register(registry: ToolRegistry) -> None:
    @registry.tool(
        description=(
            "Tira uma captura de tela e salva como arquivo (por padrão dentro do cofre em "
            "Anexos/Capturas). Use apenas quando o usuário pedir para salvar/guardar a captura; "
            "para você MESMO olhar a tela e responder algo, use look_at_screen."
        ),
        parameters={
            "type": "object",
            "properties": {
                "save_to_vault": {
                    "type": "boolean",
                    "description": "true (padrão) salva no cofre Obsidian; false salva na pasta data do Jarvis.",
                },
                "monitor": {"type": "integer", "description": "0 = todos os monitores, 1 = tela principal (padrão)."},
            },
            "required": [],
        },
    )
    def take_screenshot(save_to_vault: bool = True, monitor: int = 1, **_) -> dict:
        ctx = registry.ctx
        img = _grab(int(monitor or 1))
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        if save_to_vault:
            folder = Path(ctx.vault.root) / SCREENSHOTS_DIR
            rel = f"{SCREENSHOTS_DIR}/captura-{stamp}.png"
        else:
            folder = Path(ctx.config.data_dir) / "tmp"
            rel = ""
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"captura-{stamp}.png"
        img.save(path, "PNG")
        result = {
            "status": "ok",
            "summary": f"Captura salva: {path.name}",
            "path": str(path),
            "size": f"{img.width}x{img.height}",
        }
        if rel:
            result["vault_path"] = rel
            result["wikilink"] = f"![[{path.name}]]"
        return result

    @registry.tool(
        description=(
            "OLHA para a tela atual do usuário: captura a imagem e a envia para você analisar. "
            "Use SEMPRE que o usuário pedir para ver/ler/analisar o que está na tela, um erro, "
            "um jogo, um documento aberto etc. Depois de chamar, descreva/responda com base no "
            "que aparece na captura."
        ),
        parameters={
            "type": "object",
            "properties": {
                "question": {"type": "string", "description": "O que o usuário quer saber sobre a tela (opcional)."},
                "monitor": {"type": "integer", "description": "0 = todos os monitores, 1 = tela principal (padrão)."},
            },
            "required": [],
        },
    )
    async def look_at_screen(question: str | None = None, monitor: int = 1, **_) -> dict:
        from PIL import Image

        ctx = registry.ctx
        img = _grab(int(monitor or 1))
        max_width = 1400
        if img.width > max_width:
            ratio = max_width / img.width
            img = img.resize((max_width, int(img.height * ratio)), Image.LANCZOS)
        buffer = io.BytesIO()
        img.convert("RGB").save(buffer, format="JPEG", quality=72)
        jpeg = buffer.getvalue()
        sent = await ctx.send_screen_frame(jpeg)
        if not sent:
            return {
                "status": "error",
                "error": "não consegui enviar a captura para análise agora (sem sessão ativa ou modo sem visão)",
            }
        return {
            "status": "ok",
            "summary": "Tela capturada e enviada para análise",
            "message": (
                "A captura de tela atual foi anexada com sucesso à conversa. "
                + (f"Pergunta do usuário: {question}. " if question else "")
                + "Responda agora com base no que você vê na imagem, em português e de forma natural."
            ),
            "size": f"{img.width}x{img.height}",
        }
