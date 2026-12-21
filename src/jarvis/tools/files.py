"""Ferramentas de arquivos e pastas."""
from __future__ import annotations

import fnmatch
import os
import shutil
import time
from pathlib import Path

from ..memory.vault import normalize
from .registry import SENSITIVE_PATTERNS, ToolRegistry

HOME = Path.home()
_SKIP_DIRS = {
    "appdata",
    "node_modules",
    ".git",
    ".venv",
    "venv",
    "__pycache__",
    "$recycle.bin",
    "system volume information",
    "windows",
    "program files",
    "program files (x86)",
    "programdata",
    ".cache",
    ".cargo",
    ".rustup",
    "anaconda3",
    "miniconda3",
}
_TEXT_EXT_HINT = {
    ".txt", ".md", ".py", ".js", ".ts", ".json", ".toml", ".yaml", ".yml", ".ini", ".cfg", ".csv",
    ".html", ".css", ".xml", ".log", ".bat", ".cmd", ".ps1", ".sh", ".c", ".cpp", ".h", ".java",
    ".sql", ".env", ".gitignore", ".sqlite", ".rst", ".tex", ".lua", ".rb", ".go", ".rs",
}


def _resolve(raw: str) -> Path:
    text = str(raw or "").strip().strip('"').strip("'")
    text = os.path.expandvars(text)
    path = Path(text).expanduser()
    if not path.is_absolute():
        path = HOME / path
    return path.resolve()


def _is_sensitive(path: Path) -> bool:
    name = path.name.lower()
    parts = [p.lower() for p in path.parts]
    if name == ".env" or name.startswith(".env."):
        return True
    if any(pat in name for pat in SENSITIVE_PATTERNS):
        return True
    if any(p in ("login data", "cookies", "local state", "web data") for p in parts):
        return True
    return False


def _fmt_size(num: float) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if num < 1024 or unit == "TB":
            return f"{num:.1f} {unit}" if unit != "B" else f"{int(num)} B"
        num /= 1024
    return f"{num:.1f} TB"


def _search(root: Path, query: str, max_results: int, time_budget: float = 6.0) -> list[dict]:
    started = time.perf_counter()
    q_norm = normalize(query)
    wildcard = any(ch in query for ch in "*?[")
    results: list[dict] = []
    root_depth = len(root.parts)
    for dirpath, dirnames, filenames in os.walk(root, topdown=True):
        if time.perf_counter() - started > time_budget or len(results) >= max_results:
            break
        current = Path(dirpath)
        depth = len(current.parts) - root_depth
        dirnames[:] = [
            d for d in dirnames
            if d.lower() not in _SKIP_DIRS and not d.startswith("$") and depth < 6 and not d.startswith(".")
        ]
        for name in dirnames + filenames:
            low = name.lower()
            if wildcard:
                matched = fnmatch.fnmatch(low, q_norm.lstrip("*") if q_norm.startswith("*") else q_norm)
            else:
                matched = q_norm in normalize(name)
            if not matched:
                continue
            full = current / name
            is_dir = full.is_dir()
            item = {"path": str(full), "name": name, "type": "pasta" if is_dir else "arquivo"}
            if not is_dir:
                try:
                    item["size"] = _fmt_size(full.stat().st_size)
                except OSError:
                    pass
            results.append(item)
            if len(results) >= max_results:
                break
    return results


