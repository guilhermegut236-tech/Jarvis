"""Ferramentas de sistema: status, volume, mídia, energia."""
from __future__ import annotations

import ctypes
import platform
import subprocess
import time
from datetime import datetime

import psutil

from ..memory.vault import WEEKDAYS
from .registry import ToolRegistry

_START_TIME = time.time()


# ------------------------------------------------------------------ volume
def _volume_interface():
    """Retorna a interface IAudioEndpointVolume do renderer padrão (pycaw)."""
    import comtypes
    from comtypes import CLSCTX_ALL
    from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume

    try:
        comtypes.CoInitialize()
    except Exception:
        pass
    device = AudioUtilities.GetSpeakers()
    # pycaw >= 2026: o dispositivo já expõe EndpointVolume; versões antigas usam Activate.
    endpoint = getattr(device, "EndpointVolume", None)
    if endpoint is not None:
        return endpoint
    interface = device.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
    return interface.QueryInterface(IAudioEndpointVolume)


def _media_key(key: str) -> str:
    import pyautogui

    pyautogui.press(key)
    return key


def register(registry: ToolRegistry) -> None:
    @registry.tool(
        description=(
            "Retorna o status atual do computador: data/hora local, uso de CPU e memória RAM, "
            "espaço em disco, bateria, tempo ligado e janela em primeiro plano. Use antes de "
            "responder perguntas sobre o estado do PC."
        ),
        parameters={"type": "object", "properties": {}, "required": []},
    )
    def get_system_status(**_) -> dict:
        now = datetime.now()
        cpu = psutil.cpu_percent(interval=0.25)
        mem = psutil.virtual_memory()
        disks = []
        for part in psutil.disk_partitions(all=False):
            if "cdrom" in part.opts or not part.fstype:
                continue
            try:
                usage = psutil.disk_usage(part.mountpoint)
                disks.append(
                    {
                        "drive": part.mountpoint,
                        "total_gb": round(usage.total / 1e9, 1),
                        "free_gb": round(usage.free / 1e9, 1),
                        "used_percent": usage.percent,
                    }
                )
            except (PermissionError, OSError):
                continue
        battery = None
        try:
            bat = psutil.sensors_battery()
            if bat is not None:
                battery = {
                    "percent": round(bat.percent, 0),
                    "plugged": bool(bat.power_plugged),
                }
        except Exception:
            pass
        foreground = ""
        try:
            import pygetwindow as gw

            win = gw.getActiveWindow()
            foreground = win.title if win is not None else ""
        except Exception:
            pass
        return {
            "status": "ok",
            "datetime": f"{WEEKDAYS[now.weekday()]}, {now.strftime('%d/%m/%Y %H:%M:%S')}",
            "timezone": time.tzname[0] if time.tzname else "",
            "os": f"{platform.system()} {platform.release()} ({platform.version()})",
            "computer_name": platform.node(),
            "cpu_percent": cpu,
            "cpu_cores": psutil.cpu_count(logical=True),
            "memory_total_gb": round(mem.total / 1e9, 1),
            "memory_used_percent": mem.percent,
            "memory_available_gb": round(mem.available / 1e9, 1),
            "disks": disks,
            "battery": battery,
            "uptime_hours": round((time.time() - _START_TIME) / 3600, 1),
            "foreground_window": foreground,
        }

    @registry.tool(
        description=(
            "Consulta ou altera o volume do som do Windows. Passe 'level' (0 a 100) para definir "
            "um valor exato, ou 'delta' (ex.: -10 ou +10) para aumentar/diminuir, ou 'mute' "
            "(true/false) para silenciar/reativar."
        ),
        parameters={
            "type": "object",
            "properties": {
                "level": {"type": "integer", "description": "Volume absoluto de 0 a 100."},
                "delta": {"type": "integer", "description": "Variação em pontos percentuais, ex.: 10 ou -10."},
                "mute": {"type": "boolean", "description": "true silencia, false reativa o som."},
            },
            "required": [],
        },
    )
    def set_volume(level: int | None = None, delta: int | None = None, mute: bool | None = None, **_) -> dict:
        try:
            vol = _volume_interface()
            current = round(vol.GetMasterVolumeLevelScalar() * 100)
            if level is not None:
                target = max(0, min(100, int(level)))
                vol.SetMasterVolumeLevelScalar(target / 100.0, None)
                current = target
            elif delta is not None:
                target = max(0, min(100, current + int(delta)))
                vol.SetMasterVolumeLevelScalar(target / 100.0, None)
                current = target
            if mute is not None:
                vol.SetMute(1 if mute else 0, None)
            muted = bool(vol.GetMute())
            return {
                "status": "ok",
                "summary": f"Volume em {current}%{' (mudo)' if muted else ''}",
                "volume_percent": current,
                "muted": muted,
            }
        except Exception as exc:
            # reserva: teclas de volume via pyautogui
            try:
                import pyautogui

                steps = 0
                if mute is not None:
                    pyautogui.press("volumemute")
                    steps += 1
                if level is not None or delta is not None:
                    for _ in range(10):
                        pyautogui.press("volumedown")
                    target = level if level is not None else 0
                    n = max(0, min(50, int(target) // 2)) if delta is None else max(0, min(20, abs(int(delta)) // 2))
                    for _ in range(n):
                        pyautogui.press("volumeup" if (delta or 1) > 0 or level is not None else "volumedown")
                    steps += n
                if steps:
                    return {"status": "ok", "summary": "Volume ajustado pelas teclas de mídia.", "fallback": str(exc)}
            except Exception:
                pass
            return {"status": "error", "error": f"não consegui controlar o volume: {exc}"}

    @registry.tool(
        description=(
            "Controla a reprodução de mídia do sistema (play/pause, próxima, anterior, parar). "
            "Funciona com Spotify, YouTube, navegador, player padrão etc."
        ),
        parameters={
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["play_pause", "next", "previous", "stop", "mute"],
                    "description": "Ação de mídia a executar.",
                }
            },
            "required": ["action"],
        },
    )
    def media_control(action: str, **_) -> dict:
        keymap = {
            "play_pause": "playpause",
            "next": "nexttrack",
            "previous": "prevtrack",
            "stop": "stop",
            "mute": "volumemute",
        }
        key = keymap.get(str(action).lower())
        if not key:
            return {"status": "error", "error": f"ação inválida: {action}"}
        _media_key(key)
        return {"status": "ok", "summary": f"Mídia: {action}", "action": action}

    @registry.tool(
        description="Bloqueia a tela do computador imediatamente (o Windows vai para a tela de login).",
        parameters={"type": "object", "properties": {}, "required": []},
    )
    def lock_screen(**_) -> dict:
        ctypes.windll.user32.LockWorkStation()
        return {"status": "ok", "summary": "Tela bloqueada"}

    @registry.tool(
        description=(
            "Coloca o computador em suspensão (dormir). Ação de risco: só será executada após "
            "o usuário confirmar chamando de novo com confirmed=true."
        ),
        parameters={"type": "object", "properties": {}, "required": []},
        risk="confirm",
    )
    def sleep_pc(**_) -> dict:
        ctypes.windll.powrprof.SetSuspendState(0, 1, 0)
        return {"status": "ok", "summary": "Computador entrando em suspensão"}

    @registry.tool(
        description=(
            "Desliga ou reinicia o computador após 'delay_seconds' segundos (padrão 20). "
            "Ação de risco: só será executada após o usuário confirmar chamando de novo com confirmed=true."
        ),
        parameters={
            "type": "object",
            "properties": {
                "delay_seconds": {"type": "integer", "description": "Segundos até desligar (padrão 20)."},
                "restart": {"type": "boolean", "description": "true para reiniciar em vez de desligar."},
            },
            "required": [],
        },
        risk="confirm",
    )
    def shutdown_pc(delay_seconds: int = 20, restart: bool = False, **_) -> dict:
        delay = max(0, int(delay_seconds))
        args = ["shutdown", "/r" if restart else "/s", "/t", str(delay)]
        subprocess.run(args, capture_output=True, text=True, check=False)
        return {
            "status": "ok",
            "summary": ("Reiniciando" if restart else "Desligando") + f" em {delay}s",
            "delay_seconds": delay,
            "restart": bool(restart),
        }

    @registry.tool(
        description="Cancela um desligamento ou reinício agendado (que ainda não aconteceu).",
        parameters={"type": "object", "properties": {}, "required": []},
    )
    def cancel_shutdown(**_) -> dict:
        result = subprocess.run(["shutdown", "/a"], capture_output=True, text=True, check=False)
        ok = result.returncode == 0
        return {
            "status": "ok" if ok else "error",
            "summary": "Desligamento cancelado" if ok else "Não havia desligamento agendado.",
            "error": None if ok else (result.stderr or "").strip(),
        }
