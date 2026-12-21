"""Interface de linha de comando do Jarvis.

Comandos:
    jarvis              inicia a HUD flutuante (voz contínua + atalhos + bandeja)
    jarvis hud          idem
    jarvis doctor       diagnóstico completo (ambiente, áudio, cofre, chaves, voz e modelos)
    jarvis setup        cria .env, cofre Obsidian e atalho na área de trabalho
    jarvis key "CHAVE"  salva a GEMINI_API_KEY no .env (sem editar arquivo à mão)
    jarvis voice-ref X  define a voz clonada a partir de um áudio (ex.: --name fenrir)
    jarvis voice        testa a voz clonada local e reproduz uma frase no alto-falante
    jarvis chat         conversa por texto no terminal (com ferramentas)
    jarvis ask "..."    pergunta única (Gemini texto ou Ollama local)
    jarvis audio        lista ou troca o microfone e a saída de áudio
    jarvis vault        mostra/cria o cofre e a nota diária
    jarvis autostart    on | off | status  (iniciar com o Windows)
"""
from __future__ import annotations

import argparse
import asyncio
import importlib
import importlib.metadata as md
import logging
import os
import platform
import shutil
import subprocess
import sys
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path

from . import __version__
from .config import CONFIG_FILE, ENV_FILE, PROJECT_ROOT, ensure_dirs, load_config, set_env_value, set_toml_value

_DEPENDENCIES = [
    ("google.genai", "google-genai"),
    ("sounddevice", "sounddevice"),
    ("numpy", "numpy"),
    ("PySide6", "PySide6"),
    ("pynput", "pynput"),
    ("pyautogui", "pyautogui"),
    ("pyperclip", "pyperclip"),
    ("psutil", "psutil"),
    ("mss", "mss"),
    ("PIL", "Pillow"),
    ("pycaw", "pycaw"),
    ("comtypes", "comtypes"),
    ("dotenv", "python-dotenv"),
    ("httpx", "httpx"),
    ("send2trash", "Send2Trash"),
    ("webrtcvad", "webrtcvad-wheels"),
]


# ====================================================================== voz (probe)
def _sapi_test_wav(text: str, timeout: float = 25.0) -> bytes:
    """Gera um WAV curto com a voz do Windows (SAPI) para validar a transcrição."""
    import base64
    import subprocess

    quoted = "'" + text.replace("'", "''") + "'"
    script = (
        "Add-Type -AssemblyName System.Speech\n"
        "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer\n"
        "$ms = New-Object System.IO.MemoryStream\n"
        "$s.SetOutputToWaveStream($ms)\n"
        f"$s.Speak({quoted})\n"
        "$s.Dispose()\n"
        "[Convert]::ToBase64String($ms.ToArray())\n"
    )
    encoded = base64.b64encode(script.encode("utf-16le")).decode("ascii")
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
            capture_output=True,
            timeout=timeout,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except Exception:
        return b""
    lines = [ln.strip() for ln in proc.stdout.decode("ascii", "ignore").splitlines() if ln.strip()]
    if not lines:
        return b""
    try:
        data = base64.b64decode(lines[-1])
    except Exception:
        return b""
    return data if data[:4] == b"RIFF" else b""


async def _probe_stt(cfg, timeout: float = 45.0) -> dict:
    from .voice.stt import GeminiSTT

    stt = GeminiSTT(
        cfg.brain.api_key,
        model=cfg.voice.stt_model,
        fallbacks=list(cfg.voice.stt_fallbacks or []),
        timeout=timeout,
    )
    started = time.perf_counter()
    wav = await asyncio.to_thread(_sapi_test_wav, "Teste de transcrição do Jarvis.")
    if wav:
        text = await stt.transcribe(wav)
        return {
            "ok": bool(text),
            "model": stt._active_model,
            "text": text,
            "latency_ms": int((time.perf_counter() - started) * 1000),
        }
    # sem SAPI: valida só a conexão com ~0,6 s de silêncio
    import io
    import wave

    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"\x00\x00" * 9600)
    await stt.transcribe(buf.getvalue())
    return {
        "ok": True,
        "model": stt._active_model,
        "text": "",
        "latency_ms": int((time.perf_counter() - started) * 1000),
    }


async def _probe_tts(cfg, text: str = "Olá, senhor. Teste de voz do Jarvis.", timeout: float = 90.0) -> dict:
    from .voice.tts import build_tts_engine

    notices: list[str] = []
    engine = build_tts_engine(cfg, notify=notices.append)
    if not engine.available:
        return {
            "ok": False,
            "error": "voz clonada local não instalada (rode scripts/setup_local_voice.py)",
            "notices": notices,
        }
    started = time.perf_counter()
    try:
        try:
            audio = await asyncio.wait_for(engine.synthesize(text), timeout=timeout)
        except Exception as exc:
            return {
                "ok": False,
                "error": f"{type(exc).__name__}: {str(exc)[:240]}",
                "notices": notices,
                "label": engine.label,
            }
        elapsed = int((time.perf_counter() - started) * 1000)
        active = engine.active
        return {
            "ok": bool(audio),
            "label": engine.label,
            "provider": active.name if active is not None else "?",
            "bytes": len(audio),
            "seconds": round(len(audio) / 2 / 24000, 2),
            "latency_ms": elapsed,
            "notices": notices,
        }
    finally:
        # libera a voz clonada local (processo do XTTS) antes de fechar o event loop
        for provider in engine.providers:
            closer = getattr(provider, "close", None)
            if callable(closer):
                try:
                    await closer()
                except Exception:
                    pass


