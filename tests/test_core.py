"""Testes do núcleo do Jarvis (sem rede e sem chave de API).

Execute com:
    .venv\\Scripts\\python -m unittest discover -s tests -v
"""
from __future__ import annotations

import asyncio
import json
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace as NS

import jarvis.config as jc
from jarvis.config import JarvisConfig, ensure_dirs
from jarvis.core.bus import EventBus
from jarvis.memory.vault import ObsidianVault
from jarvis.tools import build_registry, make_context
from jarvis.tools.timers import ReminderStore, parse_duration, parse_when


class BaseCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self._old_data, self._old_log = jc.DATA_DIR, jc.LOG_DIR
        jc.DATA_DIR = self.root / "data"
        jc.LOG_DIR = self.root / "logs"
        self.cfg = JarvisConfig()
        self.cfg.memory.vault_path = str(self.root / "vault")
        self.cfg.brain.api_key = ""
        self.cfg.automation.morning_brief_at = ""
        ensure_dirs(self.cfg)
        self.vault = ObsidianVault(self.cfg.vault_dir)
        self.vault.ensure_structure("Alex")
        self.bus = EventBus()
        self.events: list[dict] = []
        self.bus.subscribe("*", lambda event: self.events.append(event))
        self.ctx = make_context(self.cfg, self.vault, self.bus)
        self.registry = build_registry(self.ctx)

    def tearDown(self) -> None:
        jc.DATA_DIR, jc.LOG_DIR = self._old_data, self._old_log
        self.tmp.cleanup()

    def run_tool(self, name: str, args: dict | None = None) -> dict:
        return asyncio.run(self.registry.execute(name, args or {}))

    def event_types(self) -> list[str]:
        return [e["type"] for e in self.events]


# ====================================================================== cofre
class VaultTests(BaseCase):
    def test_structure_and_config(self) -> None:
        root = self.vault.root
        for rel in (
            "Home.md",
            "01_Diarias",
            "04_Conversas",
            "05_Memoria/Perfil.md",
            "05_Memoria/Memoria de Longo Prazo.md",
            "06_Tarefas/Tarefas.md",
            ".obsidian/daily-notes.json",
            "Templates/Nota Diária.md",
            "Anexos/Capturas",
        ):
            self.assertTrue((root / rel).exists(), rel)
        data = json.loads((root / ".obsidian" / "daily-notes.json").read_text(encoding="utf-8"))
        self.assertEqual(data["folder"], "01_Diarias")
        self.assertEqual(self.vault.ensure_structure("Alex"), [])

    def test_tasks_clean_template_marker(self) -> None:
        res = self.vault.add_task("Comprar pão", priority="alta")
        self.assertEqual(res["status"], "ok")
        text = self.vault.read_daily_note()
        self.assertIn("- [ ] Comprar pão (prioridade: alta)", text)
        section = text.split("## Tarefas")[1].split("## ")[0]
        self.assertNotIn("- \n", section)
        tasks = self.vault.list_tasks(scope="today")
        self.assertEqual([t["text"] for t in tasks], ["Comprar pão (prioridade: alta)"])

        self.vault.add_task("Estudar Python")
        tasks = self.vault.list_tasks(scope="today")
        self.assertEqual([t["text"] for t in tasks], ["Comprar pão (prioridade: alta)", "Estudar Python"])

        done = self.vault.complete_task("pão")
        self.assertEqual(done["status"], "ok")
        self.assertEqual(len(self.vault.list_tasks(scope="today")), 1)
        self.assertEqual(len(self.vault.list_tasks(scope="today", include_done=True)), 2)
        self.assertEqual(self.vault.complete_task("inexistente")["status"], "not_found")

    def test_append_forms_and_memory(self) -> None:
        self.vault.append_to_section(None, "Foco do dia", "Terminar o Jarvis", bullets=True)
        self.vault.append_to_section(None, "Notas", "linha 1\nlinha 2")
        self.vault.append_to_section(None, "Conversas com o Jarvis", "- resumo do dia")
        text = self.vault.read_daily_note()
        self.assertIn("## Foco do dia\n- Terminar o Jarvis", text)
        self.assertIn("linha 1\nlinha 2", text)
        self.assertIn("## Conversas com o Jarvis\n- resumo do dia", text)

        r1 = self.vault.remember("Prefere café sem açúcar")
        self.assertTrue(r1["saved"])
        self.assertEqual(r1["category"], "Preferências")
        r2 = self.vault.remember("Prefere café sem açúcar")
        self.assertFalse(r2["saved"])
        self.vault.remember("Tem uma irmã chamada Ana", "Pessoas")
        mem = self.vault.read_memory()
        self.assertEqual(mem.count("Prefere café sem açúcar"), 1)
        self.assertIn("Ana", mem.split("## Pessoas")[1].split("## ")[0])

        self.vault.create_note("Receita de bolo", "Misture farinha e açúcar.", folder="03_Conhecimento", tags=["receita"])
        res = self.vault.search_notes("farinha")
        self.assertTrue(any("Receita de bolo" in r["note"] for r in res))
        bad = self.vault.create_note("X", "y", folder="../../fora")
        self.assertEqual(bad["status"], "error")

        self.vault.append_conversation("user", "Olá Jarvis")
        self.vault.append_conversation("model", "Olá, senhor.")
        conv = (self.vault.root / "04_Conversas" / f"{datetime.now().date().isoformat()}.md").read_text(encoding="utf-8")
        self.assertIn("Você:** Olá Jarvis", conv)
        self.assertIn("Jarvis:** Olá, senhor.", conv)
        ctx = self.vault.context_for_prompt()
        self.assertIn("Contexto atual", ctx)
        self.assertIn("Alex", ctx)

    def test_notes_tools(self) -> None:
        r = self.run_tool("add_task", {"title": "Pagar conta", "priority": "alta"})
        self.assertEqual(r["status"], "ok")
        listed = self.run_tool("list_tasks", {"scope": "today"})
        self.assertEqual(listed["count"], 1)
        done = self.run_tool("complete_task", {"query": "pagar"})
        self.assertEqual(done["status"], "ok")
        appended = self.run_tool("daily_note_append", {"text": "Ideia nova", "section": "Notas"})
        self.assertEqual(appended["status"], "ok")
        daily = self.run_tool("daily_note_read", {})
        self.assertIn("Ideia nova", daily["content"])
        created = self.run_tool("create_note", {"title": "Projeto X", "content": "Detalhes", "folder": "02_Projetos"})
        self.assertEqual(created["status"], "ok")
        read = self.run_tool("read_note", {"title_or_path": "Projeto X"})
        self.assertIn("Detalhes", read["content"])
        found = self.run_tool("search_notes", {"query": "detalhes"})
        self.assertGreaterEqual(found["count"], 1)
        rem = self.run_tool("remember", {"fact": "Gosta de música clássica", "category": "Preferências"})
        self.assertEqual(rem["status"], "ok")
        mem = self.run_tool("read_memory", {})
        self.assertIn("música clássica", mem["content"])


# ====================================================================== registro
class RegistryTests(BaseCase):
    def test_two_step_confirmation(self) -> None:
        @self.registry.tool(
            name="perigoso",
            description="teste",
            parameters={"type": "object", "properties": {"x": {"type": "string"}}, "required": ["x"]},
            risk="confirm",
        )
        def perigoso(x, confirmed=False, **_):
            return {"status": "ok", "x": x, "confirmed": confirmed}

        r1 = self.run_tool("perigoso", {"x": "a"})
        self.assertEqual(r1["status"], "needs_confirmation")
        r2 = self.run_tool("perigoso", {"x": "b", "confirmed": True})
        self.assertEqual(r2["status"], "not_confirmed")
        r3 = self.run_tool("perigoso", {"x": "a", "confirmed": True})
        self.assertEqual(r3["status"], "ok")
        self.assertEqual(r3["x"], "a")
        r4 = self.run_tool("perigoso", {"x": "a", "confirmed": True})
        self.assertEqual(r4["status"], "not_confirmed")

        types = self.event_types()
        self.assertIn("tool_pending", types)
        self.assertIn("tool_started", types)
        self.assertIn("tool_finished", types)
        audit = self.cfg.audit_file.read_text(encoding="utf-8").strip().splitlines()
        self.assertGreaterEqual(len(audit), 4)
        self.assertEqual(json.loads(audit[0])["status"], "pending")

    def test_unknown_tool_and_missing_args(self) -> None:
        self.assertEqual(self.run_tool("nao_existe")["status"], "error")
        self.assertEqual(self.run_tool("type_text", {})["status"], "error")

    def test_schemas_are_consistent(self) -> None:
        names = self.registry.names()
        self.assertGreaterEqual(len(names), 45)
        for item in self.registry.declarations():
            self.assertTrue(item["name"])
            self.assertTrue(item["description"])
            props = item["parameters"]["properties"]
            self.assertEqual(set(item["parameters"].get("required", [])) - set(props), set())
        openai = self.registry.openai_declarations()
        self.assertEqual(len(openai), len(names))
        self.assertEqual(openai[0]["type"], "function")


