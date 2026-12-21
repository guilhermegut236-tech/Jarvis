"""Cofre Obsidian como memória do Jarvis.

Tudo é Markdown puro com frontmatter YAML, wikilinks e tags — 100% compatível
com o Obsidian. O Jarvis lê e escreve arquivos diretamente na pasta do cofre.

Estrutura criada:
    Home.md                      painel inicial
    00_Inbox/                    capturas rápidas
    01_Diarias/YYYY-MM-DD.md     notas diárias (tarefas, foco, notas)
    02_Projetos/                 um arquivo por projeto
    03_Conhecimento/             base de conhecimento
    04_Conversas/YYYY-MM-DD.md   transcrições das conversas com o Jarvis
    05_Memoria/                  Perfil.md + Memoria de Longo Prazo.md
    06_Tarefas/                  tarefas sem data (backlog)
    07_Sistema/                  documentação do próprio Jarvis
    Anexos/Capturas/             capturas de tela salvas pelo Jarvis
    Templates/                   modelos do Obsidian
    .obsidian/                   configuração (diárias, templates, aparência)
"""
from __future__ import annotations

import json
import re
import unicodedata
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Iterable

WEEKDAYS = [
    "segunda-feira",
    "terça-feira",
    "quarta-feira",
    "quinta-feira",
    "sexta-feira",
    "sábado",
    "domingo",
]
MONTHS = [
    "janeiro",
    "fevereiro",
    "março",
    "abril",
    "maio",
    "junho",
    "julho",
    "agosto",
    "setembro",
    "outubro",
    "novembro",
    "dezembro",
]

DAILY_DIR = "01_Diarias"
CONVERSATIONS_DIR = "04_Conversas"
MEMORY_DIR = "05_Memoria"
PROJECTS_DIR = "02_Projetos"
INBOX_DIR = "00_Inbox"
KNOWLEDGE_DIR = "03_Conhecimento"
TASKS_DIR = "06_Tarefas"
SYSTEM_DIR = "07_Sistema"
ATTACHMENTS_DIR = "Anexos"
SCREENSHOTS_DIR = "Anexos/Capturas"
TEMPLATES_DIR = "Templates"

MEMORY_FILE = f"{MEMORY_DIR}/Memoria de Longo Prazo.md"
PROFILE_FILE = f"{MEMORY_DIR}/Perfil.md"
BACKLOG_FILE = f"{TASKS_DIR}/Tarefas.md"

MEMORY_CATEGORIES = ["Preferências", "Fatos", "Pessoas", "Projetos", "Rotinas", "Outros"]
_CATEGORY_ALIASES = {
    "preferencia": "Preferências",
    "preferencias": "Preferências",
    "gosto": "Preferências",
    "fato": "Fatos",
    "fatos": "Fatos",
    "pessoa": "Pessoas",
    "pessoas": "Pessoas",
    "projeto": "Projetos",
    "projetos": "Projetos",
    "rotina": "Rotinas",
    "rotinas": "Rotinas",
    "outro": "Outros",
    "outros": "Outros",
}

_IGNORED_DIRS = {".obsidian", ".trash", ".git", "node_modules", "Templates", "Anexos"}
_TASK_RE = re.compile(r"^(\s*)- \[( |x|X)\] (.+?)\s*$")


# ====================================================================== helpers
def normalize(text: str) -> str:
    """Minúsculas e sem acentos, para buscas tolerantes."""
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return text.lower().strip()


def today_str(day: date | None = None) -> str:
    return (day or date.today()).isoformat()


def human_date(day: date) -> str:
    return f"{WEEKDAYS[day.weekday()]}, {day.day} de {MONTHS[day.month - 1]} de {day.year}"


def slugify(text: str, max_len: int = 60) -> str:
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = re.sub(r"[^A-Za-z0-9]+", "-", text).strip("-").lower()
    return text[:max_len].strip("-") or "nota"


