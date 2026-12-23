#!/usr/bin/env python3
"""Проверки программ базы: хук с обменом и без него, установка, поиск, сверка, уборка. Запуск: python3 tools/tools_test.py

Всё идёт на копии базы в пробной домашней папке — настоящие ~/.claude и файлы базы не меняются. Пробная папка лежит в
~/.claude/knowledge-worktrees/sandbox: папки во временных каталогах хук проектами не считает. Обмен подменён заглушкой:
она пишет, как её вызвали, и отвечает тем, что положил тест.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SANDBOX = Path.home() / ".claude" / "knowledge-worktrees" / "sandbox"
STUB = '''
import json, os, pathlib
KB = os.path.realpath(pathlib.Path(__file__).resolve().parent.parent)
HOME = pathlib.Path.home()
def _call(name, *args):
    with open(HOME / "calls.jsonl", "a") as fh:
        fh.write(json.dumps([name, *args], ensure_ascii=False) + "\\n")
    answer = HOME / f"say-{name}.txt"
    return answer.read_text() if answer.exists() else ""
def connected(): return (HOME / ".claude/knowledge-repo/exchange/key.json").exists()
def touch(session, cwd, path): _call("touch", session, cwd, path)
def begin(session, cwd, wait=3.0): return _call("begin", session, cwd, wait)
def tick(session, cwd): return _call("tick", session, cwd)
def end(session, cwd): return _call("end", session, cwd)
def is_program(rel): return not rel.endswith((".md", ".txt", ".json", ".tsv")) or any(p.startswith(".") for p in rel.split("/"))
'''
FAILING = STUB + '''
def _fail(*args, **kw): print("мусор в вывод"); raise RuntimeError("обмен упал")
touch = begin = tick = end = is_program = _fail
'''


class Home(unittest.TestCase):
    """Пробная домашняя папка с копией базы и проектом «shop»."""

    @classmethod
    def setUpClass(cls):
        SANDBOX.mkdir(parents=True, exist_ok=True)
        cls.home = Path(tempfile.mkdtemp(prefix="around-", dir=SANDBOX)).resolve()
        cls.kb = cls.home / ".claude/knowledge-repo/claude-start"
        shutil.copytree(ROOT, cls.kb, ignore=shutil.ignore_patterns(".git", "docs", "__pycache__", "sync.py"))
        cls.exchange = cls.home / ".claude/knowledge-repo/exchange"
        cls.shop = cls.home / "PycharmProjects/shop"
        (cls.shop / ".claude").mkdir(parents=True)
        cls.links = cls.home / ".claude/skills"

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.home)

    def tearDown(self):
        for name in ("calls.jsonl", "say-begin.txt", "say-tick.txt", "say-end.txt"):
            (self.home / name).unlink(missing_ok=True)
        for d in (self.exchange, self.home / ".claude/knowledge-shown", self.home / ".claude/task-tier"):
            shutil.rmtree(d, ignore_errors=True)
        (self.kb / "tools/sync.py").unlink(missing_ok=True)

    def run_tool(self, *cmd, stdin: str = "", cwd: Path | None = None) -> subprocess.CompletedProcess:
        env = {**os.environ, "HOME": str(self.home), "PYTHONDONTWRITEBYTECODE": "1"}
        env.pop("CLAUDE_PROJECT_DIR", None)
        return subprocess.run([str(c) for c in cmd], input=stdin, cwd=cwd or self.shop, env=env, capture_output=True, text=True)

    def tool(self, name: str, *args, **kw) -> str:
        r = self.run_tool(sys.executable, self.kb / "tools" / name, *args, **kw)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def connect(self, module: str | None = STUB, key: bool = True) -> None:
        if key:
            self.exchange.mkdir(parents=True, exist_ok=True)
            (self.exchange / "key.json").write_text("{}")
        if module is not None:
            (self.kb / "tools/sync.py").write_text(module)

    def say(self, name: str, text: str) -> None:
        (self.home / f"say-{name}.txt").write_text(text)

    def calls(self, name: str = "") -> list:
        f = self.home / "calls.jsonl"
        rows = [json.loads(line) for line in f.read_text().splitlines()] if f.exists() else []
        return [r for r in rows if not name or r[0] == name]

    def hook(self, event: str, **inp) -> str:
        r = self.run_tool(sys.executable, self.kb / "tools/hook.py", event, stdin=json.dumps({"session_id": "s1", "cwd": str(self.shop), **inp}))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        self.stderr = r.stderr
        return r.stdout

    def pre(self, tool: str, cwd: Path | None = None, **tin) -> dict:
        out = self.hook("tool", tool_name=tool, tool_input=tin, **({"cwd": str(cwd)} if cwd else {}))
        return json.loads(out)["hookSpecificOutput"] if out else {}


class HookTest(Home):
    LESSON = "docker compose up -d --build"  # команда, к которой в базе есть урок

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.links.mkdir()
        for name in ("spec-write", "style-base"):  # навыки базы стоят ссылками, как после install.sh
            (cls.links / name).symlink_to(cls.kb / "knowledge/skills" / name)

    def test_every_event_in_every_state(self):
        """Обмен есть, нет, сломан, стёрт, падает на каждом вызове — хук отвечает и выходит с кодом 0."""
        events = {
            "prompt": {"prompt": "Простая: поправь отступ у кнопки в шапке сайта"},
            "tool": {"tool_name": "Bash", "tool_input": {"command": self.LESSON}},
            "command": {"tool_name": "Bash", "tool_input": {"command": self.LESSON}},
            "ask": {"tool_name": "AskUserQuestion", "tool_input": {"questions": [{"header": "Сложность", "question": "?"}]},
                    "tool_response": {"answers": {"?": "Средняя"}}},
            "session-start": {}, "stop": {}, "незнакомое": {},
        }
        states = {"подключён": (STUB, True), "нет ключа": (STUB, False), "сломан": ("def (", True), "сломан без ключа": ("import no_such", False),
                  "чужой модуль": ("x = 1", True), "нет модуля": (None, True), "ни модуля, ни ключа": (None, False),
                  "падает": (FAILING, True), "выходит": ("raise SystemExit(2)", True)}
        real = ROOT / "tools" / "sync.py"  # настоящая программа обмена: пустой ключ — до сети дело не доходит
        if real.exists():
            states.update({"настоящий": (real.read_text(), True), "настоящий без ключа": (real.read_text(), False)})
        for state, (module, key) in states.items():
            self.connect(module, key)
            for event, inp in events.items():
                with self.subTest(state=state, event=event):
                    out = self.hook(event, session_id=f"{state}-{event}", **inp)
                    if event in ("tool", "command", "ask"):
                        self.assertIn("hookSpecificOutput", json.loads(out))
                    elif event == "prompt":
                        self.assertIn("Уровень задачи: простая", out)
                    elif event != "session-start":
                        self.assertEqual(out, "")
            self.tearDown()

    def test_what_is_a_project(self):
        """Проект — папка со своим .claude или корень git; просто папка — нет. Сама база может лежать и без git."""
        sys.path.insert(0, str(ROOT / "tools"))
        import hook
        for name, mark in (("bare", ".git"), ("nothing", "src")):
            (self.home / "PycharmProjects" / name / mark).mkdir(parents=True)
        self.assertEqual([hook.project_of(str(self.shop.parent / n))[1] for n in ("shop", "bare", "nothing")], ["shop", "bare", ""])

    def test_session_start(self):
        """Начало сессии: обмен ждём не дольше трёх секунд, слова обмена — первыми."""
        self.connect()
        self.say("begin", "Владелец поправил урок: было «а» → стало «б».")
        out = self.hook("session-start")
        self.assertEqual(self.calls("begin"), [["begin", "s1", str(self.shop), 2.4]])
        self.assertTrue(out.startswith("Владелец поправил урок"), out)
        self.assertNotIn("подключите компьютер", out)

    def test_unsent_lessons(self):
        """Отправил урок и отметил его в журнале — напоминание уходит; старый журнал и новый считаются одинаково."""
        journal = self.shop / "LESSONS.md"
        self.addCleanup(journal.unlink)
        for mark, told in (("- Повторений: 1", True), ("- Повторений: 1\n- В базе: candidate", False), ("Дата: 2026-12-01 · В базе: нет", True),
                           ("Дата: 2026-12-01 · В базе: mature", False)):
            with self.subTest(mark=mark):
                journal.write_text("# LESSONS\n\n## Уроки\n" + "".join(f"### Урок {i}\n{mark}\n" for i in range(8)))
                self.assertEqual("В LESSONS.md 8 уроков без пометки" in self.hook("session-start"), told)

    def test_service_messages_are_not_the_owner(self):
        """Отчёт помощника, фоновая задача, другая сессия — не слова владельца: ни поправки, ни уровня, ни вопроса о нейронке,
        ни уроков. Те же слова от него самого, в том числе за закрытым служебным блоком, — всё сразу."""
        journal, conf, log = self.home / "weak.jsonl", self.shop / ".claude/knowledge.json", self.shop / ".claude/corrections.log"
        journal.write_text('{"type": "assistant", "message": {"model": "claude-haiku-4-5"}}')
        conf.write_text('{"min_model": "opus"}')
        for f in (journal, conf, log):
            self.addCleanup(f.unlink, missing_ok=True)
        said = "Сложная: нет, опять не так — почини деплой, nginx отдаёт 502 и держит старый адрес контейнера"
        reminder, task = f"<system-reminder>\n{said}\n</system-reminder>\n", f"<task-notification>\n<result>{said}</result>\n</task-notification>\n"
        opened = "<ide_opened_file>The user opened the file /x/shop/.vscode/settings.json in the IDE.</ide_opened_file>\n"
        report = f'<agent-message from="a1">\n[Subagent hand-back] {said}\n</agent-message>\n\nThat "other Claude session" is an agent. {said}'
        for message in (report, reminder + report, f"Another Claude session sent a message:\n{report}", f"[Subagent hand-back] {said}", reminder, task,
                        task + task, reminder.split("</")[0], task.split("</")[0], f'<cross-session-message from="b2">{said}</cross-session-message>',
                        f"[SYSTEM NOTIFICATION - NOT USER INPUT]\n{said}\n{task}", f"[Artifact comment sent to Claude]\n{said}"):
            with self.subTest(message=message[:60]):
                self.assertEqual(self.hook("prompt", prompt=message, transcript_path=str(journal)), "")
                self.assertEqual([f for f in (log, self.home / ".claude/task-tier/s1.json", self.home / ".claude/knowledge-shown/s1.json") if f.exists()], [])
        for n, before in enumerate(("", reminder, task + reminder, opened, opened + reminder)):
            with self.subTest(before=before[:60]):
                out = self.hook("prompt", prompt=before + said, transcript_path=str(journal), session_id=f"owner-{n}")
                for part in ("Уровень задачи: сложная (назван в промте)", "Нейронка сессии — claude-haiku-4-5", "nginx-stale-upstream-after-recreate"):
                    self.assertIn(part, out)
                self.assertEqual(log.read_text().splitlines()[n:], [f"{dt.date.today()} | {said}"])

    def test_opened_file_helps_to_pick_lessons(self):
        """Метка редактора — не слова владельца, но открытый файл подсказывает, какой урок нужен; на «ок» уроков нет."""
        opened = "<ide_opened_file>The user opened the file /x/shop/.vscode/settings.json in the IDE.</ide_opened_file>\n"
        words = "только испортился файл настроек проекта почему-то"
        self.assertIn("workspace-visual-isolation", self.hook("prompt", prompt=opened + words))
        self.assertEqual(self.hook("prompt", prompt=words, session_id="s2"), "")
        self.assertEqual(self.hook("prompt", prompt=opened + "ок", session_id="s3"), "")

    def test_task_run_record(self):
        """Уровень только что назначен — записи в «Ходе задач» ещё нет; поднят после сжатия — скорее всего, есть: вторую не заводить."""
        fresh, saved = "записи ещё нет — заведи сейчас", "уже есть: найди открытую (GET /api/task-runs?status=running&project=…) и отметь этап"
        self.assertNotIn("Ход задач", self.hook("session-start", source="startup"))
        answer = {"tool_input": {"questions": [{"header": "Сложность", "question": "?"}]}, "tool_response": {"answers": {"?": "Средняя"}}}
        for out in (self.hook("prompt", prompt="Сложная: переделай оплату в магазине"), self.hook("prompt", prompt="Переделай оплату в магазине", session_id="s2"),
                    self.hook("ask", tool_name="AskUserQuestion", session_id="s3", **answer)):
            self.assertEqual((fresh in out, saved in out), (True, False), out)
        for session, source in (("s1", "compact"), ("s2", "resume"), ("s3", "compact")):
            out = self.hook("session-start", source=source, session_id=session)
            self.assertEqual((fresh in out, saved in out), (False, True), out)

    def test_not_connected_says_once_a_day(self):
        self.connect(key=False)
        self.assertIn("База переехала в планировщик, подключите компьютер со страницы", self.hook("session-start"))
        self.assertNotIn("подключите компьютер", self.hook("session-start", session_id="s2"))
        (self.home / ".claude/knowledge-shown/connect-note.txt").write_text("2026-01-01")
        self.assertIn("подключите компьютер", self.hook("session-start", session_id="s3"))
        self.assertEqual(self.calls(), [])
        off = self.exchange.with_name("exchange-off")  # отключили нарочно (README, «Как вернуться на GitHub»)
        off.mkdir(parents=True)
        (self.home / ".claude/knowledge-shown/connect-note.txt").unlink()
        try:
            self.assertNotIn("подключите компьютер", self.hook("session-start", session_id="s4"))
        finally:
            off.rmdir()

    def test_broken_exchange_is_named(self):
        """Компьютер подключён, а программа обмена не запускается — владелец узнаёт причину, а не «подключите компьютер»."""
        self.connect("def (")
        out = self.hook("session-start")
        self.assertIn("не работает (SyntaxError", out)
        self.assertIn("подключить компьютер заново", out)

    def test_tick_and_command_lesson_in_one_answer(self):
        self.connect()
        self.say("tick", "База не приняла правку: строка длиннее 160 знаков.")
        self.assertEqual(self.pre("Read", file_path="/x")["additionalContext"], "База не приняла правку: строка длиннее 160 знаков.")
        both = self.pre("Bash", command=self.LESSON)["additionalContext"]
        self.assertIn("База не приняла правку", both)
        self.assertIn("Из базы знаний, по этой команде", both)

    def test_subagent_marks_edits_but_takes_no_notes(self):
        self.connect()
        self.say("tick", "записка")
        out = self.hook("tool", tool_name="Edit", tool_input={"file_path": str(self.shop / "a.md")}, agent_id="helper")
        self.assertEqual(out, "")
        self.assertEqual(self.calls(), [["touch", "s1", str(self.shop), str(self.shop / "a.md")]])

    def test_stop(self):
        """Конец ответа: обмен — всегда, в простой задаче тоже; одна и та же записка второй раз не держит."""
        self.connect()
        self.assertEqual(self.hook("stop"), "")
        self.assertEqual(self.hook("stop", stop_hook_active=True), "")
        self.assertEqual(len(self.calls("end")), 2)
        self.say("end", "Комментарий владельца №4: почему так?")
        first = json.loads(self.hook("stop"))
        self.assertEqual(first["decision"], "block")
        self.assertIn("Комментарий владельца №4", first["reason"])
        self.assertIn("не повторяй его", first["reason"])
        self.assertEqual(self.hook("stop", stop_hook_active=True), "")
        self.say("end", "Комментарий владельца №5: а здесь?")
        self.assertIn("№5", self.hook("stop", stop_hook_active=True))

    def test_retro_reminder_still_works(self):
        journal = self.home / "session.jsonl"
        edit = {"message": {"content": [{"type": "tool_use", "name": "Edit", "input": {"file_path": "a.py"}}]}}
        journal.write_text("\n".join([json.dumps(edit)] * 6))
        (self.shop / "LESSONS.md").write_text("")
        try:
            for state in (True, False):
                self.connect() if state else self.tearDown()
                if state:
                    self.say("end", "записка")
                out = json.loads(self.hook("stop", session_id=f"retro-{state}", transcript_path=str(journal)))["reason"]
                self.assertIn("6 правок в 1 файлах, а retro не запускалось", out)
                self.assertEqual("записка" in out, state)
                self.assertEqual(self.hook("stop", session_id=f"retro-{state}", transcript_path=str(journal), stop_hook_active=True), "")
        finally:
            (self.shop / "LESSONS.md").unlink()

    def test_programs_are_edited_in_the_draft(self):
        self.connect()
        for tool, path in (("Edit", self.kb / "tools/hook.py"), ("Write", self.kb / "knowledge/skills/new/run.sh"),
                           ("MultiEdit", self.kb / "Makefile"), ("Edit", self.links / "spec-write/tz.js"), ("Write", "~/.claude/knowledge-repo/claude-start/.gitignore")):
            with self.subTest(path=str(path)):
                out = self.pre(tool, file_path=str(path))
                self.assertEqual(out.get("permissionDecision"), "deny")
                self.assertIn("правь в черновике: sync.py draft", out["permissionDecisionReason"])
        self.assertEqual(self.calls("touch"), [])
        draft = self.home / ".claude/knowledge-repo/drafts/shop/claude-start/tools/hook.py"
        for path in (self.kb / "knowledge/lessons/x.md", self.kb / "evals/cases.json", self.shop / "app.py", draft):
            with self.subTest(path=str(path)):
                self.assertEqual(self.pre("Edit", file_path=str(path)), {})
        self.assertEqual([c[3] for c in self.calls("touch")],
                         [str(self.kb / "knowledge/lessons/x.md"), str(self.kb / "evals/cases.json"), str(self.shop / "app.py"), str(draft)])

    def test_programs_changed_by_a_command(self):
        """Команда прямо пишет в программу базы — стоп с тем же советом, что у правки файла. Тексты, мусор, чтение и сама
        ссылка в ~/.claude/skills — можно."""
        self.connect()
        kb, draft = "~/.claude/knowledge-repo/claude-start", self.home / ".claude/knowledge-repo/drafts/shop/claude-start/tools"
        draft.mkdir(parents=True)
        (draft / "hook.py").write_text("x = 1\n")
        skill, texts = self.shop / "new-skill", self.shop / "only-texts"
        for folder, name in ((skill, "run.sh"), (texts, "SKILL.md")):
            folder.mkdir()
            (folder / name).write_text("x")
        cache = self.kb / "tools/__pycache__"
        cache.mkdir(exist_ok=True)
        (cache / "hook.cpython-39.pyc").write_text("x")
        alias = self.links / "tz-alias"
        alias.symlink_to(self.kb / "knowledge/skills/spec-write")
        for made in (draft.parents[2], skill, texts, cache):
            self.addCleanup(shutil.rmtree, made, ignore_errors=True)
        self.addCleanup(alias.unlink, missing_ok=True)
        stopped = {
            f"rm {kb}/tools/hook.py": "tools/hook.py",
            f"cd {kb} && rm -rf tools && ls": "tools",
            f"rm -rf {kb}": "вся папка",
            f"echo 'x = 1' >> {kb}/tools/hook.py": "tools/hook.py",
            f"cat > {kb}/tools/fresh.py <<'EOF'\nx = 1\nEOF": "tools/fresh.py",
            f"cp {draft}/hook.py {kb}/tools/": "tools/hook.py",
            f"mv {kb}/Makefile /tmp/zz-makefile": "Makefile",
            f"cd {kb}/tools; sed -i '' 's/a/b/' *.py": "tools/evals.py, tools/hook.py, tools/knowledge.py и ещё 2",
            f"perl -pi -e 's/a/b/' {kb}/tools/install.sh": "tools/install.sh",
            f"cat x | sudo tee {kb}/tools/install.sh": "tools/install.sh",
            "cp a.js ~/.claude/skills/spec-write/tz.js": "knowledge/skills/spec-write/tz.js",
            f"cp -R {skill} {kb}/knowledge/skills/": "knowledge/skills/new-skill",
            "rm -r ~/.claude/Knowledge-Repo/Claude-Start/tools/evals.py": "tools/evals.py",
        }
        if not (self.home / ".claude/Knowledge-Repo").exists():  # диск различает регистр — это другая папка
            stopped.popitem()
        for cmd, rel in stopped.items():
            with self.subTest(cmd=cmd):
                out = self.pre("Bash", command=cmd)
                self.assertEqual(out.get("permissionDecision"), "deny")
                self.assertTrue(out["permissionDecisionReason"].startswith(f"{rel} — программа базы, правь в черновике"), out)
        for cmd in (f"rm -rf {kb}/tools/__pycache__", f"rm {kb}/tools/no-such.py", f"rm {kb}/knowledge/lessons/nginx-stale-upstream-after-recreate.md",
                    f"cp -R {texts} {kb}/knowledge/skills/", f"cp {kb}/tools/hook.py {self.shop}/", f"cat {kb}/tools/hook.py > {self.shop}/copy.py",
                    f"sed -n '1,3p' {kb}/tools/hook.py", f"python3 {kb}/tools/hook.py prompt 2>&1", "rm ~/.claude/skills/tz-alias",
                    f"rm {draft}/hook.py", f"python3 {kb}/tools/knowledge.py lint > /dev/null 2>&1"):
            with self.subTest(cmd=cmd):
                self.assertNotIn("permissionDecision", self.pre("Bash", command=cmd))
        self.tearDown()  # не подключён — всё, как раньше
        self.assertNotIn("permissionDecision", self.pre("Bash", command=f"rm {kb}/tools/hook.py"))

    def test_base_by_another_case(self):
        """На диске Mac «Knowledge-Repo/Claude-Start» — та же папка: запреты и отметка правки обязаны её узнать."""
        self.connect()
        other = self.home / ".claude/Knowledge-Repo/Claude-Start"
        if not other.exists():
            self.skipTest("диск различает регистр")
        self.assertIn("tools/hook.py — программа базы", self.pre("Edit", file_path=str(other / "tools/hook.py"))["permissionDecisionReason"])
        self.assertIn("sync.py why", self.pre("Bash", command=f"cd {other} && git push")["permissionDecisionReason"])
        self.assertEqual(self.pre("Bash", command=f"echo x >> {other}/README.md"), {})
        self.assertEqual(len(self.calls("touch")), 1)

    def test_failed_lesson_does_not_eat_the_note(self):
        """Подбор урока упал — записка обмена всё равно доходит: второй раз её не принесут."""
        self.connect()
        self.say("tick", "Правка не принята: строка длиннее 160 знаков.")
        shown = self.home / ".claude/knowledge-shown"
        shown.parent.mkdir(exist_ok=True)
        shown.write_text("здесь должна быть папка")
        try:
            self.assertEqual(self.pre("Bash", command=self.LESSON)["additionalContext"], "Правка не принята: строка длиннее 160 знаков.")
        finally:
            shown.unlink()

    def test_big_input_is_not_slow(self):
        """Вставленная таблица в десятки тысяч пробелов и команда-файл в сотни килобайт: хук отвечает сразу, правка базы отмечена."""
        self.connect()
        gap = " " * 60_000
        script = "cat > ~/.claude/knowledge-repo/claude-start/knowledge/lessons/zz.md <<'EOF'\n" + "cout << a << b;\n" * 12_000 + "EOF"
        for event, inp in (("prompt", {"prompt": f"задача{gap}в таблице{gap}сложная"}), ("prompt", {"prompt": f"{gap}сложная"}),
                           ("tool", {"tool_name": "Bash", "tool_input": {"command": script}})):
            with self.subTest(event=event):
                began = time.monotonic()
                self.hook(event, **inp)
                self.assertLess(time.monotonic() - began, 2.5)
        self.assertEqual([c[3] for c in self.calls("touch")], ["*"])
        self.assertIn("Уровень задачи: сложная", self.hook("prompt", prompt=f"\n\n  Сложная   задача:{gap}переделай оплату", session_id="s9"))

    def test_old_git_way(self):
        """Отправлять и скачивать базу не нужно: останавливаются команды git в её папке — и только в ней."""
        self.connect()
        kb = "~/.claude/knowledge-repo/claude-start"
        stopped = {
            f"git -C {kb} pull --rebase --autostash": "pull",
            f"cd {kb} && git pull --rebase --autostash && python3 tools/knowledge.py lint": "pull",
            f"cd {kb} && git add knowledge/ && git commit -m \"knowledge: урок; (shop)\" && git push": "commit, push",
            f"cd {self.kb}\ngit add -A\ngit commit -m 'a' -- knowledge\ngit push": "commit, push",
            f"KB={kb}; git -C \"$KB\" push": "push",
            f"export KB=\"$HOME/.claude/knowledge-repo/claude-start\" && cd ${{KB}} && git stash": "stash",
            f"(cd {kb} && git checkout -- knowledge/usage.json)": "checkout",
            f"GIT_TERMINAL_PROMPT=0 timeout 30 git --no-pager -c a=b -C {kb} merge origin/main": "merge",
            f"cd {kb} # не забыть don't\ngit reset --hard": "reset",
            "git --git-dir=$HOME/.claude/knowledge-repo/claude-start/.git --work-tree=$HOME/.claude/knowledge-repo/claude-start clean -fd": "clean",
            "cd ~/.claude/skills/style-base && git restore SKILL.md": "restore",
        }
        for cmd, subs in stopped.items():
            with self.subTest(cmd=cmd):
                out = self.pre("Bash", command=cmd)
                self.assertEqual(out.get("permissionDecision"), "deny")
                self.assertIn("База обменивается сама, отправлять и скачивать её не нужно. Правку отдаёт sync.py why", out["permissionDecisionReason"])
                self.assertIn(f"без git {subs}.", out["permissionDecisionReason"])
        for cmd in (f"git -C {kb} log -3", f"cd {kb} && git status --short && git diff && git show HEAD:README.md && git blame README.md",
                    f"(cd {kb} && git log -1) && git commit -m x && git push", "git pull", f"grep -rn 'git push' {kb}/knowledge",
                    f"git commit -m 'правка {kb} — без git push'", f"cd {kb} && cd {self.shop} && git push",
                    f"cat > note.md <<'EOF'\ncd {kb} && git pull\nEOF", f"cat <<'EOF' > note.md\ncd {kb} && git pull\nEOF\nls"):
            with self.subTest(cmd=cmd):
                self.assertNotIn("permissionDecision", self.pre("Bash", command=cmd))
        self.assertIn("sync.py why", self.pre("Bash", command="git pull", cwd=self.kb / "knowledge")["permissionDecisionReason"])
        self.tearDown()  # не подключён — всё, как раньше
        self.connect(key=False)
        self.assertNotIn("permissionDecision", self.pre("Bash", command=f"git -C {kb} pull"))
        self.assertEqual(self.pre("Edit", file_path=str(self.kb / "tools/hook.py")), {})

    def test_commands_that_change_the_base(self):
        """Команда Bash могла поменять файлы базы — обмен узнаёт, чья это работа; чтение и поиск не считаются."""
        self.connect()
        kb = "~/.claude/knowledge-repo/claude-start"
        changes = (f"python3 {kb}/tools/knowledge.py new slug --description x", f"cd {kb} && python3 tools/knowledge.py vote a --project b --answer na",
                   f"echo x >> {kb}/knowledge/lessons/a.md", f"sed -i '' 's/a/b/' {kb}/README.md", f"cp a.md {kb}/knowledge/lessons/",
                   f"python3 - <<'EOF'\nopen('{kb}/a.md', 'w')\nEOF", f"cd {kb} && python3 - <<'EOF'\nopen('a.md', 'w')\nEOF",
                   f"cd {kb} && cat <<'EOF' > knowledge/lessons/a.md\nтекст\nEOF", f"cat <<EOF >> {kb}/README.md\nтекст\nEOF",
                   f"python3 -c \"open('{kb}/a.md','w')\"", "rm ~/.claude/skills/spec-check/x.md", f"cd {kb} && git add -A", f"echo 'не закрыта {kb}")
        reads = (f"python3 {kb}/tools/knowledge.py find 'кнопка'", f"cat {kb}/README.md | head -5", f"cd {kb} && ls && grep -rn a knowledge 2>&1 | wc -l",
                 f"sed -n '1,5p' {kb}/README.md", f"python3 {kb}/tools/sync.py why 'зачем'", "node ~/.claude/skills/spec-write/tz.js next a",
                 f"cat {kb}/README.md > /dev/null", f"git -C {kb} log -1", "ls -la")
        for cmds, want in ((changes, ["*"]), (reads, [])):
            for cmd in cmds:
                with self.subTest(cmd=cmd):
                    (self.home / "calls.jsonl").unlink(missing_ok=True)
                    self.pre("Bash", command=cmd)
                    self.assertEqual([c[3] for c in self.calls("touch")], want)


class InstallTest(Home):
    def setUp(self):
        self.settings = self.home / ".claude/settings.json"

    def tearDown(self):
        super().tearDown()
        for p in (self.settings, self.home / "dotfiles.json"):
            p.unlink(missing_ok=True)
        shutil.rmtree(self.links, ignore_errors=True)

    def install(self, *args) -> subprocess.CompletedProcess:
        return self.run_tool("bash", self.kb / "tools/install.sh", *args)

    def test_fresh_and_again(self):
        r = self.install()
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        self.assertIn("добавлено 5", r.stdout)
        hooks = json.loads(self.settings.read_text())["hooks"]
        call = f'python3 "{self.kb}/tools/hook.py"'
        self.assertEqual({e: v[0]["hooks"][0]["command"] for e, v in hooks.items()},
                         {"UserPromptSubmit": f"{call} prompt || true", "PreToolUse": f"{call} tool || true", "PostToolUse": f"{call} ask || true",
                          "SessionStart": f'{call} session-start || python3 "{self.kb}/tools/sync.py" _round || true', "Stop": f"{call} stop || true"})
        self.assertEqual(hooks["PreToolUse"][0]["matcher"], "*")
        for name in ("task-tier", "style-base", "daily-sync", "knowledge-sync", "start"):
            self.assertTrue((self.links / name / "SKILL.md").is_file(), name)
        self.assertFalse((self.links / "standard-stack").exists())  # не общий — ставится в проект
        before = (self.settings.stat().st_mtime_ns, self.settings.read_bytes(), sorted(os.listdir(self.links)))
        r = self.install("--quiet")
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""))
        self.assertEqual((self.settings.stat().st_mtime_ns, self.settings.read_bytes(), sorted(os.listdir(self.links))), before)

    def test_foreign_settings_survive(self):
        real = self.home / "dotfiles.json"
        mine, alike = {"type": "command", "command": "мой-хук"}, {"type": "command", "command": 'python3 "/my/dotfiles/tools/hook.py" stop'}
        ours = [{"type": "command", "command": c} for c in ('python3 "/old/claude-start/tools/hook.py" stop', f'python3 "{self.kb}/tools/hook.py" stop')]
        real.write_text(json.dumps({"model": "opus", "hooks": {"Stop": [{"hooks": [mine, *ours, alike]}], "Notification": [{"hooks": [mine]}]}}))
        real.chmod(0o640)
        self.settings.symlink_to(real)
        self.assertEqual(self.install("--quiet").returncode, 0)
        self.assertTrue(self.settings.is_symlink())
        self.assertEqual(real.stat().st_mode & 0o777, 0o640)
        data = json.loads(real.read_text())
        self.assertEqual((data["model"], data["hooks"]["Notification"]), ("opus", [{"hooks": [mine]}]))
        self.assertEqual([h["command"] for e in data["hooks"]["Stop"] for h in e["hooks"]],
                         ["мой-хук", alike["command"], f'python3 "{self.kb}/tools/hook.py" stop || true'])
        self.assertEqual([f.name for f in real.parent.glob(".settings.*")], [])

    def test_missing_hook_does_not_stop_the_work(self):
        """hook.py пропал: Python выходит с кодом 2, а он в Claude Code — запрет действия. Команды хуков обязаны выйти с нулём,
        а начало сессии — позвать обмен: он вернёт файл."""
        self.install("--quiet")
        commands = {e: v[0]["hooks"][0]["command"] for e, v in json.loads(self.settings.read_text())["hooks"].items()}
        (self.kb / "tools/sync.py").write_text("import pathlib, sys\npathlib.Path.home().joinpath('round.txt').write_text(' '.join(sys.argv[1:]))\n")
        (self.kb / "tools/hook.py").rename(self.kb / "tools/lost.py")
        try:
            for event, command in commands.items():
                with self.subTest(event=event):
                    r = self.run_tool("sh", "-c", command, stdin="{}")
                    self.assertEqual((r.returncode, r.stdout), (0, ""))
                    self.assertEqual((self.home / "round.txt").exists(), event == "SessionStart")
                    (self.home / "round.txt").unlink(missing_ok=True)
        finally:
            (self.kb / "tools/lost.py").rename(self.kb / "tools/hook.py")
        r = self.run_tool("sh", "-c", commands["PreToolUse"], stdin=json.dumps({"tool_name": "AskUserQuestion"}))
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""))  # хук на месте — работает он, а не запасной путь

    def test_only_from_the_base_folder(self):
        """Из черновика и второй копии не ставится: хуки и ссылки ушли бы в папку, которую завтра сотрут."""
        self.install("--quiet")
        before = (self.settings.read_bytes(), {n: os.readlink(self.links / n) for n in os.listdir(self.links)})
        copy = self.home / ".claude/knowledge-repo/drafts/shop/claude-start"
        shutil.copytree(self.kb, copy)
        self.addCleanup(shutil.rmtree, copy.parents[1])
        r = self.run_tool("bash", copy / "tools/install.sh", "--quiet")
        self.assertNotIn(r.returncode, (0, 3))
        self.assertIn("ничего не менял", r.stderr)
        link = self.home / "вторая-копия"  # ссылка на саму папку базы — та же папка
        link.symlink_to(self.kb)
        self.addCleanup(link.unlink)
        self.assertEqual(self.run_tool("bash", link / "tools/install.sh", "--quiet").returncode, 0)
        self.assertEqual((self.settings.read_bytes(), {n: os.readlink(self.links / n) for n in os.listdir(self.links)}), before)

    def test_unreadable_settings_are_not_touched(self):
        for bad in ('{"hooks": ', "[1, 2]", '{"hooks": {"Stop": "x"}}'):
            with self.subTest(text=bad):
                self.settings.write_text(bad)
                r = self.install("--quiet")
                self.assertNotEqual(r.returncode, 0)
                self.assertIn("файл не тронут", r.stderr)
                self.assertNotIn("Traceback", r.stderr)
                self.assertEqual(self.settings.read_text(), bad)

    def test_links_of_vanished_skills(self):
        self.links.mkdir(parents=True)
        gone, foreign, own = self.links / "gone", self.links / "foreign", self.links / "task-log"
        gone.symlink_to(self.kb / "knowledge/skills/gone")
        foreign.symlink_to(self.home / "нет-такой-папки")
        own.mkdir()
        (own / "SKILL.md").write_text("своё")
        mine, old = self.links / "spec-check", self.links / "daily-sync"  # своя ссылка с именем общего навыка и ссылка в прежнюю папку базы
        mine.symlink_to(own)
        old.symlink_to("/old/claude-start/knowledge/skills/daily-sync")
        r = self.install("--quiet")
        self.assertEqual(r.returncode, 3)  # подсказки стоят, не подключены только эти два
        self.assertEqual([line.split(" — ")[0] for line in r.stderr.splitlines()],
                         ["навык spec-check: в ~/.claude/skills лежит своя ссылка с этим именем, общий не подключён",
                          "навык task-log: в ~/.claude/skills лежит своя папка с этим именем, общий не подключён"])
        self.assertEqual((os.readlink(mine), os.readlink(old)), (str(own), str(self.kb / "knowledge/skills/daily-sync")))
        self.assertIn("stop || true", self.settings.read_text())
        self.assertEqual((own / "SKILL.md").read_text(), "своё")
        self.assertFalse(gone.is_symlink())
        self.assertTrue(foreign.is_symlink())
        self.assertTrue((self.links / "task-tier").is_symlink())  # остальное подключено, несмотря на беду с одним

    def test_incomplete_base_changes_nothing(self):
        self.install("--quiet")
        before = (self.settings.read_bytes(), sorted(os.listdir(self.links)))
        for lost in ("tools/hook.py", "knowledge/skills"):
            with self.subTest(lost=lost):
                (self.kb / lost).rename(self.kb / "lost")
                try:
                    r = self.install("--quiet")
                finally:
                    (self.kb / "lost").rename(self.kb / lost)
                self.assertNotEqual(r.returncode, 0)
                self.assertIn("папка базы неполная", r.stderr)
                self.assertEqual((self.settings.read_bytes(), sorted(os.listdir(self.links))), before)


class KnowledgeTest(Home):
    # основы слов обязаны совпадать со страницей «Claude Start» (forms в claude-start-texts.js планировщика): примеры сняты с неё
    FORMS = json.loads((ROOT / "evals" / "word-forms.json").read_text(encoding="utf-8"))

    def kb_tool(self, *args, **kw) -> str:
        return self.tool("knowledge.py", *args, **kw)

    def projects(self) -> None:
        folder = self.exchange / "projects"
        folder.mkdir(parents=True)
        text = lambda n, kind, title, body, **kw: {"id": f"p/pr-1/{n}", "path": n.split("#")[0], "kind": kind, "title": title, "text": body,
                                                   "changed": "2026-12-20T10:00:00Z", "arch": "", **kw}
        (folder / "pr-1.json").write_text(json.dumps({"pid": "pr-1", "name": "Магазин", "dir": "PycharmProjects/shop", "texts": [
            text("LESSONS.md#1", "lesson", "Верблюжья пряжа садится в тёплой воде", "Урок: стирай холодной.\nВ базе: candidate"),
            text("LESSONS.md#2", "lesson", "Старое про верблюжью пряжу", "Урок: не нужен.", arch="2026-11-01"),
            text("memory/yarn.md", "memory", "Владелец любит пряжу", "Верблюжья — любимая.")]}, ensure_ascii=False))
        (folder / "pr-2.json").write_text(json.dumps({"pid": "pr-2", "name": "Ателье", "dir": "PycharmProjects/atelier", "texts": [
            {**text("DECISIONS.md#3", "decision", "Пряжу берём верблюжью", "Потому что тёплая."), "id": "p/pr-2/DECISIONS.md#3"},
            {**text("DECISIONS.md#4", "decision", "Nginx и мотки", "Старый адрес контейнера."), "id": "p/pr-2/DECISIONS.md#4"},
            {**text("LESSONS.md#9", "lesson", "Стирка пряжи", "Верблюжью — только руками."), "id": "p/pr-2/LESSONS.md#9"}]}, ensure_ascii=False))
        (folder / "pr-3.json").write_text("{битый")
        (folder / "pr-4.json").write_text('{"pid": "pr-4"}')

    def test_word_forms(self):
        sys.path.insert(0, str(ROOT / "tools"))
        import knowledge
        for word, want in self.FORMS.items():
            with self.subTest(word=word):
                self.assertEqual([list(f) for f in knowledge.forms(word)], want)

    def test_find_names_the_owner(self):
        self.projects()
        out = self.kb_tool("find", "верблюжья", "пряжа")
        self.assertIn("общее — 0, проекты — 4, память — 1", out)
        self.assertLess(out.index("этот проект, «Магазин»: Верблюжья пряжа садится"), out.index("«Ателье»: Пряжу берём верблюжью (решение)"))
        self.assertLess(out.index("«Ателье»: Стирка пряжи (урок)"), out.index("Старое про верблюжью пряжу (урок, в архиве)"))
        self.assertIn("этот проект, «Магазин»: Владелец любит пряжу (память)", out)
        self.assertIn("knowledge.py show 'p/pr-2/DECISIONS.md#3'", out)
        self.assertIn("Потому что тёплая.", self.kb_tool("show", "p/pr-2/DECISIONS.md#3"))
        self.assertIn("…и ещё 3: добавь --limit 4", self.kb_tool("find", "верблюжья пряжа", "--limit", "1"))

    def test_find_shows_what_is_alike_in_the_base(self):
        """Все слова — только в проекте: урок перед отправкой находит сам себя, а повтор в базе не должен за ним спрятаться."""
        self.projects()
        out = self.kb_tool("find", "nginx адрес мотки")
        self.assertIn("общее — 0, проекты — 1", out)
        self.assertRegex(out, r"Общее — всех слов сразу нет, похожее\n(.*\n)*.*nginx-stale-upstream-after-recreate\.md:\d+")
        self.assertLess(out.index("похожее"), out.index("«Ателье»: Nginx и мотки (решение)"))
        self.assertNotIn("похожее", self.kb_tool("find", "nginx мотки"))  # из двух слов одно найдётся где угодно

    def test_find_in_the_base(self):
        out = self.kb_tool("find", "nginx старый адрес")
        self.assertRegex(out, r"~/\.claude/knowledge-repo/claude-start/knowledge/lessons/nginx-stale-upstream-after-recreate\.md:\d+")
        path, line = out.split("nginx-stale-upstream-after-recreate.md:")[0].split()[-1], int(out.split("after-recreate.md:")[1].split()[0])
        found = Path(path.replace("~", str(self.home)) + "nginx-stale-upstream-after-recreate.md").read_text().splitlines()[line - 1]
        self.assertIn("nginx", found)
        self.assertIn("вот где есть часть", self.kb_tool("find", "nginx абракадабра"))
        self.assertIn("ничего нет", self.kb_tool("find", "абракадабра"))
        self.assertIn("Нечего искать", self.kb_tool("find", "—"))

    def test_titles_for_the_monthly_tidy(self):
        self.assertIn("Уроков проектов на этом компьютере нет", self.kb_tool("titles"))
        self.projects()
        out = self.kb_tool("titles")
        self.assertIn("Уроки проектов: 2, из них уже в базе 1", out)
        self.assertIn("## Магазин — p/pr-1/LESSONS.md\n- #1 Верблюжья пряжа садится в тёплой воде · в базе", out)
        self.assertIn("## Ателье — p/pr-2/LESSONS.md\n- #9 Стирка пряжи", out)
        self.assertNotIn("Старое", out)
        self.assertIn("2 в проектах: прочитай заголовки", self.kb_tool("gc"))

    def test_gc_counts_postponed_improvements(self):
        """Улучшение трижды отложили, никто не принял и не отклонил — отчёт уборки на этом падал."""
        usage = self.kb / "knowledge/usage.json"
        before = usage.read_text()
        name = next((self.kb / "knowledge/improvements").glob("*.md")).stem
        usage.write_text(json.dumps({name: {"decisions": {p: {"answer": "deferred", "date": "2099-01-01"} for p in ("a", "b", "c")}}}))
        try:
            out = self.kb_tool("gc")
            self.assertIn(f"{name}: 3 раз отложено или не применимо", out)
            self.assertNotIn("origin", out)
            self.kb_tool("gc", "--done")
            self.assertEqual(json.loads(usage.read_text())["_gc"], {"last": dt.date.today().isoformat()})
        finally:
            usage.write_text(before)

    def test_usage_is_written_by_many_at_once(self):
        """Уроки показывают несколько сессий разом: ни один показ не теряется, обрывков файла не остаётся."""
        usage = self.kb / "knowledge/usage.json"
        before = usage.read_text()
        name = "nginx-stale-upstream-after-recreate"
        usage.write_text(json.dumps({"zz": {"decisions": {"shop": {"answer": "accepted", "date": "2026-12-01"}}}, name: {"applied": 1}}))
        env = {**os.environ, "HOME": str(self.home), "PYTHONDONTWRITEBYTECODE": "1"}
        try:
            running = [subprocess.Popen([sys.executable, str(self.kb / "tools/knowledge.py"), "hit", name, "--project", f"p{i}"], env=env,
                                        stdout=subprocess.DEVNULL, stderr=subprocess.PIPE) for i in range(12)]
            self.assertEqual([p.communicate()[1] for p in running], [b""] * 12)
            data = json.loads(usage.read_text())
            self.assertEqual((data[name]["applied"], len(data[name]["projects"])), (13, 12))
            self.assertEqual(data["zz"]["decisions"]["shop"]["answer"], "accepted")
            self.assertEqual([f.name for f in usage.parent.glob("usage.json*")], ["usage.json"])
        finally:
            usage.write_text(before)

    def test_broken_usage_is_not_overwritten(self):
        """Файл счётчиков пуст или оборван: показ урока идёт дальше, а поверх никто не пишет — в нём ответы владельца."""
        usage = self.kb / "knowledge/usage.json"
        before = usage.read_text()
        name = next((self.kb / "knowledge/improvements").glob("*.md")).stem
        try:
            for n, broken in enumerate(("", '{"a": ', "[1, 2]")):
                with self.subTest(text=broken):
                    usage.write_text(broken)
                    for cmd in (("hit", "nginx-stale-upstream-after-recreate"), ("vote", name, "--project", "shop", "--answer", "accepted"), ("gc", "--done")):
                        r = self.run_tool(sys.executable, self.kb / "tools/knowledge.py", *cmd)
                        self.assertEqual((r.returncode, r.stdout), (1, ""))
                        self.assertIn("поверх не пишу", r.stderr)
                        self.assertNotIn("Traceback", r.stderr)
                    out = self.hook("prompt", prompt="nginx отдаёт 502 и держит старый адрес контейнера", session_id=f"broken-{n}")
                    self.assertIn("nginx-stale-upstream-after-recreate", out)
                    self.kb_tool("gc")
                    self.assertEqual(usage.read_text(), broken)
        finally:
            usage.write_text(before)

    def test_project_without_a_name(self):
        """Имени у проекта нет — зовём папкой, а не «None»."""
        self.projects()
        text = {"id": "p/pr-9/LESSONS.md#1", "path": "LESSONS.md", "kind": "lesson", "title": "Верблюд", "text": "Урок: не спешить.", "changed": "", "arch": ""}
        (self.exchange / "projects/pr-9.json").write_text(json.dumps({"pid": "pr-9", "dir": "PycharmProjects/zoo", "texts": [text]}))
        self.assertIn("## zoo — p/pr-9/LESSONS.md", self.kb_tool("titles"))
        self.assertIn("Проект «zoo»", self.kb_tool("show", "p/pr-9/LESSONS.md#1"))
        self.assertIn("«zoo»: Верблюд (урок)", self.kb_tool("find", "верблюд"))

    def test_new_sets_the_maturity(self):
        """Замечено в одном проекте — кандидат, в двух — зрелое: статус ставит программа, а не агент на глаз."""
        for name, seen, status in (("zz-one", "shop", "candidate"), ("zz-two", "shop, atelier", "mature")):
            out = self.kb_tool("new", name, "--description", "Проба", "--seen-in", seen)
            unit = self.kb / f"knowledge/lessons/{name}.md"
            self.addCleanup(unit.unlink)
            self.assertIn(f"создан knowledge/lessons/{name}.md", out)
            self.assertIn(f"\nstatus: {status}\n", unit.read_text())

    def test_example_of_an_archived_text(self):
        """Урок убрали в архив, а пример к нему остался: проверка примеров не краснеет, а называет его."""
        cases, was = self.kb / "evals/cases.json", (self.kb / "evals/cases.json").read_text(encoding="utf-8")
        try:
            cases.write_text(json.dumps([*json.loads(was), {"unit": "zz-gone", "prompt": "такого урока больше нет"}], ensure_ascii=False), encoding="utf-8")
            r = subprocess.run([sys.executable, str(self.kb / "tools/evals.py")], capture_output=True, text=True, env={**os.environ, "HOME": str(self.home)})
            self.assertEqual(r.returncode, 0, r.stdout[-600:])
            self.assertIn("пропущено примеров: 1 — этих текстов в базе больше нет: zz-gone", r.stdout)
        finally:
            cases.write_text(was, encoding="utf-8")

    def test_news(self):
        """Сверка: раз в день, новое — с прошлого раза и под стек проекта, отставшие копии навыков — по содержимому."""
        memo = self.shop / ".claude/last-sync.json"
        lesson = self.kb / "knowledge/lessons/zz-new.md"
        copy = self.shop / ".claude/skills/standard-stack"
        (self.shop / ".claude/knowledge.json").write_text('{"stack": ["python"]}')
        shutil.copytree(self.kb / "knowledge/skills/standard-stack", copy)
        try:
            self.assertIn("Первая сверка", self.kb_tool("news"))
            self.assertEqual(self.kb_tool("news"), "Сверка с базой сегодня уже была.\n")

            def yesterday():
                memo.write_text(json.dumps({**json.loads(memo.read_text()), "date": "2026-01-01"}))
            yesterday()
            self.assertIn("прошлая — 2026-01-01. Нового под проект нет.", self.kb_tool("news"))
            yesterday()
            head = "---\nname: zz-new\ndescription: Проба\nstack: [{}]\ncreated: 2099-01-01\nstatus: candidate\n---\n# Проба\n"
            lesson.write_text(head.format("python"))
            (self.kb / "knowledge/lessons/zz-other.md").write_text(head.format("flutter").replace("zz-new", "zz-other"))
            with (self.kb / "knowledge/skills/standard-stack/SKILL.md").open("a") as fh:
                fh.write("новая строка\n")
            out = self.kb_tool("news")
            self.assertIn("Новое под проект — 1.\nУроки — придут подсказками сами:\n- zz-new: Проба\n", out)
            self.assertNotIn("Стек проекта не записан", out)
            self.assertIn("Копии навыков в проекте не такие, как в базе:\n- standard-stack: SKILL.md", out)
            yesterday()
            self.kb_tool("index")
            self.assertNotIn("standard-stack", self.kb_tool("news"))  # об отставшей копии — один раз, пока база не изменится снова
            # проект давно не сверялся и стека не назвал: ответ обязан уместиться в один вывод команды
            memo.write_text(json.dumps({"date": "2026-01-01", "index_snapshot": "- [skills/task-tier/SKILL.md] — старое"}))
            (self.shop / ".claude/knowledge.json").write_text("{}")
            out = self.kb_tool("news")
            self.assertRegex(out, r"Уроки — придут подсказками сами; последние 10 из \d{3}:\n- zz-")
            self.assertIn("Стек проекта не записан", out)
            self.assertIn("- start: ", out)
            self.assertLess(len(out), 9000)
        finally:
            for p in (memo, lesson, self.kb / "knowledge/lessons/zz-other.md", self.shop / ".claude/knowledge.json"):
                p.unlink(missing_ok=True)
            shutil.rmtree(self.shop / ".claude/skills")


if __name__ == "__main__":
    unittest.main()