# ====================================================================== timers
class TimerTests(BaseCase):
    def test_parse_duration(self) -> None:
        self.assertEqual(parse_duration("5 minutos"), timedelta(minutes=5))
        self.assertEqual(parse_duration("1h30min"), timedelta(hours=1, minutes=30))
        self.assertEqual(parse_duration("90"), timedelta(seconds=90))
        self.assertEqual(parse_duration("1 hora e 15 minutos"), timedelta(hours=1, minutes=15))
        self.assertEqual(parse_duration("2 dias"), timedelta(days=2))
        with self.assertRaises(ValueError):
            parse_duration("abc")

    def test_parse_when(self) -> None:
        now = datetime(2026, 12, 20, 14, 30, 0)
        self.assertEqual(parse_when("+10m", now), now + timedelta(minutes=10))
        self.assertEqual(parse_when("em 2 horas", now), now + timedelta(hours=2))
        self.assertEqual(parse_when("2026-12-21T09:15", now), datetime(2026, 12, 21, 9, 15))
        self.assertEqual(parse_when("amanhã 08:00", now), datetime(2026, 12, 21, 8, 0))
        self.assertEqual(parse_when("16:00", now), datetime(2026, 12, 20, 16, 0))
        self.assertEqual(parse_when("09:00", now), datetime(2026, 12, 21, 9, 0))
        self.assertEqual(parse_when("21/12/2026 10:30", now), datetime(2026, 12, 21, 10, 30))
        self.assertEqual(parse_when("hoje 18:45", now), datetime(2026, 12, 20, 18, 45))
        self.assertEqual(parse_when("30s", now), now + timedelta(seconds=30))
        with self.assertRaises(ValueError):
            parse_when("qualquer coisa", now)

    def test_tools_and_store(self) -> None:
        r = self.run_tool("set_timer", {"duration": "5 minutos", "label": "macarrão"})
        self.assertEqual(r["status"], "ok")
        store = self.ctx.reminders
        self.assertEqual(len(store.pending()), 1)
        self.assertIn("macarrão", store.pending()[0].text)
        self.assertEqual(self.run_tool("list_reminders")["count"], 1)
        self.assertEqual(store.pop_due(), [])

        due = store.pop_due(datetime.now() + timedelta(minutes=10))
        self.assertEqual(len(due), 1)
        self.assertEqual(len(store.pending()), 0)

        self.run_tool("set_timer", {"duration": "10 minutos", "label": "chá"})
        reloaded = ReminderStore(self.cfg.reminders_file)
        self.assertEqual(len(reloaded.pending()), 1)
        self.assertEqual(reloaded.pending()[0].text, "Timer concluído: chá")
        cancel = self.run_tool("cancel_reminder", {"id_or_text": "chá"})
        self.assertEqual(cancel["status"], "ok")
        self.assertEqual(self.run_tool("cancel_reminder", {"id_or_text": "nada"})["status"], "not_found")

        future = (datetime.now() + timedelta(days=3)).replace(hour=9, minute=0, second=0, microsecond=0)
        r3 = self.run_tool("set_reminder", {"text": "Consulta médica", "when": future.strftime("%Y-%m-%dT%H:%M")})
        self.assertEqual(r3["status"], "ok")
        self.assertIn("09:00", r3["due_human"])
        self.assertEqual(self.run_tool("set_reminder", {"text": "Passado", "when": "2020-01-01T10:00"})["status"], "error")
        self.assertEqual(self.run_tool("set_timer", {"duration": "1 segundo"})["status"], "error")
        self.assertEqual(self.ctx.reminders.pending()[0].kind, "reminder")


# ====================================================================== agentes persistentes
class AgentTests(BaseCase):
    def test_create_list_remove_and_reschedule(self) -> None:
        from jarvis.tools.agents import AgentStore

        r = self.run_tool(
            "create_agent", {"name": "agua", "task": "avise o usuário a beber água", "every": "30 minutos"}
        )
        self.assertEqual(r["status"], "ok")
        self.assertIn("agua", r["summary"])

        # nome duplicado e intervalo curto são recusados
        self.assertEqual(
            self.run_tool("create_agent", {"name": "agua", "task": "x", "every": "10 minutos"})["status"],
            "error",
        )
        self.assertEqual(
            self.run_tool("create_agent", {"name": "cpu", "task": "x", "every": "1 minuto"})["status"],
            "error",
        )
        self.assertEqual(
            self.run_tool("create_agent", {"name": "cpu", "task": "veja a cpu", "every": "1h"})["status"],
            "ok",
        )
        self.assertEqual(self.run_tool("list_agents")["count"], 2)

        # ainda não vencido
        self.assertEqual(AgentStore(self.cfg.agents_file).pop_due(), [])

        # avançando o relógio: "agua" vence e é remarcada para o próximo ciclo
        store = AgentStore(self.cfg.agents_file)
        due = store.pop_due(datetime.now() + timedelta(minutes=31))
        self.assertEqual([a.name for a in due], ["agua"])
        agua = store.find("agua")
        self.assertIsNotNone(agua)
        self.assertGreater(agua.due_dt, datetime.now())

        # remoção por nome; segunda vez -> not_found
        self.assertEqual(self.run_tool("remove_agent", {"id_or_name": "cpu"})["status"], "ok")
        self.assertEqual(self.run_tool("remove_agent", {"id_or_name": "cpu"})["status"], "not_found")

        # persistência: sobra apenas "agua"
        final = AgentStore(self.cfg.agents_file)
        self.assertEqual(len(final.all()), 1)
        self.assertEqual(final.all()[0].name, "agua")

    def test_agent_interval_limits(self) -> None:
        short = self.run_tool("create_agent", {"name": "x", "task": "y", "every": "4 minutos"})
        self.assertEqual(short["status"], "error")
        long = self.run_tool("create_agent", {"name": "x", "task": "y", "every": "2 dias"})
        self.assertEqual(long["status"], "error")


