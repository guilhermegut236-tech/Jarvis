"""Atalhos do Windows: área de trabalho e inicialização automática."""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

from .config import PROJECT_ROOT

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _ps_quote(value: str) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def _startup_dir() -> Path:
    appdata = os.environ.get("APPDATA")
    base = Path(appdata) if appdata else Path.home() / "AppData" / "Roaming"
    return base / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"


def _desktop_dir() -> Path:
    desktop = Path.home() / "Desktop"
    if desktop.exists():
        return desktop
    onedrive = os.environ.get("OneDrive")
    if onedrive:
        candidate = Path(onedrive) / "Desktop"
        if candidate.exists():
            return candidate
    return desktop


def windowless_python() -> Path:
    """pythonw.exe do mesmo ambiente (sem janela de console), se existir."""
    exe = Path(sys.executable)
    candidate = exe.with_name("pythonw.exe")
    return candidate if candidate.exists() else exe


def icon_path() -> Path:
    return Path(__file__).resolve().parent / "assets" / "jarvis.ico"


def create_shortcut(
    link_path: str | Path,
    target: str | Path,
    arguments: str = "",
    working_dir: str | Path = "",
    icon: str | Path = "",
    description: str = "",
) -> bool:
    """Cria um atalho .lnk usando o WScript.Shell via PowerShell."""
    link = Path(link_path)
    script = "\n".join(
        [
            "$ErrorActionPreference = 'Stop'",
            "$shell = New-Object -ComObject WScript.Shell",
            f"$lnk = $shell.CreateShortcut({_ps_quote(str(link))})",
            f"$lnk.TargetPath = {_ps_quote(str(target))}",
            f"$lnk.Arguments = {_ps_quote(arguments)}",
            f"$lnk.WorkingDirectory = {_ps_quote(str(working_dir or PROJECT_ROOT))}",
            f"$lnk.IconLocation = {_ps_quote(str(icon or target) + ',0')}",
            f"$lnk.Description = {_ps_quote(description or 'Jarvis — assistente pessoal')}",
            "$lnk.WindowStyle = 1",
            "$lnk.Save()",
            "Write-Output 'OK'",
        ]
    )
    tmp = Path(tempfile.gettempdir()) / "jarvis_shortcut.ps1"
    try:
        link.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(script, encoding="utf-8-sig")
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(tmp)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            creationflags=_CREATE_NO_WINDOW,
        )
        return proc.returncode == 0 and "OK" in (proc.stdout or "")
    except Exception:
        return False
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


def _jarvis_launch() -> tuple[str, str]:
    """Comando que inicia a HUD sem janela de console."""
    return str(windowless_python()), "-m jarvis hud"


def autostart_link() -> Path:
    return _startup_dir() / "Jarvis.lnk"


def is_autostart_enabled() -> bool:
    return autostart_link().exists()


def set_autostart(enabled: bool) -> bool:
    link = autostart_link()
    if not enabled:
        try:
            link.unlink(missing_ok=True)
            return True
        except OSError:
            return False
    target, args = _jarvis_launch()
    return create_shortcut(
        link,
        target,
        arguments=args,
        working_dir=PROJECT_ROOT,
        icon=icon_path() if icon_path().exists() else target,
        description="Jarvis — inicia com o Windows (HUD + escuta)",
    )


def create_desktop_shortcut() -> Path | None:
    """Cria (ou atualiza) o atalho 'Jarvis' na área de trabalho."""
    target, args = _jarvis_launch()
    link = _desktop_dir() / "Jarvis.lnk"
    ok = create_shortcut(
        link,
        target,
        arguments=args,
        working_dir=PROJECT_ROOT,
        icon=icon_path() if icon_path().exists() else target,
        description="Jarvis — assistente pessoal por voz",
    )
    return link if ok else None


def remove_desktop_shortcut() -> bool:
    try:
        (_desktop_dir() / "Jarvis.lnk").unlink(missing_ok=True)
        return True
    except OSError:
        return False
