"""Lembretes e timers persistentes (disparam mesmo depois de reiniciar o Jarvis)."""
from __future__ import annotations

import json
import re
import uuid
from dataclasses import asdict, dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path

from .registry import ToolRegistry

WEEKDAYS = ["segunda-feira", "terça-feira", "quarta-feira", "quinta-feira", "sexta-feira", "sábado", "domingo"]

_UNIT_RE = re.compile(
    r"(\d+(?:[.,]\d+)?)\s*(segundos?|segs?|minutos?|mins?|horas?|hrs?|dias?|s|m|h|d)(?![a-z])",
    re.IGNORECASE,
)


# ------------------------------------------------------------------ parsing
def parse_duration(text: str) -> timedelta:
    """Converte '5 minutos', '1h30min', '10m', '90' (segundos) em timedelta."""
    raw = str(text or "").strip().lower()
    if not raw:
        raise ValueError("duração vazia")
    if re.fullmatch(r"\d+(?:[.,]\d+)?", raw):
        return timedelta(seconds=float(raw.replace(",", ".")))
    cleaned = raw.replace(" e ", " ").replace(",", ".")
    matches = _UNIT_RE.findall(cleaned)
    if not matches:
        raise ValueError(f"não entendi a duração '{text}'. Exemplos: '5 minutos', '1h30min', '90s'.")
    total = 0.0
    for number, unit in matches:
        value = float(number)
        unit = unit.lower()
        if unit.startswith("s"):
            total += value
        elif unit.startswith("m"):
            total += value * 60
        elif unit.startswith("h"):
            total += value * 3600
        elif unit.startswith("d"):
            total += value * 86400
    if total <= 0:
        raise ValueError("a duração precisa ser maior que zero")
    return timedelta(seconds=total)


def parse_when(when: str, now: datetime | None = None) -> datetime:
    """Interpreta horários em linguagem natural simples e devolve datetime local.

    Aceita: ISO ('2026-12-20T14:30', '2026-12-20 14:30'), 'DD/MM/AAAA HH:MM',
    'HH:MM' (hoje ou amanhã se já passou), 'amanhã 08:00', relativo
    ('+10m', 'em 5 minutos', 'daqui a 2 horas', '30s').
    """
    now = now or datetime.now()
    raw = " ".join(str(when or "").strip().lower().split())
    if not raw:
        raise ValueError("horário vazio")

    # ---- relativo ---------------------------------------------------------
    rel = raw
    for prefix in ("in ", "em ", "daqui a ", "daqui "):
        if rel.startswith(prefix):
            rel = rel[len(prefix) :].strip()
            break
    if raw.startswith("+") or _UNIT_RE.search(rel):
        stripped = rel.lstrip("+ ").strip()
        if re.fullmatch(r"\d+(?:[.,]\d+)?\s*\w+", stripped) or _UNIT_RE.search(stripped):
            return now + parse_duration(stripped)

    # ---- amanhã / hoje -----------------------------------------------------
    match = re.fullmatch(r"(amanha|amanhã|tomorrow|hoje|today)(?:\s+(?:as\s+|às\s+)?(\d{1,2})(?::|h)(\d{2})h?)?", raw)
    if match:
        word, hh, mm = match.groups()
        base = now.date() + (timedelta(days=1) if word in ("amanha", "amanhã", "tomorrow") else timedelta(0))
        hour = int(hh) if hh is not None else (9 if word not in ("hoje", "today") else now.hour)
        minute = int(mm) if mm is not None else (0 if hh is not None else (now.minute + 1) % 60)
        result = datetime.combine(base, time(hour, minute))
        if result <= now and word in ("hoje", "today"):
            result += timedelta(days=1)
        return result

    # ---- formatos absolutos ------------------------------------------------
    normalized = raw.replace("h", ":") if re.search(r"\d{1,2}h\d{2}", raw) else raw
    for fmt in (
        "%Y-%m-%dT%H:%M:%S",
        "%Y-%m-%dT%H:%M",
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M",
        "%Y-%m-%d",
        "%d/%m/%Y %H:%M:%S",
        "%d/%m/%Y %H:%M",
        "%d/%m/%Y",
    ):
        try:
            parsed = datetime.strptime(normalized[:19] if "%S" in fmt else normalized[:16] if "%H" in fmt else normalized[:10], fmt)
            return parsed
        except ValueError:
            continue

    # ---- apenas hora: 'HH:MM' / 'HHh' ---------------------------------------
    match = re.fullmatch(r"(\d{1,2})(?::|h)(\d{2})h?", raw) or re.fullmatch(r"(\d{1,2})h", raw)
    if match:
        hour = int(match.group(1))
        minute = int(match.group(2)) if match.lastindex and match.lastindex >= 2 and match.group(2) else 0
        if not (0 <= hour <= 23 and 0 <= minute <= 59):
            raise ValueError(f"horário inválido: {when}")
        result = datetime.combine(now.date(), time(hour, minute))
        if result <= now:
            result += timedelta(days=1)
        return result

    raise ValueError(
        f"não entendi o horário '{when}'. Use ISO (2026-12-20T14:30), 'HH:MM', 'amanhã 08:00' ou '+10m'."
    )