# ====================================================================== arquivos / shell / tela
class ToolsTests(BaseCase):
    def test_file_tools_and_sensitive_guard(self) -> None:
        folder = self.root / "trabalho"
        r = self.run_tool("create_folder", {"path": str(folder)})
        self.assertTrue(r["created"])
        target = folder / "nota.txt"

        r1 = self.run_tool("write_file", {"path": str(target), "content": "olá mundo"})
        self.assertEqual(r1["status"], "needs_confirmation")
        self.assertFalse(target.exists())
        r2 = self.run_tool("write_file", {"path": str(target), "content": "olá mundo", "confirmed": True})
        self.assertEqual(r2["status"], "ok")
        self.assertEqual(target.read_text(encoding="utf-8"), "olá mundo")
        append_args = {"path": str(target), "content": "\nmais", "mode": "append"}
        self.assertEqual(self.run_tool("write_file", append_args)["status"], "needs_confirmation")
        r2b = self.run_tool("write_file", {**append_args, "confirmed": True})
        self.assertEqual(r2b["status"], "ok")
        self.assertEqual(target.read_text(encoding="utf-8"), "olá mundo\nmais")

        read = self.run_tool("read_file", {"path": str(target)})
        self.assertIn("olá mundo", read["content"])
        listed = self.run_tool("list_directory", {"path": str(folder)})
        self.assertEqual([e["name"] for e in listed["entries"]], ["nota.txt"])
        found = self.run_tool("search_files", {"query": "nota*", "path": str(folder)})
        self.assertEqual(found["count"], 1)

        secret = self.root / ".env"
        secret.write_text("GEMINI_API_KEY=abc", encoding="utf-8")
        blocked = self.run_tool("read_file", {"path": str(secret)})
        self.assertEqual(blocked["status"], "error")

        copy_dest = folder / "copia.txt"
        self.run_tool("copy_path", {"source": str(target), "destination": str(copy_dest)})
        self.assertFalse(copy_dest.exists())
        c = self.run_tool("copy_path", {"source": str(target), "destination": str(copy_dest), "confirmed": True})
        self.assertEqual(c["status"], "ok")

        moved = folder / "movido.txt"
        move_args = {"source": str(copy_dest), "destination": str(moved)}
        self.assertEqual(self.run_tool("move_path", move_args)["status"], "needs_confirmation")
        m = self.run_tool("move_path", {**move_args, "confirmed": True})
        self.assertEqual(m["status"], "ok")
        self.assertTrue(moved.exists())

        # exclusão protegida (mesmo com confirmed=true)
        for critical in (str(Path.home()), str(self.vault.root)):
            self.run_tool("delete_path", {"path": critical})
            resp = self.run_tool("delete_path", {"path": critical, "confirmed": True})
            self.assertEqual(resp["status"], "error", critical)
            self.assertIn("crítico", resp["error"])

        self.run_tool("delete_path", {"path": str(moved)})
        deleted = self.run_tool("delete_path", {"path": str(moved), "confirmed": True})
        self.assertEqual(deleted["status"], "ok", deleted)
        self.assertFalse(moved.exists())

    def test_shell_requires_confirmation(self) -> None:
        cmd = "Write-Output 'ola-jarvis'"
        r1 = self.run_tool("run_command", {"command": cmd})
        self.assertEqual(r1["status"], "needs_confirmation")
        r2 = self.run_tool("run_command", {"command": cmd, "confirmed": True})
        self.assertEqual(r2["status"], "ok")
        self.assertIn("ola-jarvis", r2["stdout"])

        bad_cmd = "Write-Error 'falhou'; exit 3"
        self.run_tool("run_command", {"command": bad_cmd})
        r3 = self.run_tool("run_command", {"command": bad_cmd, "confirmed": True})
        self.assertEqual(r3["status"], "error")
        self.assertEqual(r3["exit_code"], 3)
        r4 = self.run_tool("run_command", {"command": cmd, "shell": "cmd", "confirmed": True})
        self.assertEqual(r4["status"], "not_confirmed")  # sem pendência para esta combinação

    def test_screen_tools(self) -> None:
        shot = self.run_tool("take_screenshot", {})
        self.assertEqual(shot["status"], "ok", shot)
        path = Path(shot["path"])
        self.assertTrue(path.exists())
        self.assertTrue(str(path).startswith(str(self.vault.root)))
        self.assertTrue(path.name.startswith("captura-"))

        received: list[bytes] = []

        class FakeBrain:
            async def send_video_frame(self, jpeg: bytes) -> bool:
                received.append(jpeg)
                return True

        self.ctx.brain = FakeBrain()
        look = self.run_tool("look_at_screen", {"question": "o que tem na tela?"})
        self.assertEqual(look["status"], "ok", look)
        self.assertEqual(len(received), 1)
        self.assertTrue(received[0].startswith(b"\xff\xd8"))

        self.ctx.brain = None
        failed = self.run_tool("look_at_screen", {})
        self.assertEqual(failed["status"], "error")

    def test_system_safe_tools(self) -> None:
        status = self.run_tool("get_system_status")
        self.assertEqual(status["status"], "ok")
        self.assertIn("cpu_percent", status)
        pos = self.run_tool("get_mouse_position")
        self.assertEqual(pos["status"], "ok")
        self.assertGreater(pos["screen_width"], 0)
        folders = self.run_tool("get_special_folders")
        self.assertIn("cofre_obsidian", folders["folders"])
        windows = self.run_tool("list_windows")
        self.assertEqual(windows["status"], "ok")
        self.run_tool("clipboard_set", {"text": "jarvis-teste-clipboard"})
        clip = self.run_tool("clipboard_get")
        self.assertEqual(clip["text"], "jarvis-teste-clipboard")


class LocalCodeAndBrowserToolsTests(BaseCase):
    def test_python_and_source_edit_require_confirmation(self) -> None:
        r1 = self.run_tool("run_python", {"code": "print(6 * 7)"})
        self.assertEqual(r1["status"], "needs_confirmation")
        r2 = self.run_tool("run_python", {"code": "print(6 * 7)", "confirmed": True})
        self.assertEqual(r2["status"], "ok", r2)
        self.assertEqual(r2["stdout"].strip(), "42")

        failing = {"code": "import sys; sys.exit(3)"}
        self.run_tool("run_python", failing)
        r3 = self.run_tool("run_python", {**failing, "confirmed": True})
        self.assertEqual(r3["status"], "error")
        self.assertEqual(r3["returncode"], 3)

        # edição do próprio código: sempre pede confirmação e só aceita .py dentro de src/jarvis
        edit = {"path": "tools/exemplo.py", "content": "x = 1\n"}
        self.assertEqual(self.run_tool("modify_source_file", edit)["status"], "needs_confirmation")
        outside = {"path": "../../fora.py", "content": "x = 1\n"}
        self.run_tool("modify_source_file", outside)
        bad = self.run_tool("modify_source_file", {**outside, "confirmed": True})
        self.assertEqual(bad["status"], "error")
        nonpy = {"path": "tools/nota.txt", "content": "x"}
        self.run_tool("modify_source_file", nonpy)
        self.assertEqual(self.run_tool("modify_source_file", {**nonpy, "confirmed": True})["status"], "error")

        from jarvis.tools.code import _safe_src_path

        self.assertIsNotNone(_safe_src_path("tools/exemplo.py"))
        self.assertIsNone(_safe_src_path("../../fora.py"))

    def test_browser_errors_without_open_page(self) -> None:
        self.assertEqual(self.run_tool("browser_read")["status"], "error")
        self.assertEqual(self.run_tool("browser_click", {"target": "#x"})["status"], "error")
        self.assertEqual(
            self.run_tool("browser_type", {"target": "#x", "text": "oi"})["status"], "error"
        )
        self.assertEqual(self.run_tool("browser_screenshot")["status"], "error")
        self.assertEqual(self.run_tool("browser_close")["status"], "ok")

    def test_browser_playwright_local_page(self) -> None:
        from jarvis.tools import browser as browser_tools

        html = self.root / "pagina.html"
        html.write_text(
            "<!doctype html><html><head><meta charset='utf-8'><title>Teste Jarvis</title></head>"
            "<body><h1>Ola Jarvis</h1>"
            "<input id='campo'>"
            "<button id='btn' onclick=\"document.getElementById('saida').textContent='clicado'\">Clique</button>"
            "<p id='saida'>nada</p></body></html>",
            encoding="utf-8",
        )

        async def scenario() -> dict:
            opened = await self.registry.execute("browser_open", {"url": html.as_uri(), "show": False})
            if opened.get("status") != "ok":
                return opened
            try:
                read = await self.registry.execute("browser_read", {})
                self.assertEqual(read["status"], "ok", read)
                self.assertIn("Ola Jarvis", read["text"])
                click = await self.registry.execute("browser_click", {"target": "#btn"})
                self.assertEqual(click["status"], "ok", click)
                typed = await self.registry.execute("browser_type", {"target": "#campo", "text": "ola mundo"})
                self.assertEqual(typed["status"], "ok", typed)
                page = browser_tools._state["page"]
                self.assertEqual(await page.input_value("#campo"), "ola mundo")
                self.assertEqual(await page.inner_text("#saida"), "clicado")
                shot = await self.registry.execute("browser_screenshot", {})
                self.assertEqual(shot["status"], "ok", shot)
                self.assertTrue(Path(shot["path"]).exists())
                return {"status": "ok"}
            finally:
                await self.registry.execute("browser_close", {})

        result = asyncio.run(scenario())
        if result.get("status") != "ok":
            error = str(result.get("error", ""))
            if "playwright" in error.lower() or "executable" in error.lower() or "install" in error.lower():
                self.skipTest(error)
            self.fail(result)


# ====================================================================== engines
def _live_message(*, user_text: str = "", model_text: str = "", audio: bytes = b"", interrupted: bool = False, turn_complete: bool = False) -> NS:
    parts = []
    if audio:
        parts.append(NS(inline_data=NS(data=audio)))
    return NS(
        tool_call=None,
        tool_call_cancellation=None,
        session_resumption_update=None,
        usage_metadata=None,
        go_away=None,
        server_content=NS(
            interrupted=interrupted,
            input_transcription=NS(text=user_text) if user_text else None,
            interim_input_transcription=None,
            output_transcription=NS(text=model_text) if model_text else None,
            model_turn=NS(parts=parts) if parts else None,
            turn_complete=turn_complete,
            generation_complete=False,
        ),
    )


