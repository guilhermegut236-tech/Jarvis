"""Configuração central do Jarvis.

Carrega `.env` (chaves) e `config/jarvis.toml` (preferências), com padrões
seguros. Qualquer valor pode ser sobrescrito por variáveis de ambiente:

    GEMINI_API_KEY, JARVIS_LIVE_MODEL, JARVIS_VAULT
"""
from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[2]
CONFIG_FILE = PROJECT_ROOT / "config" / "jarvis.toml"
ENV_FILE = PROJECT_ROOT / ".env"
DATA_DIR = PROJECT_ROOT / "data"
LOG_DIR = PROJECT_ROOT / "logs"


@dataclass
class AssistantConfig:
    name: str = "Jarvis"
    user_name: str = "senhor"
    language: str = "pt-BR"


@dataclass
class BrainConfig:
    mode: str = "live"
    live_model: str = "gemini-live-1"
    thinking_level: str = "minimal"
    google_search: bool = True
    text_model: str = "gemini-flash-lite-latest"
    text_fallbacks: list[str] = field(
        default_factory=lambda: ["gemini-3.1-flash-lite", "gemini-flash-latest"]
    )
    text_provider: str = "gemini"
    ollama_model: str = "qwen2.5:1.5b"
    ollama_url: str = "http://127.0.0.1:11434"
    api_key: str = ""


@dataclass
class VoiceConfig:
    voice: str = "Kore"
    input_device: str = ""
    output_device: str = ""
    barge_in_mode: str = "headset"
    vad_start_sensitivity: str = "high"
    vad_end_sensitivity: str = "high"
    vad_silence_ms: int = 650
    # ---- modo "pipeline": ouvir -> transcrever -> pensar -> falar ----------
    stt_model: str = "gemini-transcribe-1"
    stt_fallbacks: list[str] = field(
        default_factory=lambda: ["gemini-3.5-transcribe", "gemini-flash-lite-latest"]
    )
    # A voz do modo pipeline é sempre a voz clonada local (XTTS-v2 em CPU).
    tts_provider: str = "local"
    # Voz clonada local. Roda em um ambiente Python separado (torch/coqui-tts)
    # via scripts/local_voice_worker.py.
    local_voice_python: str = r"D:\JarvisVoice\venv\Scripts\python.exe"
    local_voice_script: str = "scripts/local_voice_worker.py"
    local_voice_reference: str = "data/voice/reference_8s.wav"
    local_voice_language: str = "pt"
    local_voice_threads: int = 4
    local_voice_speed: float = 1.0
    local_voice_timeout: float = 300.0
    local_voice_startup_timeout: float = 420.0
    # Detecção de fala local (modo pipeline)
    vad_aggressiveness: int = 2
    vad_min_speech_ms: int = 180
    vad_preroll_ms: int = 300
    # Energia mínima (RMS) para contar como fala; o detector também sobe o piso
    # automaticamente conforme o ruído ambiente.
    vad_energy_threshold: float = 180.0


@dataclass
class UIConfig:
    hotkey_toggle_mute: str = "<ctrl>+<space>"
    hotkey_interrupt: str = "<ctrl>+<alt>+j"
    hotkey_toggle_hud: str = "<ctrl>+<alt>+h"
    hotkey_text_input: str = "<ctrl>+<alt>+t"
    listen_on_start: bool = True


@dataclass
class WakeWordConfig:
    # Modo "Alexa": depois de um tempo sem interação, o Jarvis adormece e só
    # desperta quando ouve a palavra de ativação.
    enabled: bool = True
    word: str = "jarvis"
    # Segundos de escuta contínua após a última interação antes de adormecer.
    window_seconds: int = 45


@dataclass
class MemoryConfig:
    vault_path: str = ""


@dataclass
class AutomationConfig:
    morning_brief_at: str = "08:00"


@dataclass
class JarvisConfig:
    assistant: AssistantConfig = field(default_factory=AssistantConfig)
    brain: BrainConfig = field(default_factory=BrainConfig)
    voice: VoiceConfig = field(default_factory=VoiceConfig)
    ui: UIConfig = field(default_factory=UIConfig)
    wake_word: WakeWordConfig = field(default_factory=WakeWordConfig)
    memory: MemoryConfig = field(default_factory=MemoryConfig)
    automation: AutomationConfig = field(default_factory=AutomationConfig)

    # ---- caminhos derivados -------------------------------------------
    @property
    def project_root(self) -> Path:
        return PROJECT_ROOT

    @property
    def vault_dir(self) -> Path:
        raw = os.environ.get("JARVIS_VAULT") or self.memory.vault_path
        if raw:
            return Path(os.path.expandvars(raw)).expanduser()
        return Path.home() / "Documents" / "JarvisVault"

    @property
    def data_dir(self) -> Path:
        return DATA_DIR

    @property
    def log_dir(self) -> Path:
        return LOG_DIR

    @property
    def reminders_file(self) -> Path:
        return DATA_DIR / "reminders.json"

    @property
    def agents_file(self) -> Path:
        return DATA_DIR / "agents.json"

    @property
    def audit_file(self) -> Path:
        return LOG_DIR / "audit.jsonl"

    @property
    def ui_state_file(self) -> Path:
        return DATA_DIR / "ui.json"

    @property
    def has_api_key(self) -> bool:
        return bool(self.brain.api_key.strip())


def _merge(dc_obj, data: dict) -> None:
    """Aplica um dict TOML sobre um dataclass, ignorando chaves desconhecidas."""
    for key, value in data.items():
        if hasattr(dc_obj, key) and not isinstance(getattr(dc_obj, key), dict):
            setattr(dc_obj, key, value)


