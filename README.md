# Jarvis

Assistente pessoal por voz para Windows: escuta contínua com wake word, cérebro Gemini (texto + ferramentas), voz clonada local (XTTS-v2 em CPU), HUD flutuante estilo Dynamic Island e memória em cofre Obsidian.

## Recursos

- **Modo pipeline**: microfone → transcrição (Gemini STT) → texto + ferramentas (Gemini) → fala (XTTS-v2 local).
- **Voz única clonada local**: XTTS-v2 rodando em CPU em ambiente Python separado (`D:\JarvisVoice` por padrão); sem Fish Audio/Edge/Gemini TTS.
- **Wake word**: acorda com "jarvis" e dorme após 45 s sem interação.
- **Ferramentas**: apps, arquivos, shell, código, navegador (Playwright), tela, notas, lembretes, memória Obsidian, sistema.
- **Confirmação em 2 etapas** para ações destrutivas.
- **HUD Dynamic Island**: pílula transparente com vidro fosco e estados Em espera / Ouvindo / Pensando / Executando / Falando / Pausado / Dormindo / Erro; menu na bandeja; transcrição expansível.
- **Atalhos globais**: `Ctrl+Espaço` pausa/retoma, `Ctrl+Alt+J` interrompe, `Ctrl+Alt+H` mostra/oculta, `Ctrl+Alt+T` entrada de texto.

## Requisitos

- Windows 10/11, Python 3.11/3.12
- `ffmpeg` no PATH (`winget install Gyan.FFmpeg`)
- Chave do Google AI Studio: https://aistudio.google.com/apikey

## Instalação

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m pip install -e .
```

### 1. Instalar a voz clonada local (XTTS-v2)

Cria um ambiente separado com torch CPU + coqui-tts (demora bastante no primeiro download) e define a voz a partir de 10–30 s de fala limpa de um só falante:

```powershell
.\.venv\Scripts\python.exe scripts\setup_local_voice.py --audio "C:\caminho\amostra.mp3" --dir "D:\JarvisVoice"
```

Opcional: `--trim 12` usa só os primeiros segundos; `--threads 4` ajusta as threads de CPU.

### 2. Configurar a chave do Gemini e a voz do Fenrir

```powershell
.\.venv\Scripts\jarvis.exe key "SUA_CHAVE_GEMINI"
.\.venv\Scripts\jarvis.exe voice-ref "C:\caminho\audio_do_fenrir.mp3" --name fenrir
```

- `jarvis key` grava `GEMINI_API_KEY` no `.env` sem editar à mão.
- `jarvis voice-ref` converte o áudio para WAV mono 24 kHz em `data/voice/fenrir.wav` e aponta `local_voice_reference` no `config/jarvis.toml`.
- O assistente interativo faz as duas coisas (além de `.env`, cofre Obsidian e atalho):

```powershell
.\.venv\Scripts\jarvis.exe setup
```

### 3. Validar e iniciar

```powershell
.\.venv\Scripts\jarvis.exe doctor
.\.venv\Scripts\jarvis.exe voice --say "Senhor, todos os sistemas estão operacionais."
.\.venv\Scripts\jarvis.exe          # abre a HUD
```

## Comandos

| Comando | Função |
| --- | --- |
| `jarvis` / `jarvis hud` | Abre a HUD flutuante e a bandeja |
| `jarvis setup` | Configura `.env`, chave, voz, cofre e atalho |
| `jarvis key "CHAVE"` | Salva a `GEMINI_API_KEY` no `.env` |
| `jarvis voice-ref <áudio> --name fenrir` | Define a voz clonada a partir de um áudio |
| `jarvis doctor` | Diagnóstico completo (ambiente, áudio, cofre, chave, voz, modelos) |
| `jarvis voice [--say "..."]` | Testa a voz clonada local |
| `jarvis chat` | Conversa por texto no terminal |
| `jarvis ask "..."` | Pergunta única (Gemini ou Ollama com `--ollama`) |
| `jarvis audio` | Lista ou troca microfone/saída de áudio |
| `jarvis vault` | Mostra/cria o cofre Obsidian e a nota diária |
| `jarvis autostart on\|off\|status` | Inicia com o Windows |

## Testes

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests
```

## Estrutura

```text
config/jarvis.toml.example  modelo de configuração (copie para config/jarvis.toml)
src/jarvis/
  cli.py                    linha de comando
  config.py                 carregamento/gravação de config, .env e TOML
  core/                     runtime e barramento de eventos
  engine/                   pipeline de voz, texto (Gemini/Ollama) e Live
  voice/                    STT, XTTS local, referência de voz, VAD, áudio
  ui/hud.py                 HUD Dynamic Island (PySide6)
  tools/                    ferramentas do agente
  memory/                   cofre Obsidian
  prompts/system.md         persona do Jarvis
scripts/
  setup_local_voice.py      instala o ambiente XTTS-v2
  local_voice_worker.py     worker do XTTS-v2 (processo separado)
  make_icon.py              gera ícones
tests/test_core.py          suíte de testes
```

## Segurança

- `.env`, `config/jarvis.toml`, `data/`, `logs/` e `.venv/` não são versionados (veja `.gitignore`).
- Para configurar: copie `config/jarvis.toml.example` para `config/jarvis.toml` e ajuste nome, voz e dispositivos.
- Nunca faça commit da `GEMINI_API_KEY`; use `jarvis key` ou `.env.example` como modelo.
- Ações destrutivas pedem confirmação em duas etapas.