class EngineTests(BaseCase):
    def test_live_config_build(self) -> None:
        from jarvis.engine.live import LiveBrain

        self.cfg.brain.api_key = "dummy-key"
        brain = LiveBrain(self.cfg, self.registry, self.bus)
        conf = brain._build_config()
        self.assertEqual(brain.model, "gemini-live-1")
        self.assertEqual(len(conf.tools), 2)
        decls = conf.tools[0].function_declarations
        self.assertEqual(len(decls), len(self.registry.names()))
        self.assertTrue(all(d.behavior == "BLOCKING" for d in decls))
        self.assertEqual(conf.speech_config.voice_config.prebuilt_voice_config.voice_name, "Kore")
        self.assertEqual(conf.realtime_input_config.automatic_activity_detection.silence_duration_ms, 650)
        self.assertEqual([getattr(m, "value", m) for m in conf.response_modalities], ["AUDIO"])
        self.assertTrue(any(getattr(t, "google_search", None) is not None for t in conf.tools))
        self.assertIsNone(conf.session_resumption.handle)
        dumped = conf.model_dump(exclude_none=True, mode="json")
        self.assertEqual(dumped["tools"][0]["function_declarations"][0]["parameters"]["type"], "OBJECT")

        # thinking_level não-minimal usa NON_BLOCKING
        self.cfg.brain.thinking_level = "high"
        self.assertTrue(all(d.behavior == "NON_BLOCKING" for d in brain._build_config().tools[0].function_declarations))

    def test_live_message_flow(self) -> None:
        from jarvis.engine.live import LiveBrain

        self.cfg.brain.api_key = "dummy-key"

        class FakePlayer:
            def __init__(self) -> None:
                self.on_drained = None
                self.chunks: list[bytes] = []

            @property
            def is_playing(self) -> bool:
                return bool(self.chunks)

            def enqueue(self, pcm: bytes) -> None:
                self.chunks.append(pcm)

            def flush(self) -> None:
                self.chunks.clear()

        player = FakePlayer()
        brain = LiveBrain(self.cfg, self.registry, self.bus, player=player)
        self.assertFalse(asyncio.run(brain.send_text("oi")))
        self.assertFalse(asyncio.run(brain.send_video_frame(b"\xff\xd8\xff")))
        self.assertFalse(asyncio.run(brain.proactive("teste")))

        async def scenario() -> None:
            await brain._handle_message(None, _live_message(user_text="Olá Jarvis"))
            self.assertEqual(brain.state, "standby")
            await brain._handle_message(None, _live_message(model_text="Oi, ", audio=b"\x01\x02" * 10))
            self.assertEqual(brain.state, "speaking")
            self.assertEqual(len(player.chunks), 1)
            await brain._handle_message(None, _live_message(model_text="tudo bem?", audio=b"\x03\x04" * 10))
            await brain._handle_message(None, _live_message(turn_complete=True))
            # interrupção: descarta o áudio e volta a ouvir
            await brain._handle_message(None, _live_message(audio=b"\x05\x06" * 10))
            self.assertEqual(len(player.chunks), 3)
            await brain._handle_message(None, _live_message(interrupted=True))
            self.assertEqual(player.chunks, [])
            self.assertEqual(brain.state, "listening")

        asyncio.run(scenario())
        commits = [e for e in self.events if e["type"] == "transcript_commit"]
        self.assertIn({"type": "transcript_commit", "role": "user", "text": "Olá Jarvis"}, commits)
        self.assertTrue(any(e["role"] == "model" and e["text"] == "Oi, tudo bem?" for e in commits))
        self.assertIn("interrupted", self.event_types())
        self.assertIn("turn_complete", self.event_types())
        self.assertIn("speaking", [e.get("state") for e in self.events if e["type"] == "state"])

    def test_live_receive_loop_survives_multiple_turns(self) -> None:
        """Regressão: session.receive() entrega um turno e encerra; o laço deve reabri-lo."""
        from jarvis.engine.live import LiveBrain

        self.cfg.brain.api_key = "dummy-key"

        class FakeReceiveSession:
            def __init__(self) -> None:
                self.turns = [
                    [_live_message(user_text="primeira fala"), _live_message(turn_complete=True)],
                    [_live_message(model_text="segunda resposta"), _live_message(turn_complete=True)],
                ]
                self.receive_calls = 0
                self.block = asyncio.Event()

            async def receive(self):
                self.receive_calls += 1
                if not self.turns:
                    await self.block.wait()
                    return
                for message in self.turns.pop(0):
                    yield message

        brain = LiveBrain(self.cfg, self.registry, self.bus)
        session = FakeReceiveSession()
        brain._session = session

        async def scenario() -> int:
            task = asyncio.create_task(brain._receive_loop(session))
            for _ in range(100):
                if session.receive_calls >= 3:
                    break
                await asyncio.sleep(0.01)
            calls = session.receive_calls
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            return calls

        calls = asyncio.run(scenario())
        self.assertGreaterEqual(calls, 3)
        commits = [e for e in self.events if e["type"] == "transcript_commit"]
        self.assertTrue(any(e["role"] == "user" and "primeira fala" in e["text"] for e in commits))
        self.assertTrue(any(e["role"] == "model" and "segunda resposta" in e["text"] for e in commits))
        self.assertEqual(self.event_types().count("turn_complete"), 2)

    def test_live_tool_call_roundtrip(self) -> None:
        from jarvis.engine.live import LiveBrain

        self.cfg.brain.api_key = "dummy-key"

        class FakeSession:
            def __init__(self) -> None:
                self.sent: list = []

            async def send_tool_response(self, function_responses) -> None:
                self.sent.append(function_responses)

        brain = LiveBrain(self.cfg, self.registry, self.bus)
        session = FakeSession()
        brain._session = session

        async def scenario() -> None:
            await brain._run_tool_calls(
                session,
                [
                    NS(id="call-1", name="add_task", args={"title": "Ligar para o contador"}),
                    NS(id="call-2", name="nao_existe", args={}),
                ],
            )

        asyncio.run(scenario())
        self.assertEqual(len(session.sent), 1)
        responses = session.sent[0]
        self.assertEqual([r.name for r in responses], ["add_task", "nao_existe"])
        self.assertEqual(responses[0].id, "call-1")
        self.assertEqual(responses[0].response["status"], "ok")
        self.assertEqual(responses[1].response["status"], "error")
        self.assertEqual(len(self.vault.list_tasks(scope="today")), 1)
        self.assertIn("tool_call", self.event_types())


class _FakeOllama(BaseHTTPRequestHandler):
    calls: list[dict] = []

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(length) or b"{}")
        type(self).calls.append(body)
        messages = body.get("messages", [])
        tool_messages = [m for m in messages if m.get("role") == "tool"]
        if not tool_messages:
            reply = {
                "message": {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [{"function": {"name": "add_task", "arguments": {"title": "Tarefa via Ollama"}}}],
                },
                "done": True,
            }
        else:
            reply = {"message": {"role": "assistant", "content": "FEITO: " + tool_messages[-1]["content"][:160]}, "done": True}
        data = json.dumps(reply).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args) -> None:
        return


class TextBrainTests(BaseCase):
    def test_ollama_tool_loop(self) -> None:
        from jarvis.engine.text import TextBrain

        _FakeOllama.calls = []
        server = ThreadingHTTPServer(("127.0.0.1", 0), _FakeOllama)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            self.cfg.brain.text_provider = "ollama"
            self.cfg.brain.ollama_model = "modelo-teste"
            self.cfg.brain.ollama_url = f"http://127.0.0.1:{server.server_address[1]}"
            brain = TextBrain(self.cfg, self.registry, self.bus)
            answer = asyncio.run(brain.ask("Anote uma tarefa"))
        finally:
            server.shutdown()
            server.server_close()

        self.assertTrue(answer.startswith("FEITO:"), answer)
        self.assertEqual(len(_FakeOllama.calls), 2)
        first = _FakeOllama.calls[0]
        self.assertEqual(first["model"], "modelo-teste")
        self.assertEqual(first["messages"][0]["role"], "system")
        self.assertIn("Jarvis", first["messages"][0]["content"])
        self.assertEqual(first["messages"][-1], {"role": "user", "content": "Anote uma tarefa"})
        self.assertTrue(any(t["function"]["name"] == "add_task" for t in first["tools"]))
        tool_msg = [m for m in _FakeOllama.calls[1]["messages"] if m["role"] == "tool"][0]
        self.assertIn('"status": "ok"', tool_msg["content"])
        self.assertEqual(len(self.vault.list_tasks(scope="today")), 1)

    def test_gemini_requires_key(self) -> None:
        from jarvis.engine.text import TextBrain

        self.cfg.brain.text_provider = "gemini"
        with self.assertRaises(RuntimeError):
            TextBrain(self.cfg, self.registry, self.bus)

    def test_text_model_fallback_on_overload(self) -> None:
        from jarvis.engine.text import TextBrain

        self.cfg.brain.text_provider = "gemini"
        self.cfg.brain.api_key = "dummy-key"
        self.cfg.brain.text_model = "modelo-principal"
        self.cfg.brain.text_fallbacks = ["modelo-reserva"]

        class Overloaded(Exception):
            status_code = 503

        class FakeModels:
            def __init__(self) -> None:
                self.calls: list[str] = []

            async def generate_content(self, model: str, **kwargs):
                self.calls.append(model)
                if model == "modelo-principal":
                    raise Overloaded("503 UNAVAILABLE: high demand")
                return NS(text="ok", candidates=[])

        class FakeClient:
            def __init__(self) -> None:
                self.aio = NS(models=FakeModels())

        brain = TextBrain(self.cfg, self.registry, self.bus)
        client = FakeClient()
        brain._client = client

        response = asyncio.run(brain._gemini_generate(contents="oi", config=None))
        self.assertEqual(response.text, "ok")
        self.assertEqual(client.aio.models.calls, ["modelo-principal", "modelo-reserva"])
        self.assertEqual(brain._active_model, "modelo-reserva")

        # na próxima chamada já começa pelo modelo que funcionou
        asyncio.run(brain._gemini_generate(contents="de novo", config=None))
        self.assertEqual(client.aio.models.calls[-1], "modelo-reserva")


