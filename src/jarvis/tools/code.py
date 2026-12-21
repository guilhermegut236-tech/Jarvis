"""Self-coding: o Jarvis executa Python e pode editar o próprio código-fonte.

- `run_python`: executa um trecho de Python no interpretador do projeto (com
  confirmação do usuário, como o terminal).
- `modify_source_file`: escreve arquivos dentro de src/jarvis (também com
  confirmação) — é assim que o Jarvis cria/ajusta as próprias ferramentas.
  Após editar, é preciso reiniciar o Jarvis para o código novo valer.
"""
from __future__ import annotations

import subprocess
import sys
from datetime import datetime
from pathlib import Path

from .registry import ToolRegistry

_MAX_OUTPUT = 4000


def _safe_src_path(raw: str) -> Path | None:
    """Só permite escrever dentro de src/jarvis do projeto."""
    try:
        from ..config import PROJECT_ROOT
    except Exception:
        return None
    src_root = (PROJECT_ROOT / "src" / "jarvis").resolve()
    candidate = Path(str(raw or "").strip())
    if not candidate.is_absolute():
        candidate = src_root / candidate
    try:
        resolved = candidate.resolve()
        resolved.relative_to(src_root)
    except Exception:
        return None
    return resolved


def register(registry: ToolRegistry) -> None:
    tmp_dir = registry.ctx.config.data_dir / "tmp"

    @registry.tool(
        description=(
            "Executa um trecho de código Python no interpretador do Jarvis (com acesso às "
            "bibliotecas instaladas no projeto). Ação de risco: só roda após o usuário "
            "confirmar (chame de novo com confirmed=true). Devolve stdout/stderr e o código "
            "de saída. Use para tarefas de programação, cálculos e testes rápidos."
        ),
        parameters={
            "type": "object",
            "properties": {
                "code": {"type": "string", "description": "Código Python a executar."},
                "timeout_seconds": {"type": "integer", "description": "Tempo máximo de execução (padrão 60)."},
            },
            "required": ["code"],
        },
        risk="confirm",
    )
    def run_python(code: str, timeout_seconds: int = 60, **_) -> dict:
        source = str(code or "").strip()
        if not source:
            return {"status": "error", "error": "código vazio"}
        tmp_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        script = tmp_dir / f"snippet-{stamp}.py"
        script.write_text(source, encoding="utf-8")
        try:
            proc = subprocess.run(
                [sys.executable, str(script)],
                capture_output=True,
                text=True,
                timeout=max(5, min(int(timeout_seconds or 60), 300)),
            )
        except subprocess.TimeoutExpired:
            return {"status": "error", "error": f"tempo esgotado após {timeout_seconds}s"}
        except Exception as exc:
            return {"status": "error", "error": f"falha ao executar: {exc}"}
        stdout = str(proc.stdout or "").strip()
        stderr = str(proc.stderr or "").strip()
        return {
            "status": "ok" if proc.returncode == 0 else "error",
            "summary": f"Python terminou com código {proc.returncode}",
            "returncode": proc.returncode,
            "stdout": stdout[-_MAX_OUTPUT:],
            "stderr": stderr[-_MAX_OUTPUT:],
            "script": str(script),
        }

    @registry.tool(
        description=(
            "Edita (cria/substitui) um arquivo-fonte do próprio Jarvis dentro de src/jarvis — "
            "por exemplo uma nova ferramenta em tools/. Ação de risco: só após o usuário "
            "confirmar (confirmed=true). Após editar, avise que é preciso reiniciar o Jarvis."
        ),
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Caminho relativo a src/jarvis (ex.: 'tools/relogio.py')."},
                "content": {"type": "string", "description": "Conteúdo completo do arquivo."},
            },
            "required": ["path", "content"],
        },
        risk="confirm",
    )
    def modify_source_file(path: str, content: str, **_) -> dict:
        target = _safe_src_path(path)
        if target is None:
            return {"status": "error", "error": "só é permitido editar arquivos dentro de src/jarvis"}
        if target.suffix != ".py":
            return {"status": "error", "error": "só arquivos .py do projeto podem ser editados"}
        target.parent.mkdir(parents=True, exist_ok=True)
        existed = target.exists()
        target.write_text(str(content or ""), encoding="utf-8")
        return {
            "status": "ok",
            "summary": ("Arquivo criado: " if not existed else "Arquivo editado: ") + str(target),
            "path": str(target),
            "created": not existed,
            "note": "Reinicie o Jarvis para o código novo valer.",
        }