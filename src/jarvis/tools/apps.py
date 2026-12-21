"""Ferramentas de aplicativos: abrir apps/sites/paths, janelas e processos."""
from __future__ import annotations

import os
import subprocess
import time
import webbrowser
from pathlib import Path

import psutil

from ..memory.vault import normalize
from .registry import ToolRegistry

HOME = Path.home()
_START_MENUS = [
    Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs",
    Path(os.environ.get("ProgramData", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs",
]

# Aliases em português/inglês -> comando ou URL de protocolo
_ALIASES: dict[str, str] = {
    "notepad": "notepad.exe",
    "bloco de notas": "notepad.exe",
    "calculadora": "calc.exe",
    "calculator": "calc.exe",
    "calc": "calc.exe",
    "paint": "mspaint.exe",
    "cmd": "cmd.exe",
    "prompt": "cmd.exe",
    "prompt de comando": "cmd.exe",
    "powershell": "powershell.exe",
    "terminal": "wt.exe",
    "windows terminal": "wt.exe",
    "explorer": "explorer.exe",
    "explorador": "explorer.exe",
    "explorador de arquivos": "explorer.exe",
    "arquivos": "explorer.exe",
    "gerenciador de tarefas": "taskmgr.exe",
    "task manager": "taskmgr.exe",
    "painel de controle": "control.exe",
    "configuracoes": "ms-settings:",
    "configuracoes do windows": "ms-settings:",
    "settings": "ms-settings:",
    "obsidian": "obsidian://open",
    "navegador": "__BROWSER__",
    "browser": "__BROWSER__",
    "chrome": "chrome.exe",
    "google chrome": "chrome.exe",
    "edge": "msedge.exe",
    "microsoft edge": "msedge.exe",
    "firefox": "firefox.exe",
    "brave": "brave.exe",
    "opera": "opera.exe",
    "word": "winword.exe",
    "excel": "excel.exe",
    "powerpoint": "powerpnt.exe",
    "outlook": "outlook.exe",
    "spotify": "Spotify.exe",
    "vscode": "code",
    "vs code": "code",
    "visual studio code": "code",
    "code": "code",
    "discord": "Discord.exe",
    "steam": "steam.exe",
    "telegram": "Telegram.exe",
    "whatsapp": "WhatsApp.exe",
    "whatsapp web": "https://web.whatsapp.com",
    "calculadora cientifica": "calc.exe",
}


def _start_menu_shortcuts() -> list[Path]:
    out: list[Path] = []
    for base in _START_MENUS:
        if base.exists():
            try:
                out.extend(base.rglob("*.lnk"))
            except OSError:
                continue
    return out


def _find_shortcut(name_norm: str) -> Path | None:
    exact: Path | None = None
    partial: Path | None = None
    for lnk in _start_menu_shortcuts():
        stem = normalize(lnk.stem)
        if stem == name_norm:
            exact = lnk
            break
        if name_norm and (name_norm in stem or stem in name_norm) and partial is None:
            partial = lnk
    return exact or partial


def _find_app_path(name: str) -> str | None:
    """Procura em HKLM/HKCU\\...\\App Paths."""
    try:
        import winreg
    except ImportError:
        return None
    roots = (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER)
    for root in roots:
        try:
            with winreg.OpenKey(root, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths") as key:
                i = 0
                while True:
                    try:
                        sub_name = winreg.EnumKey(key, i)
                        i += 1
                    except OSError:
                        break
                    if normalize(sub_name.removesuffix(".exe")) == normalize(name):
                        try:
                            with winreg.OpenKey(key, sub_name) as sub:
                                value, _ = winreg.QueryValueEx(sub, "")
                                return str(value)
                        except OSError:
                            continue
        except OSError:
            continue
    return None


def _find_start_app(name_norm: str) -> str | None:
    """Usa Get-StartApps (inclui apps da Microsoft Store) e devolve o AppID."""
    script = (
        "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; "
        f"$n = '{name_norm.replace(chr(39), chr(39) * 2)}'; "
        "$apps = Get-StartApps; "
        "$m = $apps | Where-Object { ($_.Name -replace '\\s+',' ').Trim().ToLower() -eq $n } | Select-Object -First 1; "
        "if (-not $m) { $m = $apps | Where-Object { ($_.Name -replace '\\s+',' ').Trim().ToLower() -like \"*$n*\" } | Select-Object -First 1 }; "
        "if ($m) { $m.AppID }"
    )
    try:
        result = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=12,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        app_id = (result.stdout or "").strip().splitlines()
        return app_id[0].strip() if app_id else None
    except Exception:
        return None


def _launch(target: str) -> None:
    if target.startswith(("http://", "https://")):
        webbrowser.open(target)
        return
    if target == "__BROWSER__":
        webbrowser.open("https://www.google.com")
        return
    if target.startswith(("ms-settings:", "obsidian:", "shell:")):
        os.startfile(target)  # type: ignore[attr-defined]
        return
    if target.lower().endswith(".lnk") and os.path.exists(target):
        os.startfile(target)  # type: ignore[attr-defined]
        return
    exe = target if os.path.exists(target) else None
    if exe is None:
        import shutil

        exe = shutil.which(target) or shutil.which(target + ".exe")
    if exe:
        subprocess.Popen([exe], cwd=str(HOME), close_fds=True)
        return
    os.startfile(target)  # type: ignore[attr-defined]


def register(registry: ToolRegistry) -> None:
    @registry.tool(
        description=(
            "Abre um aplicativo instalado no Windows pelo nome (ex.: 'notepad', 'calculadora', "
            "'chrome', 'spotify', 'vscode', 'configurações', 'obsidian', 'whatsapp', "
            "'gerenciador de tarefas'). Use nomes simples; se não achar, tente o nome como aparece "
            "no menu Iniciar."
        ),
        parameters={
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Nome do aplicativo a abrir."},
            },
            "required": ["name"],
        },
    )
    def open_app(name: str, **_) -> dict:
        raw = str(name or "").strip()
        if not raw:
            return {"status": "error", "error": "informe o nome do aplicativo"}
        key = normalize(raw)
        key = key.replace("-", " ").replace("_", " ").strip()
        key = " ".join(key.split())

        target = _ALIASES.get(key)
        if target:
            try:
                _launch(target)
                return {"status": "ok", "summary": f"Abrindo {raw}", "opened": raw, "via": "alias"}
            except Exception as exc:
                return {"status": "error", "error": f"falha ao abrir {raw}: {exc}"}

        # 1) atalhos do menu Iniciar
        shortcut = _find_shortcut(key)
        if shortcut is not None:
            try:
                os.startfile(str(shortcut))  # type: ignore[attr-defined]
                return {"status": "ok", "summary": f"Abrindo {shortcut.stem}", "opened": shortcut.stem, "via": "atalho"}
            except Exception:
                pass

        # 2) App Paths no registro
        app_path = _find_app_path(raw)
        if app_path:
            try:
                _launch(app_path)
                return {"status": "ok", "summary": f"Abrindo {raw}", "opened": raw, "via": "registro"}
            except Exception:
                pass

        # 3) PATH / executável direto
        import shutil

        exe = shutil.which(raw) or shutil.which(raw + ".exe")
        if exe:
            try:
                _launch(exe)
                return {"status": "ok", "summary": f"Abrindo {raw}", "opened": raw, "via": "PATH"}
            except Exception as exc:
                return {"status": "error", "error": f"falha ao abrir {raw}: {exc}"}

        # 4) apps da Microsoft Store / menu Iniciar via Get-StartApps
        app_id = _find_start_app(key)
        if app_id:
            try:
                subprocess.Popen(["explorer.exe", f"shell:AppsFolder\\{app_id}"], close_fds=True)
                return {"status": "ok", "summary": f"Abrindo {raw}", "opened": raw, "via": "AppsFolder"}
            except Exception:
                pass

        return {
            "status": "not_found",
            "error": f"não encontrei o aplicativo '{raw}'. Tente listar os apps instalados e usar o nome exato.",
        }

    @registry.tool(
        description=(
            "Abre uma URL no navegador padrão. Sempre inclua o protocolo (https://...). "
            "Para pesquisar algo na web, monte a URL de busca do Google, ex.: "
            "https://www.google.com/search?q=termo+de+busca."
        ),
        parameters={
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "Endereço completo, ex.: https://www.google.com"},
            },
            "required": ["url"],
        },
    )
    def open_url(url: str, **_) -> dict:
        target = str(url or "").strip()
        if not target:
            return {"status": "error", "error": "URL vazia"}
        if not target.startswith(("http://", "https://", "mailto:", "ms-settings:", "obsidian:")):
            target = "https://" + target
        webbrowser.open(target)
        return {"status": "ok", "summary": f"Abrindo site: {target}", "url": target}

    @registry.tool(
        description=(
            "Abre uma pasta ou arquivo no Windows com o programa padrão (Explorer, visualizador etc.). "
            "Aceita caminhos com ~ ou variáveis de ambiente."
        ),
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Caminho de pasta ou arquivo."},
            },
            "required": ["path"],
        },
    )
    def open_path(path: str, **_) -> dict:
        target = Path(os.path.expandvars(str(path or "").strip())).expanduser()
        if not str(path).strip():
            return {"status": "error", "error": "caminho vazio"}
        if not target.exists():
            return {"status": "not_found", "error": f"caminho não encontrado: {target}"}
        os.startfile(str(target))  # type: ignore[attr-defined]
        return {"status": "ok", "summary": f"Abrindo {target.name}", "path": str(target)}

    @registry.tool(
        description=(
            "Lista os títulos das janelas abertas no momento. Opcionalmente filtra por parte do título. "
            "Útil para descobrir o que está aberto antes de focar/fechar uma janela."
        ),
        parameters={
            "type": "object",
            "properties": {
                "filter": {"type": "string", "description": "Texto para filtrar títulos (opcional)."},
            },
            "required": [],
        },
    )
    def list_windows(filter: str | None = None, **_) -> dict:
        try:
            import pygetwindow as gw

            titles = []
            seen = set()
            for title in gw.getAllTitles():
                clean = " ".join(str(title).split())
                if not clean or clean in seen:
                    continue
                if filter and normalize(filter) not in normalize(clean):
                    continue
                seen.add(clean)
                titles.append(clean)
            return {"status": "ok", "count": len(titles), "windows": titles[:40]}
        except Exception as exc:
            return {"status": "error", "error": f"não consegui listar janelas: {exc}"}

    @registry.tool(
        description="Traz para frente (foca) a janela cujo título contém o texto informado.",
        parameters={
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "Parte do título da janela, ex.: 'Bloco de Notas'."},
            },
            "required": ["title"],
        },
    )
    def focus_window(title: str, **_) -> dict:
        try:
            import pygetwindow as gw

            matches = [w for w in gw.getWindowsWithTitle(title) if w.title.strip()]
            if not matches:
                return {"status": "not_found", "error": f"nenhuma janela com título contendo '{title}'"}
            win = matches[0]
            try:
                if win.isMinimized:
                    win.restore()
            except Exception:
                pass
            try:
                win.activate()
            except Exception:
                # alguns apps bloqueiam SetForegroundWindow; minimizar/restaurar costuma funcionar
                try:
                    win.minimize()
                    win.restore()
                except Exception:
                    pass
            return {"status": "ok", "summary": f"Janela em foco: {win.title}", "window": win.title}
        except Exception as exc:
            return {"status": "error", "error": f"falha ao focar janela: {exc}"}

    @registry.tool(
        description=(
            "Fecha a janela cujo título contém o texto informado (equivale a clicar no X; programas "
            "podem pedir para salvar). Ação de risco: só será executada após confirmação com confirmed=true."
        ),
        parameters={
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "Parte do título da janela a fechar."},
            },
            "required": ["title"],
        },
        risk="confirm",
    )
    def close_window(title: str, **_) -> dict:
        try:
            import pygetwindow as gw

            matches = [w for w in gw.getWindowsWithTitle(title) if w.title.strip()]
            if not matches:
                return {"status": "not_found", "error": f"nenhuma janela com título contendo '{title}'"}
            closed = []
            for win in matches:
                try:
                    win.close()
                    closed.append(win.title)
                except Exception:
                    pass
            if not closed:
                return {"status": "error", "error": "não consegui fechar a janela"}
            return {"status": "ok", "summary": f"Janela fechada: {closed[0]}", "closed": closed}
        except Exception as exc:
            return {"status": "error", "error": f"falha ao fechar janela: {exc}"}

    @registry.tool(
        description=(
            "Lista os processos em execução, opcionalmente filtrando por nome, ordenados por uso de "
            "memória. Útil para descobrir o nome exato antes de encerrar um programa."
        ),
        parameters={
            "type": "object",
            "properties": {
                "filter": {"type": "string", "description": "Parte do nome do processo (opcional)."},
                "top_n": {"type": "integer", "description": "Quantidade máxima de resultados (padrão 15)."},
            },
            "required": [],
        },
    )
    def list_processes(filter: str | None = None, top_n: int = 15, **_) -> dict:
        rows = []
        for proc in psutil.process_iter(["pid", "name", "memory_info"]):
            try:
                info = proc.info
                name = info.get("name") or ""
                if filter and normalize(filter) not in normalize(name):
                    continue
                mem_mb = round((info["memory_info"].rss if info.get("memory_info") else 0) / 1e6, 1)
                rows.append({"pid": info["pid"], "name": name, "memory_mb": mem_mb})
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
        rows.sort(key=lambda r: -r["memory_mb"])
        return {"status": "ok", "count": len(rows), "processes": rows[: max(1, min(int(top_n or 15), 60))]}

    _PROTECTED = {
        "system",
        "system idle process",
        "registry",
        "memory compression",
        "csrss.exe",
        "wininit.exe",
        "winlogon.exe",
        "services.exe",
        "lsass.exe",
        "smss.exe",
        "svchost.exe",
        "dwm.exe",
        "explorer.exe",
        "fontdrvhost.exe",
        "sihost.exe",
        "ctfmon.exe",
        "taskhostw.exe",
        "startmenuexperiencehost.exe",
        "searchhost.exe",
    }

    @registry.tool(
        description=(
            "Encerra um processo pelo nome (ex.: 'notepad') ou pelo PID numérico. Ação de risco: "
            "só será executada após confirmação com confirmed=true. Processos vitais do Windows são protegidos."
        ),
        parameters={
            "type": "object",
            "properties": {
                "name_or_pid": {"type": "string", "description": "Nome do processo (ex.: 'notepad') ou PID (ex.: '1234')."},
            },
            "required": ["name_or_pid"],
        },
        risk="confirm",
    )
    def kill_process(name_or_pid: str, **_) -> dict:
        raw = str(name_or_pid or "").strip()
        own = {os.getpid()}
        try:
            own |= {c.pid for c in psutil.Process(os.getpid()).children(recursive=True)}
        except Exception:
            pass
        victims: list[psutil.Process] = []
        if raw.isdigit():
            try:
                proc = psutil.Process(int(raw))
                victims.append(proc)
            except psutil.NoSuchProcess:
                return {"status": "not_found", "error": f"nenhum processo com PID {raw}"}
        else:
            target = normalize(raw).removesuffix(".exe")
            for proc in psutil.process_iter(["pid", "name"]):
                try:
                    pname = normalize(proc.info.get("name") or "").removesuffix(".exe")
                    if pname == target:
                        victims.append(proc)
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    continue
            if not victims:
                return {"status": "not_found", "error": f"nenhum processo chamado '{raw}' em execução"}
        killed = []
        for proc in victims:
            try:
                pname = (proc.name() or "").lower()
                if proc.pid in own:
                    return {"status": "error", "error": "recuso encerrar o próprio Jarvis"}
                if pname in _PROTECTED:
                    return {"status": "error", "error": f"'{pname}' é um processo vital do Windows e não será encerrado"}
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except psutil.TimeoutExpired:
                    proc.kill()
                killed.append(f"{pname} (PID {proc.pid})")
            except (psutil.NoSuchProcess, psutil.AccessDenied) as exc:
                return {"status": "error", "error": f"não consegui encerrar {raw}: {exc}"}
        return {"status": "ok", "summary": "Encerrado: " + ", ".join(killed), "killed": killed}

    @registry.tool(
        description=(
            "Lista aplicativos instalados/registrados no menu Iniciar, opcionalmente filtrando por nome. "
            "Use quando não souber o nome exato de um app para abrir."
        ),
        parameters={
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Parte do nome do aplicativo (opcional)."},
                "limit": {"type": "integer", "description": "Máximo de resultados (padrão 30)."},
            },
            "required": [],
        },
    )
    def list_installed_apps(query: str | None = None, limit: int = 30, **_) -> dict:
        names = set()
        for lnk in _start_menu_shortcuts():
            stem = lnk.stem.strip()
            if not stem or stem.lower().startswith(("desinstalar", "uninstall")):
                continue
            if query and normalize(query) not in normalize(stem):
                continue
            names.add(stem)
        ordered = sorted(names, key=lambda s: normalize(s))
        cap = max(1, min(int(limit or 30), 80))
        return {"status": "ok", "count": len(ordered), "apps": ordered[:cap], "truncated": len(ordered) > cap}