# ====================================================================== voz (pipeline)
class _FakePlayer:
    def __init__(self) -> None:
        self.chunks: list[bytes] = []
        self.flushes = 0
        self.enqueued = 0

    @property
    def is_playing(self) -> bool:
        return False  # simula reprodução já drenada (sem atraso nos testes)

    def enqueue(self, pcm: bytes) -> None:
        self.chunks.append(pcm)
        self.enqueued += 1

    def flush(self) -> None:
        self.flushes += 1
        self.chunks.clear()


class _FakeSTT:
    def __init__(self, text: str = "Pergunta transcrita") -> None:
        self.text = text
        self.calls: list[bytes] = []

    async def transcribe(self, wav_bytes: bytes) -> str:
        self.calls.append(wav_bytes)
        return self.text


class _FakeTextBrain:
    def __init__(self, answer: str = "Resposta do Jarvis") -> None:
        self.answer = answer
        self.prompts: list[str] = []

    async def ask(self, prompt: str) -> str:
        self.prompts.append(prompt)
        return self.answer

    async def send_video_frame(self, jpeg: bytes) -> bool:
        return True


class _FakeTTS:
    name = "fake"
    short = "Fake"
    label = "Fake TTS"
    available = True

    def __init__(self, delay: float = 0.0, fail: bool = False) -> None:
        self.delay = delay
        self.fail = fail
        self.calls: list[str] = []

    async def synthesize(self, text: str, on_chunk=None) -> bytes:
        self.calls.append(text)
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.fail:
            raise RuntimeError("falha simulada")
        pcm = b"\x01\x00" * 240
        if on_chunk is not None:
            on_chunk(pcm)
        return pcm


