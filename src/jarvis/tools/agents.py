"""Agentes persistentes: tarefas recorrentes que o Jarvis roda por iniciativa própria.

Cada agente tem nome, tarefa (instruções) e intervalo. Quando vence, o runtime
manda a tarefa como um turno de "pensamento" (com ferramentas): o Jarvis fala o
resultado relevante ou fica em silêncio (sentinela NADA_RELEVANTE, tratado no
pipeline). Os agentes ficam em data/agents.json e sobrevivem a reinícios.
"""
from __future__ import annotations

import json
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from pathlib import Path

from .registry import ToolRegistry
from .timers import human_when, parse_duration

MIN_INTERVAL = timedelta(minutes=5)
MAX_INTERVAL = timedelta(days=1)


# ------------------------------------------------------------------ store
@dataclass
class Agent:
    id: str
    name: str
    task: str
    interval: str  # forma humana ("30 minutos")
    interval_seconds: int
    next_run: str  # ISO local
    last_run: str = ""
    created: str = ""

    @property
    def due_dt(self) -> datetime:
        return datetime.fromisoformat(self.next_run)


class AgentStore:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._items: list[Agent] = []
        self.load()

    def load(self) -> None:
        if not self.path.exists():
            self._items = []
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            self._items = [Agent(**item) for item in raw]
        except Exception:
            self._items = []

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            json.dumps([asdict(a) for a in self._items], ensure_ascii=False, indent=2), encoding="utf-8"
        )

    def all(self) -> list[Agent]:
        return sorted(self._items, key=lambda a: a.name)

    def add(self, name: str, task: str, interval: str, interval_seconds: int) -> Agent:
        now = datetime.now()
        agent = Agent(
            id=uuid.uuid4().hex[:6],
            name=" ".join(str(name).split()),
            task=" ".join(str(task).split()),
            interval=str(interval).strip(),
            interval_seconds=int(interval_seconds),
            next_run=(now + timedelta(seconds=interval_seconds)).replace(microsecond=0).isoformat(),
            created=now.replace(microsecond=0).isoformat(),
        )
        self._items.append(agent)
        self.save()
        return agent

    def find(self, id_or_name: str) -> Agent | None:
        key = str(id_or_name or "").strip().lower()
        if not key:
            return None
        for item in self._items:
            if item.id == key:
                return item
        from ..memory.vault import normalize

        for item in self._items:
            if key in normalize(item.name):
                return item
        return None

    def remove(self, id_or_name: str) -> Agent | None:
        agent = self.find(id_or_name)
        if agent is None:
            return None
        self._items.remove(agent)
        self.save()
        return agent

    def pop_due(self, now: datetime | None = None) -> list[Agent]:
        """Retira os vencidos e remarca o próximo ciclo (recurrem para sempre)."""
        now = now or datetime.now()
        due = [a for a in self._items if a.due_dt <= now]
        for a in due:
            a.last_run = now.replace(microsecond=0).isoformat()
            a.next_run = (now + timedelta(seconds=a.interval_seconds)).replace(microsecond=0).isoformat()
        if due:
            self.save()
        return sorted(due, key=lambda a: a.name)


# ------------------------------------------------------------------ tools
def register(registry: ToolRegistry) -> None:
    def _store() -> AgentStore:
        store = registry.ctx.agents
        if store is None:
            store = AgentStore(registry.ctx.config.agents_file)
            registry.ctx.agents = store
        return store

    @registry.tool(
        description=(
            "Cria um agente persistente: uma tarefa que o Jarvis executa sozinho a cada intervalo "
            "(pensa com ferramentas, fala o resultado relevante e fica em silêncio se não houver nada). "
            "'every' aceita '30 minutos', '1h', '2h30m' (mínimo 5 minutos, máximo 24 horas). "
            "A 'task' deve dizer o que verificar e quando vale avisar o usuário."
        ),
        parameters={
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Nome curto do agente (ex.: 'monitor-cpu', 'agua')."},
                "task": {"type": "string", "description": "O que o agente deve fazer a cada execução."},
                "every": {"type": "string", "description": "Intervalo, ex.: '30 minutos', '1h'."},
            },
            "required": ["name", "task", "every"],
        },
    )
    def create_agent(name: str, task: str, every: str, **_) -> dict:
        store = _store()
        name = " ".join(str(name or "").split())
        task = " ".join(str(task or "").split())
        if not name or not task:
            return {"status": "error", "error": "informe nome e tarefa do agente"}
        try:
            delta = parse_duration(every)
        except ValueError as exc:
            return {"status": "error", "error": str(exc)}
        if delta < MIN_INTERVAL:
            return {"status": "error", "error": "o intervalo do agente precisa ter pelo menos 5 minutos (para não gastar cota à toa)"}
        if delta > MAX_INTERVAL:
            return {"status": "error", "error": "o intervalo do agente é de no máximo 24 horas"}
        if store.find(name) is not None:
            return {"status": "error", "error": f"já existe um agente chamado '{name}'"}
        agent = store.add(name, task, every, int(delta.total_seconds()))
        return {
            "status": "ok",
            "summary": (
                f"Agente '{agent.name}' criado: roda a cada {agent.interval}; "
                f"primeira execução {human_when(agent.due_dt)}."
            ),
            "id": agent.id,
            "next_run": agent.next_run,
            "next_run_human": human_when(agent.due_dt),
        }

    @registry.tool(
        description="Lista os agentes persistentes (nome, tarefa, intervalo e próxima execução).",
        parameters={"type": "object", "properties": {}, "required": []},
    )
    def list_agents(**_) -> dict:
        store = _store()
        items = [
            {
                "id": a.id,
                "name": a.name,
                "task": a.task,
                "every": a.interval,
                "next_run": a.next_run,
                "next_run_human": human_when(a.due_dt),
                "last_run": a.last_run,
            }
            for a in store.all()
        ]
        return {"status": "ok", "count": len(items), "agents": items}

    @registry.tool(
        description="Remove um agente persistente pelo nome OU id (para a tarefa recorrente).",
        parameters={
            "type": "object",
            "properties": {"id_or_name": {"type": "string", "description": "Nome ou id do agente."}},
            "required": ["id_or_name"],
        },
    )
    def remove_agent(id_or_name: str, **_) -> dict:
        store = _store()
        removed = store.remove(id_or_name)
        if removed is None:
            return {"status": "not_found", "error": f"nenhum agente corresponde a '{id_or_name}'"}
        return {"status": "ok", "summary": f"Agente '{removed.name}' removido.", "id": removed.id}