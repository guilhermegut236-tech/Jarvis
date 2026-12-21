"""Montagem das instruções de sistema (persona + contexto do cofre)."""
from __future__ import annotations

from pathlib import Path

_PROMPT_FILE = Path(__file__).parent / "prompts" / "system.md"


def build_system_prompt(config, vault) -> str:
    """Lê a persona e injeta nome, usuário, caminho e contexto atual do cofre."""
    template = _PROMPT_FILE.read_text(encoding="utf-8")
    try:
        context = vault.context_for_prompt()
    except Exception as exc:  # o Jarvis deve iniciar mesmo se o cofre estiver quebrado
        context = f"(não consegui carregar o contexto do cofre: {exc})"
    return (
        template.replace("{{ASSISTANT_NAME}}", config.assistant.name)
        .replace("{{USER_NAME}}", config.assistant.user_name)
        .replace("{{VAULT_PATH}}", str(vault.root))
        .replace("{{VAULT_CONTEXT}}", context)
    )
