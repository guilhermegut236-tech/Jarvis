"""Jarvis — assistente pessoal local-first para Windows.

Arquitetura inspirada no OpenJarvis (Stanford):
  - Intelligence : modelo (Gemini Live 1 / Gemini texto / Ollama)
  - Engine       : sessão Live bidirecional ou agente de texto com loop de ferramentas
  - Agents       : orquestração de turnos, confirmação de ações, automações
  - Tools/Memory : ferramentas de controle do Windows + cofre Obsidian
  - Learning     : memória de longo prazo e histórico de conversas no cofre
"""

__version__ = "0.1.0"
