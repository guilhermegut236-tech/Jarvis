"""Ferramentas do Jarvis — controle do Windows + cofre Obsidian."""
from __future__ import annotations

from typing import Any

from .registry import ToolContext, ToolRegistry


def build_registry(ctx: ToolContext) -> ToolRegistry:
    """Instancia o registro e registra todos os módulos de ferramentas."""
    registry = ToolRegistry(ctx)

    from . import agents, apps, browser, code, files, input_control, notes, screen, shell, system, timers

    for module in (system, apps, input_control, screen, files, shell, notes, timers, agents, browser, code):
        module.register(registry)
    return registry


def make_context(config: Any, vault: Any, bus: Any) -> ToolContext:
    return ToolContext(config=config, vault=vault, bus=bus)


__all__ = ["ToolContext", "ToolRegistry", "build_registry", "make_context"]
