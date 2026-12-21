"""Ferramentas de linha de comando (poder total, com confirmação obrigatória)."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

from .registry import ToolRegistry

HOME = Path.home()


def _run(command: str, shell: str, cwd: str | None, timeout: int) -> dict:
    shell = (shell or "powershell").lower()
    workdir = str(Path(os.path.expandvars(cwd)).expanduser()) if cwd else str(HOME)
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    if shell == "cmd":
        full = ["cmd", "/c", f"chcp 65001>nul & {command}"]
    else:
        prefix = "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; $OutputEncoding=[System.Text.Encoding]::UTF8; "
        full = ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", prefix + command]
    try:
        proc = subprocess.run(
            full,
            cwd=workdir,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=flags,
        )
        return {
            "exit_code": proc.returncode,
            "stdout": (proc.stdout or "").strip()[:6000],
            "stderr": (proc.stderr or "").strip()[:2000],
        }
    except subprocess.TimeoutExpired:
        return {"status": "error", "error": f"o comando excedeu o tempo limite de {timeout}s"}
    except FileNotFoundError:
        return {"status": "error", "error": f"shell não encontrado: {shell}"}


def register(registry: ToolRegistry) -> None:
    @registry.tool(
        description=(
            "Executa um comando no terminal do Windows (PowerShell por padrão, ou cmd) e devolve "
            "saída e código de saída. Use para tarefas que nenhuma outra ferramenta cobre (ex.: "
            "consultar serviços, rede, instalar algo com winget, rodar scripts). Evite comandos "
            "interativos. AÇÃO DE RISCO: só será executada depois que o usuário confirmar e você "
            "chamar novamente com confirmed=true. Sempre explique o que o comando faz antes de pedir confirmação."
        ),
        parameters={
            "type": "object",
            "properties": {
                "command": {"type": "string", "description": "Comando a executar (sintaxe PowerShell por padrão)."},
                "shell": {"type": "string", "enum": ["powershell", "cmd"], "description": "Terminal a usar (padrão powershell)."},
                "cwd": {"type": "string", "description": "Pasta de trabalho (opcional; padrão: pasta do usuário)."},
                "timeout_seconds": {"type": "integer", "description": "Tempo máximo em segundos (padrão 60, máx 300)."},
            },
            "required": ["command"],
        },
        risk="confirm",
    )
    def run_command(command: str, shell: str = "powershell", cwd: str | None = None, timeout_seconds: int = 60, **_) -> dict:
        cmd = str(command or "").strip()
        if not cmd:
            return {"status": "error", "error": "comando vazio"}
        timeout = max(5, min(int(timeout_seconds or 60), 300))
        result = _run(cmd, shell, cwd, timeout)
        if result.get("status") == "error":
            return result
        ok = result["exit_code"] == 0
        summary = (result["stdout"] or result["stderr"] or "").splitlines()
        return {
            "status": "ok" if ok else "error",
            "summary": (summary[0][:180] if summary else f"exit code {result['exit_code']}"),
            "exit_code": result["exit_code"],
            "stdout": result["stdout"],
            "stderr": result["stderr"],
        }