def load_config(reload: bool = False) -> JarvisConfig:
    """Carrega a configuração do Jarvis (em cache; use reload=True para reler)."""
    if reload:
        _load_config.cache_clear()
    return _load_config()


@lru_cache(maxsize=1)
def _load_config() -> JarvisConfig:
    if ENV_FILE.exists():
        load_dotenv(ENV_FILE, override=False)

    cfg = JarvisConfig()

    toml_data: dict = {}
    if CONFIG_FILE.exists():
        try:
            with CONFIG_FILE.open("rb") as fh:
                toml_data = tomllib.load(fh)
        except Exception as exc:  # TOML inválido não deve derrubar o Jarvis
            print(f"[config] aviso: não consegui ler {CONFIG_FILE}: {exc}")

    for section_name in ("assistant", "brain", "voice", "ui", "wake_word", "memory", "automation"):
        section = getattr(cfg, section_name)
        _merge(section, toml_data.get(section_name, {}) or {})

    # Variáveis de ambiente têm a palavra final.
    cfg.brain.api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    env_model = os.environ.get("JARVIS_LIVE_MODEL", "").strip()
    if env_model:
        cfg.brain.live_model = env_model
    env_text = os.environ.get("JARVIS_TEXT_MODEL", "").strip()
    if env_text:
        cfg.brain.text_model = env_text
    env_fallbacks = os.environ.get("JARVIS_TEXT_FALLBACKS", "").strip()
    if env_fallbacks:
        cfg.brain.text_fallbacks = [m.strip() for m in env_fallbacks.split(",") if m.strip()]

    cfg.brain.mode = str(cfg.brain.mode or "live").strip().lower()
    if cfg.brain.mode not in ("live", "pipeline", "text"):
        cfg.brain.mode = "live"

    cfg.voice.tts_provider = "local"
    env_local_ref = os.environ.get("JARVIS_LOCAL_VOICE_REFERENCE", "").strip()
    if env_local_ref:
        cfg.voice.local_voice_reference = env_local_ref

    cfg.voice.vad_silence_ms = int(cfg.voice.vad_silence_ms)
    cfg.voice.vad_min_speech_ms = int(cfg.voice.vad_min_speech_ms)
    cfg.voice.vad_preroll_ms = int(cfg.voice.vad_preroll_ms)
    cfg.voice.vad_aggressiveness = max(0, min(3, int(cfg.voice.vad_aggressiveness)))
    cfg.voice.vad_energy_threshold = max(20.0, float(cfg.voice.vad_energy_threshold))
    cfg.voice.local_voice_threads = max(1, min(8, int(cfg.voice.local_voice_threads)))
    cfg.voice.local_voice_speed = float(cfg.voice.local_voice_speed)
    cfg.voice.local_voice_timeout = max(30.0, float(cfg.voice.local_voice_timeout))
    cfg.voice.local_voice_startup_timeout = max(30.0, float(cfg.voice.local_voice_startup_timeout))
    cfg.voice.barge_in_mode = cfg.voice.barge_in_mode if cfg.voice.barge_in_mode in ("headset", "half_duplex") else "headset"
    cfg.wake_word.word = str(cfg.wake_word.word or "jarvis").strip().lower() or "jarvis"
    cfg.wake_word.window_seconds = max(5, int(cfg.wake_word.window_seconds))
    return cfg


def _toml_quote(value: str) -> str:
    return '"' + str(value).replace("\\", "\\\\").replace('"', '\\"') + '"'


def set_toml_value(section: str, key: str, value: str, path: str | Path | None = None) -> None:
    """Atualiza (ou insere) `key = "value"` na seção do jarvis.toml, preservando o resto."""
    path = Path(path) if path is not None else CONFIG_FILE
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    newline = "\r\n" if "\r\n" in text else "\n"
    line = f"{key} = {_toml_quote(value)}"
    header = re.compile(rf"(?m)^\[{re.escape(section)}\][ \t]*\r?$")
    match = header.search(text)
    if match is None:
        if text and not text.endswith(("\n", "\r")):
            text += newline
        if text:
            text += newline
        text += f"[{section}]{newline}{line}{newline}"
    else:
        start = match.end()
        following = re.search(r"(?m)^\[[^\]]+\][ \t]*\r?$", text[start:])
        end = start + following.start() if following else len(text)
        block = text[start:end]
        pattern = re.compile(rf"(?m)^([ \t]*{re.escape(key)}[ \t]*=[ \t]*)[^\r\n]*")
        new_block, count = pattern.subn(lambda m: m.group(1) + _toml_quote(value), block, count=1)
        if count == 0:
            new_block = f"{newline}{line}{block}"
        text = text[:start] + new_block + text[end:]
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8", newline="")
    tmp.replace(path)


def set_env_value(key: str, value: str, path: str | Path | None = None) -> None:
    """Atualiza (ou adiciona) KEY=value no .env, preservando as demais linhas."""
    path = Path(path) if path is not None else ENV_FILE
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    newline = "\r\n" if "\r\n" in text else "\n"
    value = str(value).strip()
    if any(ch in value for ch in ' \t#"\'') or "\n" in value:
        value = '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'
    line = f"{key}={value}"
    pattern = re.compile(rf"(?m)^[ \t]*(?:export[ \t]+)?{re.escape(key)}[ \t]*=.*$")
    if pattern.search(text):
        text = pattern.sub(lambda _m: line, text, count=1)
    else:
        if text and not text.endswith(("\n", "\r")):
            text += newline
        text += line + newline
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8", newline="")
    tmp.replace(path)


def ensure_dirs(cfg: JarvisConfig | None = None) -> None:
    cfg = cfg or load_config()
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    cfg.log_dir.mkdir(parents=True, exist_ok=True)