# ====================================================================== utilidades
def _setup_console() -> None:
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def _is_pythonw() -> bool:
    return Path(sys.executable).name.lower() == "pythonw.exe"


def setup_logging(config, *, console: bool = True) -> None:
    ensure_dirs(config)
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    has_file = any(isinstance(h, RotatingFileHandler) for h in root.handlers)
    if not has_file:
        handler = RotatingFileHandler(
            config.log_dir / "jarvis.log", maxBytes=2_000_000, backupCount=2, encoding="utf-8"
        )
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
        root.addHandler(handler)
    if console and sys.stderr is not None:
        has_console = any(
            type(h) is logging.StreamHandler for h in root.handlers
        )
        if not has_console:
            sh = logging.StreamHandler(sys.stderr)
            sh.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
            sh.setLevel(logging.WARNING)
            root.addHandler(sh)
    for noisy in ("websockets", "httpx", "httpcore", "google_genai", "PIL", "asyncio"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


# ====================================================================== hud
def cmd_hud(args) -> int:
    cfg = load_config(reload=True)

    # Modo de teste: HUD com eventos simulados e fechamento automático.
    if getattr(args, "smoke", None) is not None:
        from .ui.hud import run_hud

        return run_hud(cfg, smoke_seconds=float(args.smoke), demo=True, enable_audio=False)

    # Se fomos chamados pelo console (jarvis.exe / python), reinicia sem janela de console.
    if not _is_pythonw() and os.environ.get("JARVIS_NO_RELAUNCH") != "1":
        pythonw = Path(sys.executable).with_name("pythonw.exe")
        if pythonw.exists():
            flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            env = dict(os.environ)
            env["JARVIS_NO_RELAUNCH"] = "1"
            try:
                subprocess.Popen(
                    [str(pythonw), "-m", "jarvis", "hud"],
                    cwd=str(PROJECT_ROOT),
                    env=env,
                    creationflags=flags,
                    close_fds=True,
                )
                print("Jarvis iniciado — a HUD está no canto da tela e na bandeja do sistema.")
                print("Atalhos: Ctrl+Alt+H mostra/oculta · Ctrl+Espaço pausa/retoma · Ctrl+Alt+J interrompe · Ctrl+Alt+T digita")
                return 0
            except Exception as exc:
                print(f"(não consegui iniciar sem janela de console: {exc}; continuando aqui)")

    setup_logging(cfg, console=False)
    logging.getLogger("jarvis").info("iniciando HUD (versão %s)", __version__)
    from .ui.hud import run_hud

    return run_hud(cfg, enable_audio=True)


# ====================================================================== doctor
def cmd_doctor(args) -> int:
    cfg = load_config(reload=True)
    fails = 0
    warns = 0

    marks = {"OK": "[ OK ]", "AVISO": "[AVISO]", "FALHA": "[FALHA]", "INFO": "[ INFO]"}

    def line(tag: str, title: str, detail: str = "") -> None:
        nonlocal fails, warns
        if tag == "FALHA":
            fails += 1
        elif tag == "AVISO":
            warns += 1
        suffix = f" — {detail}" if detail else ""
        print(f"{marks[tag]} {title}{suffix}")

    def section(name: str) -> None:
        print(f"\n{name}\n" + "-" * len(name))

    print(f"Jarvis {__version__} — diagnóstico do ambiente")
    print("=" * 60)

    # ---- sistema -------------------------------------------------------------
    section("Sistema")
    line("OK", "Python", f"{platform.python_version()} ({sys.executable})")
    line("OK", "Windows", f"{platform.system()} {platform.release()} (build {platform.version()})")
    line("INFO", "Projeto", str(PROJECT_ROOT))
    mode = (cfg.brain.mode or "live").strip().lower()
    if mode == "pipeline":
        line(
            "INFO",
            "Modo",
            f"pipeline · voz: voz clonada local (XTTS-v2 em CPU) · transcrição: {cfg.voice.stt_model}",
        )
    else:
        line("INFO", "Modo", f"{mode} · modelo Live: {cfg.brain.live_model} · voz: {cfg.voice.voice}")

    # ---- dependências --------------------------------------------------------
    section("Dependências")
    missing: list[str] = []
    versions: list[str] = []
    for module, dist in _DEPENDENCIES:
        try:
            importlib.import_module(module)
            try:
                versions.append(f"{dist} {md.version(dist)}")
            except Exception:
                versions.append(dist)
        except Exception as exc:
            missing.append(f"{dist} ({type(exc).__name__}: {exc})")
    if missing:
        line("FALHA", "Pacotes", f"{len(missing)} ausente(s): " + ", ".join(missing))
        print("        corrija com:  .venv\\Scripts\\python -m pip install -r requirements.txt")
    else:
        line("OK", "Pacotes", f"{len(_DEPENDENCIES)} instalados ({', '.join(versions[:4])}, …)")

    # ---- cofre Obsidian ------------------------------------------------------
    section("Memória (cofre Obsidian)")
    vault_dir = cfg.vault_dir
    vault = None
    if not (vault_dir / "Home.md").exists():
        if getattr(args, "fix", False):
            from .memory.vault import ObsidianVault

            vault = ObsidianVault(vault_dir)
            vault.ensure_structure(cfg.assistant.user_name)
            line("OK", "Cofre", f"criado agora em {vault_dir}")
        else:
            line("AVISO", "Cofre", f"não encontrado em {vault_dir} — rode `jarvis setup` (ou `jarvis doctor --fix`)")
    else:
        try:
            from .memory.vault import ObsidianVault

            vault = ObsidianVault(vault_dir)
            probe = vault_dir / ".jarvis_write_test"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
            notes = sum(1 for _ in vault._iter_markdown())
            daily = "criada" if vault.daily_path().exists() else "será criada ao primeiro uso"
            line("OK", "Cofre", f"{vault_dir}")
            line("OK", "Conteúdo", f"{notes} notas · nota diária de hoje: {daily}")

            def _mem_items() -> int:
                text = vault.read_memory()
                return sum(1 for ln in text.splitlines() if ln.startswith("- "))

            line("INFO", "Memória de longo prazo", f"{_mem_items()} fato(s) salvo(s)")
        except Exception as exc:
            line("FALHA", "Cofre", f"{vault_dir}: {exc}")

    try:
        from .obsidian import find_obsidian_exe, is_registered

        obsidian_exe = find_obsidian_exe()
        if obsidian_exe is not None:
            line("OK", "Obsidian", f"instalado ({obsidian_exe})")
        else:
            line("AVISO", "Obsidian", "não encontrado — instale com: winget install Obsidian.Obsidian")
        if is_registered(vault_dir):
            line("OK", "Cofre no Obsidian", "registrado no aplicativo")
        else:
            line("INFO", "Cofre no Obsidian", "ainda não registrado — rode `jarvis setup`")
    except Exception as exc:
        line("AVISO", "Obsidian", f"não consegui verificar: {exc}")

    # ---- chave e modelos -----------------------------------------------------
    section("Gemini (voz, transcrição e texto)")
    if not ENV_FILE.exists():
        line("AVISO", "Arquivo .env", "não existe — rode `jarvis setup`")
    else:
        line("OK", "Arquivo .env", str(ENV_FILE))
    key = cfg.brain.api_key
    if not key:
        line(
            "AVISO",
            "GEMINI_API_KEY",
            "ausente — crie uma chave grátis em https://aistudio.google.com/apikey e cole no .env",
        )
    else:
        masked = f"{key[:4]}…{key[-4:]}" if len(key) > 12 else "…"
        line("OK", "GEMINI_API_KEY", f"presente ({masked}, {len(key)} caracteres)")
        if mode != "pipeline":
            from .engine.live import test_live_connection

            result = asyncio.run(test_live_connection(key, cfg.brain.live_model))
            if result.get("ok"):
                line("OK", f"Gemini Live ({cfg.brain.live_model})", f"conexão aberta em {result.get('latency_ms', '?')} ms")
            else:
                detail = result.get("error", "falhou")
                if result.get("detail"):
                    detail += f" ({str(result['detail'])[:140]})"
                line("FALHA", f"Gemini Live ({cfg.brain.live_model})", detail)
        else:
            line("INFO", "Gemini Live", 'não usado no modo "pipeline" (a voz vem do TTS)')

        # modelo de texto (chamada mínima, com fallback automático)
        try:
            from .engine.text import probe_text_model

            result = asyncio.run(probe_text_model(cfg, timeout=20.0))
        except Exception as exc:
            result = {"ok": False, "error": f"{type(exc).__name__}: {str(exc)[:160]}"}
        if result.get("ok"):
            detail = f"respondeu em {result['latency_ms']} ms"
            if result.get("fallback"):
                detail += f" — reserva (principal {result['primary']} indisponível agora)"
            line("OK", f"Modelo de texto ({result['model']})", detail)
        else:
            line("AVISO", f"Modelo de texto ({cfg.brain.text_model})", f"não validado: {result.get('error')}")

    # ---- voz realista (modo pipeline) -----------------------------------------
    if mode == "pipeline":
        section("Voz clonada local (modo pipeline)")
        from .voice.local_tts import LocalCloneTTS

        local_probe = LocalCloneTTS(
            cfg.voice.local_voice_python,
            cfg.voice.local_voice_script,
            cfg.voice.local_voice_reference,
        )
        if local_probe.installed:
            line("OK", "Voz clonada local", f"XTTS-v2 instalada ({local_probe.python}) · ref. {local_probe.reference.name}")
        else:
            line(
                "AVISO",
                "Voz clonada local",
                f"não instalada (python={local_probe.python}, script={local_probe.script}, ref={local_probe.reference})",
            )
            print("        rode:  .venv\\Scripts\\python scripts\\setup_local_voice.py")

        if local_probe.installed:
            try:
                probe_timeout = cfg.voice.local_voice_startup_timeout + 60.0
                result = asyncio.run(_probe_tts(cfg, timeout=probe_timeout))
            except Exception as exc:
                result = {"ok": False, "error": f"{type(exc).__name__}: {str(exc)[:160]}"}
            for note in result.get("notices", []):
                line("INFO", "Aviso da voz", str(note)[:160])
            if result.get("ok"):
                line(
                    "OK",
                    "Síntese de voz",
                    f"{result.get('label')} — {result.get('seconds')}s de áudio em {result.get('latency_ms')} ms",
                )
            else:
                line("FALHA", "Síntese de voz", str(result.get("error") or "falhou")[:240])
        else:
            line("AVISO", "Síntese de voz", "não testada (voz clonada local não instalada)")

        if key:
            try:
                result = asyncio.run(_probe_stt(cfg))
            except Exception as exc:
                result = {"ok": False, "error": f"{type(exc).__name__}: {str(exc)[:160]}"}
            if result.get("ok"):
                detail = f"em {result.get('latency_ms')} ms"
                if result.get("text"):
                    detail += f" — ouviu: “{str(result['text'])[:80]}”"
                line("OK", f"Transcrição ({result.get('model')})", detail)
            else:
                line("AVISO", "Transcrição (STT)", f"não validada: {result.get('error') or 'texto vazio'}")
        else:
            line("AVISO", "Transcrição (STT)", "precisa da GEMINI_API_KEY no .env")

    # ---- áudio ---------------------------------------------------------------
    section("Áudio (voz)")
    try:
        import sounddevice as sd

        devices = sd.query_devices()
        din, dout = sd.default.device
        in_name = devices[din]["name"] if din is not None and 0 <= int(din) < len(devices) else "?"
        out_name = devices[dout]["name"] if dout is not None and 0 <= int(dout) < len(devices) else "?"
        line("OK", "Dispositivos padrão", f"microfone: {in_name} · alto-falante: {out_name}")
        line(
            "INFO",
            "Escolhidos no config",
            f"microfone: {cfg.voice.input_device or 'padrão do Windows'} · "
            f"saída: {cfg.voice.output_device or 'padrão do Windows'}",
        )
        try:
            stream = sd.RawInputStream(samplerate=16000, channels=1, dtype="int16", blocksize=1600)
            stream.start()
            stream.stop()
            stream.close()
            line("OK", "Microfone (16 kHz)", "captura funcionando")
        except Exception as exc:
            line("FALHA", "Microfone (16 kHz)", str(exc)[:160])
        try:
            stream = sd.RawOutputStream(samplerate=24000, channels=1, dtype="int16", blocksize=1200)
            stream.start()
            stream.write(b"\x00\x00" * 1200)
            stream.stop()
            stream.close()
            line("OK", "Alto-falante (24 kHz)", "reprodução funcionando")
        except Exception as exc:
            line("FALHA", "Alto-falante (24 kHz)", str(exc)[:160])
        mode = cfg.voice.barge_in_mode
        hint = "interrompa falando (use fone de ouvido)" if mode == "headset" else "microfone pausa enquanto o Jarvis fala"
        line("INFO", "Modo de escuta", f"{mode} — {hint}")
    except Exception as exc:
        line("FALHA", "Áudio", f"{type(exc).__name__}: {exc}")

    # ---- Ollama (reserva offline) -------------------------------------------
    try:
        import httpx

        resp = httpx.get(cfg.brain.ollama_url.rstrip("/") + "/api/tags", timeout=1.5)
        models = [m.get("name", "?") for m in (resp.json().get("models") or [])]
        line("OK", "Ollama (modo local)", f"ativo em {cfg.brain.ollama_url} · modelos: {', '.join(models) or 'nenhum'}")
    except Exception:
        line("INFO", "Ollama (modo local)", "servidor não está rodando (opcional; só para o modo texto offline)")

    # ---- atalhos ---------------------------------------------------------------
    section("Atalhos e inicialização")
    try:
        from .shortcuts import autostart_link, create_desktop_shortcut  # noqa: F401

        line(
            "INFO",
            "Iniciar com o Windows",
            "ativado" if autostart_link().exists() else "desativado (use `jarvis autostart on`)",
        )
        desktop = Path.home() / "Desktop" / "Jarvis.lnk"
        line("INFO", "Atalho na área de trabalho", "presente" if desktop.exists() else "ausente (use `jarvis setup`)")
    except Exception:
        pass
    line("INFO", "Atalhos globais", f"{cfg.ui.hotkey_toggle_mute} pausar/retomar · {cfg.ui.hotkey_interrupt} interromper · {cfg.ui.hotkey_toggle_hud} HUD · {cfg.ui.hotkey_text_input} digitar")

    # ---- resultado -------------------------------------------------------------
    print("\n" + "=" * 60)
    if fails:
        print(f"Resultado: {fails} falha(s), {warns} aviso(s). Corrija os itens [FALHA] acima.")
    elif warns:
        print(f"Resultado: tudo certo, com {warns} aviso(s) — veja os itens [AVISO] acima.")
    else:
        print("Resultado: tudo pronto! Rode `jarvis` para iniciar.")
    if not key:
        print("\nPróximo passo: coloque a GEMINI_API_KEY no .env (veja .env.example) e rode `jarvis doctor` de novo.")
    print()
    return 1 if fails else 0


# ====================================================================== chave / voz
def _mask_secret(value: str) -> str:
    value = str(value or "")
    return f"{value[:4]}…{value[-4:]}" if len(value) > 12 else "…"


def _save_gemini_key(raw: str, path: str | Path | None = None) -> tuple[bool, str]:
    key = " ".join(str(raw or "").split()).strip().strip("\"'")
    if len(key) < 20 or any(ch.isspace() for ch in key):
        return False, "chave inválida (cole só a GEMINI_API_KEY, ex.: AIza... ou AQ...) — nada foi alterado"
    target = Path(path) if path is not None else ENV_FILE
    set_env_value("GEMINI_API_KEY", key, target)
    os.environ["GEMINI_API_KEY"] = key
    return True, f"GEMINI_API_KEY salva em {target} ({_mask_secret(key)})"


def _prompt_secret(prompt: str) -> str:
    try:
        import getpass

        return getpass.getpass(prompt).strip()
    except Exception:
        try:
            return input(prompt).strip()
        except EOFError:
            return ""


def cmd_key(args) -> int:
    raw = " ".join(getattr(args, "key", None) or []).strip()
    if not raw:
        cfg = load_config(reload=True)
        if cfg.brain.api_key:
            print(f"GEMINI_API_KEY configurada ({_mask_secret(cfg.brain.api_key)}) em {ENV_FILE}")
            print('Para trocar:  jarvis key "SUA_NOVA_CHAVE"')
            return 0
        print("GEMINI_API_KEY ainda não configurada.")
        print("Crie a chave grátis em https://aistudio.google.com/apikey e rode:")
        print('  jarvis key "SUA_CHAVE"')
        return 1
    ok, message = _save_gemini_key(raw)
    print(("[ OK ] " if ok else "[erro] ") + message)
    if ok:
        print("Reinicie o Jarvis (HUD) para passar a usar a nova chave.")
        return 0
    return 1


def _apply_voice_ref(
    audio: str | Path,
    *,
    name: str | None = None,
    trim: float | None = None,
    config_path: str | Path | None = None,
) -> int:
    from .voice.reference import ReferenceError, prepare_reference, sanitize_voice_name

    if name and not sanitize_voice_name(name):
        print(f"[erro] nome de voz inválido: {name!r} (use letras, números, _ ou -)")
        return 1
    if os.environ.get("JARVIS_LOCAL_VOICE_REFERENCE", "").strip():
        print("[aviso] JARVIS_LOCAL_VOICE_REFERENCE está definido no ambiente/.env e tem prioridade sobre o config.")
    try:
        ref = prepare_reference(audio, trim=trim, name=name, log=lambda msg: print(msg, flush=True))
    except ReferenceError as exc:
        print(f"[erro] {exc}")
        return 1
    try:
        rel = ref.relative_to(PROJECT_ROOT).as_posix()
    except ValueError:
        rel = str(ref)
    target = Path(config_path) if config_path is not None else CONFIG_FILE
    old = load_config(reload=True).voice.local_voice_reference
    set_toml_value("voice", "local_voice_reference", rel, target)
    cfg = load_config(reload=True)
    label = sanitize_voice_name(name) if name else ref.stem
    print(f"[ OK ] Voz '{label}' definida em {target}: local_voice_reference = \"{rel}\" (antes: {old})")
    python = Path(cfg.voice.local_voice_python).expanduser()
    if not python.is_absolute():
        python = PROJECT_ROOT / python
    if not python.is_file():
        print(f"[aviso] ambiente da voz (XTTS) não encontrado em {python}")
        print("        instale uma vez com:  .venv\\Scripts\\python scripts\\setup_local_voice.py --audio \"<áudio>\"")
    print("Teste a voz:  .venv\\Scripts\\jarvis voice")
    print("Reinicie o Jarvis (HUD) para carregar a nova voz.")
    return 0


def cmd_voice_ref(args) -> int:
    return _apply_voice_ref(args.audio, name=getattr(args, "name", None), trim=getattr(args, "trim", None))


# ====================================================================== setup
def cmd_setup(args) -> int:
    cfg = load_config(reload=True)
    ensure_dirs(cfg)
    print("Configurando o Jarvis...\n")

    # 1) .env (criado antes de gravar a chave para manter os comentários do modelo)
    if not ENV_FILE.exists():
        example = PROJECT_ROOT / ".env.example"
        ENV_FILE.write_text(
            example.read_text(encoding="utf-8") if example.exists() else "GEMINI_API_KEY=\n",
            encoding="utf-8",
        )
        print("• .env criado a partir de .env.example")
    else:
        print("• .env já existe")

    key_arg = str(getattr(args, "gemini_key", "") or "").strip()
    if key_arg:
        ok, message = _save_gemini_key(key_arg)
        if not ok:
            print(f"[erro] {message}")
            return 1
        print(f"• {message}")
    elif not cfg.brain.api_key and sys.stdin is not None and sys.stdin.isatty():
        print("Cole a GEMINI_API_KEY (crie grátis em https://aistudio.google.com/apikey):")
        pasted = _prompt_secret("GEMINI_API_KEY (Enter para pular): ")
        if pasted:
            ok, message = _save_gemini_key(pasted)
            print(f"• {message}" if ok else f"[erro] {message}")
        else:
            print('• Chave GEMINI_API_KEY: pulada (depois rode: jarvis key "SUA_CHAVE")')
    cfg = load_config(reload=True)
    print("• Chave GEMINI_API_KEY: " + ("configurada" if cfg.brain.api_key else "AINDA VAZIA (falta colar a chave)"))

    # voz clonada (ex.: a voz do Fenrir): --voice <arquivo> ou pergunta interativa
    voice_arg = str(getattr(args, "voice", "") or "").strip()
    voice_name = getattr(args, "voice_name", None)
    interactive_voice = False
    if not voice_arg and sys.stdin is not None and sys.stdin.isatty():
        print("\nVoz clonada (ex.: a voz do Fenrir):")
        print("  Informe um áudio com 6–30 s de fala limpa de um só falante (wav/mp3/m4a/ogg).")
        try:
            voice_arg = input("Arquivo de áudio da voz (Enter para manter a atual): ").strip().strip('"')
        except EOFError:
            voice_arg = ""
        interactive_voice = bool(voice_arg)
    if voice_arg:
        if interactive_voice and not voice_name:
            voice_name = "fenrir"
        elif voice_name:
            voice_name = str(voice_name).strip()
        code = _apply_voice_ref(voice_arg, name=voice_name, trim=getattr(args, "trim", None))
        if code != 0:
            return code
    cfg = load_config(reload=True)
    ref_rel = cfg.voice.local_voice_reference
    ref_path = Path(ref_rel).expanduser()
    if not ref_path.is_absolute():
        ref_path = PROJECT_ROOT / ref_path
    print(f"• Voz clonada: {ref_rel} " + ("(ok)" if ref_path.is_file() else "(ARQUIVO AUSENTE — use: jarvis voice-ref <áudio> --name fenrir)"))

    # 2) cofre
    from .memory.vault import ObsidianVault

    vault = ObsidianVault(cfg.vault_dir)
    created = vault.ensure_structure(cfg.assistant.user_name)
    vault.ensure_daily_note()
    print(f"• Cofre Obsidian: {cfg.vault_dir} " + (f"({len(created)} itens criados)" if created else "(já estava pronto)"))

    # 3) registrar no Obsidian
    try:
        from .obsidian import register_vault

        if register_vault(cfg.vault_dir):
            print("• Obsidian: cofre registrado no aplicativo")
        else:
            print("• Obsidian: não consegui registrar automaticamente (abra a pasta pelo próprio Obsidian)")
    except Exception as exc:
        print(f"• Obsidian: registro automático falhou ({exc})")

    # 4) atalho na área de trabalho
    if not getattr(args, "no_shortcut", False):
        try:
            from .shortcuts import create_desktop_shortcut

            link = create_desktop_shortcut()
            print(f"• Atalho na área de trabalho: {link}" if link else "• Atalho na área de trabalho: não foi possível criar")
        except Exception as exc:
            print(f"• Atalho na área de trabalho: falhou ({exc})")

    print()
    if not cfg.brain.api_key:
        print("Falta só a chave do Gemini (~2 minutos):")
        print("  1. Abra https://aistudio.google.com/apikey e clique em 'Create API key' (plano gratuito)")
        print("  2. Copie a chave (geralmente começa com AIza... ou AQ...) — não compartilhe com ninguém")
        print('  3. Rode:  jarvis key "SUA_CHAVE"   (ou edite o .env com: jarvis setup --open-env)')
        print("  4. Rode:  jarvis doctor    (testa a conexão com o Gemini)")
        print("  5. Rode:  jarvis           (abre a HUD e começa a ouvir)")
    else:
        print("Tudo configurado! Rode `jarvis` para iniciar (ou use o atalho na área de trabalho).")
    if getattr(args, "open_env", False) and ENV_FILE.exists():
        try:
            os.startfile(str(ENV_FILE))  # type: ignore[attr-defined]
        except Exception as exc:
            print(f"(não consegui abrir o .env: {exc})")
    return 0


# ====================================================================== vault
def cmd_vault(args) -> int:
    from .memory.vault import ObsidianVault

    cfg = load_config(reload=True)
    vault = ObsidianVault(cfg.vault_dir)
    created = vault.ensure_structure(cfg.assistant.user_name)
    vault.ensure_daily_note()
    print(f"Cofre: {vault.root}")
    print(f"Notas: {sum(1 for _ in vault._iter_markdown())} · Nota de hoje: {vault.daily_path()}")
    if created:
        print(f"Itens criados agora: {len(created)}")
    if getattr(args, "open", False):
        from .obsidian import open_vault

        print("Abrindo no Obsidian..." if open_vault(cfg.vault_dir) else "Não consegui abrir o Obsidian.")
    if getattr(args, "folder", False):
        try:
            os.startfile(str(vault.root))  # type: ignore[attr-defined]
        except Exception as exc:
            print(f"(não consegui abrir a pasta: {exc})")
    return 0


# ====================================================================== voice (testar/ouvir voz)
def cmd_voice(args) -> int:
    import io
    import wave

    cfg = load_config(reload=True)
    from .voice.tts import build_tts_engine

    notices: list[str] = []
    engine = build_tts_engine(cfg, notify=notices.append)
    if not engine.available:
        print(
            "[erro] Voz clonada local não instalada. "
            "Instale com: .venv\\Scripts\\python scripts\\setup_local_voice.py"
        )
        return 1

    text = " ".join(args.say).strip() if args.say else "Senhor, todos os sistemas estão operacionais."
    if not text:
        print("[erro] texto vazio")
        return 1
    print(f"Voz: {engine.label} · texto: “{text}”")

    async def _synth() -> tuple[bytes, int]:
        started = time.perf_counter()
        try:
            audio = await engine.synthesize(text)
        finally:
            # libera a voz clonada local (processo do XTTS) antes de sair
            for provider in engine.providers:
                closer = getattr(provider, "close", None)
                if callable(closer):
                    try:
                        await closer()
                    except Exception:
                        pass
        return audio, int((time.perf_counter() - started) * 1000)

    try:
        audio, elapsed = asyncio.run(_synth())
    except Exception as exc:
        for note in notices:
            print(f"(aviso) {note}")
        print(f"[erro] {exc}")
        return 1
    for note in notices:
        print(f"(aviso) {note}")
    seconds = len(audio) / 2 / 24000 if audio else 0.0
    print(f"Provedor usado: {engine.label} · {len(audio)} bytes ({seconds:.2f}s de áudio) em {elapsed} ms")
    if not audio:
        print("[erro] a síntese não gerou áudio")
        return 1

    if getattr(args, "out", None):
        out = Path(args.out).expanduser()
        if out.suffix.lower() != ".wav":
            out = out.with_suffix(".wav")
        out.parent.mkdir(parents=True, exist_ok=True)
        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(24000)
            w.writeframes(audio)
        out.write_bytes(buf.getvalue())
        print(f"Salvo em {out}")

    if getattr(args, "play", True):
        from .voice.audio_io import AudioPlayer

        player = AudioPlayer(device=cfg.voice.output_device)
        if not player.start():
            print(f"[erro] não consegui abrir a saída de áudio: {player.last_error}")
            return 1
        try:
            player.enqueue(audio)
            while player.is_playing:
                time.sleep(0.05)
        finally:
            player.stop()
        print("Reproduzido no alto-falante.")
    return 0


# ====================================================================== texto (chat / ask)
def _build_text_brain(cfg, *, provider: str | None = None, model: str | None = None):
    from .core.bus import EventBus
    from .engine.text import TextBrain
    from .memory.vault import ObsidianVault
    from .tools import build_registry, make_context

    if provider:
        cfg.brain.text_provider = provider
    if model:
        if cfg.brain.text_provider == "ollama":
            cfg.brain.ollama_model = model
        else:
            cfg.brain.text_model = model
    ensure_dirs(cfg)
    vault = ObsidianVault(cfg.vault_dir)
    vault.ensure_structure(cfg.assistant.user_name)
    bus = EventBus()
    ctx = make_context(cfg, vault, bus)
    registry = build_registry(ctx)
    brain = TextBrain(cfg, registry, bus)
    return brain, registry, bus, vault


async def _chat_repl(brain, bus) -> None:
    bus.bind_loop(asyncio.get_running_loop())

    def _on_event(ev: dict) -> None:
        if ev["type"] == "tool_started":
            print(f"  · executando {ev['name']}…", flush=True)
        elif ev["type"] == "tool_finished":
            summary = str(ev.get("summary") or "")
            print(f"  · {ev['name']}: {ev.get('status')}" + (f" — {summary}" if summary else ""), flush=True)

    bus.subscribe("tool_started", _on_event)
    bus.subscribe("tool_finished", _on_event)

    provider = "Ollama local" if brain.provider == "ollama" else "Gemini"
    print(f"Jarvis — conversa por texto ({provider}: {brain.model}).")
    print("Comandos: /sair para encerrar · /limpar para reiniciar a conversa")
    while True:
        try:
            line = (await asyncio.to_thread(input, "\nVocê: ")).strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if not line:
            continue
        lowered = line.lower()
        if lowered in ("/sair", "/exit", "/quit"):
            break
        if lowered in ("/limpar", "/reset"):
            brain.reset()
            print("(conversa reiniciada)")
            continue
        try:
            answer = await brain.ask(line)
        except KeyboardInterrupt:
            print("\n(interrompido)")
            continue
        except Exception as exc:
            print(f"[erro] {type(exc).__name__}: {exc}")
            continue
        print(f"\nJarvis: {answer}")


def cmd_chat(args) -> int:
    cfg = load_config(reload=True)
    try:
        brain, _registry, bus, _vault = _build_text_brain(
            cfg,
            provider="ollama" if args.ollama else None,
            model=args.model,
        )
    except Exception as exc:
        print(f"[erro] {exc}")
        return 1
    if brain.provider == "ollama":
        print("(modo local: modelos pequenos podem não chamar as ferramentas com confiabilidade)")
    try:
        asyncio.run(_chat_repl(brain, bus))
    except KeyboardInterrupt:
        print()
    return 0


def cmd_ask(args) -> int:
    cfg = load_config(reload=True)
    question = " ".join(args.question).strip()
    if not question:
        print("[erro] pergunta vazia")
        return 1
    try:
        brain, registry, bus, _vault = _build_text_brain(
            cfg,
            provider="ollama" if args.ollama else None,
            model=args.model,
        )
    except Exception as exc:
        print(f"[erro] {exc}")
        return 1

    async def _run() -> str:
        bus.bind_loop(asyncio.get_running_loop())

        def _on_event(ev: dict) -> None:
            if ev["type"] == "tool_started":
                print(f"· {ev['name']}…", file=sys.stderr, flush=True)

        bus.subscribe("tool_started", _on_event)
        return await brain.ask(question)

    try:
        answer = asyncio.run(_run())
    except Exception as exc:
        print(f"[erro] {type(exc).__name__}: {exc}")
        return 1
    print(answer)
    if getattr(registry, "_pending", None):
        print(
            "\n(Alguma ação ficou pendente de confirmação. Para confirmar ações de risco, use `jarvis chat`.)",
            file=sys.stderr,
        )
    return 0


# ====================================================================== autostart
def cmd_autostart(args) -> int:
    from .shortcuts import autostart_link, is_autostart_enabled, set_autostart

    action = args.action
    if action == "status":
        print("Inicialização automática com o Windows: " + ("ativada" if is_autostart_enabled() else "desativada"))
        print(f"Atalho: {autostart_link()}")
        return 0
    if action == "on":
        ok = set_autostart(True)
        print("Inicialização automática ativada." if ok else "Não consegui criar o atalho de inicialização.")
        return 0 if ok else 1
    if action == "off":
        ok = set_autostart(False)
        print("Inicialização automática desativada." if ok else "Não consegui remover o atalho de inicialização.")
        return 0 if ok else 1
    return 0


# ====================================================================== audio
def cmd_audio(args) -> int:
    from .voice.audio_io import unique_device_names

    cfg = load_config(reload=True)
    changed = False
    for attr, opt in (
        ("input_device", getattr(args, "input", None)),
        ("output_device", getattr(args, "output", None)),
    ):
        if opt is None:
            continue
        value = " ".join(str(opt).split())
        if not value or value.lower() in ("default", "padrao", "padrão"):
            value = ""
        setattr(cfg.voice, attr, value)
        set_toml_value("voice", attr, value)
        changed = True

    names = unique_device_names()
    print("Microfones:")
    for name in names.get("inputs", []):
        print(f"  - {name}{'  ← atual' if name == cfg.voice.input_device else ''}")
    print(f"  (padrão do Windows){'  ← atual' if not cfg.voice.input_device else ''}")
    print("\nSaídas de áudio:")
    for name in names.get("outputs", []):
        print(f"  - {name}{'  ← atual' if name == cfg.voice.output_device else ''}")
    print(f"  (padrão do Windows){'  ← atual' if not cfg.voice.output_device else ''}")
    if changed:
        print("\nSalvo em config/jarvis.toml. Reinicie o Jarvis (ou troque pelo menu da bandeja, que aplica na hora).")
    else:
        print("\nUse:  jarvis audio --input \"parte do nome\" --output \"parte do nome\"  (vazio/padrão = padrão do Windows)")
    return 0


# ====================================================================== parser
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="jarvis",
        description="Jarvis — assistente pessoal por voz para Windows (Gemini Live + cofre Obsidian).",
    )
    parser.add_argument("--version", action="version", version=f"jarvis {__version__}")
    sub = parser.add_subparsers(dest="command")

    p = sub.add_parser("hud", help="Abre a HUD flutuante (padrão quando nenhum comando é dado).")
    p.add_argument("--smoke", type=float, default=None, help=argparse.SUPPRESS)
    p.set_defaults(func=cmd_hud)

    p = sub.add_parser("doctor", help="Testa ambiente, áudio, cofre, chave e conexão com o Gemini.")
    p.add_argument("--fix", action="store_true", help="Cria o cofre e pastas que estiverem faltando.")
    p.set_defaults(func=cmd_doctor)

    p = sub.add_parser("setup", help="Prepara .env, chave do Gemini, voz clonada, cofre e atalho.")
    p.add_argument("--gemini-key", default=None, help="Salva a GEMINI_API_KEY no .env (pule o Bloco de Notas).")
    p.add_argument("--voice", default=None, help='Áudio de referência da voz clonada (ex.: a voz do Fenrir).')
    p.add_argument("--voice-name", default=None, help='Nome do perfil em data/voice/<nome>.wav (padrão no assistente: fenrir).')
    p.add_argument("--trim", type=float, default=None, help="Usa só os primeiros N segundos do áudio da voz.")
    p.add_argument("--open-env", action="store_true", help="Abre o .env no editor padrão para colar a chave.")
    p.add_argument("--no-shortcut", action="store_true", help="Não cria o atalho na área de trabalho.")
    p.set_defaults(func=cmd_setup)

    p = sub.add_parser("key", help='Salva a GEMINI_API_KEY no .env: jarvis key "SUA_CHAVE".')
    p.add_argument("key", nargs="*", help="Chave do Google AI Studio (https://aistudio.google.com/apikey).")
    p.set_defaults(func=cmd_key)

    p = sub.add_parser("voice-ref", help="Define a voz clonada (XTTS) a partir de um arquivo de áudio.")
    p.add_argument("audio", help="Áudio com 6–30 s de fala limpa de um só falante (wav/mp3/m4a/ogg...).")
    p.add_argument("--name", default=None, help='Nome do perfil em data/voice/<nome>.wav (ex.: fenrir).')
    p.add_argument("--trim", type=float, default=None, help="Usa só os primeiros N segundos do áudio.")
    p.set_defaults(func=cmd_voice_ref)

    p = sub.add_parser("chat", help="Conversa por texto no terminal (com ferramentas e confirmação).")
    p.add_argument("--ollama", action="store_true", help="Usa o Ollama local em vez do Gemini.")
    p.add_argument("--model", default=None, help="Sobrescreve o modelo de texto.")
    p.set_defaults(func=cmd_chat)

    p = sub.add_parser("ask", help="Faz uma pergunta única e imprime a resposta.")
    p.add_argument("question", nargs="+", help="Pergunta (entre aspas).")
    p.add_argument("--ollama", action="store_true", help="Usa o Ollama local em vez do Gemini.")
    p.add_argument("--model", default=None, help="Sobrescreve o modelo de texto.")
    p.set_defaults(func=cmd_ask)

    p = sub.add_parser("vault", help="Mostra/cria o cofre Obsidian e a nota diária.")
    p.add_argument("--open", action="store_true", help="Abre o cofre no Obsidian.")
    p.add_argument("--folder", action="store_true", help="Abre a pasta do cofre no Explorador.")
    p.set_defaults(func=cmd_vault)

    p = sub.add_parser("voice", help="Testa a voz clonada local: sintetiza uma frase e reproduz no alto-falante.")
    p.add_argument("--say", nargs="+", default=None, help="Frase a ser falada (padrão: teste curto).")
    p.add_argument("--out", default=None, help="Salva o áudio em um arquivo .wav.")
    p.add_argument("--play", action=argparse.BooleanOptionalAction, default=True, help="Reproduzir no alto-falante (padrão: sim).")
    p.set_defaults(func=cmd_voice)

    p = sub.add_parser("audio", help="Lista ou troca o microfone e a saída de áudio (salva no config).")
    p.add_argument("--list", action="store_true", help="Lista os dispositivos disponíveis (padrão).")
    p.add_argument("--input", default=None, help='Microfone: parte do nome ("" ou "padrão" = padrão do Windows).')
    p.add_argument("--output", default=None, help='Saída de áudio: parte do nome ("" ou "padrão" = padrão do Windows).')
    p.set_defaults(func=cmd_audio)

    p = sub.add_parser("autostart", help="Iniciar com o Windows: on | off | status.")
    p.add_argument("action", choices=["on", "off", "status"])
    p.set_defaults(func=cmd_autostart)

    return parser


def main(argv: list[str] | None = None) -> int:
    _setup_console()
    parser = build_parser()
    args = parser.parse_args(argv)
    func = getattr(args, "func", None)
    if func is None:
        args = argparse.Namespace(smoke=None)
        return cmd_hud(args)
    return int(func(args) or 0)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
