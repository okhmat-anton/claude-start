#!/usr/bin/env python3
"""Обмен этого компьютера с базой «Claude Start» в планировщике: своё отдаёт, новое забирает.

  why "зачем" [файл …]     отдать правки сейчас, с причиной; без файлов — всё, что меняла эта сессия
  draft                    черновик базы для программ: готовит его и печатает путь
  offer --gives "что изменится" --why "зачем" --checked "чем проверено" [файл …]
                           предложить владельцу программы из черновика; без файлов — всё, что в нём поменяли
  say <номер> "ответ"      ответить владельцу в ленте текста
  done <номер>             правка владельца внесена другими словами; у спора за строку — верно то, что в базе
  status                   когда был обмен, что не принято, чего ждём
  round                    один обмен сейчас
  connect <адрес> <код>    подключить компьютер — эту команду даёт страница планировщика

Крючку hook.py — connected, touch, begin, tick, end, is_program, KB: они не печатают и не бросают.

Как устроено. exchange/mirror — база, какой её отдал планировщик в последний раз. Чем папка базы отличается от mirror — своё:
оно уходит правкой вместе с версией, от которой правили; складывает правки планировщик. Чем список планировщика отличается от
mirror — новое: ложится в папку, если файла за это время никто не тронул. Сначала папка, потом mirror: оборвался обмен
в любом месте — следующий его доделает. Программы (is_program) в папке — только принятые владельцем: правка уезжает
в черновик, новая ставится после пробного запуска. Копии проектов и память — раздел «Знания проектов».
Только стандартная библиотека, Python 3.9; сеть — curl: системный Python на Mac не видит сертификатов.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import time

HOME = os.path.realpath(os.path.expanduser("~"))
REPO = os.path.join(HOME, ".claude", "knowledge-repo")
KB = os.path.realpath(os.path.join(REPO, "claude-start"))
EX = os.path.join(REPO, "exchange")
MIRROR, NOTES, DRAFTS = os.path.join(EX, "mirror"), os.path.join(EX, "notes"), os.path.join(REPO, "drafts")
ME = "python3 ~/.claude/knowledge-repo/claude-start/tools/sync.py"

EVERY = 600         # работает дольше 10 минут после прошлого обмена — новый обмен
RIPE = 600          # правка без пояснения уходит, когда файл 10 минут никто не трогал
SILENT = 7200       # сессия молчит два часа — её записки получает другая
DAY = 86400
PART = 3_500_000    # байт в одной отправке: сервер принимает до 5 МБ
LIMIT = 1024 * 1024 # байт: файл больше база не берёт

MAIN = "project_start.md"
USAGE, INDEX = "knowledge/usage.json", "knowledge/INDEX.md"
SERVICE = (USAGE, INDEX)       # счётчики складываются числами, оглавление собирается на месте: правками не считаются
NEEDED = ("tools/hook.py", "tools/knowledge.py", "tools/sync.py", "tools/install.sh")     # пропадёт хоть один — встанут все сессии
JUNK = re.compile(r"^\.DS_Store$|\.pyc$|\.tmp$|\.tmp\.|\.sw[a-p]$|~$|^\.#|\.sync-\d+$")
SKIP = (".git", "__pycache__", "node_modules")
UNREAD = object()              # файл есть, а прочитать не вышло: не трогаем и стёртым не считаем


class Trouble(Exception):
    """Обмен не вышел; причина — словами для человека."""


class Unsure(Trouble):
    """Проба не успела или не запустилась: судить по ней о программе нельзя."""

    def __init__(self, rel: str):
        super().__init__(f"проба не закончилась на {rel} — компьютер занят, повтори через минуту")
        self.rel = rel


# --------------------------------------------------------------------------- мелочи


def is_program(rel: str) -> bool:
    """То, что компьютер запускает сам: всё, кроме .md .txt .json .tsv, и любое имя или папка с точки. Как isProgram на сервере."""
    return any(s.startswith(".") for s in rel.split("/")) or not re.search(r"\.(md|txt|json|tsv)$", rel, re.I)


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def as_text(data: bytes) -> str:
    """Байты → текст. Не текст — нулевой знак: по нему базе видно, что файл она не возьмёт, и отказ виден на странице. Файл из
    управляющих знаков (нули после сбоя диска) — тоже: в отправке они занимают вшестеро больше места."""
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return "\0"
    return "\0" if "\0" in text or weight(text) > 2 * LIMIT + 2 else text


def weight(row) -> int:
    """Сколько байт это займёт в отправке."""
    return len(json.dumps(row, ensure_ascii=False).encode())


def pack(data, size: int = 0) -> dict:
    """Текст для отправки (None — файла нет). Больше предела — только размер: откажут этому файлу, а не всей отправке."""
    size = max(size, len(data or b""))
    return {"text": "\0", "size": size} if size > LIMIT else {"text": None if data is None else as_text(data)}


def iso(t: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(t)) + f".{int(t * 1000) % 1000:03d}Z"


def many(n: int, one: str, few: str, lot: str) -> str:
    word = one if n % 10 == 1 and n % 100 != 11 else few if n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14) else lot
    return f"{n} {word}"


def quote(lines, limit: int = 30) -> str:
    rows = list(lines) or ["(пусто: строка убрана)"]
    return "\n".join(f"> {r}" for r in rows[:limit]) + (f"\n> … и ещё {len(rows) - limit}" if len(rows) > limit else "")


def slurp(path: str):
    """Байты файла; нет его — None."""
    try:
        with open(path, "rb") as fh:
            return fh.read()
    except (FileNotFoundError, NotADirectoryError):
        return None


def put(path: str, data: bytes, mode: int = 0o644) -> None:
    """Записать подменой: мига, когда файла нет или он записан наполовину, не бывает."""
    folder, name = os.path.split(path)
    os.makedirs(folder, exist_ok=True)
    tmp = os.path.join(folder, f"{name[:80]}.sync-{os.getpid()}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise


def load(name: str) -> dict:
    try:
        data = json.loads(slurp(os.path.join(EX, name)) or b"{}")
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def store(name: str, data: dict) -> None:
    put(os.path.join(EX, name), json.dumps(data, ensure_ascii=False).encode(), 0o600)


def log(line: str) -> None:
    path = os.path.join(EX, "log.txt")
    try:
        if os.path.exists(path) and os.path.getsize(path) > 300_000:
            put(path, (slurp(path) or b"")[-150_000:], 0o600)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(f"{time.strftime('%d.%m %H:%M:%S')} {line}\n")
    except OSError:
        pass


def scan(root: str, known=()) -> dict:
    """{путь: байты} всей папки, без мусора и .git. Не прочитали или на пути символьная ссылка — UNREAD, и у known за нею тоже:
    иначе это сошло бы за удаление. Имена — в той же записи, что на сервере (NFC)."""
    import unicodedata
    out, links = {}, []
    for at, dirs, names in os.walk(root):
        dirs[:] = [d for d in dirs if d not in SKIP]
        for name in [*names, *(d for d in dirs if os.path.islink(os.path.join(at, d)))]:
            path = os.path.join(at, name)
            if JUNK.search(name):
                if re.search(r"\.sync-\d+$", name) and time.time() - os.lstat(path).st_mtime > 60:
                    os.remove(path)            # обмен оборвался посреди записи — это её обрывок
                continue
            rel = unicodedata.normalize("NFC", os.path.relpath(path, root))
            if os.path.islink(path):
                links.append(rel)
                data = UNREAD
            else:
                try:
                    data = slurp(path)
                except OSError:
                    data = UNREAD
            if data is not None:
                out[rel] = data
    out.update({rel: UNREAD for rel in known for link in links if rel.startswith(link + "/")})
    return out


def fold(rel: str) -> str:
    """Имя, каким его видит Mac: большие буквы и малые — одно и то же. Так же сравнивает сервер."""
    import unicodedata
    return unicodedata.normalize("NFKD", rel).upper().lower()


def same_names(root: str, have: dict, known) -> list:
    """Сменили только регистр букв — для Mac имя то же, и второго такого база не возьмёт: возвращаем прежнее, на диске и в have,
    иначе это ушло бы удалением. → прежние имена."""
    gone, back = {fold(rel): rel for rel in known if rel not in have}, []
    for new in [rel for rel in have if rel not in known and have[rel] is not UNREAD and fold(rel) in gone]:
        old = gone[fold(new)]
        want, now = old.split("/"), new.split("/")
        try:
            for i, name in enumerate(want):
                at = os.path.join(root, *want[:i], now[i])
                if now[i] != name and os.path.lexists(at):      # папку мог вернуть предыдущий файл
                    os.rename(at, os.path.join(root, *want[:i], name))
        except OSError as err:
            log(f"имя {new} не вернулось к {old}: {err}")
            continue
        have[old] = have.pop(new)
        back.append(old)
    return back


def linked(root: str, rel: str) -> bool:
    """На пути к файлу — символьная ссылка: запись по ней ушла бы из папки."""
    parts = rel.split("/")
    return any(os.path.islink(os.path.join(root, *parts[:i + 1])) for i in range(len(parts)))


def inside(path: str, folder: str) -> bool:
    return path == folder or path.startswith(folder.rstrip("/") + "/")


def run(cmd: list, timeout: int = 30, **more):
    """Ответ команды — (код, вывод, ошибки); не запустилась или не успела — код -1."""
    import subprocess
    try:
        r = subprocess.run(cmd, stdin=None if "input" in more else subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout, **more)
        return r.returncode, r.stdout, r.stderr.decode("utf-8", "replace")
    except (OSError, subprocess.SubprocessError) as ex:
        return -1, b"", str(ex)


def git(root: str, *args: str, timeout: int = 30) -> bytes:
    """Ответ git; нет git, репозитория или времени — пусто. На Mac без инструментов разработчика git — заглушка с окном «установить»."""
    import shutil
    if shutil.which("git") == "/usr/bin/git" and sys.platform == "darwin" and run(["xcode-select", "-p"])[0]:
        return b""
    code, out, _ = run(["git", "-C", root, "-c", "core.quotepath=off", *args], timeout, env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"})
    return out if code == 0 else b""


class lock:
    """Папку базы делят все сессии компьютера: обмен — один за раз. folder — замок на ней самой: под таким knowledge.py пишет
    счётчики. Не дождались — TimeoutError."""

    def __init__(self, wait: float, folder: str = ""):
        self.wait, self.folder = wait, folder

    def __enter__(self):
        import fcntl
        os.makedirs(EX, mode=0o700, exist_ok=True)
        self.fd = os.open(self.folder or os.path.join(EX, "lock"), os.O_RDONLY if self.folder else os.O_RDWR | os.O_CREAT, 0o600)
        end = time.time() + self.wait
        while True:
            try:
                fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return self
            except OSError:
                if time.time() >= end:
                    os.close(self.fd)
                    raise TimeoutError from None
                time.sleep(0.05)

    def __exit__(self, *_):
        os.close(self.fd)


# --------------------------------------------------------------------------- сеть


class Net:
    def __init__(self, base: str, key: str = ""):
        self.base, self.key = base.rstrip("/"), key
        if not re.match(r"https://[^\s\"\\]+$|http://(localhost|127\.0\.0\.1)(:\d+)?$", self.base):
            raise Trouble("адрес планировщика должен начинаться с https://")

    def ask(self, path: str, body: dict, timeout: int = 90) -> dict:
        """Запрос планировщику. Ключ — в настройках curl по отдельной трубе: ни в списке процессов, ни на диске его не видно."""
        conf = [f'url = "{self.base}/api/claude-start/{path}"', 'header = "Content-Type: application/json"', 'header = "Expect:"', "silent", "show-error",
                "compressed", "connect-timeout = 10", f"max-time = {timeout}", 'write-out = "\\n%{http_code}"']
        if self.key:
            conf.append(f'header = "Authorization: Bearer {self.key}"')
        r, w = os.pipe()
        os.write(w, "\n".join(conf).encode())
        os.close(w)
        try:
            code, out, err = run(["curl", "-q", "--config", f"/dev/fd/{r}", "--data-binary", "@-"], timeout + 5, input=json.dumps(body, ensure_ascii=False).encode(), pass_fds=(r,))
        finally:
            os.close(r)
        if code:
            raise Trouble({6: "нет сети", 7: "планировщик не отвечает", 28: "планировщик не ответил вовремя"}.get(code) or f"до планировщика не достучаться ({err.strip()[:160]})")
        text, _, status = out.decode("utf-8", "replace").rpartition("\n")
        try:
            ans = json.loads(text)
        except ValueError:
            ans = None
        if status.startswith("2") and isinstance(ans, dict):
            return ans
        said = str((ans or {}).get("error") or "") if isinstance(ans, dict) else ""
        if status == "401":
            raise Trouble("этот компьютер отключён от базы; подключить снова — кнопка «Подключить» на странице Claude Start")
        raise Trouble(said or (f"планировщик ответил ошибкой {status}" if not status.startswith("2") else "вместо планировщика ответил кто-то другой: похоже на страницу входа в сеть"))


# --------------------------------------------------------------------------- сессии и записки


def alive(session: str) -> None:
    if session:
        path = os.path.join(EX, "sessions", re.sub(r"[^\w-]", "", session)[:80])
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a"):
            os.utime(path)


def silent(session: str) -> bool:
    try:
        return time.time() - os.path.getmtime(os.path.join(EX, "sessions", session)) > SILENT
    except OSError:
        return True


def tell(text: str, session: str = "", where: str = "", only: bool = False) -> None:
    """Записка сессии: прочтёт её на ближайшем вызове крючка. session пусто — любой; where — только работающей в этой папке;
    only — ушла сессия, и записка ни к чему (поручение планировщик даст другой сам)."""
    to = re.sub(r"[^\w-]", "", session)[:80] or "any"
    put(os.path.join(NOTES, f"{to}~{time.time_ns()}.json"), json.dumps({"text": text, "where": where, "only": only}, ensure_ascii=False).encode(), 0o600)


def collect(session: str, cwd: str, limit: int = 6000) -> str:
    """Забрать записки: свои, ничьи и тех сессий, что молчат два часа. Одну записку получает одна сессия."""
    out, size = [], 0
    try:
        names = sorted(os.listdir(NOTES), key=lambda n: n.rpartition("~")[2])
    except OSError:
        return ""
    for name in names:
        to, _, when = name.rpartition("~")
        if not name.endswith(".json") or (to not in (session, "any") and not silent(to)) or size > limit:
            continue
        path, mine = os.path.join(NOTES, name), os.path.join(NOTES, f"{name}.{os.getpid()}")
        try:
            note = json.loads(slurp(path) or b"{}")
            if note.get("where") and not inside(os.path.realpath(cwd or "/"), note["where"]):
                if time.time() - int(when.split(".")[0]) / 1e9 > 30 * DAY:
                    os.remove(path)
                continue
            os.rename(path, mine)              # успел первым — записка твоя
            os.remove(mine)
        except (OSError, ValueError):
            continue
        if note.get("only") and to != session:
            continue
        out.append(str(note.get("text") or ""))
        size += len(out[-1])
    return "\n\n".join(t for t in out if t)


# --------------------------------------------------------------------------- проба программ и черновик


def check(files: dict, changed) -> dict:
    """Пробный запуск в отдельной папке: {путь: что не так}, пусто — всё работает. files — база, какой она станет."""
    import shutil
    trial, bad = os.path.join(EX, f"trial-{os.getpid()}"), {}
    kb, work = os.path.join(trial, ".claude", "knowledge-repo", "claude-start"), os.path.join(trial, "project")
    env = {**{k: v for k, v in os.environ.items() if not k.startswith("CLAUDE")}, "HOME": trial, "PYTHONDONTWRITEBYTECODE": "1"}
    last = lambda err: (err.strip().splitlines() or ["без объяснения"])[-1][:300]
    try:
        for rel in changed:
            data, path = files.get(rel), os.path.join(kb, rel)
            if data is None:
                if rel in NEEDED:
                    bad[rel] = "без этого файла не работают подсказки и обмен"
                continue
            if rel.endswith(".py"):
                try:
                    compile(data, rel, "exec", dont_inherit=True)
                except (SyntaxError, ValueError) as ex:
                    bad[rel] = f"не разбирается: {ex}"
                continue
            first = data.split(b"\n", 1)[0]
            tool = ["node", "--check"] if re.search(r"\.[cm]?js$", rel) or b"node" in first[:60] and first.startswith(b"#!") else ["bash", "-n"] if rel.endswith(".sh") or re.match(rb"#!.*\b(ba)?sh\b", first) else None
            if tool and shutil.which(tool[0]):
                put(path, data)
                code, _, err = run([*tool, path], env=env)
                if code < 0:
                    raise Unsure(rel)
                if code:
                    bad[rel] = f"не разбирается: {last(err)}"
        if bad or not any(re.match(r"tools/.*\.py$", rel) for rel in changed) or "tools/hook.py" not in files:
            return bad
        for rel, data in files.items():
            try:
                if isinstance(data, bytes):
                    put(os.path.join(kb, rel), data)
            except OSError as ex:
                return {rel: f"не ложится на место: {ex.strerror}"}
        os.makedirs(os.path.join(work, ".claude"))
        inp = {"session_id": "trial", "cwd": work, "prompt": "поправь кнопку на странице входа", "source": "startup", "tool_name": "Bash", "tool_input": {"command": "ls"}}
        ask = {**inp, "tool_name": "AskUserQuestion", "tool_input": {"questions": [{"question": "Какой сложности задача?", "header": "Сложность"}]}, "tool_response": {"answers": {"Какой сложности задача?": "Простая"}}}
        for event in ("session-start", "prompt", "tool", "command", "ask", "stop"):
            code, _, err = run([sys.executable, os.path.join(kb, "tools", "hook.py"), event], 15, cwd=work, env=env, input=json.dumps(ask if event == "ask" else inp).encode())
            if code < 0:
                raise Unsure("tools/hook.py")
            if code or "failed" in err or "Traceback" in err:
                return {"tools/hook.py": f"не отвечает на событие {event}: {last(err)}"}
        if "tools/sync.py" in files:
            code, _, err = run([sys.executable, os.path.join(kb, "tools", "sync.py"), "status"], 15, cwd=work, env=env)
            if code < 0:
                raise Unsure("tools/sync.py")
            if code:
                return {"tools/sync.py": f"не запускается: {last(err)}"}
        return bad
    finally:
        shutil.rmtree(trial, ignore_errors=True)


def draft(name: str, accepted: dict):
    """Черновик базы для проекта: копия принятого, сделанное в нём раньше — цело. → (папка, {путь: версия, от которой правят})."""
    root = os.path.join(DRAFTS, name)
    at, memo = os.path.join(root, "claude-start"), os.path.join(root, "from.json")
    have = scan(at, accepted)
    try:
        was = json.loads(slurp(memo) or b"{}") if MAIN in have else {}
    except ValueError:
        was = {}
    same_names(at, have, {**was, **accepted})
    base = {}
    for rel, data in accepted.items():
        if not isinstance(data, bytes):
            continue
        mine = have.get(rel)
        if mine is UNREAD or linked(at, rel):
            continue
        if rel in was and mine != data and (mine is None or sha(mine) != was[rel]):
            base[rel] = was[rel]               # здесь правили или отсюда убрали
            continue
        if mine != data:
            lay(os.path.join(at, rel), data)
        if rel not in SERVICE:
            base[rel] = sha(data)
    for rel, mine in have.items():
        if rel not in accepted and rel in was and mine is not UNREAD and sha(mine) == was[rel]:
            os.remove(os.path.join(at, rel))   # в базе этого больше нет, и здесь не правили
    put(memo, json.dumps(base).encode())
    return at, base


def lay(path: str, data: bytes) -> None:
    put(path, data, 0o755 if data.startswith(b"#!") else 0o644)


def unread(rel: str) -> str:
    return "на его пути символьная ссылка" if linked(KB, rel) else "файл не читается"


def prune(folder: str) -> None:
    """Опустевшие папки базы — вслед за последним файлом."""
    try:
        while folder != KB:
            os.rmdir(folder)
            folder = os.path.dirname(folder)
    except OSError:                            # не пустая
        pass


# --------------------------------------------------------------------------- счётчики


def grown(was: dict, cur: dict) -> dict:
    """Чем cur прибавилось против was: числа — прибавкой, даты — новой, оценки и ответы владельца — целиком, {"=": значение}.
    Убавиться нечему: меньше или нет вовсе — файл испорчен. Одну оценку снимает отказ."""
    out = {}
    for k, v in cur.items():
        w = was.get(k)
        if k in ("scores", "decisions") and isinstance(v, dict):
            w, said = w if isinstance(w, dict) else {}, cur.get("decisions") or {}
            d = {p: {"=": x} for p, x in v.items() if w.get(p) != x}
            d.update({p: {"=": None} for p in w if k == "scores" and p not in v and (said.get(p) or {}).get("answer", "accepted") != "accepted"})
        elif isinstance(v, dict):
            d = grown(w if isinstance(w, dict) else {}, v)
        elif isinstance(v, (int, float)) and not isinstance(v, bool):
            n = w if isinstance(w, (int, float)) else 0
            if v > n or w is None:
                out[k] = v - n
            continue
        elif isinstance(v, str) and v != w:
            out[k] = v
            continue
        else:
            continue
        if d or k not in was:
            out[k] = d
    return out


def grow(to: dict, add: dict) -> dict:
    """Приложить прибавку: то же делает addCounts на сервере."""
    for k, v in add.items():
        if isinstance(v, dict) and "=" in v:
            to.pop(k, None) if v["="] is None else to.update({k: v["="]})
        elif isinstance(v, dict):
            to[k] = grow(to[k] if isinstance(to.get(k), dict) else {}, v)
        elif isinstance(v, str):
            to[k] = max(v, to[k]) if isinstance(to.get(k), str) else v
        else:
            to[k] = (to[k] if isinstance(to.get(k), (int, float)) else 0) + v
    return to


def as_counts(data) -> dict:
    try:
        got = json.loads(data) if isinstance(data, bytes) else {}
        return got if isinstance(got, dict) else {}
    except ValueError:
        return {}


# --------------------------------------------------------------------------- знания проектов

OWN = ("CLAUDE.md", "LESSONS.md", "DECISIONS.md", "ACCEPTANCE.md")
ASIDE = "-до-переезда"                          # так зовётся вторая копия базы, когда на её месте уже ссылка
JOURNALS = ("LESSONS.md", "DECISIONS.md")      # вложенная папка со своими уроками или решениями — отдельный проект
PROJECTS = os.path.join(HOME, ".claude", "projects")
NOT_HERE = ("/tmp", "/private/tmp", "/var/folders", "/private/var/folders", *(os.path.join(HOME, d) for d in (".claude", "Downloads", "Library", ".Trash")))


def foreign(path: str) -> bool:
    """Не проект: временное, «Загрузки», сама домашняя папка и всё служебное Claude Code."""
    return path in ("/", HOME) or "scratchpad" in path.split("/") or any(inside(path, d) for d in NOT_HERE)


def is_base(path: str) -> bool:
    return all(os.path.exists(os.path.join(path, *p.split("/"))) for p in (MAIN, "tools/knowledge.py", "knowledge/lessons"))


def top_of(path: str) -> str:
    """Корень git, в котором лежит папка; у рабочей копии (worktree) — место в самом репозитории, а у копии базы — папка базы.
    Нет git — пусто."""
    at = path
    while True:
        mark = os.path.join(at, ".git")
        if os.path.isdir(mark):
            return at
        if os.path.isfile(mark):
            m = re.search(r"^gitdir:\s*(.+)/worktrees/", (slurp(mark) or b"").decode("utf-8", "replace"), re.M)
            home = os.path.realpath(os.path.join(at, m.group(1))) if m else ""
            return KB if inside(home, os.path.realpath(REPO)) else os.path.dirname(home) if os.path.basename(home) == ".git" else at
        up = os.path.dirname(at)
        if up == at or at == HOME:
            return ""
        at = up


def remote_of(top: str) -> str:
    """Адрес репозитория без имени и пароля, если они в нём записаны."""
    text = (slurp(os.path.join(top, ".git", "config")) or b"").decode("utf-8", "replace") if os.path.isdir(os.path.join(top, ".git")) else ""
    m = re.search(r'\[remote "origin"\][^\[]*?\n\s*url\s*=\s*(\S+)', text)
    return re.sub(r"^(\w+://)[^@/]*@", r"\1", m.group(1)) if m else ""


def project_at(path: str) -> dict:
    """Проект, которому принадлежит папка: {dir, repo, sub, name}; не проект — {}."""
    path = os.path.realpath(path or "/")
    top = top_of(path)
    if top and not inside(path, top):
        path = top                             # рабочая копия: знания у самого репозитория
    at = path
    while top and at != top and not any(os.path.isfile(os.path.join(at, n)) for n in JOURNALS):
        at = os.path.dirname(at)
    if not top:
        while at not in ("/", HOME) and not any(os.path.exists(os.path.join(at, n)) for n in (*OWN, ".claude")):
            at = os.path.dirname(at)
        at = path if at in ("/", HOME) else at
    if foreign(at):
        return {}
    return {"dir": at, "repo": remote_of(top) if top else "", "sub": os.path.relpath(at, top) if top and at != top else "", "name": os.path.basename(at), "inner": [], "memory": []}


def nested(top: str) -> list:
    """Вложенные файлы правил и журналов репозитория — по списку git: в скрытое от него не заходим."""
    names = git(top, "ls-files", "-co", "--exclude-standard", "-z", "--", *(f"*{n}" for n in ("CLAUDE.md", *JOURNALS))).decode("utf-8", "replace").split("\0")
    return sorted({n for n in names if "/" in n and os.path.basename(n) in ("CLAUDE.md", *JOURNALS) and not re.search(r"(^|/)(\.[^/]+|node_modules)/", n) and os.path.isfile(os.path.join(top, n))})


def decode(name: str):
    """Имя папки в ~/.claude/projects → (настоящая папка, True). Её больше нет → (где она была, False). В имени всё, кроме букв
    и цифр, заменено дефисом, поэтому сверяемся с тем, что лежит на диске."""
    best = [name.lstrip("-"), "/"]

    def walk(rest: str, at: str):
        if not rest:
            return at
        if len(rest) < len(best[0]) + 1:
            best[:] = [rest.lstrip("-"), at]
        try:
            names = [e.name for e in os.scandir(at) if e.is_dir()]
        except OSError:
            return ""
        for n in sorted(names, key=len, reverse=True):
            code = "-" + re.sub(r"[^A-Za-z0-9]", "-", n)
            if rest == code or rest.startswith(code + "-"):
                got = walk(rest[len(code):], os.path.join(at, n))
                if got:
                    return got
        return ""

    got = walk(name, "/")
    return (got, True) if got else (os.path.join(best[1], best[0]), False)


def discover(here: str = ""):
    """Все проекты компьютера и вторые копии базы: ([{dir, repo, sub, name, inner, memory}], [папка]). От папок, где работал
    Claude Code (here — где он сейчас), и их соседей с git или правилами: проект с одними правилами следа в ~/.claude/projects
    не оставляет."""
    found, clones, memories = {}, set(), []

    def add(path: str):
        p = project_at(path)
        if not p:
            return None
        if is_base(p["dir"]):
            p["bare"] = True                   # из второй копии базы берём только память
            if not re.search(rf"{ASIDE}(-\d+)?$", p["dir"]):
                clones.add(p["dir"])
        return found.setdefault(p["dir"], p)

    if here:
        add(here)
    for name in sorted(os.listdir(PROJECTS)) if os.path.isdir(PROJECTS) else []:
        path, real = decode(name)
        memory = os.path.join(PROJECTS, name, "memory")
        has = os.path.isdir(memory) and any(n.endswith(".md") for n in os.listdir(memory))
        if real:
            p = add(path)
        elif has and not foreign(path):
            p = found.setdefault(path, {"dir": path, "repo": "", "sub": "", "name": os.path.basename(path), "inner": [], "memory": [], "bare": True})
        else:
            continue
        if p and has:
            memories.append((p, memory, "" if os.path.realpath(path) == p["dir"] else os.path.basename(path) + "/"))
    for folder in {os.path.dirname(top_of(d) or d) for d in found}:
        for e in os.scandir(folder) if os.path.isdir(folder) else []:
            if e.is_dir(follow_symlinks=False) and any(os.path.exists(os.path.join(e.path, n)) for n in (".git", ".claude", *OWN)):
                add(e.path)
    for top in {top_of(d) for d, p in list(found.items()) if not p.get("bare")} - {""}:
        names = nested(top)
        for n in names:
            if os.path.basename(n) in JOURNALS:
                add(os.path.join(top, os.path.dirname(n)))
        for n in names:                        # правила вложенной папки без своих журналов — среди правил внешнего проекта
            p = project_at(os.path.join(top, os.path.dirname(n)))
            rel = os.path.relpath(os.path.join(top, n), p["dir"]) if p else ""
            if "/" in rel and p["dir"] in found and rel not in found[p["dir"]]["inner"]:
                found[p["dir"]]["inner"].append(rel)
    for p, memory, prefix in memories:
        p["memory"].append([memory, prefix])
    return list(found.values()), sorted(clones)


def files_of(p: dict) -> dict:
    """{путь в базе: файл на диске} — правила, журналы, чек-лист, все .md из .claude и память проекта."""
    root, out = p["dir"], {}
    if p.get("all"):
        path = os.path.join(root, "CLAUDE.md")
        return {"CLAUDE.md": path} if os.path.isfile(path) else {}
    if not p.get("bare"):
        for n in (*OWN, *p.get("inner", [])):
            if os.path.isfile(os.path.join(root, n)):
                out[n] = os.path.join(root, n)
        for at, dirs, names in os.walk(os.path.join(root, ".claude")):
            dirs[:] = [d for d in dirs if d not in ("worktrees", "node_modules", "__pycache__")]
            for n in names:
                path = os.path.join(at, n)
                if n.endswith(".md") and not os.path.islink(path):
                    out[os.path.relpath(path, root)] = path
    for folder, prefix in p.get("memory", []):
        for n in os.listdir(folder) if os.path.isdir(folder) else []:
            if n.endswith(".md"):
                out[f"memory/{prefix}{n}"] = os.path.join(folder, n)
    homes = [root, *(os.path.realpath(folder) for folder, _ in p.get("memory", []))]      # ссылка на чужой файл — не знания проекта
    return {rel: path for rel, path in out.items() if any(inside(os.path.realpath(path), home) for home in homes)}


def story(root: str, paths: list) -> dict:
    """Что о файлах помнит git: {путь: {changed, added, blob, past}}. past — отпечатки прежних версий: по ним сервер узнаёт
    копию, которую давно не обновляли."""
    out, when = {}, ""
    for line in git(root, "log", "--relative", "--raw", "--no-abbrev", "--no-renames", "--format=%x01%at", "--", *paths, timeout=60).decode("utf-8", "replace").splitlines():
        if line.startswith("\x01"):
            when = iso(int(line[1:] or 0))
        elif line.startswith(":"):
            meta, _, path = line.partition("\t")
            _, _, old, new = meta.split()[:4]
            s = out.setdefault(path, {"changed": when, "blob": new[:12], "past": []})
            s["added"] = when
            s["past"] += [b[:12] for b in (new, old) if b.strip("0") and b[:12] not in s["past"]]
    return out


def ages(root: str) -> dict:
    """{путь: [когда менялся, когда появился]} по git, сквозь переименования."""
    out, now_name, when = {}, {}, ""
    for line in git(root, "log", "-M", "--name-status", "--format=%x01%at", timeout=60).decode("utf-8", "replace").splitlines():
        if line.startswith("\x01"):
            when = iso(int(line[1:] or 0))
        elif "\t" in line:
            kind, *names = line.split("\t")
            path = now_name.get(names[-1], names[-1])
            if kind[0] == "R":
                now_name[names[0]] = path
            out.setdefault(path, [when, when])[1] = when
    return out


def tree(root: str) -> dict:
    """База с GitHub, от которой в этой папке правили: {путь: байты}. Это последняя общая с GitHub версия, а не самая свежая
    скачанная: новое могли получить (git fetch) и в папку не внести — отставание сошло бы за свою правку и затёрло новое у всех.
    Нет git, такой ветки или общей версии — пусто."""
    import io
    import tarfile
    for ref in ("origin/main", "origin/HEAD", "origin/master"):
        common = git(root, "merge-base", "HEAD", ref).decode().strip()
        data = git(root, "archive", "--format=tar", common, timeout=60) if common else b""
        if data:
            with tarfile.open(fileobj=io.BytesIO(data)) as tar:
                return {m.name: tar.extractfile(m).read() for m in tar.getmembers() if m.isfile() and not JUNK.search(os.path.basename(m.name))}
    return {}


# --------------------------------------------------------------------------- обмен


class Exchange:
    """Один обмен. Зовётся под замком."""

    def __init__(self, net: Net, session: str = "", cwd: str = "", begin: bool = False, first: bool = False):
        self.net, self.session, self.cwd, self.begin = net, session, os.path.realpath(cwd) if cwd else "", begin
        self.first = first                     # подключение: своё уходит сразу, ждать нечего
        self.st = load("state.json")
        for k in ("at", "gone", "refused", "clash", "why", "offers", "ahead", "tasks", "projects", "local"):
            self.st.setdefault(k, {})
        self.mirror = scan(MIRROR)
        self.here = scan(KB, self.mirror)
        self.touched = self.read_touched()
        self.sent, self.laid, self.answered, self.denied = set(), set(), {}, {}
        self.confirm = not first and load("key.json").get("fresh", False)      # ключ новый: первый удачный обмен гасит прежний

    # ── общее ──
    def save(self) -> None:
        store("state.json", self.st)

    def read_touched(self) -> list:
        """Кто и когда правил папку базы; строки старше двух дней уходят."""
        rows, path = [], os.path.join(EX, "touched.jsonl")
        for line in (slurp(path) or b"").decode("utf-8", "replace").splitlines():
            try:
                rows.append(json.loads(line))
            except ValueError:
                continue
        old = [r for r in rows if time.time() - r["t"] > 2 * DAY]
        if len(old) > 200:
            put(path, "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows if r not in old).encode(), 0o600)
        return sorted(rows, key=lambda r: r["t"])

    def mtime(self, rel: str) -> float:
        try:
            return os.path.getmtime(os.path.join(KB, rel))
        except OSError:
            return 0

    def owner(self, rel: str):
        """(сессия, папка), которая последней правила файл; неизвестно — пусто. «*» — команда задела папку базы, чем — не видно."""
        when, best = self.mtime(rel) or time.time(), None
        for r in self.touched:
            if r["t"] <= when + 2 and (r["p"] == rel or (r["p"] == "*" and r["t"] > when - 3600)):
                best = r
        return (best["s"], best["c"]) if best else ("", "")

    def mirrored(self, rel: str, data) -> None:
        path = os.path.join(MIRROR, rel)
        try:
            if data is None:
                if os.path.exists(path):
                    os.remove(path)
                self.mirror.pop(rel, None)
                self.st["at"].pop(rel, None)
            elif self.mirror.get(rel) != data:
                put(path, data, 0o600)
                self.mirror[rel] = data
        except OSError as err:
            log(f"не записалось {rel}: {err}")

    def lay(self, rel: str, data, seen) -> bool:
        """Положить в папку базы (None — убрать) и в mirror. Файл с начала обмена тронули (seen — каким мы его видели) — не трогаем.
        Не ложится — запись в журнал: из-за одного файла остальные не ждут."""
        path = os.path.join(KB, rel)
        try:
            if linked(KB, rel) or slurp(path) != seen:
                return False
            if data is None and seen is not None:
                os.remove(path)
                prune(os.path.dirname(path))
            elif data is not None and data != seen:
                lay(path, data)
        except OSError as err:
            log(f"не легло {rel}: {err}")
            return False
        if data is None:
            self.here.pop(rel, None)
        else:
            self.here[rel] = data
        self.laid.add(rel)
        self.mirrored(rel, data)
        return True

    def aside(self, rel: str, data: bytes) -> str:
        """Свой вариант, которому в базе места не нашлось, — рядом, чтобы не пропал. Лежит два месяца."""
        import shutil
        box, old = os.path.join(EX, "aside"), time.strftime("%Y-%m-%d", time.localtime(time.time() - 60 * DAY))
        for day in os.listdir(box) if os.path.isdir(box) else []:
            if day < old:
                shutil.rmtree(os.path.join(box, day), ignore_errors=True)
        path = os.path.join(box, time.strftime("%Y-%m-%d"), f"{time.strftime('%H%M%S')}{time.time_ns() // 10**6 % 1000:03d}-{rel.replace('/', '__')}")
        put(path, data, 0o600)
        return path.replace(HOME, "~", 1)

    def draft_name(self, cwd: str) -> str:
        at = os.path.relpath(os.path.realpath(cwd), os.path.realpath(DRAFTS)).split("/")[0] if cwd else ".."
        if at not in (".", ".."):              # команду дали прямо из черновика
            return at
        return re.sub(r"[^\w.-]", "-", (project_at(cwd) if cwd else {}).get("name") or "") or "claude-start"

    def accepted(self) -> dict:
        return {**self.mirror, **{rel: self.here[rel] for rel in SERVICE if isinstance(self.here.get(rel), bytes)}}

    def links(self) -> None:
        """Символьные ссылки в папке базы: через них обмен не ходит. Агенту — один раз."""
        now = sorted(rel for rel, data in self.here.items() if data is UNREAD and os.path.islink(os.path.join(KB, rel)))
        if now and now != self.st.get("links"):
            tell(f"В папке базы стоят символьные ссылки: {', '.join(now)}. Через них обмен не ходит: что за ними — не отдаётся, новое туда не ложится. Верни на их место настоящие папки и файлы.")
        self.st["links"] = now

    # ── весь обмен ──
    def run(self) -> dict:
        back = same_names(KB, self.here, self.mirror)
        if back:
            tell(f"Сменить в имени один регистр букв нельзя: на Mac это тот же файл, а в базе он зовётся по-прежнему. Вернул имена: {', '.join(back)}; тексты целы. Нужно другое имя — назови иначе.", self.owner(back[0])[0])
        self.links()
        self.hear_whys()
        if not self.first:
            self.tidy()
        ans = self.ask()
        if ans.get("empty"):
            self.first_copy()
            ans = self.ask()
        elif self.first:
            self.tidy()
        if ans.get("back"):
            self.give_back(ans.get("files") or {})
            ans = self.ask()
        self.st["seen"] = ans.get("seen")
        self.save()                            # раньше самих текстов: иначе откат сервера между ними остался бы незамеченным
        self.give()
        if "files" in ans:
            self.take(ans["files"], ans.get("waits") or [])
        self.save()
        self.counters()
        self.finish()
        self.send_projects(ans.get("want") or [])
        self.others(ans.get("local") or {})
        self.hear(ans)
        self.st["ok"] = time.time()
        self.st.pop("fail", None)
        self.save()
        return ans

    def ask(self) -> dict:
        wait = self.grown()
        own = self.own()
        self.st["refused"] = {rel: r for rel, r in self.st["refused"].items() if rel in own}      # вернули как было — и отказа больше нет
        dated = all(rel in self.st["at"] for rel in self.mirror if rel not in SERVICE)      # даты версий нужны, если сервер откатится
        body = {
            "sum": self.sum(self.mirror) if dated else "", "seen": self.st.get("seen"), "stuck": self.st.get("stuck") or [], "counts": wait and {"id": wait["id"], "add": wait["add"]},
            "projects": {p["pid"]: p["sum"] for p in self.st["projects"].values() if p.get("pid") and p.get("sum")}, "local": self.st["local"],
            "refused": [*self.st["refused"], *self.st["clash"]],
        }
        if self.confirm:
            body["ready"] = True
        if self.begin:
            mine = self.st["projects"].get(project_at(self.cwd).get("dir", ""), {}) if self.cwd else {}
            body.update(begin=True, session=self.session, pid=mine.get("pid", ""))
        self.save()                            # прибавка счётчиков уйдёт с тем же номером, даже если ответ потеряется
        ans = self.net.ask("sync", body)
        if self.confirm:
            self.confirm = False
            store("key.json", {k: v for k, v in load("key.json").items() if k != "fresh"})
        if wait and not ans.get("empty"):
            self.mirrored(USAGE, wait["upto"].encode())
            del self.st["counts"]
        return ans

    @staticmethod
    def sum(files: dict) -> str:
        return sha("".join(sorted(sha(f"{rel}\n{sha(data)}".encode()) for rel, data in files.items() if rel not in SERVICE and isinstance(data, bytes))).encode())

    # ── порядок в папке ──
    def tidy(self) -> None:
        """Программы в папке — только принятые, а пропавшее разом — беда, не правка. Что отдал планировщик, неизвестно — не трогаем ничего."""
        if MAIN not in self.mirror:
            return
        lost = [r for r in self.mirror if r not in self.here and r != INDEX]
        if MAIN in lost or len(lost) > max(20, len(self.mirror) // 5):
            for rel in lost:
                self.lay(rel, self.mirror[rel], None)
            tell(f"Из папки базы разом пропало: {many(len(lost), 'файл', 'файла', 'файлов')} — вернул все. Если что-то из них правда лишнее, убирай по одному: сотри файл и отдай {ME} why \"зачем\" <файл>.")
            return
        for rel in lost:
            if is_program(rel) and self.lay(rel, self.mirror[rel], None):
                tell(f"Программу {rel} стёрли из папки базы — вернул на место: убрать её может только владелец. Нужно убрать — {ME} draft, сотри её в черновике и предложи: {ME} offer --gives … --why … --checked … {rel}", self.owner(rel)[0])
        for rel, data in list(self.here.items()):
            if is_program(rel) and data is not UNREAD and data != self.mirror.get(rel) and time.time() - self.mtime(rel) > 5:
                self.to_draft(rel, data, f"Программу {rel} поправили прямо в папке базы, а там стоят только принятые владельцем.")

    def to_draft(self, rel: str, data: bytes, why: str) -> None:
        session, cwd = self.owner(rel)
        name = self.draft_name(cwd)
        at, _ = draft(name, self.accepted())
        path = os.path.join(at, rel)
        old = slurp(path)
        kept = f" Прежняя правка этого файла в черновике отложена: {self.aside(rel, old)}." if old not in (None, data, self.mirror.get(rel)) else ""
        lay(path, data)
        if rel not in NEEDED or rel in self.mirror:
            self.lay(rel, self.mirror.get(rel), data)
        tell(f"{why} Правка перенесена в черновик {path.replace(HOME, '~', 1)}, в папке — снова принятая версия.{kept} Проверь её там и предложи владельцу: {ME} offer --gives \"что изменится\" --why \"зачем\" --checked \"чем проверено\" {rel}", session)

    # ── первая копия и возвращение после сбоя ──
    def first_copy(self) -> None:
        """Планировщик пуст: база приезжает целиком, с настоящими датами. Впервые — какой лежит в папке; уже была у него —
        какой он её отдал, а своё уйдёт следом правками."""
        again = bool(self.st.get("ok"))
        files = {rel: d for rel, d in (self.mirror if again else self.here).items() if rel != INDEX}
        if MAIN not in files:
            raise Trouble("база в планировщике пустая, и на этом компьютере её нет: первым подключите тот, на котором она есть")
        born, bad, rows = {} if again else ages(KB), {}, []
        for rel, data in sorted(files.items()):
            if data is UNREAD:
                bad[rel] = unread(rel)
                continue
            changed, added, *was = self.st["at"].get(rel) or born.get(rel) or [None, None]
            if data != self.mirror.get(rel):
                changed = None                 # правили уже после того, как получили с GitHub
            rows.append({"path": rel, **pack(data), "added": added or iso(self.mtime(rel)), "changed": changed or iso(self.mtime(rel)), "was": was and was[0]})
        parts = list(chunks(rows))
        for i, part in enumerate(parts):
            ans = self.net.ask("push", {"start": True, "done": i == len(parts) - 1, "files": part})
            for f, r in zip(part, ans["results"]):
                if r.get("ok") and r.get("h") == sha(f["text"].encode()):
                    self.mirrored(f["path"], f["text"].encode())
                    self.st["at"][f["path"]] = [f["changed"], f["added"], f["was"]]
                else:
                    bad[f["path"]] = r.get("error") or "в планировщике оказался другой текст"
        for rel in [r for r in self.mirror if r not in files]:
            self.mirrored(rel, None)
        for rel, error in bad.items():
            if isinstance(files.get(rel), bytes):
                self.st["refused"][rel] = {"h": sha(files[rel]), "code": "text", "error": error, "t": time.time()}
        self.copied = (len(files) - len(bad), len(files), bad)
        self.save()

    def give_back(self, files: dict) -> None:
        """Планировщик откатился к старой копии: возвращаем версии, которые он сам нам отдал. Программу владелец примет заново,
        а до его решения здесь работает она же (ahead), а не вчерашняя."""
        rows, split = [], []
        for rel, data in self.mirror.items():
            if rel not in SERVICE and (files.get(rel) or [""])[0] != sha(data):
                changed, _, was = [*(self.st["at"].get(rel) or [iso(time.time()), ""]), None][:3]
                rows.append({"path": rel, **pack(data), "changed": changed, "was": was})
        for part in chunks(rows):
            for r in self.net.ask("push", {"lost": True, "files": part})["results"]:
                rel = r["path"]
                if not r.get("ok"):
                    log(f"не вернулось {rel}: {r.get('error')}")
                elif r.get("waits"):
                    self.st["ahead"][rel] = {"h": (files.get(rel) or [""])[0], "offer": r["offer"]}
                if r.get("split") or not r.get("ok"):
                    split.append(f"- {rel}: {self.aside(rel, self.mirror[rel])}")
        if split:
            tell("Планировщик терял данные и вернулся к старой копии. Всё, что здесь было новее, отдано ему обратно, а эти тексты за это время разошлись — в базе остался другой вариант, здешний отложен:\n" + "\n".join(split) + f"\nСверь их с папкой базы и перенеси недостающее: {ME} why \"зачем\" <файл>.")
        log(f"планировщик откатился, вернул версий: {len(rows)}")

    # ── своё ──
    def hear_whys(self) -> None:
        """Пояснения команды why: лежат отдельно, пока обмен занят или нет сети."""
        box = os.path.join(EX, "why")
        own = self.own()
        same = {fold(rel): rel for rel in own}
        for name in sorted(os.listdir(box)) if os.path.isdir(box) else []:
            path = os.path.join(box, name)
            try:
                said = json.loads(slurp(path) or b"{}")
            except ValueError:
                said = {}
            rels = said.get("files")
            if rels is None:                   # всё, что меняла эта сессия; кто менял, неизвестно — тоже её
                who = {rel: self.owner(rel) for rel in own}
                rels = [r for r, (s, c) in who.items() if (s == said.get("s") if s else c == "" or inside(c, said.get("c") or "/"))]
            for rel in [same.get(fold(r), r) for r in rels]:
                self.st["why"][rel] = {"why": said.get("why", ""), "s": said.get("s", ""), "c": said.get("c", "")}
            os.remove(path)
        self.st["why"] = {rel: w for rel, w in self.st["why"].items() if rel in own}

    def own(self) -> dict:
        """Своё: чем тексты папки отличаются от отданного планировщиком. None — файл стёрли."""
        out = {rel: d for rel, d in self.here.items() if rel not in SERVICE and not is_program(rel) and d is not UNREAD and d != self.mirror.get(rel)}
        out.update({rel: None for rel in self.mirror if rel not in self.here and rel not in SERVICE and not is_program(rel)})
        return out

    def rated(self, rel: str, data) -> bool:
        """Правка сделана программой базы: в шапке улучшения сменились проекты, статус или оценка."""
        was = self.mirror.get(rel)
        if not rel.startswith("knowledge/improvements/") or not was or not data:
            return False
        strip = lambda b: re.sub(rb"^(seen_in|status|rating):[^\n]*(\n[ \t]*-[^\n]*)*\n", b"", b, flags=re.M)
        return strip(was) == strip(data)

    def give(self) -> None:
        own, refused, gone, now, groups = self.own(), self.st["refused"], self.st["gone"], time.time(), {}
        for rel in [r for r in gone if own.get(r, b"") is not None]:
            del gone[rel]
        for rel, data in own.items():
            h, bad, said = sha(data) if data is not None else "", refused.get(rel), self.st["why"].get(rel)
            if data is None:
                gone.setdefault(rel, now)
            if bad and bad["h"] == h and not said and not (bad["code"] in ("limit", "full") and now - bad["t"] > 3600):
                continue                       # уже отказали, а файл прежний
            rated = self.rated(rel, data)
            age = now - (gone[rel] if data is None else self.mtime(rel))
            if not (said or self.first or rated or age >= RIPE or age < -60):      # дата из будущего — ждать её незачем
                continue
            session, cwd = (said["s"], said["c"]) if said else self.owner(rel)
            why = said["why"] if said else "Было на этом компьютере до подключения" if self.first else "Оценка улучшения" if rated else (bad or {}).get("why", "")
            groups.setdefault((why, session, cwd), []).append(rel)
        for (why, session, cwd), rels in groups.items():
            again = self.push(rels, own, why, session, cwd, texts=self.first)
            if again:
                self.push(again, own, why, session, cwd, texts=True)
        for session, rows in self.denied.items():
            tell("База не приняла:\n" + "\n".join(rows) + f"\nОстальное ушло. Непринятое цело на этом компьютере: исправь и отдай снова — {ME} why \"зачем\" <файл>.", session)

    def push(self, rels: list, own: dict, why: str, session: str, cwd: str, texts: bool) -> list:
        """Отдать тексты; вернёт те, у которых сервер не знает исходной версии: их шлём снова вместе с ней."""
        rows, again = [], []
        for rel in rels:
            data, base = own[rel], self.mirror.get(rel)
            rows.append({"path": rel, **pack(data), **({"base": sha(base), **({"baseText": as_text(base)} if texts else {})} if base is not None else {})})
        for part in chunks(rows):
            ans = self.net.ask("push", {"files": part, "why": why, "project": {"name": project_at(cwd).get("name", "") if cwd else ""}})
            self.st["seen"] = ans.get("seen") or self.st.get("seen")
            self.save()
            for row, r in zip(part, ans["results"]):
                rel = row["path"]
                if r.get("code") == "base" and not texts and rel in self.mirror:
                    again.append(rel)
                else:
                    self.took(rel, own[rel], r, why, session, cwd)
            self.save()
        return again

    def took(self, rel: str, data, r: dict, why: str, session: str, cwd: str) -> None:
        """Ответ базы на одну правку."""
        code = r.get("code")
        self.sent.add(rel)
        self.answered[rel] = r
        if not r.get("ok") and code not in ("conflict", "arch", "explain", "denied", "base"):
            return self.no(rel, data, r, why, session)
        for k in ("why", "refused", "clash"):
            self.st[k].pop(rel, None)
        if code in ("explain", "denied"):      # в навык добавили то, что компьютер выполнит сам
            return self.to_draft(rel, data, f"{r['error']}." if code == "denied" else f"В навыке {rel} появилось то, что компьютер выполняет сам (команда, подписка или разрешение), — это решает владелец.")
        if code in ("arch", "base"):           # base: своей исходной версии у нас нет — чужую не затираем
            kept = self.aside(rel, data)
            tell(f"{rel}: {'владелец или другой агент убрал этот текст в архив' if code == 'arch' else 'в базе лежит другой текст с этим именем'}, правка в базу не вошла. Твой вариант цел: {kept}. {'Текст снова нужен — попроси владельца вернуть его из архива' if code == 'arch' else 'Нужно твоё — внеси его в файл из папки базы'}.", session)
            if self.lay(rel, None, data):
                self.sent.discard(rel)
            return None
        if data is None:
            return self.mirrored(rel, None)
        text = r["text"].encode() if "text" in r else data
        if r.get("h") == sha(text):
            self.st["at"][rel] = [r.get("changed"), (self.st["at"].get(rel) or [None, r.get("changed")])[1], r.get("was")]
            if not self.lay(rel, text, data):  # файл снова тронули: его правят от того, что мы отдали
                self.mirrored(rel, data)
        if code == "conflict":
            self.clash(rel, data, r, session)
        return None

    def no(self, rel: str, data, r: dict, why: str, session: str) -> None:
        self.st["why"].pop(rel, None)
        self.answered[rel] = r
        if data is None:                       # убрать не дали — файл возвращается; сотрут снова — спросим снова
            self.st["refused"].pop(rel, None)
            self.lay(rel, self.mirror.get(rel), None)
            self.denied.setdefault(session, []).append(f"- {rel}: {r.get('error')}. Файл вернулся на место.")
            return
        h, known = sha(data), self.st["refused"].get(rel)
        self.st["refused"][rel] = {"h": h, "code": r.get("code", ""), "error": r.get("error", ""), "why": why, "t": time.time()}
        if not known or known["h"] != h:
            self.denied.setdefault(session, []).append(f"- {rel}: {r.get('error')}.")

    def clash(self, rel: str, data: bytes, r: dict, session: str) -> None:
        n, rows = self.number(kind="clash", id=f"c/{rel}"), []
        self.st["clash"][rel] = n
        for c in r.get("conflicts") or []:
            rows.append(f"В базе и в файле сейчас:\n{quote(c['now'])}\nТвой вариант:\n{quote(c['mine'])}")
        tell(f"Спор за строку №{n} — {rel}: пока ты правил, её поменял другой. Остальное из твоей правки вошло.\n" + "\n".join(rows) + f"\nТвой текст целиком: {self.aside(rel, data)}\nСведи их: поправь файл так, чтобы учесть оба, и отдай {ME} why \"зачем\" {rel}. Верно то, что уже в базе, — {ME} done {n}.", session)

    def number(self, **task) -> int:
        n = self.st["n"] = self.st.get("n", 0) + 1
        tasks = self.st["tasks"]
        tasks[str(n)] = task
        for k in list(tasks)[:-200]:
            del tasks[k]
        return n

    # ── новое ──
    def fetch(self, ids: list) -> dict:
        out = {}
        while ids:
            ans = self.net.ask("texts", {"ids": ids[:2000]})
            out.update({k: v for k, v in ans["texts"].items() if v})
            ids = ans["left"] + ids[2000:]
        return out

    def take(self, files: dict, waits: list) -> None:
        """Забрать то, чем список планировщика отличается от mirror. Нет в нём главного протокола — это поломка, а не новость."""
        if MAIN not in files:
            return log("в списке планировщика нет главного протокола — ничего не трогаю")
        want, at = [], self.st["at"]
        ahead = self.st["ahead"] = {rel: a for rel, a in self.st["ahead"].items() if a["h"] == (files.get(rel) or [""])[0] and a["offer"] in waits}
        for rel, (h, *when) in files.items():
            if rel in self.sent or rel in ahead or not safe(rel):
                continue
            mine, have = self.mirror.get(rel), self.here.get(rel)
            if mine is not None and sha(mine) == h:
                at[rel] = when
            elif isinstance(have, bytes) and sha(have) == h:
                self.mirrored(rel, have)       # уже лежит: прошлый обмен оборвался на полпути
                at[rel] = when
            elif have is UNREAD:
                continue
            elif have == mine:                 # своей правки здесь нет
                want.append(rel)
            elif mine is None and is_program(rel):      # папка не из этой базы: действует программа, принятая владельцем
                tell(f"{rel} на этом компьютере был другой — теперь стоит принятый владельцем. Прежний цел: {self.aside(rel, have)}.")
                want.append(rel)
        got = self.fetch([f"c/{rel}" for rel in want])
        fresh = {rel: got[f"c/{rel}"]["text"].encode() for rel in want if got.get(f"c/{rel}", {}).get("h") == files[rel][0]}
        for rel in [r for r in self.mirror if r not in files and r not in SERVICE and r not in self.sent and r not in ahead]:
            if rel not in self.here:
                self.mirrored(rel, None)
            elif self.here[rel] == self.mirror[rel]:
                fresh[rel] = None              # убрали в архив, а здесь файла никто не правил
        for rel, data in fresh.items():
            if not is_program(rel) and self.lay(rel, data, self.here.get(rel)) and data is not None:
                at[rel] = files[rel][1:]
        self.install({rel: d for rel, d in fresh.items() if is_program(rel)}, files)

    def install(self, new: dict, files: dict) -> None:
        """Принятые программы ставятся после пробы, все или ни одной: порознь они могут и не работать. Не прошли — снова через час.
        Проба не успела — в следующий обмен, и только третья такая подряд — отказ."""
        mark, bad, had = sha(json.dumps(sorted((rel, sha(d) if d is not None else "") for rel, d in new.items())).encode()), self.st.get("bad"), self.st.get("stuck") or []
        bad = bad if isinstance(bad, dict) and bad.get("mark") == mark else {}
        if not new or time.time() - bad.get("t", 0) < 3600:
            if not new and had:
                self.st.update(stuck=[], bad={})
            return
        after, late = {**self.accepted(), **new}, bad.get("late", 0) + 1
        try:
            errors, late = check({rel: d for rel, d in after.items() if d is not None}, list(new)), 0
        except Unsure as err:
            errors = {err.rel: "три пробы подряд не закончились вовремя"} if late > 2 else {}
            if not errors:
                self.st["bad"] = {"mark": mark, "late": late}
                return log(str(err))
        self.st["stuck"] = [{"path": rel, "error": e} for rel, e in errors.items()]
        self.st["bad"] = {"mark": mark, "t": time.time(), "late": late} if errors else {}
        if errors:
            log(f"программы не поставлены: {errors}")
        if errors and self.st["stuck"] != had:
            tell("Принятая программа здесь не запускается, работает прежняя: " + "; ".join(f"{rel} — {e}" for rel, e in errors.items()) + f". Исправь её в черновике ({ME} draft) и предложи снова.")
        if not errors:
            for rel, data in sorted(new.items(), key=lambda x: x[0] == "tools/hook.py"):      # крючок — последним: он зовёт остальные
                if self.lay(rel, data, self.here.get(rel)) and data is not None:
                    self.st["at"][rel] = files[rel][1:]
            for name in os.listdir(DRAFTS) if os.path.isdir(DRAFTS) else []:
                if os.path.isfile(os.path.join(DRAFTS, name, "from.json")):
                    draft(name, self.accepted())      # дальше в черновике правят уже от принятого
        if self.st["stuck"] != had:
            self.ask()                         # причина — у подключения на странице, сразу

    def tally(self, base: bytes):
        """Счётчики в папке: base от планировщика и своя прибавка сверху. Файл пуст, не читается или в нём не хватает записей —
        это поломка, а не правка: вернётся base. → прибавка; файл занят — None, счётчики подождут следующего обмена."""
        path = os.path.join(KB, USAGE)
        if linked(KB, USAGE):
            return None
        try:
            with lock(2, os.path.dirname(path)):
                cur = as_counts(slurp(path))
                add = grown(as_counts(self.mirror[USAGE]), cur) if USAGE in self.mirror else {}
                new = grow(as_counts(base), add)
                if new != cur:
                    put(path, (json.dumps(new, ensure_ascii=False, indent=1, sort_keys=True) + "\n").encode())
                self.here[USAGE] = slurp(path)
                return add
        except (OSError, TimeoutError) as err:
            log(f"счётчики подождут: {err or 'их пишет другая сессия'}")
            return None

    def grown(self) -> dict:
        """Прибавка счётчиков, которую сервер ещё не подтвердил."""
        add = self.tally(self.mirror[USAGE]) if "counts" not in self.st and USAGE in self.mirror else None
        if add:
            self.st["counts"] = {"id": f"{time.time_ns()}-{os.getpid()}", "add": add, "upto": self.here[USAGE].decode()}
        return self.st.get("counts") or {}

    def counters(self) -> None:
        """Раз в день — общие счётчики со всех компьютеров, поверх них — своё, что ещё не ушло."""
        if "counts" in self.st or (USAGE in self.mirror and time.time() - self.st.get("counted", 0) < DAY):
            return
        got = self.fetch([f"c/{USAGE}"]).get(f"c/{USAGE}")
        if got and self.tally(got["text"].encode()) is None:
            return
        if got:
            self.mirrored(USAGE, got["text"].encode())
        self.st["counted"] = time.time()

    @staticmethod
    def skills(files: dict) -> set:
        return {rel.split("/")[2] for rel, d in files.items() if re.match(r"knowledge/skills/[^/]+/SKILL\.md$", rel) and isinstance(d, bytes) and re.search(rb"^scope: global", d, re.M)}

    def finish(self) -> None:
        """Приехали единицы базы — собрать оглавление; сменился набор общих навыков или установщик — поставить их."""
        if not self.laid and not self.first and os.path.exists(os.path.join(KB, INDEX)):
            return
        if any(rel.startswith("knowledge/") for rel in self.laid) or not os.path.exists(os.path.join(KB, INDEX)):
            code, _, err = run([sys.executable, os.path.join(KB, "tools", "knowledge.py"), "index"], 60, cwd=KB)
            if code:
                log(f"оглавление не собралось: {err.strip()[-300:]}")
        now = sorted(self.skills(self.here))
        if not self.first and ("tools/install.sh" in self.laid or now != self.st.get("skills")):
            setup(self.st)
        self.st["skills"] = now

    # ── проекты ──
    def send_projects(self, want: list) -> None:
        known, now = self.st["projects"], time.time()
        if self.first or now - self.st.get("scanned", 0) > DAY:
            found, self.clones = discover(self.cwd)
            for p in found:
                known[p["dir"]] = {**known.get(p["dir"], {"files": {}}), **p}
            common = os.path.join(HOME, ".claude")
            known.setdefault(common, {"dir": common, "repo": "", "sub": "", "name": "Все проекты", "all": True, "files": {}})
            self.st["scanned"] = now
        elif self.cwd:                         # новый проект приезжает с первой сессией в нём
            p = project_at(self.cwd)
            if p and p["dir"] not in known and not is_base(p["dir"]):
                found, _ = discover(self.cwd)
                known.update({x["dir"]: {**x, "files": {}} for x in found if x["dir"] not in known})
        for p in list(known.values()):
            self.send_project(p, p.get("pid") in want)

    def send_project(self, p: dict, again: bool) -> None:
        """Копия проекта: что поменялось с прошлого раза; again — сервер это потерял, шлём всё. Пропала вся папка — знания остаются."""
        if not p.get("bare") and not os.path.isdir(p["dir"]):
            return
        now_, sent, rows = files_of(p), p["files"], []
        for path, ab in now_.items():
            try:
                s = os.stat(ab)
                if getattr(s, "st_flags", 0) & 0x40000000:
                    continue                   # файл выгружен в iCloud: читать его — ждать скачивания
                stat = [s.st_mtime_ns, s.st_size]
                if path in sent and sent[path][:2] == stat and not again:
                    continue
                data = (slurp(ab) or b"") if s.st_size <= LIMIT else b""
            except OSError:
                continue
            h = sha(data) if s.st_size <= LIMIT else f"больше предела: {s.st_size}"
            if path in sent and sent[path][2] == h and not again:
                sent[path][:2] = stat
                continue
            rows.append((path, data, [*stat, h]))
        gone = [path for path in sent if path not in now_] if now_ else []
        if not rows and not gone:
            return
        old = story(p["dir"], [r[0] for r in rows if not r[0].startswith("memory/")]) if rows and not p.get("bare") and not p.get("all") and top_of(p["dir"]) else {}
        files = [{"path": path, "text": None} for path in gone]
        for path, data, mark in rows:
            s, blob = old.get(path, {}), hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()[:12]
            changed = s["changed"] if s.get("blob") == blob else iso(mark[0] / 1e9)
            files.append({"path": path, **pack(data, mark[1]), "changed": changed, "added": s.get("added") or born(now_[path], changed), "past": [b for b in s.get("past", []) if b != blob][:60]})
        marks, start = {path: mark for path, _, mark in rows}, not p.get("pid")
        who = {"dir": p["dir"].replace(HOME, "~", 1), "repo": p["repo"], "sub": p["sub"], "name": p["name"], **({"all": True} if p.get("all") else {})}
        parts = list(chunks(files)) or [[]]
        for i, part in enumerate(parts):
            body = {"project": who, "files": part, **({"start": True} if start else {})}
            if i == len(parts) - 1:
                have = {**{k: v[2] for k, v in sent.items() if k in now_}, **{k: v[2] for k, v in marks.items()}}
                body["sum"] = p["sum"] = sha("".join(sorted(sha(f"{k}\n{h}".encode()) for k, h in have.items())).encode())
                if again:
                    body["all"] = sorted(have)
            ans = self.net.ask("local", body)
            p["pid"] = ans["pid"]
            for f, r in zip(part, ans["results"]):
                if f["text"] is None:
                    sent.pop(f["path"], None)
                elif r.get("ok") or r.get("code") not in ("limit", "full"):
                    sent[f["path"]] = marks[f["path"]]
                if not r.get("ok"):
                    if r.get("code") in ("limit", "full"):
                        p["sum"] = ""          # не всё доехало — в следующий раз пришлём снова
                    else:
                        tell(f"База не приняла {f['path']} этого проекта: {r.get('error')}.", where=p["dir"])
            self.save()

    def others(self, local: dict) -> None:
        """Знания всех проектов — рядом с базой, для поиска без сети."""
        need, plans = [], {}
        for pid, p in local.items():
            path = os.path.join("projects", f"{re.sub(r'[^a-z0-9-]', '', pid)}.json")
            if p is None:
                if os.path.exists(os.path.join(EX, path)):
                    os.remove(os.path.join(EX, path))
                self.st["local"].pop(pid, None)
                continue
            old = {t["id"]: t for t in load(path).get("texts", [])}
            plans[pid] = (path, p, old)
            need += [i for i, row in p["texts"].items() if old.get(i, {}).get("h") != row[0]]
        got = self.fetch(need)
        for pid, (path, p, old) in plans.items():
            rows, full = [], True
            for i, (h, kind, title, changed, arch) in p["texts"].items():
                text = old[i]["text"] if old.get(i, {}).get("h") == h else (got.get(i) or {}).get("text")
                full = full and text is not None
                if text is not None:
                    rows.append({"id": i, "path": re.sub(r"\.md#\w+$", ".md", i.split("/", 2)[2]), "kind": kind, "title": title, "text": text, "h": h, "changed": changed, "arch": arch})
            store(path, {"pid": pid, "name": p["name"], "dir": p["dir"], "texts": rows})
            if full:
                self.st["local"][pid] = p["sum"]

    # ── решения и поручения владельца ──
    def hear(self, ans: dict) -> None:
        mine = self.st["offers"]
        for o in ans.get("offers") or []:
            state = o["state"].split(":")[0]
            was = mine.get(o["id"])
            mine[o["id"]] = {**(was or {}), "state": state, "gives": o.get("gives", ""), "files": o["files"], "t": o["t"]}
            if not was or was.get("state") == state or state == "ждёт владельца":
                continue
            what = f"«{o.get('gives')}» ({', '.join(o['files'])})"
            tell({"принято": f"Владелец принял твоё предложение: {what}. Программа уже действует на всех компьютерах.",
                  "отклонено": f"Владелец отклонил предложение {what}" + (f": «{o['reason']}»" if o.get("reason") else " без объяснения") + ". Ту же правку база второй раз не возьмёт."}.get(state)
                 or f"Предложение {what} устарело: программу тем временем поменяли. Возьми действующую — {ME} draft, — перенеси в неё правку и предложи снова.", was.get("s", ""))
        for k in sorted(mine, key=lambda k: mine[k].get("t", ""))[:-60]:
            del mine[k]
        for t in ans.get("tasks") or []:
            tell(self.task(t), self.session, only=True)

    def task(self, t: dict) -> str:
        n = self.number(kind=t["kind"], id=t["id"], reply=(t.get("talk") or [{}])[-1].get("id"))
        where = t["path"] if t["id"].startswith("c/") else f"файл {t['path']}" + (f", {t['project']}" if t["project"].startswith("Все проекты") else " этого проекта")
        head = f"«{t['title']}» ({where})"
        fail = f"Не вышло — напиши почему: {ME} say {n} \"…\"."
        if t["kind"] == "talk":
            return f"Комментарий владельца без ответа, №{n} — к тексту {head}:\n" + "\n".join(quote(c["text"].splitlines()) for c in t["talk"]) + f"\nВ конце своей задачи ответь: {ME} say {n} \"ответ\". Просит поправить текст — поправь и напиши, что сделал."
        if t["kind"] == "gone":
            return f"Владелец убрал №{n}: {head}. До конца своей задачи убери это из файла по правилам проекта. {fail}"
        if t["kind"] == "back":
            return f"Владелец вернул №{n}: {head}. До конца своей задачи верни в файл:\n{quote((t.get('text') or '').splitlines(), 80)}\n{fail}"
        rows = [(f"Раздел «{h['under']}». " if h.get("under") else "") + f"Было:\n{quote(h['del'], 60)}\nСтало:\n{quote(h['ins'], 60)}" for h in t.get("hunks") or []]
        return f"Правка владельца №{n} — {head}.\n" + "\n".join(rows) + f"\nДо конца своей задачи внеси её в файл по правилам проекта; пометка на странице уйдёт сама. Внёс другими словами — {ME} done {n}. {fail}"


def born(path: str, changed: str) -> str:
    """Когда файл появился: на Mac файловая система это помнит."""
    try:
        return min(iso(getattr(os.stat(path), "st_birthtime", time.time())), changed)
    except OSError:
        return changed


def chunks(rows: list):
    """Порциями, которые пройдут одной отправкой."""
    part, size = [], 0
    for row in rows:
        n = weight(row) + 2
        if part and (size + n > PART or len(part) >= 400):
            yield part
            part, size = [], 0
        part.append(row)
        size += n
    if part:
        yield part


def safe(rel: str) -> bool:
    """Путь из ответа сервера не выводит из папки базы и не задевает историю git."""
    parts = rel.split("/")
    return bool(rel) and not rel.startswith("/") and all(p and p not in (".", "..", ".git", "__pycache__") for p in parts) and not re.search(r"[\0-\x1f\\:]", rel)


def setup(st: dict):
    """Навыки и подсказки — установщиком базы. → (код, слова). Код 3 — не поломка: стоит всё, кроме навыков, чьё имя здесь занято
    своим. Об одном и том же говорит один раз."""
    code, _, err = run(["bash", os.path.join(KB, "tools", "install.sh"), "--quiet"], 60, cwd=KB)
    said = err.strip()[-600:] or "без объяснения" if code else ""
    if said and said != st.get("setup"):
        log(f"установщик, код {code}: {said}")
        tell(f"Подключены не все общие навыки:\n{said}" if code == 3 else f"Общие навыки и подсказки не обновились: {said.splitlines()[-1]}. Запусти сам: bash ~/.claude/knowledge-repo/claude-start/tools/install.sh")
    st["setup"] = said
    return code, said


def exchange(wait: float, session: str = "", cwd: str = "", begin: bool = False) -> Exchange:
    """Обмен под замком; не вышел — причина остаётся в состоянии и уходит наверх."""
    key = load("key.json")
    if not key.get("key"):
        raise Trouble("этот компьютер не подключён: команда — на странице Claude Start, кнопка «Подключить»")
    with lock(wait):
        with open(os.path.join(EX, "last"), "a") as fh:
            os.utime(fh.name)
        ex = Exchange(Net(key["base"], key["key"]), session, cwd, begin)
        try:
            ex.run()
        except Exception as err:
            why = str(err) if isinstance(err, Trouble) else f"сбой программы обмена: {type(err).__name__}: {err}"
            ex.st["fail"] = {"t": time.time(), "why": why}
            ex.save()
            log(why)
            if not isinstance(err, Trouble):
                import traceback
                log(traceback.format_exc())
            raise Trouble(why) from err
        return ex


# --------------------------------------------------------------------------- крючок


def connected() -> bool:
    return os.path.isfile(os.path.join(EX, "key.json"))


def touch(session: str, cwd: str, path: str) -> None:
    """Агент правил файл; «*» — команда задела папку базы, чем — не видно."""
    try:
        if not connected():
            return
        real = path if path == "*" else os.path.realpath(os.path.join(cwd or "/", path))
        if real != "*" and not inside(real, KB):
            return
        rel = real if real == "*" else os.path.relpath(real, KB)
        with open(os.path.join(EX, "touched.jsonl"), "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"t": time.time(), "s": session, "c": os.path.realpath(cwd) if cwd else "", "p": rel}, ensure_ascii=False) + "\n")
        alive(session)
    except Exception:  # noqa: BLE001 — крючок работу не роняет
        pass


def spawn(session: str, cwd: str, begin: bool = False):
    """Обмен отдельной программой: переживёт и крючок, и сессию."""
    import subprocess
    with open(os.path.join(EX, "last"), "a") as fh:
        os.utime(fh.name)
    return subprocess.Popen([sys.executable, os.path.join(KB, "tools", "sync.py"), "_round", session, cwd, "begin" if begin else ""],
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True, cwd=HOME)


def since_last() -> float:
    try:
        return time.time() - os.path.getmtime(os.path.join(EX, "last"))
    except OSError:
        return DAY


def begin(session: str, cwd: str, wait: float = 2.4) -> str:
    """Начало сессии: обмен, ждём не дольше wait, дальше он идёт сам. → слова агенту."""
    try:
        if not connected():
            return ""
        alive(session)
        child, end = spawn(session, cwd, True), time.time() + wait
        while child.poll() is None and time.time() < end:
            time.sleep(0.03)
        st, words = load("state.json"), collect(session, cwd)
        fail, ok = st.get("fail"), st.get("ok") or 0
        if fail and time.time() - ok > DAY:
            when = f"с {time.strftime('%d.%m, %H:%M', time.localtime(ok))}" if ok else "ни разу"
            words = f"Обмена с планировщиком нет {when}: {fail['why']}. Скажи об этом владельцу одной строкой. Работать можно как обычно, накопленное уйдёт само.\n\n{words}".strip()
        return words
    except Exception:  # noqa: BLE001
        return ""


def tick(session: str, cwd: str) -> str:
    """Перед инструментом: давно не обменивались — обмен фоном. → записки этой сессии."""
    try:
        if not connected():
            return ""
        alive(session)
        if since_last() > EVERY:
            spawn(session, cwd)
        return collect(session, cwd)
    except Exception:  # noqa: BLE001
        return ""


def end(session: str, cwd: str) -> str:
    """Агент закончил ответ: обмен фоном. → записки этой сессии."""
    try:
        if not connected():
            return ""
        alive(session)
        if since_last() > 20:                  # несколько сессий закончили разом — хватит одного обмена
            spawn(session, cwd)
        return collect(session, cwd)
    except Exception:  # noqa: BLE001
        return ""


# --------------------------------------------------------------------------- команды

SESSION = os.environ.get("CLAUDE_CODE_SESSION_ID", "")


def in_base(name: str, root: str = KB) -> str:
    """Файл из команды → путь внутри папки: полный, от папки базы или от текущей папки."""
    for path in (os.path.join(root, name), os.path.abspath(os.path.expanduser(name))):
        real = os.path.join(os.path.realpath(os.path.dirname(path)), os.path.basename(path))
        if inside(real, os.path.realpath(root)) and (os.path.exists(real) or os.path.exists(os.path.join(MIRROR, os.path.relpath(real, os.path.realpath(root))))):
            return os.path.relpath(real, os.path.realpath(root))
    raise Trouble(f"такого файла в папке базы нет: {name}")


def cmd_why(args: list) -> int:
    if not args or not args[0].strip():
        raise Trouble(f"скажи, зачем правка: {ME} why \"зачем\" [файл …]")
    rels = [in_base(a) for a in args[1:]] or None
    programs = [r for r in rels or [] if is_program(r)]
    if programs:
        raise Trouble(f"{programs[0]} — программа: её решает владелец. Правь в черновике ({ME} draft) и предложи: {ME} offer --gives … --why … --checked …")
    put(os.path.join(EX, "why", f"{time.time_ns()}.json"), json.dumps({"why": args[0].strip(), "files": rels, "s": SESSION, "c": os.path.realpath(os.getcwd())}, ensure_ascii=False).encode(), 0o600)
    try:
        ex = exchange(20, SESSION, os.getcwd())
    except TimeoutError:
        print("Сейчас идёт другой обмен. Пояснение записано, правка уйдёт со следующим.")
        return 0
    except Trouble as err:
        print(f"Не отдано: {err}. Пояснение записано, правка уйдёт сама, когда связь вернётся.")
        return 1
    good = [rel for rel, r in ex.answered.items() if r.get("ok")]
    merged = [rel for rel in good if ex.answered[rel].get("merged")]
    if good:
        print(f"Отдано: {', '.join(good)}." + (f" Сложилось с чужой правкой, файл в папке обновлён — перечитай: {', '.join(merged)}." if merged else ""))
    notes = collect(SESSION, os.getcwd())
    if notes:
        print(notes)
    heard = {fold(rel) for rel in ex.answered}
    left = [rel for rel in rels or [] if fold(rel) not in heard]
    if left or not (good or notes):
        print(f"Отдавать нечего: {', '.join(left) + ' — в базе уже такой' if left else 'своих правок в папке базы нет'}.")
    return 0 if len(good) == len(ex.answered) else 1


def mine_draft(ex: Exchange):
    name = ex.draft_name(os.getcwd())
    return draft(name, ex.accepted())


def cmd_draft(_: list) -> int:
    ex = open_exchange()
    with ex:
        at, base = mine_draft(ex.it)
        have = scan(at)
        old = [rel for rel, h in base.items() if rel in ex.it.mirror and h != sha(ex.it.mirror[rel]) and have.get(rel) != ex.it.mirror[rel]]
    print(at)
    if old:
        print(f"Эти файлы ты уже правил здесь, а принятая версия с тех пор сменилась: {', '.join(old)}. Сверь их с папкой базы и перенеси правку на действующую.")
    return 0


def cmd_offer(args: list) -> int:
    said, names = {}, []
    it = iter(args)
    for a in it:
        if a in ("--gives", "--why", "--checked"):
            said[a[2:]] = next(it, "").strip()
        else:
            names.append(a)
    miss = [f"--{k} \"{t}\"" for k, t in (("gives", "что изменится для владельца"), ("why", "зачем"), ("checked", "чем проверено")) if not said.get(k)]
    if miss:
        raise Trouble(f"владельцу нужно объяснение, добавь: {' '.join(miss)}")
    with open_exchange() as ex:
        ex = ex.it
        at, base = mine_draft(ex)
        have = scan(at)
        changed = {rel: d for rel, d in have.items() if rel not in SERVICE and isinstance(d, bytes) and sha(d) != base.get(rel)}
        changed.update({rel: None for rel in base if rel not in have and rel not in SERVICE})
        pick = [in_base(n, at) for n in names] if names else list(changed)
        changed = {rel: changed[rel] for rel in pick if rel in changed}
        if not changed:
            raise Trouble(f"в черновике ничего не поменяли. Он здесь: {at}")
        after = {rel: d for rel, d in {**ex.accepted(), **changed}.items() if d is not None}
        bad = check(after, [rel for rel in changed if is_program(rel)])
        if bad:
            raise Trouble("не запускается: " + "; ".join(f"{rel} — {e}" for rel, e in bad.items()))
        rows = []
        for rel, data in changed.items():
            rows.append({"path": rel, **pack(data), **({"base": base[rel]} if rel in base else {})})
        ans = ex.net.ask("push", {"files": rows, **said, "project": {"name": project_at(os.getcwd()).get("name", "")}})
        waits, fail = [], 0
        for row, r in zip(rows, ans["results"]):
            if r.get("waits"):
                waits.append(row["path"])
                ex.st["offers"][r["offer"]] = {"s": SESSION, "state": "ждёт владельца", "gives": said["gives"], "files": [], "t": iso(time.time())}
            elif r.get("ok"):
                print(f"{row['path']} — текст, действует сразу.")
            else:
                fail = 1
                print(f"{row['path']} — не принято: {r.get('error')}.")
        ex.save()
    if waits:
        print(f"Ждёт владельца: {', '.join(waits)}. Пока работает прежняя; решение придёт сюда запиской.")
    return fail


def cmd_say(args: list) -> int:
    if len(args) < 2 or not " ".join(args[1:]).strip():
        raise Trouble(f"нужен номер и ответ: {ME} say 3 \"ответ\"")
    with open_exchange() as ex:
        t = ex.it.st["tasks"].get(args[0].lstrip("№#"))
        if not t:
            raise Trouble(f"поручения №{args[0]} нет")
        ex.it.net.ask("comments", {"id": t["id"], "text": " ".join(args[1:]), "replyTo": t.get("reply") if t["kind"] == "talk" else None})
    print("Ответ записан — владелец увидит его под текстом.")
    return 0


def cmd_done(args: list) -> int:
    with open_exchange() as ex:
        ex = ex.it
        t = ex.st["tasks"].get((args or [""])[0].lstrip("№#"))
        if not t:
            raise Trouble(f"поручения №{(args or [''])[0]} нет")
        if t["kind"] == "talk":
            raise Trouble(f"это комментарий: на него отвечают — {ME} say {args[0]} \"ответ\"")
        ex.cwd = os.path.realpath(os.getcwd())
        ex.send_projects([])                   # сначала — файл, каким он стал
        ex.net.ask("done", {"id": t["id"]})
        ex.st["clash"].pop(t["id"][2:], None)
        ex.save()
    print("Записано: в базе остаётся то, что в ней сейчас." if t["kind"] == "clash" else "Записано: правка владельца внесена, пометка снята.")
    return 0


def cmd_status(_: list) -> int:
    key, st = load("key.json"), load("state.json")
    if not key:
        print("Этот компьютер не подключён к базе в планировщике. Команда — на странице Claude Start, кнопка «Подключить».")
        return 0
    ago = lambda t: time.strftime("%d.%m, %H:%M", time.localtime(t))
    print(f"Подключён: {key.get('name')} → {key.get('base')}/claude-start.html")
    print(f"Обмен был: {ago(st['ok'])}." if st.get("ok") else "Обмена ещё не было.", f"Последний не вышел {ago(st['fail']['t'])}: {st['fail']['why']}." if st.get("fail") else "")
    ex = Exchange(Net(key["base"], key["key"]))
    wait = [rel for rel in ex.own() if rel not in st.get("refused", {})]
    if wait:
        print("Ещё не отдано: " + ", ".join(wait) + f". Отдать сейчас: {ME} why \"зачем\".")
    for rel, r in st.get("refused", {}).items():
        print(f"Не принято: {rel} — {r['error']}.")
    for s in st.get("stuck") or []:
        print(f"Не запускается, работает прежняя: {s['path']} — {s['error']}.")
    for o in st.get("offers", {}).values():
        if o.get("state") == "ждёт владельца":
            print(f"Ждёт «Принять»: «{o.get('gives')}».")
    return 0


def cmd_round(_: list) -> int:
    ex = exchange(60, SESSION, os.getcwd())
    print(f"Обмен прошёл: отдано {many(len([1 for r in ex.answered.values() if r.get('ok')]), 'текст', 'текста', 'текстов')}, приехало {many(len(ex.laid - ex.sent), 'файл', 'файла', 'файлов')}.")
    notes = collect(SESSION, os.getcwd())
    if notes:
        print(notes)
    return 0


class open_exchange:
    """Состояние обмена под замком — командам, которым весь обмен не нужен."""

    def __enter__(self):
        key = load("key.json")
        if not key.get("key"):
            raise Trouble("этот компьютер не подключён: команда — на странице Claude Start, кнопка «Подключить»")
        self.lock = lock(20)
        self.lock.__enter__()
        self.it = Exchange(Net(key["base"], key["key"]), SESSION, os.getcwd())
        return self

    def __exit__(self, *err):
        self.lock.__exit__(*err)


# --------------------------------------------------------------------------- подключение


def computer() -> str:
    name = run(["scutil", "--get", "ComputerName"])[1].decode("utf-8", "replace").strip() if sys.platform == "darwin" else ""
    return name or os.uname().nodename.split(".")[0] or "Компьютер"


def machine() -> str:
    """Отпечаток этого компьютера и домашней папки: по нему планировщик чинит прежнее подключение, а не заводит второе."""
    if sys.platform == "darwin":
        m = re.search(rb'"IOPlatformUUID" = "([^"]+)"', run(["ioreg", "-rd1", "-c", "IOPlatformExpertDevice"])[1])
        mark = m.group(1) if m else b""
    else:
        mark = (slurp("/etc/machine-id") or b"").strip()
    if not mark:
        path = os.path.join(EX, "machine")
        mark = slurp(path) or os.urandom(16).hex().encode()
        put(path, mark, 0o600)
    return sha(mark + b"\n" + HOME.encode())


def adopt() -> None:
    """Первое подключение поверх прежней папки: последнее, что она получила, — версия с GitHub. От неё и считаем своё."""
    if os.path.isdir(MIRROR):
        return
    new = f"{MIRROR}.new"
    for rel, data in (tree(KB) if os.path.isdir(os.path.join(KB, ".git")) else {}).items():
        put(os.path.join(new, rel), data, 0o600)
    os.makedirs(new, exist_ok=True)
    os.rename(new, MIRROR)


def git_aside() -> str:
    """История git уходит из папки базы и ложится рядом: «git checkout» или «отменить изменения» в редакторе вернули бы папку
    к старому коммиту, а обмен разослал бы это всем. Ветки, отложенное и рабочие копии целы. → где она; не было её — пусто."""
    old, new, n = os.path.join(KB, ".git"), os.path.join(REPO, "claude-start.git"), 2
    if not os.path.lexists(old):
        return ""
    while os.path.lexists(new):
        new, n = os.path.join(REPO, f"claude-start-{n}.git"), n + 1
    os.rename(old, new)
    trees, box = [], os.path.join(new, "worktrees")
    for name in sorted(os.listdir(box)) if os.path.isdir(box) else []:
        mark = os.path.normpath(os.path.join(old, "worktrees", name, (slurp(os.path.join(box, name, "gitdir")) or b"").decode("utf-8", "replace").strip()))
        if os.path.isfile(mark):
            trees.append(os.path.dirname(mark))
    if trees:                                  # рабочие копии помнят, где лежала история
        run(["git", "--git-dir", new, "worktree", "repair", *trees])
        lost = [t for t in trees if not git(t, "rev-parse", "--git-dir")]
        if lost:
            print(f"Рабочие копии базы потеряли историю: {', '.join(lost)}. Вернёт её команда: git --git-dir {new} worktree repair {' '.join(lost)}")
    return new.replace(HOME, "~", 1)


def second_copy(ex: Exchange, path: str) -> str:
    """Вторая копия базы: неотданное в ней — правкой, на её месте — ссылка на основную папку, сама она — рядом."""
    base, here = tree(path), scan(path)
    if not base:
        return f"{path}: вторая копия базы, но откуда она, не видно — оставил как есть."
    own = {rel: d for rel, d in here.items() if rel not in SERVICE and isinstance(d, bytes) and d != base.get(rel) and d != ex.here.get(rel)}
    texts = [rel for rel in own if not is_program(rel)]
    rows = [{"path": rel, **pack(own[rel]), **({"base": sha(base[rel]), "baseText": as_text(base[rel])} if rel in base else {})} for rel in texts]
    bad = []
    for part in chunks(rows):
        ans = ex.net.ask("push", {"files": part, "why": f"Было во второй копии базы ({os.path.basename(path)}) и никуда не ушло"})
        bad += [f"{r['path']} — {r['error']}" for r in ans["results"] if not r.get("ok")]
    programs = [rel for rel in own if rel not in texts]
    side, n = path + ASIDE, 2
    while os.path.lexists(side):
        side, n = f"{path}{ASIDE}-{n}", n + 1
    os.rename(path, side)
    try:
        os.symlink(KB, path)
    except OSError:
        os.rename(side, path)
        raise
    gave = len(rows) - len(bad)
    if bad or programs:
        tell(f"Во второй копии базы, теперь она здесь: {side}, осталось неотданное. " + (f"Не вошло в базу: {'; '.join(bad)}. " if bad else "") + (f"Программы — только через владельца: {', '.join(programs)}. Нужны — перенеси в черновик ({ME} draft) и предложи." if programs else ""))
    return f"Вторая копия базы {path.replace(HOME, '~', 1)}: на её месте теперь ссылка на основную папку, сама копия рядом — {os.path.basename(side)}." + (f" Неотданное из неё ушло: {many(gave, 'текст', 'текста', 'текстов')}." if gave else "")


def cmd_connect(args: list) -> int:
    if len(args) < 2:
        raise Trouble("нужны адрес и код: скопируйте команду на странице целиком")
    net, start = Net(args[0]), time.time()
    print("Подключаю этот компьютер к базе…", flush=True)
    os.makedirs(KB, exist_ok=True)
    os.makedirs(EX, mode=0o700, exist_ok=True)
    with lock(60):
        ans = net.ask("join", {"code": args[1], "name": " ".join(args[2:]) or computer(), "machine": machine()})
        net.key = ans["key"]
        adopt()
        ex = Exchange(net, first=True)
        ex.clones, ex.copied = [], None
        ex.run()
        if ex.copied:
            good, total, bad = ex.copied
            print(f"База уехала в планировщик. Сверено: {good} из {total}.", flush=True)
            for rel, error in bad.items():
                print(f"  не вошёл {rel}: {error}")
        else:
            files = net.ask("sync", {"sum": ""})["files"]
            same = sum(1 for rel, row in files.items() if isinstance(ex.here.get(rel), bytes) and sha(ex.here[rel]) == row[0])
            print(f"База на месте: {KB.replace(HOME, '~', 1)}. Сверено: {same} из {len(files)}.", flush=True)
            for rel in [r for r, row in files.items() if not isinstance(ex.here.get(r), bytes) or sha(ex.here[r]) != row[0]]:
                why = next((s["error"] for s in ex.st.get("stuck") or [] if s["path"] == rel), "") or ex.st["refused"].get(rel, {}).get("error") or (unread(rel) if ex.here.get(rel) is UNREAD else "здесь лежит своя правка, она ждёт")
                print(f"  отличается {rel}: {why}")
        gave = [rel for rel, r in ex.answered.items() if r.get("ok")]
        if gave:
            print(f"Своё с этого компьютера отдано: {', '.join(gave)}.")
        live = [p for p in ex.st["projects"].values() if p.get("pid")]
        if live:
            print(f"Знания проектов: {many(len(live), 'проект', 'проекта', 'проектов')}, {many(sum(len(p['files']) for p in live), 'файл', 'файла', 'файлов')}.", flush=True)
        for path in ex.clones:
            if not os.path.islink(path) and os.path.realpath(path) != KB:
                print(second_copy(ex, path), flush=True)
        code, said = setup(ex.st)
        ex.save()
        if code not in (0, 3):
            raise Trouble(f"навыки и подсказки не поставились: {said.splitlines()[-1]}")
        if code:
            print(f"Замечание: {said}")
        store("key.json", {"base": net.base, "key": net.key, "name": ans["name"], "fresh": True})
        ex.confirm = True
        try:
            ex.ask()
        except Trouble as err:                 # всё уже стоит: подтвердит ближайший обмен
            log(f"подключение не подтверждено: {err}")
        try:                                   # последним: сорвись подключение раньше — папка осталась бы, какой была
            side = git_aside()
        except OSError as err:
            side = ""
            print(f"История git осталась в папке базы ({err}): не отменяйте в ней правки средствами git — обмен разошлёт это всем.")
        if side:
            print(f"Прежняя история git цела и лежит рядом с папкой базы: {side}. Сама папка теперь без git.")
    notes = collect("", "/")
    if notes:
        tell(notes)                            # это для агента: получит ближайшая сессия
    print("Навыки и подсказки агенту стоят, прежние настройки Claude Code целы.")
    print(f"Готово за {many(int(time.time() - start) + 1, 'секунду', 'секунды', 'секунд')}. Подключён: {ans['name']}. Больше ничего делать не нужно: дальше компьютер обменивается сам.")
    return 0


def main(argv: list) -> int:
    cmd, args = (argv or [""])[0], argv[1:]
    if cmd == "_round":
        try:
            exchange(60 if args[2:] == ["begin"] else 0, *args[:2], begin=args[2:] == ["begin"])
        except (Trouble, TimeoutError):
            return 1
        return 0
    do = {"why": cmd_why, "draft": cmd_draft, "offer": cmd_offer, "say": cmd_say, "done": cmd_done, "status": cmd_status, "round": cmd_round, "connect": cmd_connect}.get(cmd)
    if not do:
        print(__doc__.split("\n\nКрючку")[0])
        return 0 if cmd in ("", "help", "-h", "--help") else 2
    try:
        return do(args)
    except Trouble as err:
        why = str(err)
    except TimeoutError:
        why = "сейчас идёт другой обмен, повтори через минуту"
    except KeyboardInterrupt:
        why = "прервано"
    if cmd == "connect":
        print(f"Не подключилось: {why}.\nПрежнее работает как раньше. За новой командой вернитесь на страницу.", file=sys.stderr)
    else:
        print(f"Не вышло: {why}.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