def _strip_frontmatter(text: str) -> str:
    if text.startswith("---"):
        parts = text.split("---", 2)
        if len(parts) == 3:
            return parts[2].lstrip("\n")
    return text


def _one_line(text: Any) -> str:
    return " ".join(str(text or "").split())


# ======================================================================== cofre
class ObsidianVault:
    def __init__(self, root: str | Path) -> None:
        # resolve() normaliza caminhos curtos (ex.: USUA~1) e evita erros de relative_to
        self.root = Path(root).expanduser().resolve()

    # ------------------------------------------------------------------ setup
    def exists(self) -> bool:
        return (self.root / "Home.md").exists() or (self.root / ".obsidian").exists()

    def ensure_structure(self, user_name: str = "senhor") -> list[str]:
        """Cria pastas, arquivos e config do Obsidian que ainda não existirem."""
        created: list[str] = []
        self.root.mkdir(parents=True, exist_ok=True)

        for folder in (
            INBOX_DIR,
            DAILY_DIR,
            PROJECTS_DIR,
            KNOWLEDGE_DIR,
            CONVERSATIONS_DIR,
            MEMORY_DIR,
            TASKS_DIR,
            SYSTEM_DIR,
            SCREENSHOTS_DIR,
            TEMPLATES_DIR,
        ):
            path = self.root / folder
            if not path.exists():
                path.mkdir(parents=True, exist_ok=True)
                created.append(folder + "/")

        # ---- configuração do Obsidian ------------------------------------
        obsidian_dir = self.root / ".obsidian"
        obsidian_dir.mkdir(exist_ok=True)
        configs = {
            "app.json": {
                "alwaysUpdateLinks": True,
                "newLinkFormat": "shortest",
                "useMarkdownLinks": False,
                "attachmentFolderPath": ATTACHMENTS_DIR,
                "showInlineTitle": False,
                "readableLineLength": True,
                "promptDelete": True,
                "trashOption": "local",
                "propertiesInDocument": "visible",
            },
            "appearance.json": {
                "theme": "obsidian",
                "accentColor": "#22d3ee",
                "baseFontSize": 16,
            },
            "daily-notes.json": {
                "folder": DAILY_DIR,
                "format": "YYYY-MM-DD",
                "template": f"{TEMPLATES_DIR}/Nota Diária",
                "autorun": False,
            },
            "templates.json": {
                "folder": TEMPLATES_DIR,
                "dateFormat": "YYYY-MM-DD",
                "timeFormat": "HH:mm",
            },
            "core-plugins.json": [
                "file-explorer",
                "global-search",
                "switcher",
                "graph",
                "backlink",
                "outgoing-link",
                "tag-pane",
                "properties",
                "page-preview",
                "daily-notes",
                "templates",
                "note-composer",
                "command-palette",
                "outline",
                "word-count",
                "file-recovery",
                "bookmarks",
            ],
        }
        for name, data in configs.items():
            path = obsidian_dir / name
            if not path.exists():
                path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
                created.append(f".obsidian/{name}")

        # ---- arquivos de conteúdo ----------------------------------------
        files: dict[str, str] = {
            "Home.md": self._home_content(user_name),
            f"{TEMPLATES_DIR}/Nota Diária.md": self._daily_template_content(),
            f"{TEMPLATES_DIR}/Nota.md": self._note_template_content(),
            PROFILE_FILE: self._profile_content(user_name),
            MEMORY_FILE: self._memory_content(),
            f"{PROJECTS_DIR}/Jarvis.md": self._jarvis_project_content(),
            f"{SYSTEM_DIR}/Sobre o Jarvis.md": self._about_content(user_name),
            f"{TASKS_DIR}/Tarefas.md": self._backlog_content(),
        }
        for rel, content in files.items():
            path = self.root / rel
            if not path.exists():
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(content, encoding="utf-8")
                created.append(rel)

        # mantém pastas vazias vivas sem poluir a interface do Obsidian
        for folder in (INBOX_DIR, KNOWLEDGE_DIR, CONVERSATIONS_DIR, SCREENSHOTS_DIR):
            marker = self.root / folder / ".gitkeep"
            if not any((self.root / folder).iterdir()):
                marker.touch()

        return created

    # ------------------------------------------------------- templates iniciais
    @staticmethod
    def _home_content(user_name: str) -> str:
        return f"""---
tags:
  - painel
---
# 🏠 Central do {user_name}

Bem-vindo ao seu segundo cérebro — o cofre que o **Jarvis** usa como memória.

## Acesso rápido
- 📅 **Diárias:** pasta `01_Diarias/` (uma nota por dia, formato `AAAA-MM-DD`)
- 🧠 **Memória de longo prazo:** [[Memoria de Longo Prazo]]
- 👤 **Perfil:** [[Perfil]]
- 🗂️ **Projetos:** pasta `02_Projetos/`
- 💬 **Conversas com o Jarvis:** pasta `04_Conversas/`
- 📥 **Inbox:** pasta `00_Inbox/` para capturas rápidas
- ⚙️ **Sobre o Jarvis:** [[Sobre o Jarvis]]

## Como o Jarvis usa este cofre
| Pasta | O que o Jarvis faz |
| --- | --- |
| `01_Diarias` | Lê e atualiza sua nota do dia: tarefas, foco, notas |
| `05_Memoria` | Guarda preferências, fatos, pessoas, projetos e rotinas |
| `02_Projetos` | Consulta e cria notas de projeto |
| `04_Conversas` | Registra automaticamente o que foi conversado |
| `00_Inbox` / `03_Conhecimento` | Onde você (ou o Jarvis) guarda ideias e conhecimento |
| `Anexos/Capturas` | Capturas de tela salvas pelo Jarvis |

> Dica: peça ao Jarvis *"anota isso aí"*, *"lembra que eu prefiro X"* ou *"minhas tarefas de hoje"*.
"""

    @staticmethod
    def _daily_template_content() -> str:
        return """---
data: {{date:YYYY-MM-DD}}
tags:
  - diaria
---
# {{date:dddd, D [de] MMMM [de] YYYY}}

## Foco do dia
- 

## Tarefas
- 

## Notas
- 

## Conversas com o Jarvis
"""

    @staticmethod
    def _note_template_content() -> str:
        return """---
criado: {{date:YYYY-MM-DD}}
tags: []
---
# {{title}}

"""

    @staticmethod
    def _profile_content(user_name: str) -> str:
        return f"""---
tags:
  - memoria
  - perfil
---
# 👤 Perfil

- **Nome:** {user_name}
- **Idioma:** Português do Brasil
- **Sistema:** Windows 11
- **Fuso:** horário de Brasília (local)

## Preferências e contexto
<!-- Edite livremente. O Jarvis lê esta nota em toda conversa. -->
- Tratamento: "senhor" ou pelo nome.
- Respostas curtas e diretas quando estiver falando por voz.

## Rotina
- 

## Pessoas importantes
- 
"""

    @staticmethod
    def _memory_content() -> str:
        sections = "\n\n".join(f"## {cat}\n" for cat in MEMORY_CATEGORIES)
        return f"""---
tags:
  - memoria
---
# 🧠 Memória de Longo Prazo

Fatos duradouros sobre o usuário, salvos pelo Jarvis com a ferramenta `remember`.
<!-- Não apague os títulos "## Categoria": o Jarvis insere novos itens abaixo deles. -->

{sections}
"""

    @staticmethod
    def _jarvis_project_content() -> str:
        return """---
tags:
  - projeto
  - jarvis
status: ativo
criado: 2026-12-20
---
# 🤖 Jarvis

Assistente pessoal local-first do meu PC (Windows 11), inspirado no OpenJarvis.

## Arquitetura
- **Intelligence:** Gemini Live 1 (`gemini-live-1`) para voz contínua + Gemini texto / Ollama como reserva.
- **Engine:** sessão WebSocket bidirecional com barge-in e function calling.
- **Tools:** controle do sistema (apps, arquivos, shell, teclado/mouse, tela, volume, energia, lembretes) e cofre Obsidian.
- **Memory:** este cofre.
- **Interface:** HUD flutuante + atalhos globais + bandeja do sistema.

## Atalhos
- `Ctrl+Espaço` — pausar / retomar a escuta
- `Ctrl+Alt+J` — interromper a fala do Jarvis
- `Ctrl+Alt+H` — mostrar / ocultar a HUD
- `Ctrl+Alt+T` — digitar uma mensagem para o Jarvis

## Comandos
```
jarvis            # inicia a HUD
jarvis doctor     # diagnóstico do ambiente
jarvis chat       # conversa por texto no terminal
jarvis ask "..."  # pergunta única
```
"""

    @staticmethod
    def _about_content(user_name: str) -> str:
        return f"""---
tags:
  - sistema
---
# ⚙️ Sobre o Jarvis

O Jarvis é o assistente pessoal do {user_name}. Ele roda no próprio PC e usa
este cofre Obsidian como memória de longo prazo.

## O que ele faz sozinho (ações seguras)
- Abrir apps, sites e arquivos; listar janelas e processos.
- Ler e pesquisar arquivos e notas; tirar e analisar capturas de tela.
- Controlar teclado, mouse, volume e mídia.
- Ler e escrever nas notas diárias, tarefas, projetos e memória.
- Criar lembretes e timers; pesquisar na web (Google Search).

## O que ele sempre pergunta antes (ações de risco)
- Executar comandos no terminal, apagar/mover arquivos, fechar programas,
  encerrar processos, desligar/reiniciar o PC e dormir.

## Registro
- Toda ação executada fica registrada em `Jarvis/logs/audit.jsonl`.
- As conversas ficam em `04_Conversas/AAAA-MM-DD.md`.
"""

    @staticmethod
    def _backlog_content() -> str:
        return """---
tags:
  - tarefas
---
# ✅ Tarefas (backlog)

Tarefas sem data definida. Use `- [ ]` para abertas e `- [x]` para concluídas.

- 
"""

    # ------------------------------------------------------------------ diárias
    def daily_path(self, day: date | None = None) -> Path:
        return self.root / DAILY_DIR / f"{today_str(day)}.md"

    def ensure_daily_note(self, day: date | None = None) -> Path:
        day = day or date.today()
        path = self.daily_path(day)
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            content = (
                "---\n"
                f"data: {today_str(day)}\n"
                "tags:\n"
                "  - diaria\n"
                "---\n"
                f"# {human_date(day)}\n\n"
                "## Foco do dia\n- \n\n"
                "## Tarefas\n- \n\n"
                "## Notas\n- \n\n"
                "## Conversas com o Jarvis\n"
            )
            path.write_text(content, encoding="utf-8")
        return path

    def read_daily_note(self, day: date | None = None) -> str:
        day = day or date.today()
        path = self.daily_path(day)
        if not path.exists():
            return ""
        return path.read_text(encoding="utf-8", errors="ignore")

    def append_to_section(self, day: date | None, section: str, text: str, *, bullets: bool = False) -> str:
        """Insere linhas ao final de uma seção `## <section>` da nota diária."""
        day = day or date.today()
        path = self.ensure_daily_note(day)
        lines = path.read_text(encoding="utf-8").splitlines()
        new_lines = [ln for ln in str(text).splitlines() if ln.strip()]
        if bullets:
            new_lines = [f"- {ln.lstrip('- ').strip()}" for ln in new_lines]

        target = normalize(section)
        heading_idx = None
        for idx, line in enumerate(lines):
            if line.startswith("## ") and normalize(line[3:]) == target:
                heading_idx = idx
                break
        if heading_idx is None:
            while lines and not lines[-1].strip():
                lines.pop()
            lines += ["", f"## {section}", ""] + new_lines + [""]
            path.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")
            return "## " + section

        # fim da seção = próximo título de mesmo nível ou EOF
        end_idx = len(lines)
        for idx in range(heading_idx + 1, len(lines)):
            if lines[idx].startswith("## "):
                end_idx = idx
                break
        body = [ln.strip() for ln in lines[heading_idx + 1 : end_idx] if ln.strip()]
        if body and all(item in ("-", "*", "- [ ]", "* [ ]") for item in body):
            # a seção só tem o marcador vazio do template ("- "): substitui pelos itens novos
            del lines[heading_idx + 1 : end_idx]
            insert_at = heading_idx + 1
            trailing_blank = True
        else:
            insert_at = end_idx
            while insert_at - 1 > heading_idx and not lines[insert_at - 1].strip():
                insert_at -= 1
            trailing_blank = insert_at < len(lines)
        lines[insert_at:insert_at] = new_lines
        if trailing_blank and insert_at + len(new_lines) < len(lines) and lines[insert_at + len(new_lines)].strip():
            lines.insert(insert_at + len(new_lines), "")
        elif not trailing_blank:
            lines.insert(insert_at + len(new_lines), "")
        if insert_at + len(new_lines) < len(lines) and lines[insert_at + len(new_lines)].strip():
            lines.insert(insert_at + len(new_lines), "")
        path.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")
        return section

    # ------------------------------------------------------------------ tarefas
    def add_task(
        self,
        title: str,
        due: str | None = None,
        priority: str | None = None,
        project: str | None = None,
        day: date | None = None,
    ) -> dict:
        title = _one_line(title)
        if not title:
            return {"status": "error", "error": "título da tarefa vazio"}
        target_day = day
        if due:
            parsed = _parse_date(due)
            if parsed is None:
                return {"status": "error", "error": f"data inválida para 'due': {due}. Use AAAA-MM-DD."}
            target_day = parsed
        target_day = target_day or date.today()
        line = f"- [ ] {title}"
        if priority and normalize(priority) in ("alta", "media", "baixa", "urgente"):
            line += f" (prioridade: {normalize(priority)})"
        if project:
            line += f" (projeto: [[{_one_line(project)}]])"
        if due:
            line += f" (para: {today_str(target_day)})"
        self.append_to_section(target_day, "Tarefas", line)
        rel = f"{DAILY_DIR}/{today_str(target_day)}.md"
        return {
            "status": "ok",
            "summary": f"Tarefa adicionada em {rel}: {title}",
            "task": line,
            "file": rel,
            "date": today_str(target_day),
        }

    def _iter_daily_files(self) -> list[tuple[date, Path]]:
        folder = self.root / DAILY_DIR
        if not folder.exists():
            return []
        out: list[tuple[date, Path]] = []
        for path in folder.glob("*.md"):
            try:
                out.append((date.fromisoformat(path.stem), path))
            except ValueError:
                continue
        out.sort(key=lambda item: item[0])
        return out

    def list_tasks(
        self,
        day: date | None = None,
        scope: str = "today",
        include_done: bool = False,
        limit: int = 80,
    ) -> list[dict]:
        """Lista tarefas das notas diárias. scope: today | week | all | overdue."""
        today = day or date.today()
        files = self._iter_daily_files()
        if scope == "today":
            files = [f for f in files if f[0] == today]
        elif scope == "week":
            end = today + timedelta(days=7)
            files = [f for f in files if today <= f[0] <= end]
        elif scope == "overdue":
            files = [f for f in files if f[0] < today]

        results: list[dict] = []
        for file_day, path in files:
            for line_no, line in enumerate(path.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
                match = _TASK_RE.match(line)
                if not match:
                    continue
                done = match.group(2).lower() == "x"
                if done and not include_done:
                    continue
                results.append(
                    {
                        "text": match.group(3).strip(),
                        "done": done,
                        "date": file_day.isoformat(),
                        "overdue": file_day < today and not done,
                        "file": f"{DAILY_DIR}/{path.name}",
                        "line": line_no,
                    }
                )
        if scope in ("all", "week"):
            results.sort(key=lambda r: (r["done"], r["date"]))
        return results[:limit]

    def complete_task(self, query: str, day: date | None = None) -> dict:
        query_norm = normalize(query)
        if not query_norm:
            return {"status": "error", "error": "informe qual tarefa concluir"}
        today = day or date.today()
        files = self._iter_daily_files()
        # prioridade: nota de hoje primeiro, depois as mais recentes
        files.sort(key=lambda item: (item[0] != today, -item[0].toordinal()))
        for file_day, path in files:
            lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
            for idx, line in enumerate(lines):
                match = _TASK_RE.match(line)
                if not match or match.group(2).lower() == "x":
                    continue
                text = match.group(3).strip()
                if query_norm in normalize(text):
                    new_line = f"{match.group(1)}- [x] {text} ✅ {today_str(today)}"
                    lines[idx] = new_line
                    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
                    return {
                        "status": "ok",
                        "summary": f"Tarefa concluída: {text}",
                        "task": text,
                        "file": f"{DAILY_DIR}/{path.name}",
                    }
        return {"status": "not_found", "error": f"nenhuma tarefa aberta encontrada com: {query}"}

    # ------------------------------------------------------------------- notas
    def create_note(
        self,
        title: str,
        content: str = "",
        folder: str = INBOX_DIR,
        tags: Iterable[str] | None = None,
    ) -> dict:
        title = _one_line(title)
        if not title:
            return {"status": "error", "error": "título vazio"}
        folder = (folder or INBOX_DIR).strip("/\\") or INBOX_DIR
        target_dir = (self.root / folder).resolve()
        if not str(target_dir).lower().startswith(str(self.root.resolve()).lower()):
            return {"status": "error", "error": "pasta fora do cofre"}
        target_dir.mkdir(parents=True, exist_ok=True)
        safe_title = re.sub(r'[<>:"/\\|?*#^\[\]]', "-", title).strip(" .-") or "Nota"
        path = target_dir / f"{safe_title}.md"
        tag_list = [str(t).lstrip("#").strip() for t in (tags or []) if str(t).strip()]
        created = date.today().isoformat()
        if path.exists():
            existing = path.read_text(encoding="utf-8", errors="ignore").rstrip()
            addition = (content or "").strip()
            if addition and normalize(addition) not in normalize(existing):
                path.write_text(existing + "\n\n" + addition + "\n", encoding="utf-8")
            rel = path.relative_to(self.root).as_posix()
            return {"status": "ok", "summary": f"Nota atualizada: [[{path.stem}]]", "note": path.stem, "path": rel, "updated": True}
        front = "---\n" f"criado: {created}\n" "tags:\n" + "".join(f"  - {t}\n" for t in (tag_list or ["nota"])) + "---\n"
        body = (content or "").strip()
        text = f"{front}# {title}\n\n{body}\n" if body else f"{front}# {title}\n"
        path.write_text(text, encoding="utf-8")
        rel = path.relative_to(self.root).as_posix()
        return {"status": "ok", "summary": f"Nota criada: [[{path.stem}]] em {folder}", "note": path.stem, "path": rel, "updated": False}

    def _resolve_note_path(self, name_or_path: str) -> Path | None:
        raw = str(name_or_path or "").strip().strip("[]")
        if not raw:
            return None
        candidates = [raw, raw + ".md"]
        for cand in candidates:
            direct = (self.root / cand).resolve()
            if str(direct).lower().startswith(str(self.root.resolve()).lower()) and direct.is_file():
                return direct
        target = Path(raw).stem if raw.lower().endswith(".md") else raw
        target_norm = normalize(target)
        exact: list[Path] = []
        partial: list[Path] = []
        for path in self._iter_markdown():
            stem_norm = normalize(path.stem)
            if stem_norm == target_norm:
                exact.append(path)
            elif target_norm in stem_norm and len(target_norm) >= 3:
                partial.append(path)
        pool = exact or sorted(partial, key=lambda p: len(p.stem))
        return pool[0] if pool else None

    def read_note(self, name_or_path: str, max_chars: int = 8000) -> dict:
        path = self._resolve_note_path(name_or_path)
        if path is None:
            return {"status": "not_found", "error": f"nota não encontrada: {name_or_path}"}
        text = path.read_text(encoding="utf-8", errors="ignore")
        truncated = len(text) > max_chars
        rel = path.relative_to(self.root).as_posix()
        return {
            "status": "ok",
            "title": path.stem,
            "path": rel,
            "content": text[:max_chars] + ("\n… [truncado]" if truncated else ""),
            "truncated": truncated,
        }

    def _iter_markdown(self) -> Iterable[Path]:
        for path in self.root.rglob("*.md"):
            parts = set(path.relative_to(self.root).parts[:-1])
            if parts & _IGNORED_DIRS:
                continue
            yield path

    def search_notes(self, query: str, limit: int = 8) -> list[dict]:
        terms = [t for t in normalize(query).split() if len(t) >= 2]
        if not terms:
            return []
        scored: list[tuple[float, Path, str, str]] = []
        for path in self._iter_markdown():
            try:
                text = path.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            content_norm = normalize(text)
            score = 0.0
            for term in terms:
                count = content_norm.count(term)
                if count == 0:
                    continue
                score += min(count, 6) * 1.0
                if term in normalize(path.stem):
                    score += 5.0
                if term in normalize(path.parent.name):
                    score += 0.5
            if score <= 0:
                continue
            raw_lines = text.splitlines()
            snippet = ""
            first = terms[0]
            for line in raw_lines:
                if first in normalize(line) and line.strip() and not line.startswith("---"):
                    snippet = line.strip()[:180]
                    break
            if not snippet:
                snippet = " ".join(l.strip() for l in raw_lines if l.strip() and not l.startswith("---"))[:180]
            scored.append((score, path, snippet, path.relative_to(self.root).as_posix()))
        scored.sort(key=lambda item: (-item[0], item[3]))
        return [
            {"note": f"[[{path.stem}]]", "path": rel, "snippet": snippet}
            for _, path, snippet, rel in scored[:limit]
        ]

    # ------------------------------------------------------------------ memória
    def read_memory(self) -> str:
        path = self.root / MEMORY_FILE
        if not path.exists():
            return ""
        return path.read_text(encoding="utf-8", errors="ignore")

    def read_profile(self) -> str:
        path = self.root / PROFILE_FILE
        if not path.exists():
            return ""
        return _strip_frontmatter(path.read_text(encoding="utf-8", errors="ignore")).strip()

    def remember(self, fact: str, category: str = "Outros") -> dict:
        fact = _one_line(fact)
        if len(fact) < 3:
            return {"status": "error", "error": "fato muito curto"}
        cat_norm = normalize(category)
        cat = _CATEGORY_ALIASES.get(cat_norm)
        if cat is None or cat == "Outros":
            # categoria genérica (ou padrão): tenta inferir pelo texto do fato
            fact_norm = normalize(fact)
            guessed = None
            if any(
                k in fact_norm
                for k in ("prefiro", "prefere", "gosto", "gosta", "odeio", "odeia", "nao gosto", "nao gosta", "favorit", "adoro", "detesto")
            ):
                guessed = "Preferências"
            elif any(k in fact_norm for k in ("sempre", "todo dia", "toda ", "costumo", "rotina", "habitualmente")):
                guessed = "Rotinas"
            if guessed:
                cat = guessed
            elif cat is None:
                cat = "Fatos"
            else:
                cat = "Outros"
        path = self.root / MEMORY_FILE
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(self._memory_content(), encoding="utf-8")
        text = path.read_text(encoding="utf-8")
        # deduplicação simples: compara o fato sem a data
        fact_norm = normalize(fact)
        for line in text.splitlines():
            if line.startswith("- "):
                existing = normalize(line[2:].split(" — _")[0])
                if existing == fact_norm or (len(fact_norm) > 12 and fact_norm in existing):
                    return {"status": "ok", "saved": False, "summary": "Já estava na memória.", "category": cat, "fact": fact}
        entry = f"- {fact} — _{date.today().isoformat()}_"
        lines = text.splitlines()
        heading = f"## {cat}"
        try:
            idx = next(i for i, l in enumerate(lines) if normalize(l) == normalize(heading))
        except StopIteration:
            lines += ["", heading, ""]
            idx = len(lines) - 2
        end = len(lines)
        for i in range(idx + 1, len(lines)):
            if lines[i].startswith("## "):
                end = i
                break
        insert_at = end
        while insert_at - 1 > idx and not lines[insert_at - 1].strip():
            insert_at -= 1
        lines.insert(insert_at, entry)
        if insert_at + 1 < len(lines) and lines[insert_at + 1].strip():
            lines.insert(insert_at + 1, "")
        path.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")
        return {"status": "ok", "saved": True, "summary": f"Memorizado em {cat}: {fact}", "category": cat, "fact": fact}

    # ---------------------------------------------------------------- conversas
    def append_conversation(self, role: str, text: str, when: datetime | None = None) -> None:
        text = _one_line(text)
        if not text:
            return
        when = when or datetime.now()
        label = "Você" if role == "user" else "Jarvis"
        folder = self.root / CONVERSATIONS_DIR
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{today_str(when.date())}.md"
        if not path.exists():
            path.write_text(
                "---\n"
                f"data: {today_str(when.date())}\n"
                "tags:\n"
                "  - conversa\n"
                "---\n"
                f"# 💬 Conversa — {human_date(when.date())}\n\n",
                encoding="utf-8",
            )
        with path.open("a", encoding="utf-8") as fh:
            fh.write(f"**{when.strftime('%H:%M')} {label}:** {text}\n\n")

    # ------------------------------------------------------------- prompt extra
    def context_for_prompt(self, max_chars: int = 6500) -> str:
        """Resumo do cofre para injetar nas instruções do sistema."""
        now = datetime.now()
        parts: list[str] = [
            "## Contexto atual (injetado automaticamente pelo sistema)",
            f"Agora: {human_date(now.date())}, {now.strftime('%H:%M')} (horário local do PC).",
        ]

        profile = self.read_profile()
        if profile:
            parts.append("### Perfil do usuário (05_Memoria/Perfil.md)\n" + profile[:1800])

        memory = self.read_memory()
        if memory:
            mem_body = _strip_frontmatter(memory).strip()
            mem_body = mem_body.replace("# 🧠 Memória de Longo Prazo", "").strip()
            parts.append("### Memória de longo prazo\n" + mem_body[:2200])

        daily = self.read_daily_note()
        if daily:
            parts.append("### Nota diária de hoje\n" + _strip_frontmatter(daily).strip()[:1800])

        try:
            today_tasks = self.list_tasks(scope="today")
            overdue = self.list_tasks(scope="overdue")
            if today_tasks or overdue:
                lines = [f"- [ ] {t['text']}" for t in today_tasks]
                lines += [f"- [ ] {t['text']} (atrasada, de {t['date']})" for t in overdue[:8]]
                parts.append("### Tarefas abertas (hoje e atrasadas)\n" + "\n".join(lines)[:1200])
        except Exception:
            pass

        try:
            projects_dir = self.root / PROJECTS_DIR
            if projects_dir.exists():
                names = sorted(p.stem for p in projects_dir.glob("*.md"))
                if names:
                    parts.append("### Projetos\n" + ", ".join(f"[[{n}]]" for n in names))
        except Exception:
            pass

        text = "\n\n".join(parts)
        if len(text) > max_chars:
            text = text[: max_chars - 40].rsplit("\n", 1)[0] + "\n… [contexto truncado]"
        return text


def _parse_date(value: str) -> date | None:
    raw = str(value or "").strip()
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y"):
        try:
            return datetime.strptime(raw[:10], fmt).date()
        except ValueError:
            continue
    return None
