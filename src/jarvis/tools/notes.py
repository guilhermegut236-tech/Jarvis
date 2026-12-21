"""Ferramentas do cofre Obsidian: notas diárias, tarefas, notas, busca e memória."""
from __future__ import annotations

from datetime import date as _date
from datetime import datetime

from .registry import ToolRegistry


def _parse_day(value: str | None) -> _date | None:
    if not value:
        return None
    raw = str(value).strip()[:10]
    for fmt in ("%Y-%m-%d", "%d/%m/%Y"):
        try:
            return datetime.strptime(raw, fmt).date()
        except ValueError:
            continue
    raise ValueError(f"data inválida: {value}. Use AAAA-MM-DD.")


def register(registry: ToolRegistry) -> None:
    vault = registry.ctx.vault

    @registry.tool(
        description=(
            "Lê a nota diária do cofre Obsidian (a de hoje por padrão, ou uma data AAAA-MM-DD). "
            "Contém foco do dia, tarefas, notas e conversas."
        ),
        parameters={
            "type": "object",
            "properties": {
                "date": {"type": "string", "description": "Data no formato AAAA-MM-DD (opcional; padrão hoje)."},
            },
            "required": [],
        },
    )
    def daily_note_read(date: str | None = None, **_) -> dict:
        try:
            day = _parse_day(date)
        except ValueError as exc:
            return {"status": "error", "error": str(exc)}
        content = vault.read_daily_note(day)
        if not content:
            return {"status": "not_found", "error": f"não existe nota diária para {day or 'hoje'} ainda."}
        return {"status": "ok", "date": (day or _date.today()).isoformat(), "content": content[:7000]}

    @registry.tool(
        description=(
            "Acrescenta texto a uma seção da nota diária do cofre (padrão: seção 'Notas'). "
            "Seções comuns: 'Foco do dia', 'Tarefas', 'Notas', 'Conversas com o Jarvis'. "
            "Use para registrar resumos, ideias, acontecimentos do dia."
        ),
        parameters={
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "Texto a adicionar (uma ou mais linhas)."},
                "section": {"type": "string", "description": "Seção da nota diária (padrão: 'Notas')."},
                "bullets": {"type": "boolean", "description": "true para adicionar como itens '- ...'."},
                "date": {"type": "string", "description": "Data AAAA-MM-DD (padrão: hoje)."},
            },
            "required": ["text"],
        },
    )
    def daily_note_append(
        text: str, section: str = "Notas", bullets: bool = False, date: str | None = None, **_
    ) -> dict:
        try:
            day = _parse_day(date)
        except ValueError as exc:
            return {"status": "error", "error": str(exc)}
        if not str(text or "").strip():
            return {"status": "error", "error": "texto vazio"}
        vault.append_to_section(day or _date.today(), section or "Notas", text, bullets=bool(bullets))
        return {"status": "ok", "summary": f"Anotado em '{section or 'Notas'}' na nota diária.", "section": section}

    @registry.tool(
        description=(
            "Adiciona uma tarefa à nota diária do cofre (seção 'Tarefas'). 'due' é a data limite "
            "AAAA-MM-DD (opcional; se informada, a tarefa vai para a nota diária daquela data). "
            "'priority' pode ser alta, media ou baixa. 'project' é o nome de uma nota de projeto (opcional)."
        ),
        parameters={
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "Descrição curta da tarefa."},
                "due": {"type": "string", "description": "Data limite AAAA-MM-DD (opcional)."},
                "priority": {"type": "string", "enum": ["alta", "media", "baixa"], "description": "Prioridade (opcional)."},
                "project": {"type": "string", "description": "Projeto relacionado (opcional)."},
            },
            "required": ["title"],
        },
    )
    def add_task(title: str, due: str | None = None, priority: str | None = None, project: str | None = None, **_) -> dict:
        return vault.add_task(title, due=due, priority=priority, project=project)

    @registry.tool(
        description=(
            "Lista as tarefas das notas diárias. 'scope': 'today' (só hoje, padrão), 'week' (próximos "
            "7 dias), 'overdue' (atrasadas de dias anteriores) ou 'all' (todas). "
            "Use include_done=true para incluir as concluídas."
        ),
        parameters={
            "type": "object",
            "properties": {
                "scope": {"type": "string", "enum": ["today", "week", "overdue", "all"], "description": "Período das tarefas."},
                "include_done": {"type": "boolean", "description": "Incluir tarefas concluídas."},
            },
            "required": [],
        },
    )
    def list_tasks(scope: str = "today", include_done: bool = False, **_) -> dict:
        scope = scope if scope in ("today", "week", "overdue", "all") else "today"
        tasks = vault.list_tasks(scope=scope, include_done=bool(include_done))
        return {"status": "ok", "scope": scope, "count": len(tasks), "tasks": tasks}

    @registry.tool(
        description=(
            "Marca uma tarefa como concluída (procura pela descrição na nota de hoje e depois nas "
            "outras notas diárias). Ex.: complete_task(query='comprar pão')."
        ),
        parameters={
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Parte do texto da tarefa a concluir."},
            },
            "required": ["query"],
        },
        risk="safe",
    )
    def complete_task(query: str, **_) -> dict:
        return vault.complete_task(query)

    @registry.tool(
        description=(
            "Cria uma nota nova no cofre Obsidian (ou acrescenta conteúdo a uma existente). "
            "Pastas: '00_Inbox' (padrão, capturas rápidas), '02_Projetos', '03_Conhecimento', "
            "'05_Memoria', '06_Tarefas', '07_Sistema'. Use [[Wikilinks]] no conteúdo para conectar notas."
        ),
        parameters={
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "Título da nota (vira o nome do arquivo)."},
                "content": {"type": "string", "description": "Conteúdo Markdown da nota."},
                "folder": {"type": "string", "description": "Pasta do cofre (padrão '00_Inbox')."},
                "tags": {"type": "array", "items": {"type": "string"}, "description": "Tags do Obsidian (opcional)."},
            },
            "required": ["title"],
        },
    )
    def create_note(title: str, content: str = "", folder: str = "00_Inbox", tags: list[str] | None = None, **_) -> dict:
        return vault.create_note(title, content=content, folder=folder, tags=tags)

    @registry.tool(
        description="Lê uma nota do cofre pelo título (ex.: 'Jarvis', 'Memoria de Longo Prazo') ou caminho relativo.",
        parameters={
            "type": "object",
            "properties": {
                "title_or_path": {"type": "string", "description": "Título da nota ou caminho dentro do cofre."},
                "max_chars": {"type": "integer", "description": "Máximo de caracteres (padrão 6000)."},
            },
            "required": ["title_or_path"],
        },
    )
    def read_note(title_or_path: str, max_chars: int = 6000, **_) -> dict:
        return vault.read_note(title_or_path, max_chars=max(500, min(int(max_chars or 6000), 20000)))

    @registry.tool(
        description=(
            "Pesquisa por texto em TODAS as notas do cofre Obsidian (diárias, memória, projetos, "
            "conhecimento, conversas). Use ANTES de responder perguntas sobre o usuário, projetos, "
            "compromissos ou qualquer informação que possa estar anotada."
        ),
        parameters={
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Palavras-chave a procurar."},
                "limit": {"type": "integer", "description": "Máximo de notas retornadas (padrão 8)."},
            },
            "required": ["query"],
        },
    )
    def search_notes(query: str, limit: int = 8, **_) -> dict:
        results = vault.search_notes(query, limit=max(1, min(int(limit or 8), 20)))
        return {
            "status": "ok",
            "query": query,
            "count": len(results),
            "results": results,
            "note": "" if results else "Nada encontrado no cofre. Tente sinônimos ou termos mais simples.",
        }

    @registry.tool(
        description=(
            "Salva um fato DURADOURO sobre o usuário na memória de longo prazo do cofre "
            "(05_Memoria/Memoria de Longo Prazo.md). Use quando ele pedir para lembrar de algo, "
            "revelar preferência, rotina, pessoa importante, projeto ou fato pessoal. Categorias: "
            "Preferências, Fatos, Pessoas, Projetos, Rotinas, Outros. Não salve trivialidades nem "
            "dados sensíveis (senhas, documentos)."
        ),
        parameters={
            "type": "object",
            "properties": {
                "fact": {"type": "string", "description": "Fato curto em terceira pessoa, ex.: 'Prefere café sem açúcar'."},
                "category": {
                    "type": "string",
                    "enum": ["Preferências", "Fatos", "Pessoas", "Projetos", "Rotinas", "Outros"],
                    "description": "Categoria do fato.",
                },
            },
            "required": ["fact"],
        },
    )
    def remember(fact: str, category: str = "Outros", **_) -> dict:
        return vault.remember(fact, category)

    @registry.tool(
        description="Lê a memória de longo prazo completa atualizada (preferências, fatos, pessoas, projetos, rotinas).",
        parameters={"type": "object", "properties": {}, "required": []},
    )
    def read_memory(**_) -> dict:
        text = vault.read_memory()
        return {"status": "ok", "content": text[:6000] if text else "(memória vazia)"}
