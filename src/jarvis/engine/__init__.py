"""Engines (cérebros) do Jarvis: Gemini Live (voz contínua) e agente de texto."""
from .live import LiveBrain, test_live_connection

__all__ = ["LiveBrain", "test_live_connection"]