def human_when(due: datetime, now: datetime | None = None) -> str:
    now = now or datetime.now()
    delta = due - now
    day_label = WEEKDAYS[due.weekday()]
    if due.date() == now.date():
        base = f"hoje às {due.strftime('%H:%M')}"
    elif due.date() == (now + timedelta(days=1)).date():
        base = f"amanhã ({day_label}) às {due.strftime('%H:%M')}"
    else:
        base = f"{day_label}, {due.strftime('%d/%m/%Y às %H:%M')}"
    if 0 < delta.total_seconds() < 3600 and delta.total_seconds() >= 40:
        mins = int(round(delta.total_seconds() / 60))
        base += f" (em ~{mins} min)"
    return base


# ------------------------------------------------------------------ store
@dataclass
class Reminder:
    id: str
    text: str
    due: str  # ISO local
    kind: str = "reminder"  # reminder | timer | brief
    created: str = ""

    @property
    def due_dt(self) -> datetime:
        return datetime.fromisoformat(self.due)


class ReminderStore:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._items: list[Reminder] = []
        self.load()

    def load(self) -> None:
        if not self.path.exists():
            self._items = []
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            self._items = [Reminder(**item) for item in raw]
        except Exception:
            self._items = []

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            json.dumps([asdict(r) for r in self._items], ensure_ascii=False, indent=2), encoding="utf-8"
        )

    def add(self, text: str, due: datetime, kind: str = "reminder") -> Reminder:
        reminder = Reminder(
            id=uuid.uuid4().hex[:6],
            text=" ".join(str(text).split()),
            due=due.replace(microsecond=0).isoformat(),
            kind=kind,
            created=datetime.now().replace(microsecond=0).isoformat(),
        )
        self._items.append(reminder)
        self.save()
        return reminder

    def pending(self) -> list[Reminder]:
        return sorted(self._items, key=lambda r: r.due)

    def cancel(self, id_or_text: str) -> Reminder | None:
        key = str(id_or_text or "").strip().lower()
        if not key:
            return None
        for item in list(self._items):
            if item.id == key:
                self._items.remove(item)
                self.save()
                return item
        normalized = _norm(key)
        for item in list(self._items):
            if normalized in _norm(item.text):
                self._items.remove(item)
                self.save()
                return item
        return None

    def pop_due(self, now: datetime | None = None) -> list[Reminder]:
        now = now or datetime.now()
        due_now = [r for r in self._items if r.due_dt <= now]
        if due_now:
            self._items = [r for r in self._items if r.due_dt > now]
            self.save()
        return sorted(due_now, key=lambda r: r.due)

    def has_kind_on(self, kind: str, day: date) -> bool:
        return any(r.kind == kind and r.due_dt.date() == day for r in self._items)


def _norm(text: str) -> str:
    from ..memory.vault import normalize

    return normalize(text)


