"""Integração com o aplicativo Obsidian (registrar o cofre e abri-lo)."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import time
import webbrowser
from pathlib import Path
from urllib.parse import quote


def _obsidian_config_file() -> Path:
    return Path(os.environ.get("APPDATA", str(Path.home()))) / "obsidian" / "obsidian.json"


def _read_config() -> dict:
    cfg_file = _obsidian_config_file()
    if cfg_file.exists():
        try:
            data = json.loads(cfg_file.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return {}


def find_obsidian_exe() -> Path | None:
    """Localiza o Obsidian.exe instalado (instalador do usuário ou do sistema)."""
    local = os.environ.get("LOCALAPPDATA", "")
    candidates: list[Path] = []
    if local:
        candidates += [
            Path(local) / "Programs" / "Obsidian" / "Obsidian.exe",
            Path(local) / "Obsidian" / "Obsidian.exe",
        ]
    for env_name in ("ProgramFiles", "ProgramFiles(x86)"):
        base = os.environ.get(env_name, "")
        if base:
            candidates.append(Path(base) / "Obsidian" / "Obsidian.exe")
    for cand in candidates:
        if cand.exists():
            return cand
    found = shutil.which("obsidian")
    return Path(found) if found else None


def is_registered(vault_path: str | Path) -> bool:
    vault = Path(vault_path).expanduser().resolve()
    vaults = _read_config().get("vaults") or {}
    target = str(vault).replace("/", "\\").lower()
    for entry in vaults.values():
        if isinstance(entry, dict) and str(entry.get("path", "")).replace("/", "\\").lower() == target:
            return True
    return False


def register_vault(vault_path: str | Path) -> bool:
    """Garante que o cofre aparece na lista de cofres do Obsidian."""
    vault = Path(vault_path).expanduser().resolve()
    cfg_file = _obsidian_config_file()
    try:
        if is_registered(vault):
            return True
        cfg_file.parent.mkdir(parents=True, exist_ok=True)
        data = _read_config()
        vaults = data.setdefault("vaults", {})
        key = hashlib.sha256(str(vault).encode("utf-8")).hexdigest()[:16]
        while key in vaults:
            key = hashlib.sha256((key + "x").encode("utf-8")).hexdigest()[:16]
        vaults[key] = {"path": str(vault), "ts": int(time.time() * 1000), "open": False}
        cfg_file.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        return True
    except Exception:
        return False


def open_vault(vault_path: str | Path) -> bool:
    """Abre o cofre no aplicativo Obsidian (registra antes, se necessário).

    Prefere iniciar o Obsidian.exe diretamente com a URI `obsidian://` (não bloqueia
    e funciona mesmo antes de o Windows registrar o protocolo). Se o executável não
    for encontrado, tenta a URI pelo Windows/navegador.
    """
    vault = Path(vault_path).expanduser().resolve()
    register_vault(vault)
    uri = "obsidian://open?path=" + quote(str(vault), safe="")
    exe = find_obsidian_exe()
    if exe is not None:
        try:
            flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            subprocess.Popen([str(exe), uri], close_fds=True, creationflags=flags)
            return True
        except Exception:
            pass
    try:
        os.startfile(uri)  # type: ignore[attr-defined]
        return True
    except Exception:
        try:
            return bool(webbrowser.open(uri))
        except Exception:
            return False