def register(registry: ToolRegistry) -> None:
    @registry.tool(
        description=(
            "Retorna os atalhos das pastas importantes do usuário (Área de Trabalho, Documentos, "
            "Downloads, Imagens, Música, Vídeos, pasta do usuário e do cofre Obsidian)."
        ),
        parameters={"type": "object", "properties": {}, "required": []},
    )
    def get_special_folders(**_) -> dict:
        ctx = registry.ctx
        folders = {
            "usuario": str(HOME),
            "area_de_trabalho": str(HOME / "Desktop"),
            "documentos": str(HOME / "Documents"),
            "downloads": str(HOME / "Downloads"),
            "imagens": str(HOME / "Pictures"),
            "musicas": str(HOME / "Music"),
            "videos": str(HOME / "Videos"),
            "cofre_obsidian": str(ctx.vault.root),
            "pasta_do_jarvis": str(ctx.config.project_root),
        }
        return {"status": "ok", "folders": folders}

    @registry.tool(
        description="Lista o conteúdo de uma pasta (arquivos e subpastas). Aceita ~ e variáveis de ambiente.",
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Caminho da pasta. Ex.: '~/Desktop' ou 'C:\\Users\\...\\Documents'."},
            },
            "required": ["path"],
        },
    )
    def list_directory(path: str, **_) -> dict:
        target = _resolve(path)
        if not target.exists():
            return {"status": "not_found", "error": f"pasta não encontrada: {target}"}
        if not target.is_dir():
            return {"status": "error", "error": f"não é uma pasta: {target}"}
        entries = []
        try:
            for entry in sorted(target.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower())):
                try:
                    is_dir = entry.is_dir()
                    item = {"name": entry.name, "type": "pasta" if is_dir else "arquivo"}
                    if not is_dir:
                        item["size"] = _fmt_size(entry.stat().st_size)
                    entries.append(item)
                except OSError:
                    continue
        except PermissionError:
            return {"status": "error", "error": f"sem permissão para listar {target}"}
        return {"status": "ok", "path": str(target), "count": len(entries), "entries": entries[:120]}

    @registry.tool(
        description=(
            "Pesquisa arquivos e pastas pelo NOME a partir de uma pasta (padrão: pasta do usuário). "
            "Aceita parte do nome (ex.: 'relatorio') ou curinga (ex.: '*.pdf'). Não busca dentro de "
            "AppData/Windows para ser rápida."
        ),
        parameters={
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Parte do nome ou padrão, ex.: 'nota' ou '*.pdf'."},
                "path": {"type": "string", "description": "Pasta onde começar a busca (padrão: pasta do usuário)."},
                "max_results": {"type": "integer", "description": "Máximo de resultados (padrão 20)."},
            },
            "required": ["query"],
        },
    )
    def search_files(query: str, path: str | None = None, max_results: int = 20, **_) -> dict:
        root = _resolve(path) if path else HOME
        if not root.exists() or not root.is_dir():
            return {"status": "not_found", "error": f"pasta não encontrada: {root}"}
        limit = max(1, min(int(max_results or 20), 50))
        results = _search(root, str(query or "").strip(), limit)
        return {
            "status": "ok",
            "query": query,
            "root": str(root),
            "count": len(results),
            "results": results,
            "note": "Busca limitada a 6 segundos/pastas comuns; se não achar, tente outra pasta ou termo." if not results else "",
        }

    @registry.tool(
        description=(
            "Lê o conteúdo de um arquivo de texto (txt, md, código, json, csv, log...). "
            "Arquivos binários e arquivos sensíveis (.env, senhas, cookies) são bloqueados."
        ),
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Caminho do arquivo."},
                "max_chars": {"type": "integer", "description": "Máximo de caracteres retornados (padrão 6000)."},
            },
            "required": ["path"],
        },
    )
    def read_file(path: str, max_chars: int = 6000, **_) -> dict:
        target = _resolve(path)
        if _is_sensitive(target):
            return {"status": "error", "error": "arquivo protegido (pode conter senhas/chaves); leitura bloqueada por segurança"}
        if not target.exists():
            return {"status": "not_found", "error": f"arquivo não encontrado: {target}"}
        if not target.is_file():
            return {"status": "error", "error": f"não é um arquivo: {target}"}
        size = target.stat().st_size
        if size > 5_000_000:
            return {"status": "error", "error": f"arquivo grande demais ({_fmt_size(size)}); use run_command com get-content/select para partes"}
        data = target.read_bytes()
        if b"\x00" in data[:2048]:
            return {"status": "error", "error": "arquivo binário; não posso mostrar o conteúdo como texto"}
        text = data.decode("utf-8", errors="replace")
        cap = max(500, min(int(max_chars or 6000), 20000))
        truncated = len(text) > cap
        return {
            "status": "ok",
            "path": str(target),
            "size": _fmt_size(size),
            "truncated": truncated,
            "content": text[:cap] + ("\n… [truncado]" if truncated else ""),
        }

    @registry.tool(
        description=(
            "Cria ou sobrescreve um arquivo de texto (ou acrescenta com mode='append'). Cria as pastas "
            "necessárias. Ação de risco: só será executada após confirmação com confirmed=true."
        ),
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Caminho do arquivo."},
                "content": {"type": "string", "description": "Conteúdo a escrever."},
                "mode": {"type": "string", "enum": ["overwrite", "append"], "description": "overwrite (padrão) ou append."},
            },
            "required": ["path", "content"],
        },
        risk="confirm",
    )
    def write_file(path: str, content: str, mode: str = "overwrite", **_) -> dict:
        target = _resolve(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        text = str(content)
        if mode == "append":
            with target.open("a", encoding="utf-8") as fh:
                fh.write(text)
        else:
            target.write_text(text, encoding="utf-8")
        return {
            "status": "ok",
            "summary": f"Arquivo {'atualizado' if mode == 'append' else 'salvo'}: {target.name}",
            "path": str(target),
            "characters": len(text),
        }

    @registry.tool(
        description="Cria uma pasta (incluindo pastas-pai). Não sobrescreve nada.",
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Caminho da nova pasta."},
            },
            "required": ["path"],
        },
    )
    def create_folder(path: str, **_) -> dict:
        target = _resolve(path)
        existed = target.exists()
        target.mkdir(parents=True, exist_ok=True)
        return {
            "status": "ok",
            "summary": f"Pasta {'já existia' if existed else 'criada'}: {target}",
            "path": str(target),
            "created": not existed,
        }

    @registry.tool(
        description="Copia um arquivo ou pasta para outro destino. Ação de risco: exige confirmed=true.",
        parameters={
            "type": "object",
            "properties": {
                "source": {"type": "string", "description": "Caminho de origem."},
                "destination": {"type": "string", "description": "Caminho de destino."},
            },
            "required": ["source", "destination"],
        },
        risk="confirm",
    )
    def copy_path(source: str, destination: str, **_) -> dict:
        src, dst = _resolve(source), _resolve(destination)
        if not src.exists():
            return {"status": "not_found", "error": f"origem não encontrada: {src}"}
        if dst.exists() and dst.is_dir():
            dst = dst / src.name
        if src.is_dir():
            shutil.copytree(src, dst, dirs_exist_ok=True)
        else:
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
        return {"status": "ok", "summary": f"Copiado para {dst}", "destination": str(dst)}

    @registry.tool(
        description=(
            "Move (ou renomeia) um arquivo ou pasta. Para renomear, use o mesmo destino com outro nome. "
            "Ação de risco: exige confirmed=true."
        ),
        parameters={
            "type": "object",
            "properties": {
                "source": {"type": "string", "description": "Caminho de origem."},
                "destination": {"type": "string", "description": "Caminho de destino."},
            },
            "required": ["source", "destination"],
        },
        risk="confirm",
    )
    def move_path(source: str, destination: str, **_) -> dict:
        src, dst = _resolve(source), _resolve(destination)
        if not src.exists():
            return {"status": "not_found", "error": f"origem não encontrada: {src}"}
        if dst.exists() and dst.is_dir():
            dst = dst / src.name
        if dst.exists():
            return {"status": "error", "error": f"o destino já existe: {dst}"}
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dst))
        return {"status": "ok", "summary": f"Movido para {dst}", "destination": str(dst)}

    @registry.tool(
        description=(
            "Envia um arquivo ou pasta para a Lixeira do Windows (pode ser restaurado). É bloqueado "
            "para pastas críticas (raiz de disco, pasta do usuário, cofre). Ação de risco: exige confirmed=true."
        ),
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Caminho do arquivo ou pasta a excluir."},
            },
            "required": ["path"],
        },
        risk="confirm",
    )
    def delete_path(path: str, **_) -> dict:
        ctx = registry.ctx
        target = _resolve(path)
        if not target.exists():
            return {"status": "not_found", "error": f"caminho não encontrado: {target}"}
        protected = {HOME.resolve(), Path(ctx.vault.root).resolve(), Path(ctx.config.project_root).resolve()}
        if len(target.parts) <= 2 or target in protected or target.parent == Path(target.anchor) or target.parent == HOME.resolve():
            return {"status": "error", "error": f"recuso excluir um caminho crítico: {target}"}
        try:
            from send2trash import send2trash

            send2trash(str(target))
        except ImportError:
            return {"status": "error", "error": "biblioteca Send2Trash não instalada; não vou apagar permanentemente"}
        return {"status": "ok", "summary": f"Enviado para a Lixeira: {target.name}", "path": str(target)}