# ------------------------------------------------------------------ tools
def register(registry: ToolRegistry) -> None:
    def _store() -> ReminderStore | None:
        store = registry.ctx.reminders
        if store is None:
            store = ReminderStore(registry.ctx.config.reminders_file)
            registry.ctx.reminders = store
        return store

    @registry.tool(
        description=(
            "Cria um lembrete que o Jarvis vai avisar em voz alta na hora marcada (e mostra "
            "notificação). 'when' aceita: ISO local ('2026-12-20T14:30'), 'HH:MM' (hoje ou amanhã), "
            "'amanhã 08:00', ou relativo ('+10m', 'em 2 horas', 'daqui a 30 minutos')."
        ),
        parameters={
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "O que o Jarvis deve lembrar/avisar."},
                "when": {"type": "string", "description": "Quando avisar (ISO, HH:MM, 'amanhã 08:00' ou '+10m')."},
            },
            "required": ["text", "when"],
        },
    )
    def set_reminder(text: str, when: str, **_) -> dict:
        store = _store()
        if not str(text or "").strip():
            return {"status": "error", "error": "texto do lembrete vazio"}
        try:
            due = parse_when(when)
        except ValueError as exc:
            return {"status": "error", "error": str(exc)}
        if due <= datetime.now() - timedelta(seconds=5):
            return {"status": "error", "error": f"esse horário já passou ({due.strftime('%d/%m %H:%M')})."}
        reminder = store.add(text, due, kind="reminder")
        return {
            "status": "ok",
            "summary": f"Lembrete criado para {human_when(due)}: {reminder.text}",
            "id": reminder.id,
            "due": reminder.due,
            "due_human": human_when(due),
        }

    @registry.tool(
        description=(
            "Inicia um timer (contagem regressiva). 'duration' aceita '5 minutos', '1h30min', '90s' "
            "ou segundos em número ('300'). 'label' é o assunto opcional (ex.: 'macarrão')."
        ),
        parameters={
            "type": "object",
            "properties": {
                "duration": {"type": "string", "description": "Duração do timer, ex.: '5 minutos', '10m', '1h'."},
                "label": {"type": "string", "description": "Assunto do timer (opcional)."},
            },
            "required": ["duration"],
        },
    )
    def set_timer(duration: str, label: str = "", **_) -> dict:
        store = _store()
        try:
            delta = parse_duration(duration)
        except ValueError as exc:
            return {"status": "error", "error": str(exc)}
        if delta.total_seconds() < 3:
            return {"status": "error", "error": "o timer precisa ter pelo menos 3 segundos"}
        if delta.total_seconds() > 7 * 86400:
            return {"status": "error", "error": "timer máximo: 7 dias"}
        text = f"Timer concluído: {label.strip()}" if str(label or "").strip() else "Tempo do timer esgotado!"
        reminder = store.add(text, datetime.now() + delta, kind="timer")
        return {
            "status": "ok",
            "summary": f"Timer de {duration} iniciado. Aviso às {reminder.due_dt.strftime('%H:%M:%S')}.",
            "id": reminder.id,
            "due": reminder.due,
        }

    @registry.tool(
        description="Lista os lembretes e timers pendentes, com id e horário.",
        parameters={"type": "object", "properties": {}, "required": []},
    )
    def list_reminders(**_) -> dict:
        store = _store()
        now = datetime.now()
        items = [
            {"id": r.id, "text": r.text, "due": r.due, "kind": r.kind, "when": human_when(r.due_dt, now)}
            for r in store.pending()
        ]
        return {"status": "ok", "count": len(items), "reminders": items}

    @registry.tool(
        description="Cancela um lembrete ou timer pendente pelo id OU por parte do texto (ex.: 'remédio').",
        parameters={
            "type": "object",
            "properties": {
                "id_or_text": {"type": "string", "description": "Id do lembrete ou parte do texto."},
            },
            "required": ["id_or_text"],
        },
    )
    def cancel_reminder(id_or_text: str, **_) -> dict:
        store = _store()
        removed = store.cancel(id_or_text)
        if removed is None:
            return {"status": "not_found", "error": f"nenhum lembrete pendente corresponde a '{id_or_text}'"}
        return {"status": "ok", "summary": f"Lembrete cancelado: {removed.text}", "id": removed.id}