class VoicePipelineTests(BaseCase):
    def _brain(self, *, stt=None, text=None, tts=None, player=None):
        from jarvis.engine.pipeline import PipelineBrain

        brain = PipelineBrain(self.cfg, self.registry, self.bus, player=player or _FakePlayer(), mic=None)
        brain._backends_tried = True
        brain._stt = stt or _FakeSTT()
        brain._text = text or _FakeTextBrain()
        brain._tts = tts or _FakeTTS()
        return brain

    async def _wait_ready(self, brain) -> None:
        for _ in range(200):
            if brain.state == "listening":
                return
            await asyncio.sleep(0.01)
        self.fail(f"pipeline não ficou pronto (estado={brain.state})")

    async def _wait_for(self, predicate, timeout: float = 3.0) -> None:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while loop.time() < deadline:
            if predicate():
                return
            await asyncio.sleep(0.01)
        self.fail("condição não atendida a tempo")

    def test_voice_config_defaults(self) -> None:
        self.assertEqual(self.cfg.voice.tts_provider, "local")
        self.assertEqual(self.cfg.voice.local_voice_reference, "data/voice/reference_8s.wav")
        self.assertFalse(hasattr(self.cfg.voice, "fish_api_key"))

    def test_stop_closes_tts_providers(self) -> None:
        closed: list[str] = []

        class _Closable(_FakeTTS):
            name = "local"

            async def close(self) -> None:
                closed.append("local")

        class _Engine(_FakeTTS):
            providers = [_Closable()]
            label = "fake"

        async def scenario() -> None:
            brain = self._brain(tts=_Engine())
            await brain.stop()

        asyncio.run(scenario())
        self.assertEqual(closed, ["local"])
        self.assertEqual(self.cfg.brain.mode, "live")  # padrão da dataclass; o TOML do projeto usa pipeline

    def test_vad_state_machine(self) -> None:
        from jarvis.voice.vad import SpeechDetector

        det = SpeechDetector(silence_ms=300, min_speech_ms=90, preroll_ms=60)
        det._is_speech = lambda frame: any(abs(b) > 10 for b in frame)  # type: ignore[method-assign]
        loud = b"\x80\x00" * 480  # 30 ms de "fala"
        quiet = b"\x00\x00" * 480

        events: list[tuple[str, bytes]] = []

        def feed(frame: bytes, ms: int) -> None:
            data = frame * (ms // 30)
            for i in range(0, len(data), 1600):  # chunks de 50 ms, como o MicStream
                events.extend(det.feed(data[i : i + 1600]))

        feed(quiet, 360)
        self.assertEqual(events, [])
        feed(loud, 300)
        self.assertEqual([e[0] for e in events], ["start"])
        feed(quiet, 450)
        self.assertEqual([e[0] for e in events], ["start", "end"])
        utterance = events[1][1]
        # 60 ms de pré-roll + 300 ms de fala + ~150 ms de silêncio final
        self.assertGreaterEqual(len(utterance), (60 + 300 + 120) * 32)
        self.assertLessEqual(len(utterance), (60 + 300 + 180) * 32)
        self.assertFalse(det.in_speech)
        # ruído curto demais não vira fala
        events.clear()
        feed(loud, 30)
        feed(quiet, 400)
        self.assertEqual(events, [])

    def test_vad_energy_gate_ignores_quiet_noise(self) -> None:
        from jarvis.voice.vad import SpeechDetector

        class AlwaysSpeech:
            def is_speech(self, frame: bytes, rate: int) -> bool:
                return True  # simula webrtcvad enganado por ruído

        det = SpeechDetector(silence_ms=300, min_speech_ms=180, preroll_ms=60)
        det._vad = AlwaysSpeech()
        quiet = b"\x0a\x00" * 480  # RMS 10 (silêncio)
        noisy = b"\x60\x00" * 480  # RMS 96: abaixo do piso de 180
        loud = b"\x00\x04" * 480  # RMS 1024: fala
        events: list[tuple[str, bytes]] = []

        def feed(frame: bytes, ms: int) -> None:
            data = frame * (ms // 30)
            for i in range(0, len(data), 1600):
                events.extend(det.feed(data[i : i + 1600]))

        feed(quiet, 1500)
        feed(noisy, 1200)  # ruído contínuo abaixo do piso: não dispara
        self.assertEqual(events, [])
        feed(loud, 240)
        self.assertEqual([e[0] for e in events], ["start"])
        feed(quiet, 400)
        self.assertEqual([e[0] for e in events], ["start", "end"])
        # rajada forte porém curta (< 180 ms) é ignorada
        events.clear()
        feed(loud, 90)
        feed(quiet, 400)
        self.assertEqual(events, [])

    def test_split_sentences_and_clean_text(self) -> None:
        from jarvis.voice.tts import clean_text_for_speech, split_sentences

        text = "**Pronto**, senhor. Abri o [Bloco de Notas](https://exemplo.com). `Feito`!"
        cleaned = clean_text_for_speech(text)
        self.assertNotIn("**", cleaned)
        self.assertNotIn("https://", cleaned)
        self.assertIn("Bloco de Notas", cleaned)
        chunks = split_sentences(cleaned)
        self.assertEqual(chunks, ["Pronto, senhor.", "Abri o Bloco de Notas.", "Feito!"])
        self.assertEqual(split_sentences(""), [])
        long = "palavra " * 80
        self.assertTrue(all(len(c) <= 330 for c in split_sentences(long.strip())))

    def test_chunk_for_speech_groups_short_sentences(self) -> None:
        from jarvis.voice.tts import chunk_for_speech

        self.assertEqual(chunk_for_speech("Olá, senhor. Tudo certo por aqui."), ["Olá, senhor. Tudo certo por aqui."])
        long_text = " ".join(["Esta é uma frase comprida para testar a divisão em blocos."] * 6)
        chunks = chunk_for_speech(long_text, max_chars=160)
        self.assertGreater(len(chunks), 1)
        self.assertTrue(all(len(c) <= 160 for c in chunks))
        self.assertEqual(" ".join(chunks), " ".join(long_text.split()))
        self.assertEqual(chunk_for_speech(""), [])
        long_text = "Frase um do começo. " + "Esta é uma frase comprida para testar a divisão em blocos do Jarvis. " * 4
        chunks = chunk_for_speech(long_text, max_chars=160, first_max_chars=80)
        self.assertGreater(len(chunks), 1)
        self.assertTrue(all(len(c) <= 160 for c in chunks))
        self.assertLessEqual(len(chunks[0]), 80)
        self.assertEqual(chunks[0], "Frase um do começo.")
        self.assertEqual(" ".join(chunks), " ".join(long_text.split()))

    def test_tts_engine_wraps_provider_errors(self) -> None:
        from jarvis.voice.tts import TTSEngine, TTSError

        class Broken:
            name = "broken"
            label = "Quebrado"
            available = True

            async def synthesize(self, text: str, on_chunk=None) -> bytes:
                raise RuntimeError("falhou")

        engine = TTSEngine([Broken()])
        with self.assertRaises(TTSError):
            asyncio.run(engine.synthesize("oi"))
        with self.assertRaises(TTSError):
            asyncio.run(TTSEngine([]).synthesize("oi"))
        self.assertFalse(TTSEngine([]).available)

    def test_build_tts_engine_uses_only_local_clone(self) -> None:
        from jarvis.voice.tts import build_tts_engine

        notices: list[str] = []
        self.cfg.voice.local_voice_python = str(self.root / "nao_existe" / "python.exe")
        self.cfg.voice.local_voice_script = str(self.root / "nao_existe.py")
        self.cfg.voice.local_voice_reference = str(self.root / "nao_existe.wav")
        engine = build_tts_engine(self.cfg, notify=notices.append)
        self.assertEqual(engine.providers, [])
        self.assertFalse(engine.available)
        self.assertTrue(notices and "setup_local_voice" in notices[0])

        (self.root / "nao_existe").mkdir()
        (self.root / "nao_existe" / "python.exe").write_bytes(b"")
        (self.root / "nao_existe.py").write_text("print('x')\n", encoding="utf-8")
        (self.root / "nao_existe.wav").write_bytes(b"RIFF")
        engine = build_tts_engine(self.cfg, notify=notices.append)
        self.assertEqual([p.name for p in engine.providers], ["local"])

    def test_pipeline_text_and_proactive_turns(self) -> None:
        from jarvis.engine.pipeline import PROACTIVE_PREFIX, PipelineBrain

        player = _FakePlayer()
        stt, text, tts = _FakeSTT(), _FakeTextBrain("Olá, senhor. Tudo certo."), _FakeTTS()
        brain = PipelineBrain(self.cfg, self.registry, self.bus, player=player, mic=None)
        brain._backends_tried = True
        brain._stt, brain._text, brain._tts = stt, text, tts

        async def scenario() -> None:
            await brain.start()
            await brain.activate()
            await self._wait_ready(brain)
            self.assertTrue(brain.has_session)
            self.assertTrue(await brain.send_text("Oi Jarvis"))
            await self._wait_for(lambda: any(e["type"] == "turn_complete" for e in self.events))

            text.answer = "Lembrete: beber água."
            self.assertTrue(await brain.proactive("Lembrete: beber água"))
            await self._wait_for(lambda: sum(1 for e in self.events if e["type"] == "turn_complete") >= 2)
            await brain.stop()

        asyncio.run(scenario())
        self.assertEqual(text.prompts[0], "Oi Jarvis")
        self.assertTrue(text.prompts[1].startswith(PROACTIVE_PREFIX))
        self.assertIn("Lembrete: beber água", text.prompts[1])
        self.assertEqual(tts.calls, ["Olá, senhor. Tudo certo.", "Lembrete: beber água."])
        self.assertEqual(player.enqueued, 2)
        commits = [e for e in self.events if e["type"] == "transcript_commit"]
        self.assertIn({"type": "transcript_commit", "role": "user", "text": "Oi Jarvis"}, commits)
        self.assertTrue(any(e["role"] == "model" and e["text"] == "Olá, senhor. Tudo certo." for e in commits))
        self.assertTrue(any(e["type"] == "proactive" for e in self.events))
        states = [e.get("state") for e in self.events if e["type"] == "state"]
        self.assertIn("listening", states)
        self.assertIn("speaking", states)
        self.assertTrue(any(e["type"] == "session_started" for e in self.events))

    def test_pipeline_audio_job_and_interrupt(self) -> None:
        from jarvis.engine.pipeline import PipelineBrain

        player = _FakePlayer()
        stt = _FakeSTT("Que horas são?")
        text = _FakeTextBrain("São dez horas, senhor.")
        tts = _FakeTTS(delay=0.4)
        brain = PipelineBrain(self.cfg, self.registry, self.bus, player=player, mic=None)
        brain._backends_tried = True
        brain._stt, brain._text, brain._tts = stt, text, tts

        async def scenario() -> None:
            await brain.start()
            await brain.activate()
            await self._wait_ready(brain)
            brain._enqueue_job(("audio", b"\x01\x00" * 16000))  # 1 s de fala simulada
            await self._wait_for(lambda: bool(stt.calls))
            await self._wait_for(lambda: brain._is_busy())
            brain._interrupt_turn(reset_capture=False, emit=True)  # barge-in
            await asyncio.sleep(0.05)
            self.assertEqual(brain.state, "listening")
            self.assertFalse(brain._is_busy())

            text.answer = "Pronto, senhor."
            tts.delay = 0.0
            self.assertTrue(await brain.send_text("obrigado"))
            await self._wait_for(
                lambda: any(
                    e["type"] == "transcript_commit" and e.get("role") == "model" and e.get("text") == "Pronto, senhor."
                    for e in self.events
                )
            )
            await self._wait_for(lambda: any(e["type"] == "turn_complete" for e in self.events))
            await brain.stop()

        asyncio.run(scenario())
        wav = stt.calls[0]
        self.assertEqual(wav[:4], b"RIFF")
        self.assertEqual(wav[-1:], b"\x00")
        commits = [e for e in self.events if e["type"] == "transcript_commit"]
        self.assertTrue(any(e["role"] == "user" and e["text"] == "Que horas são?" for e in commits))
        self.assertIn("interrupted", self.event_types())
        # o turno interrompido não chegou a falar (foi cancelado durante a síntese)
        self.assertEqual(tts.calls, ["São dez horas, senhor.", "Pronto, senhor."])
        self.assertEqual(player.enqueued, 1)

    def test_pipeline_mic_only_barge_in_while_speaking(self) -> None:
        from jarvis.engine.pipeline import PipelineBrain

        class FakeMic:
            def __init__(self) -> None:
                self.sent = False

            async def get_chunk(self) -> bytes:
                if not self.sent:
                    self.sent = True
                    return b"\x01\x00" * 800
                await asyncio.sleep(5)
                return b""

        async def run_loop(brain, events):
            brain._running = True
            brain._active = True
            brain._detector.feed = lambda chunk: list(events)  # type: ignore[method-assign]
            task = asyncio.create_task(brain._mic_loop())
            await asyncio.sleep(0.05)
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

        # 1) transcrevendo/pensando (não está falando): ruído NÃO cancela o turno
        brain = PipelineBrain(self.cfg, self.registry, self.bus, player=_FakePlayer(), mic=FakeMic())
        interrupts, jobs = [], []
        brain._is_busy = lambda: True  # type: ignore[method-assign]
        brain._is_speaking = lambda: False  # type: ignore[method-assign]
        brain._interrupt_turn = lambda **kw: interrupts.append(kw)  # type: ignore[method-assign]
        brain._enqueue_job = lambda job: jobs.append(job) or True  # type: ignore[method-assign]
        asyncio.run(run_loop(brain, [("start", b""), ("end", b"abc")]))
        self.assertEqual(interrupts, [])
        self.assertEqual(jobs, [])

        # 2) falando de verdade: "start" interrompe (barge-in)
        brain = PipelineBrain(self.cfg, self.registry, self.bus, player=_FakePlayer(), mic=FakeMic())
        brain._is_busy = lambda: True  # type: ignore[method-assign]
        brain._is_speaking = lambda: True  # type: ignore[method-assign]
        brain._interrupt_turn = lambda **kw: interrupts.append(kw)  # type: ignore[method-assign]
        brain._enqueue_job = lambda job: jobs.append(job) or True  # type: ignore[method-assign]
        asyncio.run(run_loop(brain, [("start", b"")]))
        self.assertEqual(len(interrupts), 1)
        self.assertEqual(interrupts[0], {"reset_capture": False, "emit": True})
        self.assertEqual(jobs, [])

        # 3) ocioso: "end" vira um turno de áudio normalmente
        sound = b"\x02\x00" * 3200
        brain = PipelineBrain(self.cfg, self.registry, self.bus, player=_FakePlayer(), mic=FakeMic())
        brain._is_busy = lambda: False  # type: ignore[method-assign]
        brain._is_speaking = lambda: False  # type: ignore[method-assign]
        brain._enqueue_job = lambda job: jobs.append(job) or True  # type: ignore[method-assign]
        asyncio.run(run_loop(brain, [("start", b""), ("end", sound)]))
        self.assertEqual(jobs, [("audio", sound)])

    def test_speak_groups_short_reply_in_one_tts_call(self) -> None:
        from jarvis.engine.pipeline import PipelineBrain

        class _LocalFake(_FakeTTS):
            name = "local"

        tts = _LocalFake()
        text = _FakeTextBrain("Olá, senhor. Em que posso ajudar?")
        brain = PipelineBrain(self.cfg, self.registry, self.bus, player=_FakePlayer(), mic=None)
        brain._backends_tried = True
        brain._stt, brain._text, brain._tts = _FakeSTT(), text, tts

        async def scenario() -> None:
            await brain.start()
            await brain.activate()
            try:
                await self._wait_ready(brain)
                self.assertTrue(await brain.send_text("oi"))
                await self._wait_for(lambda: any(e["type"] == "turn_complete" for e in self.events))
            finally:
                await brain.stop()

        asyncio.run(scenario())
        self.assertEqual(tts.calls, ["Olá, senhor. Em que posso ajudar?"])

    def test_speak_continues_after_transient_chunk_failure(self) -> None:
        from jarvis.engine.pipeline import PipelineBrain

        class _FlakyLocal(_FakeTTS):
            name = "local"

            async def synthesize(self, text: str, on_chunk=None) -> bytes:
                self.calls.append(text)
                if len(self.calls) == 1:
                    raise RuntimeError("falha transitória")
                pcm = b"\x02\x00" * 240
                if on_chunk is not None:
                    on_chunk(pcm)
                return pcm

        answer = ("Primeira frase bem comprida para ocupar o primeiro bloco de fala. " * 3).strip() + " " + (
            "Segunda parte da resposta que precisa continuar depois da falha."
        )
        tts = _FlakyLocal()
        brain = PipelineBrain(self.cfg, self.registry, self.bus, player=_FakePlayer(), mic=None)
        brain._backends_tried = True
        brain._stt, brain._text, brain._tts = _FakeSTT(), _FakeTextBrain(answer), tts

        async def scenario() -> None:
            await brain.start()
            await brain.activate()
            try:
                await self._wait_ready(brain)
                self.assertTrue(await brain.send_text("oi"))
                await self._wait_for(lambda: any(e["type"] == "turn_complete" for e in self.events))
            finally:
                await brain.stop()

        asyncio.run(scenario())
        from jarvis.voice.tts import chunk_for_speech

        expected = chunk_for_speech(answer, max_chars=160, first_max_chars=80)
        self.assertGreater(len(expected), 1)
        # o primeiro bloco falhou uma vez, foi repetido e a resposta inteira foi falada
        self.assertEqual(tts.calls, [expected[0], expected[0], *expected[1:]])
        commits = [e for e in self.events if e["type"] == "transcript_commit" and e.get("role") == "model"]
        self.assertTrue(commits and commits[-1]["text"] == answer)

    def test_is_speaking_only_while_audio_is_playing(self) -> None:
        from jarvis.engine.pipeline import PipelineBrain

        class _PlayingPlayer(_FakePlayer):
            playing = False

            @property
            def is_playing(self) -> bool:
                return self.playing

        player = _PlayingPlayer()
        brain = PipelineBrain(self.cfg, self.registry, self.bus, player=player, mic=None)
        brain._speaking_audio = True  # sintetizando, ainda sem áudio tocando
        self.assertFalse(brain._is_speaking())
        player.playing = True
        self.assertTrue(brain._is_speaking())
        self.assertTrue(brain._is_busy())

    def test_wake_word_sleeps_and_wakes_on_activation(self) -> None:
        from jarvis.engine.pipeline import PipelineBrain

        stt, text = _FakeSTT("bom dia pessoal"), _FakeTextBrain("Pois não, senhor.")
        brain = PipelineBrain(self.cfg, self.registry, self.bus, player=_FakePlayer(), mic=None)
        brain._backends_tried = True
        brain._stt, brain._text, brain._tts = stt, text, _FakeTTS()

        async def scenario() -> None:
            await brain.start()
            await brain.activate()
            try:
                await self._wait_ready(brain)
                self.assertTrue(brain._awake)
                self.assertEqual(brain._wake_word_norm(), "jarvis")

                # fim da janela sem interação: o watchdog adormece e o HUD vai para "sleep"
                brain._awake_deadline = time.monotonic() - 1
                await self._wait_for(lambda: brain.state == "sleep", timeout=3.0)
                self.assertFalse(brain._awake)
                self.assertIn("sleep", [e.get("state") for e in self.events if e["type"] == "state"])

                # fala que não é a palavra de ativação: continua dormindo e não chama o cérebro
                calls_before = len(stt.calls)
                brain._enqueue_job(("wake", b"\x01\x00" * 1600))
                await self._wait_for(lambda: len(stt.calls) > calls_before)
                await asyncio.sleep(0.1)
                self.assertFalse(brain._awake)
                self.assertEqual(brain.state, "sleep")
                self.assertEqual(text.prompts, [])

                # "Jarvis, que horas são?" acorda, emite o evento e aproveita o resto como comando
                stt.text = "Jarvis, que horas são?"
                brain._enqueue_job(("wake", b"\x01\x00" * 1600))
                await self._wait_for(lambda: text.prompts == ["que horas são?"])
                self.assertTrue(brain._awake)
                self.assertTrue(any(e["type"] == "wake" for e in self.events))
            finally:
                await brain.stop()

        asyncio.run(scenario())

    def test_mic_while_asleep_only_searches_wake_word(self) -> None:
        from jarvis.engine.pipeline import PipelineBrain

        class FakeMic:
            def __init__(self) -> None:
                self.sent = False

            async def get_chunk(self) -> bytes:
                if not self.sent:
                    self.sent = True
                    return b"\x00" * 800
                await asyncio.sleep(5)
                return b""

        async def run_loop(brain, events):
            brain._running = True
            brain._active = True
            brain._detector.feed = lambda chunk: list(events)  # type: ignore[method-assign]
            task = asyncio.create_task(brain._mic_loop())
            await asyncio.sleep(0.05)
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

        brain = PipelineBrain(self.cfg, self.registry, self.bus, player=_FakePlayer(), mic=FakeMic())
        brain._awake = False
        jobs: list = []
        brain._is_busy = lambda: False  # type: ignore[method-assign]
        brain._is_speaking = lambda: False  # type: ignore[method-assign]
        brain._interrupt_turn = lambda **kw: jobs.append(("interrupt", kw))  # type: ignore[method-assign]
        brain._enqueue_job = lambda job: jobs.append(job) or True  # type: ignore[method-assign]
        sound = b"\x03\x00" * 3200
        asyncio.run(run_loop(brain, [("start", b""), ("end", sound)]))
        self.assertEqual(jobs, [("wake", sound)])


class LocalVoiceTests(BaseCase):
    def test_build_tts_engine_local_provider_fallback_and_order(self) -> None:
        from jarvis.voice.local_tts import LocalCloneTTS
        from jarvis.voice.tts import build_tts_engine

        cfg = JarvisConfig()
        cfg.brain.api_key = "k-teste"
        cfg.voice.tts_provider = "local"
        cfg.voice.local_voice_python = str(self.root / "nao_existe" / "python.exe")
        cfg.voice.local_voice_script = str(self.root / "nao_existe.py")
        cfg.voice.local_voice_reference = str(self.root / "nao_existe.wav")
        engine = build_tts_engine(cfg)
        self.assertEqual(engine.providers, [])

        (self.root / "nao_existe").mkdir()
        (self.root / "nao_existe" / "python.exe").write_bytes(b"")
        (self.root / "nao_existe.py").write_text("print('x')\n", encoding="utf-8")
        (self.root / "nao_existe.wav").write_bytes(b"RIFF")
        engine = build_tts_engine(cfg)
        self.assertEqual([p.name for p in engine.providers], ["local"])
        self.assertIsInstance(engine.providers[0], LocalCloneTTS)
        self.assertEqual(engine.providers[0].threads, 4)

    def test_local_clone_tts_talks_to_worker_process(self) -> None:
        import base64
        import sys

        from jarvis.voice.local_tts import LocalCloneTTS

        worker = self.root / "fake_worker.py"
        worker.write_text(
            "import base64, json, sys\n"
            "print(json.dumps({'ready': True, 'model': 'fake', 'sample_rate': 24000}), flush=True)\n"
            "for raw in sys.stdin:\n"
            "    msg = json.loads(raw)\n"
            "    if msg.get('shutdown'):\n"
            "        break\n"
            "    if msg.get('cancel'):\n"
            "        continue\n"
            "    pcm = bytes([1, 0, 2, 0])\n"
            "    print(json.dumps({'id': msg['id'], 'audio': base64.b64encode(pcm).decode(), 'sample_rate': 24000}), flush=True)\n",
            encoding="utf-8",
        )
        ref = self.root / "ref.wav"
        ref.write_bytes(b"RIFF")
        client = LocalCloneTTS(
            sys.executable,
            worker,
            ref,
            threads=1,
            startup_timeout=20.0,
            timeout=20.0,
            log_path=self.root / "local_voice.log",
        )

        async def scenario() -> bytes:
            chunks: list[bytes] = []
            try:
                audio = await client.synthesize("Olá, senhor.", on_chunk=chunks.append)
                return audio + b"|" + b"".join(chunks)
            finally:
                await client.close()

        try:
            audio, echoed = asyncio.run(scenario()).split(b"|")
        finally:
            # se falhar antes, garante que o processo não fica órfão
            if client._proc is not None:
                client._proc.kill()
        self.assertEqual(audio, b"\x01\x00\x02\x00")
        self.assertEqual(echoed, b"\x01\x00\x02\x00")
        self.assertIsNone(client._proc)


class ConfigWriteTests(BaseCase):
    def test_set_toml_value_preserves_sections_and_roundtrips(self) -> None:
        import tomllib

        from jarvis.config import set_toml_value

        path = self.root / "jarvis.toml"
        path.write_text(
            '[voice]\n# comentário\ninput_device = ""\noutput_device = ""\nvad_silence_ms = 650\n\n'
            "[ui]\nlisten_on_start = true\n",
            encoding="utf-8",
        )
        tricky = 'Fones "A" \\ B'
        set_toml_value("voice", "input_device", tricky, path)
        set_toml_value("voice", "output_device", "Microfone (AB13X USB Audio)", path)
        set_toml_value("voice", "local_voice_language", "pt-BR", path)
        set_toml_value("wake_word", "word", "jarvis", path)
        set_toml_value("voice", "input_device", "", path)

        data = tomllib.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(data["voice"]["input_device"], "")
        self.assertEqual(data["voice"]["output_device"], "Microfone (AB13X USB Audio)")
        self.assertEqual(data["voice"]["local_voice_language"], "pt-BR")
        self.assertEqual(data["voice"]["vad_silence_ms"], 650)
        self.assertTrue(data["ui"]["listen_on_start"])
        self.assertEqual(data["wake_word"]["word"], "jarvis")


class KeyAndVoiceRefTests(BaseCase):
    def test_set_env_value_updates_and_appends(self) -> None:
        from jarvis.config import set_env_value

        env = self.root / ".env"
        env.write_text("# topo\nGEMINI_API_KEY=antiga\nOUTRA=1\n", encoding="utf-8")
        key = "AIza" + "x" * 30
        set_env_value("GEMINI_API_KEY", key, env)
        set_env_value("JARVIS_LOCAL_VOICE_REFERENCE", "data/voice/fenrir.wav", env)
        text = env.read_text(encoding="utf-8")
        self.assertIn(f"GEMINI_API_KEY={key}", text)
        self.assertEqual(text.count("GEMINI_API_KEY="), 1)
        self.assertIn("OUTRA=1", text)
        self.assertIn("# topo", text)
        self.assertIn("JARVIS_LOCAL_VOICE_REFERENCE=data/voice/fenrir.wav", text)

    def test_save_gemini_key_validates_and_persists(self) -> None:
        import os
        from unittest import mock

        from jarvis import cli

        env = self.root / ".env"
        with mock.patch.dict(os.environ, {}, clear=False):
            ok, message = cli._save_gemini_key("curta", env)
            self.assertFalse(ok)
            self.assertIn("inválida", message)
            self.assertFalse(env.exists())

            key = "AIza" + "k" * 32
            ok, message = cli._save_gemini_key(f'  "{key}"  ', env)
            self.assertTrue(ok)
            self.assertTrue(message.startswith("GEMINI_API_KEY salva em "))
            self.assertIn("AIza…", message)
            self.assertIn(f"GEMINI_API_KEY={key}", env.read_text(encoding="utf-8"))
            self.assertEqual(os.environ.get("GEMINI_API_KEY"), key)

    def test_apply_voice_ref_writes_profile_to_config(self) -> None:
        import contextlib
        import io
        import os
        import tomllib
        from unittest import mock

        from jarvis import cli

        config = self.root / "jarvis.toml"
        config.write_text('[voice]\nlocal_voice_reference = "data/voice/reference_8s.wav"\n', encoding="utf-8")
        ref = self.root / "fenrir.wav"
        buf = io.StringIO()
        with mock.patch.dict(os.environ, {}, clear=False), mock.patch(
            "jarvis.voice.reference.prepare_reference", return_value=ref
        ), contextlib.redirect_stdout(buf):
            os.environ.pop("JARVIS_LOCAL_VOICE_REFERENCE", None)
            code = cli._apply_voice_ref("audio_original.mp3", name="fenrir", config_path=config)
        self.assertEqual(code, 0)
        data = tomllib.loads(config.read_text(encoding="utf-8"))
        self.assertEqual(data["voice"]["local_voice_reference"], str(ref))
        self.assertIn("Voz 'fenrir' definida", buf.getvalue())

        out = io.StringIO()
        with mock.patch.dict(os.environ, {}, clear=False), contextlib.redirect_stdout(out):
            os.environ.pop("JARVIS_LOCAL_VOICE_REFERENCE", None)
            code = cli._apply_voice_ref("audio_original.mp3", name="!!!", config_path=config)
        self.assertEqual(code, 1)
        self.assertIn("nome de voz inválido", out.getvalue())


    def test_prepare_reference_converts_and_trims(self) -> None:
        from unittest import mock

        from jarvis.voice import reference
        from jarvis.voice.reference import ReferenceError, prepare_reference

        src = self.root / "fenrir.mp3"
        src.write_bytes(b"fake")
        calls: list[list[str]] = []

        def fake_run(cmd, log):
            calls.append([str(c) for c in cmd])
            out = Path(cmd[-1])
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(b"wav")

        with mock.patch.object(reference, "PROJECT_ROOT", self.root), mock.patch.object(
            reference, "ffmpeg_exe", return_value="ffmpeg"
        ), mock.patch.object(reference, "_run", side_effect=fake_run), mock.patch.object(
            reference, "_duration", return_value=42.0
        ):
            ref = prepare_reference(src, trim=12, name="Fenrir!", log=lambda _m: None)
            self.assertEqual(ref, self.root / "data" / "voice" / "fenrir.wav")
            self.assertEqual(len(calls), 2)
            self.assertIn("-ar", calls[0])
            self.assertIn("24000", calls[0])
            self.assertIn("-t", calls[1])
            self.assertIn("12.00", calls[1])

            with self.assertRaises(ReferenceError):
                prepare_reference(self.root / "nao_existe.wav", name="fenrir", log=lambda _m: None)
            with self.assertRaises(ReferenceError):
                prepare_reference(src, name="!!!", log=lambda _m: None)


class AudioSwitchTests(BaseCase):
    def test_runtime_switches_audio_devices_and_persists(self) -> None:
        import tomllib

        from jarvis.core.runtime import JarvisRuntime

        path = self.root / "jarvis.toml"
        path.write_text('[voice]\ninput_device = ""\noutput_device = ""\n', encoding="utf-8")
        original = jc.CONFIG_FILE
        jc.CONFIG_FILE = path
        try:
            runtime = JarvisRuntime(self.cfg, enable_audio=False)
            events: list[dict] = []
            runtime.bus.subscribe("*", events.append)

            class _FakeStream:
                def __init__(self) -> None:
                    self.ok = True
                    self.calls: list[str] = []
                    self.last_error = "sem acesso"

                def switch_device(self, name: str) -> bool:
                    self.calls.append(name)
                    return self.ok

            mic, player = _FakeStream(), _FakeStream()
            runtime.mic, runtime.player = mic, player

            self.assertTrue(asyncio.run(runtime.set_input_device("Microfone (AB13X USB Audio)")))
            self.assertEqual(mic.calls, ["Microfone (AB13X USB Audio)"])
            self.assertEqual(self.cfg.voice.input_device, "Microfone (AB13X USB Audio)")

            self.assertTrue(asyncio.run(runtime.set_output_device("Fones de ouvido (AB13X USB Audio)")))
            self.assertEqual(player.calls, ["Fones de ouvido (AB13X USB Audio)"])
            data = tomllib.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(data["voice"]["input_device"], "Microfone (AB13X USB Audio)")
            self.assertEqual(data["voice"]["output_device"], "Fones de ouvido (AB13X USB Audio)")

            player.ok = False
            self.assertFalse(asyncio.run(runtime.set_output_device("Saída inexistente")))
            self.assertEqual(self.cfg.voice.output_device, "Fones de ouvido (AB13X USB Audio)")
            self.assertTrue(any(e["type"] == "warning" for e in events))
            self.assertTrue(any(e["type"] == "info" for e in events))
        finally:
            jc.CONFIG_FILE = original


if __name__ == "__main__":
    unittest.main(verbosity=2)
