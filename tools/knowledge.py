#!/usr/bin/env python3
"""Инструмент базы знаний claude-start. Только стандартная библиотека.

Команды:
  find "слова"          поиск без сети: общая база, знания всех проектов и память; у найденного видно, чьё оно
  show <name>           напечатать единицу базы или найденное в проекте (id из find)
  news                  сверка раз в день: что нового в базе с прошлого раза и что из этого касается проекта
  lint                  проверить формат всех единиц знания
  index                 пересобрать knowledge/INDEX.md из шапок файлов
  match                 подобрать единицы под промт / команду / файлы (для хуков)
  hit <name>            отметить, что урок реально применён (счётчик в usage.json)
  new <name> ...        создать каркас новой единицы в правильном формате (--improvement — улучшение)
  improvements          подобрать улучшения из базы под проект: по стеку и задаче, без решённых в нём, по рейтингу
  vote <name> ...       записать ответ владельца на улучшение (принято / отклонено / отложено / не применимо) и оценку
  gc                    отчёт для уборки: дубли, протухшее, кандидаты на зрелость; --done — отметить, что убрано
  titles                заголовки всех уроков проектов одним списком — для уборки
  stats                 сводка по базе
"""
from __future__ import annotations

import argparse
import bisect
import contextlib
import datetime as dt
from collections import namedtuple
import fnmatch
import functools
import json
import os
import re
import sys
import time
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
KB = ROOT / "knowledge"
EXCHANGE = Path.home() / ".claude" / "knowledge-repo" / "exchange"  # состояние обмена с планировщиком; пишет только sync.py
USAGE = KB / "usage.json"
INDEX = KB / "INDEX.md"
KINDS = {"lessons": "lesson", "stacks": "stack", "skills": "skill", "improvements": "improvement"}
STATUSES = {"candidate", "mature", "archived"}
LIFECYCLE = ("lesson", "improvement")  # единицы с жизненным циклом: статус, дата, проекты, обязательные триггеры
MATURE_PROJECTS = 2  # зрелость — замечено (урок) или принято (улучшение) в стольких проектах
REQUIRED_BLOCKS = {"lesson": (("Урок", "## Правило"),), "improvement": (("Когда",), ("Предложение",))}  # варианты через «или»
IMPROVEMENT_KINDS = {"solution", "module", "code"}  # что улучшает: решение задачи, модуль, где шла работа, код
VOTES = ("accepted", "rejected", "deferred", "na")  # ответ владельца: принято / отклонено / отложено / не применимо
VOTE_RU = {"accepted": "принято", "rejected": "отклонено", "deferred": "отложено", "na": "не применимо"}
RETRY_DAYS = {"deferred": 30, "na": 180}  # отложенное предлагается снова через месяц, «не применимо» перепроверяется через полгода
_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
DESC_MAX = 160
PROSE_MAX = 30
TRIGGER_KEYS = ("keywords", "commands", "errors", "paths")

# --------------------------------------------------------------------------- yaml-lite


def _split_flow(s: str) -> list[str]:
    """'[a, "b, c", 'd']' -> ['a', 'b, c', 'd']"""
    s = s.strip()
    if not (s.startswith("[") and s.endswith("]")):
        return [_unquote(s)] if s else []
    s = s[1:-1]
    out, buf, q = [], "", None
    for ch in s:
        if q:
            if ch == q:
                q = None
            else:
                buf += ch
        elif ch in "'\"":
            q = ch
        elif ch == ",":
            if buf.strip():
                out.append(buf.strip())
            buf = ""
        else:
            buf += ch
    if buf.strip():
        out.append(buf.strip())
    return out


def _unquote(v: str) -> str:
    v = v.strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
        return v[1:-1]
    return v


def _front_end(text: str) -> int:
    """Где кончается шапка (---…---); -1 — шапки нет."""
    return text.find("\n---", 3) if text.startswith("---") else -1


def _days_since(iso: str, today: dt.date | None = None) -> int | None:
    try:
        return ((today or dt.date.today()) - dt.date.fromisoformat(iso)).days
    except ValueError:
        return None


def _maturity(projects: list[str]) -> str:
    return "mature" if len(set(projects)) >= MATURE_PROJECTS else "candidate"


def parse_frontmatter(text: str) -> tuple[dict, str]:
    end = _front_end(text)
    if end < 0:
        return {}, text
    head = text[3:end].strip("\n")
    body = text[end + 4 :].lstrip("\n")
    data: dict = {}
    cur_key = None
    for raw in head.splitlines():
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip())
        line = raw.strip()
        if indent == 0:
            if line.startswith("- ") and cur_key:
                data.setdefault(cur_key, [])
                if isinstance(data[cur_key], list):
                    data[cur_key].append(_unquote(line[2:]))
                continue
            key, _, val = line.partition(":")
            cur_key = key.strip()
            val = val.strip()
            if val == "":
                data[cur_key] = {}
            elif val.startswith("["):
                data[cur_key] = _split_flow(val)
            else:
                data[cur_key] = _unquote(val)
        else:
            if cur_key is None:
                continue
            if line.startswith("- "):
                if isinstance(data.get(cur_key), dict) and data[cur_key].get("__last"):
                    sub = data[cur_key]["__last"]
                    data[cur_key].setdefault(sub, [])
                    data[cur_key][sub].append(_unquote(line[2:]))
                else:
                    if not isinstance(data.get(cur_key), list):
                        data[cur_key] = []
                    data[cur_key].append(_unquote(line[2:]))
                continue
            key, _, val = line.partition(":")
            if not isinstance(data.get(cur_key), dict):
                data[cur_key] = {}
            val = val.strip()
            data[cur_key][key.strip()] = _split_flow(val) if val.startswith("[") else (_unquote(val) if val else [])
            data[cur_key]["__last"] = key.strip()
    for v in data.values():
        if isinstance(v, dict):
            v.pop("__last", None)
    return data, body


# --------------------------------------------------------------------------- units


class Unit:
    def __init__(self, path: Path):
        self.path = path
        self.rel = path.relative_to(KB).as_posix()
        self.kind = KINDS.get(path.relative_to(KB).parts[0], "other")
        text = path.read_text(encoding="utf-8")
        self.meta, self.body = parse_frontmatter(text)
        self.has_frontmatter = bool(self.meta)
        self.name = str(self.meta.get("name") or path.stem if self.kind != "skill" else self.meta.get("name") or path.parent.name)
        self.description = str(self.meta.get("description") or "")
        self.index_line = str(self.meta.get("index") or self.description)
        self.stack = _as_list(self.meta.get("stack")) or ["any"]
        self.status = str(self.meta.get("status") or ("" if self.kind in LIFECYCLE else "mature"))
        self.seen_in = _as_list(self.meta.get("seen_in"))
        self.created = str(self.meta.get("created") or "")
        self.scope = str(self.meta.get("scope") or "project")
        trig = self.meta.get("triggers") or {}
        self.triggers = {k: _as_list(trig.get(k)) for k in TRIGGER_KEYS} if isinstance(trig, dict) else {k: [] for k in TRIGGER_KEYS}
        self.ikind = str(self.meta.get("kind") or "")  # улучшение: solution | module | code
        self.benefit = _as_number(self.meta.get("benefit"))  # улучшение: оценка выгоды агентом 1–5
        self.rating = _as_number(self.meta.get("rating"))  # улучшение: оценка владельца 1–5, None — не оценивал
        self.revised = str(self.meta.get("revised") or "")  # улучшение: дата переформулировки — ответы старше неё не считаются

    # prose lines: without fenced code, tables, blank lines
    def prose_lines(self) -> int:
        n, fenced = 0, False
        for line in self.body.splitlines():
            s = line.strip()
            if s.startswith("```"):
                fenced = not fenced
                continue
            if fenced or not s or s.startswith("|") or s.startswith("<!--"):
                continue
            n += 1
        return n

    def title(self) -> str:
        for line in self.body.splitlines():
            if line.startswith("# "):
                return line[2:].strip()
        return self.name

    def age_days(self, today: dt.date | None = None) -> int | None:
        return _days_since(self.created, today) if self.created else None


def _as_number(v) -> float | None:
    if v is None or v == "" or isinstance(v, (dict, list)):
        return None
    try:
        return float(v)
    except ValueError:
        return None


def _fmt_num(v: float | None) -> str:
    if v is None:
        return "—"
    return str(int(v)) if float(v).is_integer() else f"{v:.1f}"


def _as_list(v) -> list[str]:
    if v is None or v == "":
        return []
    if isinstance(v, list):
        return [str(x) for x in v]
    return [str(v)]


def load_units(kinds=("lessons", "stacks", "skills", "improvements")) -> list[Unit]:
    units = []
    for d in kinds:
        base = KB / d
        if not base.exists():
            continue
        files = sorted(base.glob("*/SKILL.md")) if d == "skills" else sorted(base.glob("*.md"))
        for f in files:
            units.append(Unit(f))
    return units


def find_unit(name: str) -> Unit | None:
    for u in load_units():
        if u.name == name:
            return u
    return None


# --------------------------------------------------------------------------- usage


class BrokenUsage(ValueError):
    """usage.json есть, а не читается."""


def _read_usage() -> dict:
    data = json.loads(USAGE.read_text(encoding="utf-8")) if USAGE.exists() else {}
    if not isinstance(data, dict):
        raise ValueError("внутри не набор записей")
    return {name: rec for name, rec in data.items() if isinstance(rec, dict)}


def load_usage() -> dict:
    """Счётчики показов и ответы владельца на улучшения; не читается — как пустые."""
    try:
        return _read_usage()
    except (OSError, ValueError):
        return {}


@contextlib.contextmanager
def usage_change(wait: float = 2.0):
    """Счётчики на запись: прочитать, дать поменять, записать. Под замком на папке knowledge — его берут хуки всех сессий и
    обмен. Файл не читается — BrokenUsage и ни байта поверх: пустая запись стёрла бы ответы владельца на улучшения."""
    import fcntl
    at, end = os.open(KB, os.O_RDONLY), time.monotonic() + wait
    tmp = USAGE.with_name(f"{USAGE.name}.tmp.{os.getpid()}")
    try:
        while True:
            try:
                fcntl.flock(at, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() > end:
                    raise TimeoutError("счётчики базы сейчас пишет другая сессия — повтори через минуту") from None
                time.sleep(0.02)
        try:
            data = _read_usage()
        except ValueError as ex:
            raise BrokenUsage(f"{_tilde(USAGE)} не читается ({ex}), в нём ответы владельца на улучшения — поверх не пишу. "
                              "Вернёт обмен: python3 tools/sync.py round") from None
        yield data
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        os.replace(tmp, USAGE)
    finally:
        tmp.unlink(missing_ok=True)
        os.close(at)


def record_usage(names: list[str], field: str, project: str | None) -> None:
    if not names:
        return
    today = dt.date.today().isoformat()
    with usage_change() as data:
        for n in names:
            rec = data.setdefault(n, {"shown": 0, "applied": 0, "projects": {}})
            rec[field] = rec.get(field, 0) + 1
            rec["last_" + field] = today
            if project:
                p = rec.setdefault("projects", {})
                p[project] = p.get(project, 0) + (1 if field == "applied" else 0)


# --------------------------------------------------------------------------- lint


def lint(units: list[Unit] | None = None) -> list[str]:
    units = units or load_units()
    errors: list[str] = []
    names: dict[str, str] = {}
    for u in units:
        e = lambda msg: errors.append(f"{u.rel}: {msg}")  # noqa: E731
        if not u.has_frontmatter:
            e("нет шапки (frontmatter)")
            continue
        expected = u.path.parent.name if u.kind == "skill" else u.path.stem
        if u.name != expected:
            e(f"name '{u.name}' не совпадает с именем файла '{expected}'")
        if u.name in names:
            e(f"имя дублирует {names[u.name]}")
        names[u.name] = u.rel
        if not u.description:
            e("пустой description")
        if len(u.index_line) > DESC_MAX:
            e(f"строка для INDEX длиннее {DESC_MAX} символов ({len(u.index_line)}); укороти description или добавь index:")
        if u.kind in LIFECYCLE:
            if u.status not in STATUSES:
                e(f"status '{u.status}' не из {sorted(STATUSES)}")
            if not u.created or not _DATE_RE.fullmatch(u.created):
                e("created должен быть датой YYYY-MM-DD")
            if not u.seen_in and not u.revised:
                e("seen_in пуст — в каком проекте это появилось?")
            if not any(u.triggers.values()):
                e("нет ни одного триггера (triggers.keywords/commands/errors/paths)")
            if len(u.triggers["keywords"]) < 2:
                e("меньше двух keywords — триггеры почти никогда не найдут единицу")
            n = u.prose_lines()
            if n > PROSE_MAX:
                e(f"тело {n} строк прозы при норме {PROSE_MAX} — разрежь на несколько единиц")
            if not u.body.lstrip().startswith("# "):
                e("тело начинается не с заголовка '# '")
            for alternatives in REQUIRED_BLOCKS[u.kind]:
                if not any(a in u.body for a in alternatives):
                    e(f"в теле нет блока «{alternatives[0]}»")
            if u.kind == "improvement":
                if u.ikind not in IMPROVEMENT_KINDS:
                    e(f"kind '{u.ikind}' не из {sorted(IMPROVEMENT_KINDS)} — что улучшает: решение, модуль или код")
                if u.benefit is None or not (1 <= u.benefit <= 5):
                    e("benefit — оценка выгоды агентом, от 1 до 5")
                if u.rating is not None and not (1 <= u.rating <= 5):
                    e("rating — оценка владельца от 1 до 5 (пусто — ещё не оценивал)")
                if u.revised and not _DATE_RE.fullmatch(u.revised):
                    e("revised — дата переформулировки YYYY-MM-DD")
            for pat in u.triggers["commands"] + u.triggers["errors"]:
                try:
                    re.compile(pat)
                except re.error as ex:
                    e(f"регулярка '{pat}' не компилируется: {ex}")
        elif u.kind == "stack":
            if len(u.triggers["keywords"]) < 2:
                e("у заметки по стеку меньше двух keywords")
    return errors


# --------------------------------------------------------------------------- index


def build_index(units: list[Unit] | None = None) -> str:
    units = units or load_units()
    lines = [
        "# INDEX — оглавление базы знаний",
        "",
        "Файл генерируется: `python3 tools/knowledge.py index`. Руками не править — правь шапку единицы.",
        "Формат: `- [путь] — описание (стек; from проекты)`. Статус кандидата помечен `[candidate]`.",
        "Улучшение: `(что улучшает; стек; агент — оценка выгоды, владелец — его оценка; from проекты)`.",
        "",
    ]
    for kind, title in (("skill", "## Скиллы"), ("stack", "## Стеки"), ("improvement", "## Улучшения"), ("lesson", "## Уроки")):
        group = [u for u in units if u.kind == kind and u.status != "archived"]
        if not group:
            continue
        lines.append(title)
        lines.append("")
        for u in sorted(group, key=lambda x: x.name):
            tag = " [candidate]" if u.status == "candidate" else ""
            src = f"; from {', '.join(u.seen_in)}" if u.seen_in else ""
            what = f"{u.ikind}; " if u.kind == "improvement" else ""
            score = f"; агент {_fmt_num(u.benefit)}, владелец {_fmt_num(u.rating)}" if u.kind == "improvement" else ""
            lines.append(f"- [{u.rel}]{tag} — {u.index_line} ({what}{', '.join(u.stack)}{score}{src})")
        lines.append("")
    archived = [u for u in units if u.status == "archived"]
    if archived:
        lines.append("## Архив (не импортируется, хуки не показывают)")
        lines.append("")
        for u in sorted(archived, key=lambda x: x.name):
            lines.append(f"- [{u.rel}] — {u.index_line}")
        lines.append("")
    return "\n".join(lines)


# --------------------------------------------------------------------------- match


def _kw_weight(kw: str) -> int:
    return 4 if (len(kw) >= 12 or re.search(r"[^\w\s]|\d", kw)) else 2


def _stack_ok(u: Unit, stack: list[str] | None) -> bool:
    return not stack or "any" in u.stack or bool(set(s.lower() for s in u.stack) & set(s.lower() for s in stack))


Query = namedtuple("Query", "prompt command files text")  # text — склейка в нижнем регистре, считается один раз на подбор


def _query(prompt: str = "", command: str = "", files: list[str] | None = None) -> Query:
    files = files or []
    return Query(prompt, command, files, " ".join([prompt, command, " ".join(files)]).lower())


def _trigger_score(u: Unit, q: Query, use_keywords: bool = True) -> tuple[int, list[str]]:
    """Сколько триггеров единицы совпало с запросом — и какие именно."""
    score, why = 0, []
    for kw in (u.triggers["keywords"] if use_keywords else []):
        if kw.lower() in q.text:
            score += _kw_weight(kw)
            why.append(f"kw:{kw}")
    if q.command:
        for pat in u.triggers["commands"]:
            if re.search(pat, q.command):
                score += 5
                why.append(f"cmd:{pat}")
    for pat in u.triggers["errors"]:
        if re.search(pat, q.prompt + " " + q.command, flags=re.I):
            score += 5
            why.append(f"err:{pat}")
    for f in q.files:
        for pat in u.triggers["paths"]:
            if fnmatch.fnmatch(f, pat) or fnmatch.fnmatch(Path(f).name, pat):
                score += 3
                why.append(f"path:{pat}")
                break
    return score, why


def match(prompt: str = "", command: str = "", files: list[str] | None = None, stack: list[str] | None = None,
          limit: int = 3, threshold: int = 3, exclude: set[str] | None = None, kinds=("lessons", "stacks"),
          use_keywords: bool = True) -> list[tuple[Unit, int, list[str]]]:
    exclude = exclude or set()
    usage = load_usage()
    q = _query(prompt, command, files)
    scored = []
    for u in load_units(kinds):
        if u.status == "archived" or u.name in exclude or not _stack_ok(u, stack):
            continue
        score, why = _trigger_score(u, q, use_keywords)
        if score >= threshold:
            applied = usage.get(u.name, {}).get("applied", 0)
            scored.append((score, applied, u, why))
    scored.sort(key=lambda t: (-t[0], -t[1], t[2].name))
    return [(u, s, why) for s, _, u, why in scored[:limit]]


def render_hint(u: Unit, full: bool = True, max_lines: int = 40) -> str:
    body = u.body.strip()
    if not full:
        body = "\n".join(body.splitlines()[:max_lines])
    return f"[база знаний · {u.name}] {u.description}\n{body}\n"


# --------------------------------------------------------------------------- improvements


def _live(rec: dict, revised: str = "") -> dict:
    """Ответы проектов, которые ещё в силе: после переформулировки единицы (revised) прежние ответы не считаются."""
    return {p: d for p, d in (rec.get("decisions") or {}).items() if not revised or str(d.get("date", "")) >= revised}


def _voted(rec: dict, answer: str, revised: str = "") -> list[str]:
    """Проекты, ответившие так; единственный источник счётчиков — история decisions."""
    return [p for p, d in _live(rec, revised).items() if d.get("answer") == answer]


def _rating(rec: dict, revised: str = "") -> float | None:
    """Средняя оценка владельца по проектам, где улучшение принято и ответ в силе."""
    accepted = _voted(rec, "accepted", revised)
    scores = [float(s) for p, s in (rec.get("scores") or {}).items() if p in accepted]
    return round(sum(scores) / len(scores), 1) if scores else None


def decided_in(rec: dict, project: str, revised: str = "") -> str | None:
    """Ответ проекта, пока он в силе: отложенное и «не применимо» со временем предлагаются снова."""
    d = _live(rec, revised).get(project) or {}
    answer = d.get("answer")
    if answer in RETRY_DAYS:
        age = _days_since(str(d.get("date", "")))
        if age is None or age >= RETRY_DAYS[answer]:
            return None
    return answer


def improvements(project: str = "", stack: list[str] | None = None, prompt: str = "", files: list[str] | None = None,
                 include_all: bool = False) -> list[dict]:
    """Улучшения под проект: по стеку, без решённых в нём; сперва совпавшие с задачей, затем по оценке владельца,
    балансу принято/отклонено и оценке агента."""
    usage = load_usage()
    q = _query(prompt, "", files)
    rows = []
    for u in load_units(("improvements",)):
        if u.status == "archived" or not _stack_ok(u, stack):
            continue
        rec = usage.get(u.name, {})
        decided = decided_in(rec, project, u.revised) if project else None
        if decided and not include_all:
            continue
        score, why = _trigger_score(u, q)
        rows.append({
            "unit": u, "score": score, "why": why, "decided": decided, "rating": _rating(rec, u.revised),
            "accepted": len(_voted(rec, "accepted", u.revised)), "rejected": len(_voted(rec, "rejected", u.revised)),
        })
    unrated = 2.5  # ещё не оценённое идёт после оценённого на 3 и выше, но раньше оценённого на 2 и ниже
    rows.sort(key=lambda r: (-r["score"], -(r["rating"] if r["rating"] is not None else unrated),
                             -(r["accepted"] - r["rejected"]), -(r["unit"].benefit or 0), r["unit"].name))
    return rows


def render_improvement(r: dict, full: bool = False) -> str:
    u = r["unit"]
    head = (
        f"[улучшение · {u.name}] {u.description}\n"
        f"  {u.ikind}; {', '.join(u.stack)}; владелец {_fmt_num(r['rating'])}, агент {_fmt_num(u.benefit)}; "
        f"принято {r['accepted']}, отклонено {r['rejected']}; from {', '.join(u.seen_in) or '—'}"
        + (f"; совпало: {', '.join(r['why'])}" if r["why"] else "")
        + (f"; в этом проекте: {r['decided']}" if r["decided"] else "")
    )
    return head + ("\n" + u.body.strip() + "\n" if full else "")


def _set_front(text: str, key: str, value: str) -> str:
    """Заменить строку `key: …` в шапке единицы вместе с блочным списком под ней; нет такой — вставить перед triggers:."""
    end = _front_end(text)
    if end < 0:
        raise SystemExit("у единицы нет шапки (frontmatter) — сначала приведи её к формату, см. lint")
    head, rest = text[:end], text[end:]
    line = f"{key}: {value}".rstrip()
    pat = rf"^{key}:[^\n]*(?:\n[ \t]*-[^\n]*)*"
    if re.search(pat, head, flags=re.M):
        head = re.sub(pat, lambda _: line, head, count=1, flags=re.M)
    elif re.search(r"^triggers:", head, flags=re.M):
        head = re.sub(r"^triggers:", lambda _: f"{line}\ntriggers:", head, count=1, flags=re.M)
    else:
        head += f"\n{line}"
    return head + rest


def _record_decision(data: dict, name: str, project: str, answer: str, score: float | None = None, reason: str = "") -> dict:
    """Ответ проекта в usage.json: последний ответ проекта, его причина и оценка; отказ снимает оценку."""
    rec = data.setdefault(name, {})
    decision = {"answer": answer, "date": dt.date.today().isoformat()}
    if reason:
        decision["reason"] = reason
    rec.setdefault("decisions", {})[project] = decision
    scores = rec.setdefault("scores", {})
    if score is not None:
        scores[project] = score
    elif answer != "accepted":
        scores.pop(project, None)  # оценка ставится сделанному; отказ её снимает
    return rec


def _sync_unit(u: Unit, rec: dict) -> Unit:
    """Шапка улучшения — производная от истории ответов: seen_in — принявшие проекты, status — зрелость по ним
    (архив не трогается), rating — средняя оценка владельца. Переписывает файл, возвращает перечитанную единицу."""
    accepted = _voted(rec, "accepted", u.revised)
    text = u.path.read_text(encoding="utf-8")
    text = _set_front(text, "seen_in", f"[{', '.join(accepted)}]")
    if u.status != "archived":
        text = _set_front(text, "status", _maturity(accepted))
    rating = _rating(rec, u.revised)
    text = _set_front(text, "rating", _fmt_num(rating) if rating is not None else "")
    u.path.write_text(text, encoding="utf-8")
    return Unit(u.path)


def vote(name: str, project: str, answer: str, score: float | None = None, reason: str = "", memory: str = "") -> str:
    """Ответ владельца на улучшение: история в usage.json, шапка единицы и INDEX.md — следом; memory — путь к
    simplify-memory.md проекта, туда дописывается строка ответа (один шаг вместо двух, решение владельца 21.10.2026)."""
    if score is not None and not (1 <= score <= 5):
        raise SystemExit("оценка владельца — от 1 до 5")
    if score is not None and answer != "accepted":
        raise SystemExit("оценка ставится только сделанному улучшению (--answer accepted)")
    if not project:
        raise SystemExit("--project обязателен: решения и зрелость считаются по проектам")
    u = find_unit(name)
    if not u or u.kind != "improvement":
        raise SystemExit(f"улучшения '{name}' нет (knowledge/improvements/{name}.md)")
    with usage_change() as data:
        rec = _record_decision(data, name, project, answer, score, reason)
    u = _sync_unit(u, rec)
    INDEX.write_text(build_index(), encoding="utf-8")
    if memory:
        with open(memory, "a", encoding="utf-8") as fh:
            fh.write(f"| {dt.date.today().isoformat()} | улучшение из базы {name}: {u.description} | {VOTE_RU[answer]} | {reason} |\n")
    return (f"{name}: {project} — {answer}" + (f", оценка {_fmt_num(score)}" if score is not None else "")
            + f"; принято в {len(_voted(rec, 'accepted', u.revised))} проект(ах), status: {u.status}, rating: {_fmt_num(u.rating)}")


# --------------------------------------------------------------------------- find

# Основы слов — те же, что у поиска на странице «Claude Start» (forms и queryWords в claude-start-texts.js планировщика):
# прочтений у слова несколько — как имя, как глагол, с беглой гласной; запрос берёт только надёжные. Меняешь там — меняй и здесь.
_NAME = re.compile("(?:иями|ями|ами|иям|иях|иев|ием|ией|ого|его|ому|ему|ыми|ими|ая|яя|ое|ее|ые|ие|ый|ий|ой|ей|ую|юю|ою|ею|ых|их|ым|"
                   "им|ом|ем|ам|ям|ах|ях|ов|ев|ия|ии|ию|ье|ья|ьи|ью|а|я|о|е|и|ы|у|ю|ь|й)$")
_VERB = re.compile("(?:(?:ова|ева|ыва|ива|[аяиеуы])?(?:ть|ет|ют|ем|ешь|ете|йте|вш[а-я]{2,3})|ит|ят|ат|ут|ишь|ите)$")
_PAST = re.compile("(?:ова|ева|ыва|ива|[аяиеуы])?(?:ла|ло|ли|л)$")
_DOING = re.compile("^(.{3,}?)(?:ени|ани|яни)(?:е|я|ю|ем|и|й)$")
_AS_IS = frozenset("видео аудио радио фото меню кино демо лого превью интервью ревью".split())
_DAY = frozenset("день дня дню днем дни дней дням днями днях".split())
_STOP = frozenset("в во и на по с со к ко у о об за из от до для а но не что как это при the a an of to in on for and or is".split())
_VOWEL = re.compile("[аеиоуыэюя]")
_LETTER = "a-zа-я0-9"


@functools.lru_cache(maxsize=None)
def forms(word: str) -> tuple[tuple[str, bool], ...]:
    """Основы слова: (основа, надёжная ли)."""
    out: list[tuple[str, bool]] = []

    def add(stem: str, sure: bool) -> None:
        if len(stem) >= 3 and _VOWEL.search(stem) and all(stem != known for known, _ in out):
            out.append((stem, sure))

    if word in _DAY:
        return (("ден", True),)
    if not re.search("[а-я]", word) or len(word) < 4 or word in _AS_IS:
        return ((word[:-1] if re.fullmatch("[a-z]{4,}[^s]s", word) else word, True),)
    w = word[:-2] if len(word) > 5 and re.search("(?:ть|ет|ют|ут|ит|ят|ат|л|ла|ло|ли|м|шь|я)с[яь]$", word) else word
    cut = _NAME.sub("", w, count=1)
    name = cut if len(cut) >= 3 and _VOWEL.search(cut) else w
    add(name, True)
    if re.search("[бвгджзклмнпрстфхцчшщ][ое][кцнл]$", name):
        add(name[:-2] + name[-1], True)  # «кнопок» → «кнопк»
    doing = _DOING.match(w)
    if doing:
        add(doing[1], len(doing[1]) > 4)  # «сохранение» → «сохран»
    if _VERB.search(w):
        v = _VERB.sub("", w, count=1)
        add(v, len(v) > 3)
    if _PAST.search(w):
        v = _PAST.sub("", w, count=1)
        add(v, len(v) > 4)
    return tuple(out)


def _lower(s: str) -> str:
    return s.lower().replace("ё", "е")


def query_words(query: str, loose: bool = False) -> list[list[tuple[str, bool]]]:
    """Запрос → слова, каждое — варианты (основа, только целиком). Короткое («ТЗ», «код») ищется целиком, длинное — и как
    начало слова; loose — всё как начало. Предлоги выкидываем, если кроме них есть что искать."""
    every = list(dict.fromkeys(re.findall(f"[{_LETTER}]+", _lower(query))))[:10]
    main = [w for w in every if w not in _STOP]
    return [[(f, not (loose or len(f) > 3)) for f, sure in forms(w) if sure] for w in main or every]


def _hits(token: str, word: list[tuple[str, bool]]) -> bool:
    """Слово текста — это слово запроса?"""
    return any(g == f if whole else g.startswith(f) for g, _ in forms(token) for f, whole in word)


def _marks(low: str, word: list[tuple[str, bool]]) -> list[tuple[int, int]]:
    """Где в тексте (нижний регистр) стоит слово запроса. Основа отличается от самого слова только концом, поэтому сперва
    отбираем по началу, а основы считаем у отобранных — иначе на всю базу уходят секунды."""
    if not word:
        return []
    starts = "|".join("д" if "ден".startswith(f) else re.escape(f[:-1]) for f, _ in word)  # «дня» — тоже «ден»
    return [m.span() for m in re.finditer(f"(?<![{_LETTER}])(?:{starts})[{_LETTER}]*", low) if _hits(m[0], word)]


def _closeness(low: str, words: list) -> int:
    """Насколько тесно стоят слова запроса: 8 — подряд и в том же порядке, дальше — меньше, 0 — порознь; предлоги не в счёт."""
    at = [(i, k) for i, token in enumerate(t for t in re.findall(f"[{_LETTER}]+", low) if t not in _STOP)
          for k in [next((k for k, w in enumerate(words) if _hits(token, w)), -1)] if k >= 0]
    best, straight = 999, False
    for i in range(len(at)):
        for j in range(i, len(at)):
            order = [k for _, k in at[i:j + 1]]
            if len(set(order)) == len(words):
                span, line = at[j][0] - at[i][0] + 1, order == sorted(set(order))
                if span < best or (span == best and line):
                    best, straight = span, line
                break
    loose = best - len(words)
    return 0 if len(words) < 2 else (8 if straight else 6) if loose == 0 else 5 if loose == 1 else 3 if loose < 4 else 1 if loose < 7 else 0


Text = namedtuple("Text", "group whose kind title body where skip arch changed near")  # skip — строк до body в файле
_GROUPS = ("Общее", "Проекты", "Память")
_KIND_RU = {"lessons": "урок", "improvements": "улучшение", "stacks": "заметка по стеку", "skills": "навык", "docs": "исследование",
            "lesson": "урок", "decision": "решение", "memory": "память"}  # остальное — протокол
_LONG = ("протокол", "навык", "исследование")  # в длинном тексте найдутся любые слова: там они нужны в одном куске
_PIECE = re.compile(r"\n(?=\s*(?:\n|[-*+] |\d+[.)] |#{1,4} |\|))")  # абзац, пункт списка, заголовок, строка таблицы


def _tilde(path: Path) -> str:
    home = str(Path.home()) + "/"
    return "~/" + str(path)[len(home):] if str(path).startswith(home) else str(path)


def project_copies() -> list[dict]:
    """Копии знаний проектов и памяти, которые кладёт обмен. Не читается — проекта просто нет."""
    out = []
    for f in sorted((EXCHANGE / "projects").glob("*.json")):
        try:
            rec = json.loads(f.read_text(encoding="utf-8"))
            out.append({**rec, "texts": [t for t in rec["texts"] if isinstance(t, dict) and t.get("id")]})
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return out


def _project_name(rec: dict) -> str:
    """Имя проекта; без имени — папка, без папки — номер."""
    return str(rec.get("name") or os.path.basename(str(rec.get("dir") or "")) or rec.get("pid") or "без имени")


def library() -> list[Text]:
    """Всё, где ищем: тексты общей базы и копии знаний проектов."""
    out = []
    for f in sorted([*ROOT.glob("*.md"), *KB.rglob("*.md"), *(ROOT / "docs").rglob("*.md")]):
        if f == INDEX:
            continue
        text = f.read_text(encoding="utf-8", errors="replace")
        meta, body = parse_frontmatter(text)
        part = f.relative_to(KB).parts[0] if KB in f.parents else "docs" if ROOT / "docs" in f.parents else ""
        heading = re.search(r"^# (.+)$", body, flags=re.M)
        about = f"{meta.get('description') or ''}\n\n"
        out.append(Text(0, "", _KIND_RU.get(part, "протокол"), heading[1].strip() if heading else f.stem, about + body, _tilde(f),
                        text[:len(text) - len(body)].count("\n") - 2, meta.get("status") == "archived", str(meta.get("created") or ""), False))
    here = Path.cwd()
    for rec in project_copies():
        home = Path.home() / str(rec.get("dir") or "-")
        near = here == home or home in here.parents
        for t in rec["texts"]:
            kind = _KIND_RU.get(str(t.get("kind")), "протокол")
            out.append(Text(2 if kind == "память" else 1, f"{'этот проект, ' if near else ''}«{_project_name(rec)}»: ", kind,
                            str(t.get("title") or t.get("path") or ""), str(t.get("text") or ""), str(t["id"]), 0, bool(t.get("arch")),
                            str(t.get("changed") or ""), near))
    return out


def _place(t: Text, query: str, words: list, need: int) -> tuple[float, int, str] | None:
    """Лучшее место текста: (насколько подходит, строка, кусок вокруг найденного); слов запроса меньше need — None.
    Счёт — как у поиска на странице: слово в слово и рядом важнее, чем порознь; из равных ближе короткий кусок."""
    n, title, low = len(words), _lower(t.title), _lower(t.body)
    named = {k for k, w in enumerate(words) if _marks(title, w)}
    marks = sorted((*span, k) for k, w in enumerate(words) for span in _marks(low, w))
    if len(named | {k for *_, k in marks}) < need:
        return None
    edges = [0, *(m.start() + 1 for m in _PIECE.finditer(t.body)), len(t.body)]
    pieces: dict[int, list[tuple[int, int, int]]] = {}
    for mark in marks:
        pieces.setdefault(bisect.bisect_right(edges, mark[0], hi=len(edges) - 1) - 1, []).append(mark)
    best = None
    for i, found in pieces.items():
        a, b, own = edges[i], edges[i + 1], {k for *_, k in found}
        if low[a:b].strip("# \n") == title or (t.kind in _LONG and len(own | named) < need):
            continue  # заголовок и так напечатан
        score = 4 * len(own) / n + (12 if len(own) == n else 7 if len(own | named) == n else 0) + (2 if b - a < 200 else 1 if b - a < 400 else 0)
        score += (_closeness(low[a:b], words) if len(own) == n else 0) + (12 if len(query) > 4 and _lower(query) in low[a:b] else 0)
        if best is None or score > best[0]:
            best = (score, a, b, found[0][0])
    if best is None and len(named) < need:
        return None
    score, a, b, first = best or (0, 0, edges[1], 0)
    start = max(a, min(first - 60, b - 260))
    piece = " ".join(re.sub(r"[*`#|]+", " ", t.body[start:min(b, start + 260)]).split())
    score += 12 if len(named) == n and (n == 1 or _closeness(title, words) > 4) else len(named)
    score *= 0.6 if t.kind in _LONG else 1  # знание — раньше протокола: протоколы агент читает и без поиска
    return score, t.skip + t.body.count("\n", 0, first or a) + 1, ("…" if start > a else "") + piece + ("…" if b > start + 260 else "")


def find(query: str, limit: int = 5) -> str:
    """Поиск по общей базе, всем проектам и памяти — без сети. Сперва тексты, где есть все слова; нет таких — слова как
    начало других; нет и так — где есть хотя бы половина. Всё нашлось только в проекте — рядом похожее из общего: урок,
    который собираются отправить в базу, всегда находит сам себя и закрыл бы собой повтор."""
    if not query_words(query):
        return "Нечего искать: назови два-три слова по теме."
    texts = library()

    def look(words: list, part: int, among: list[Text]) -> list:
        rows = [(t, *place) for t in among for place in (_place(t, query, words, -(-len(words) // part)),) if place]
        rows.sort(key=lambda r: r[0].changed, reverse=True)
        rows.sort(key=lambda r: (r[0].arch, not r[0].near, -r[1]))
        return rows

    for loose, part, how in ((False, 1, ""), (True, 1, ""), (False, 2, " Все слова вместе нигде не стоят — вот где есть часть.")):
        words = query_words(query, loose)
        found = look(words, part, texts)
        if found:
            break
    else:
        return f"«{query}»: ничего нет ни в общей базе, ни в проектах, ни в памяти. Попробуй одно слово или другое название."
    groups = [(name, [r for r in found if r[0].group == g]) for g, name in enumerate(_GROUPS)]
    out = [f"«{query}»: " + ", ".join(f"{name.lower()} — {len(rows)}" for name, rows in groups) + "." + how]
    if not groups[0][1] and part == 1 and len(words) > 2:
        groups[0] = ("Общее — всех слов сразу нет, похожее", look(words, 2, [t for t in texts if t.group == 0])[:3])
    for name, rows in groups:
        out += ["", name] if rows else []
        for t, _, line, piece in rows[:limit]:
            out.append(f"- {t.whose}{t.title} ({t.kind}{', в архиве' if t.arch else ''})")
            out += [f"  {piece}"] if piece and _lower(piece) != _lower(t.title) else []
            out.append(f"  {t.where}:{line}" if t.group == 0 else f"  целиком: python3 {_tilde(ROOT)}/tools/knowledge.py show '{t.where}'")
        if len(rows) > limit:
            out.append(f"  …и ещё {len(rows) - limit}: добавь --limit {len(rows)}")
    return "\n".join(out)


def show(name: str) -> str | None:
    """Единица базы по имени или текст проекта по id из find."""
    u = find_unit(name)
    if u:
        return u.path.read_text(encoding="utf-8")
    for rec in project_copies():
        for t in rec["texts"]:
            if t["id"] == name:
                return f"Проект «{_project_name(rec)}», {t.get('path')}: {t.get('title')}\n\n{t.get('text')}"
    return None


def titles() -> str:
    """Заголовки всех уроков проектов одним списком: по ним уборка находит то, что повторилось в двух и больше проектах."""
    out, total, own = [], 0, 0
    for rec in sorted(project_copies(), key=_project_name):
        files: dict[str, list[str]] = {}
        for t in rec["texts"]:
            if t.get("kind") != "lesson" or t.get("arch"):
                continue
            total += 1
            sent = bool(re.search(r"В базе:\W*(?:candidate|mature)", str(t.get("text") or "")))
            own += sent
            where, _, number = str(t["id"]).partition("#")
            files.setdefault(where, []).append(f"- {'#' + number + ' ' if number else ''}{t.get('title')}{' · в базе' if sent else ''}")
        for where, rows in files.items():
            out += ["", f"## {_project_name(rec)} — {where}", *rows]
    if not total:
        return "Уроков проектов на этом компьютере нет: их приносит обмен с планировщиком (sync.py status)."
    head = f"Уроки проектов: {total}, из них уже в базе {own}. Прочитать один: knowledge.py show '<файл>#<номер>'."
    return "\n".join([head, *out])


# --------------------------------------------------------------------------- news


def _skill_print(folder: Path) -> str:
    """Отпечаток навыка: по нему видно, что в базе он поменялся."""
    crc = 0
    for f in sorted(f for f in folder.rglob("*") if f.is_file() and not f.name.startswith(".")):
        crc = zlib.crc32(f.relative_to(folder).as_posix().encode() + b"\0" + f.read_bytes(), crc)
    return f"{crc:08x}"


def _project_config(root: Path) -> dict:
    try:
        cfg = json.loads((root / ".claude" / "knowledge.json").read_text(encoding="utf-8"))
        return cfg if isinstance(cfg, dict) else {}
    except (OSError, ValueError):
        return {}


NEWS_SHOWN = 10  # уроки и улучшения приходят сами: в сверке — последние, остальные числом


def news(root: Path) -> str:
    """Сверка проекта с базой раз в день: новое с прошлого раза под его стек, отставшие копии навыков, пора ли убираться.
    Отметка — .claude/last-sync.json проекта, той же формы, что у прежних проектных навыков сверки."""
    memo, today = root / ".claude" / "last-sync.json", dt.date.today().isoformat()
    try:
        last = json.loads(memo.read_text(encoding="utf-8"))
        last = last if isinstance(last, dict) else {}
    except (OSError, ValueError):
        last = {}
    if last.get("date") == today:
        return "Сверка с базой сегодня уже была."
    units, stack = load_units(), _as_list(_project_config(root).get("stack"))
    known = set(re.findall(r"^- \[([^\]]+)\]", str(last.get("index_snapshot") or ""), flags=re.M))
    out = []
    if known:
        fresh = [u for u in units if u.rel not in known and u.status != "archived" and _stack_ok(u, stack)]
        out.append(f"Сверка с базой, прошлая — {last.get('date')}. " + (f"Новое под проект — {len(fresh)}." if fresh else "Нового под проект нет."))
        heads = {"skill": "Навыки", "stack": "Заметки по стеку — проверь, нужен ли такой факт в CLAUDE.md или правилах проекта",
                 "improvement": "Улучшения — предложит skill improve-sweep по слову владельца", "lesson": "Уроки — придут подсказками сами"}
        for kind, head in heads.items():
            rows = sorted((u for u in fresh if u.kind == kind), key=lambda u: u.created, reverse=True)
            shown = rows[:NEWS_SHOWN] if kind in LIFECYCLE else rows
            out += [f"{head}{f'; последние {len(shown)} из {len(rows)}' if len(shown) < len(rows) else ''}:"] if rows else []
            for u in shown:
                way = "" if kind != "skill" else " — общий, уже работает" if u.scope == "global" else " — можно скопировать в .claude/skills"
                out.append(f"- {u.name}: {u.index_line}{way}")
    else:
        out.append("Первая сверка проекта с базой: запомнил, что в ней сейчас, — новое покажу в следующий раз.")
    if not stack:
        out.append('Стек проекта не записан, поэтому и новое, и подсказки приходят без разбора. Впиши его сам в .claude/knowledge.json: "stack": ["python", …] — значения в knowledge/FORMAT.md базы.')
    prints = {u.name: _skill_print(u.path.parent) for u in units if u.kind == "skill" and u.scope != "global"}
    seen = last.get("skills") if isinstance(last.get("skills"), dict) else {}
    behind = []
    for name, mark in prints.items():
        copy, base = root / ".claude" / "skills" / name, KB / "skills" / name
        if not copy.is_dir() or copy.is_symlink() or seen.get(name) == mark:
            continue
        differ = [f.relative_to(base).as_posix() for f in sorted(base.rglob("*")) if f.is_file() and not f.name.startswith(".")
                  and not ((copy / f.relative_to(base)).is_file() and (copy / f.relative_to(base)).read_bytes() == f.read_bytes())]
        if differ:
            behind.append(f"- {name}: {', '.join(differ)}")
    if behind:
        out += ["Копии навыков в проекте не такие, как в базе:", *behind]
    since = _days_since(str((load_usage().get("_gc") or {}).get("last") or ""))
    if since is None or since > 30:
        out.append("Базу давно не убирали" + (f" ({since} дн.)" if since is not None else "") + " — предложи владельцу skill knowledge-gc.")
    if memo.parent.is_dir():
        text = INDEX.read_text(encoding="utf-8") if INDEX.exists() else build_index(units)
        memo.write_text(json.dumps({"date": today, "index_snapshot": text, "skills": prints}, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return "\n".join(out)


# --------------------------------------------------------------------------- gc


def gc_report() -> str:
    units = load_units()
    lessons = [u for u in units if u.kind == "lesson"]
    usage = load_usage()
    out: list[str] = ["# Отчёт knowledge-gc", f"Дата: {dt.date.today().isoformat()}", ""]

    errs = lint(units)
    out.append(f"## Формат: {'ок' if not errs else f'{len(errs)} замечаний'}")
    out += [f"- {e}" for e in errs]
    out.append("")

    promote = [u for u in units if u.kind in LIFECYCLE and u.status == "candidate" and _maturity(u.seen_in) == "mature"]
    out.append("## Кандидаты, замеченные в двух и более проектах → status: mature")
    out += [f"- {u.name} (seen_in: {', '.join(u.seen_in)})" for u in promote] or ["- нет"]
    out.append("")

    stale, silent = [], []
    for u in lessons:
        if u.status == "archived":
            continue
        age = u.age_days()
        rec = usage.get(u.name, {})
        if age is not None and age >= 90:
            if rec.get("shown", 0) >= 5 and rec.get("applied", 0) == 0:
                stale.append(f"- {u.name}: показан {rec.get('shown')} раз, применён 0 — триггер шумит или урок бесполезен")
            if rec.get("shown", 0) == 0 and rec.get("applied", 0) == 0:
                silent.append(f"- {u.name}: {age} дней, ни одного показа — триггеры не срабатывают, пересмотри keywords/commands")
    out.append("## Показывается, но не применяется (кандидаты в архив или на переформулировку)")
    out += stale or ["- нет"]
    out.append("")
    out.append("## Ни разу не показан за 90+ дней (триггеры мёртвые)")
    out += silent or ["- нет"]
    out.append("")

    dups = []
    for i, a in enumerate(lessons):
        ka = set(k.lower() for k in a.triggers["keywords"])
        for b in lessons[i + 1 :]:
            kb = set(k.lower() for k in b.triggers["keywords"])
            if not ka or not kb:
                continue
            inter = ka & kb
            j = len(inter) / len(ka | kb)
            if len(inter) >= 3 or j >= 0.4:
                dups.append(f"- {a.name} ↔ {b.name}: общие ключи {sorted(inter)} — слить или развести триггеры")
    out.append("## Похожие единицы (пересечение триггеров)")
    out += dups or ["- нет"]
    out.append("")

    big = [f"- {u.name}: {u.prose_lines()} строк" for u in lessons if u.prose_lines() > PROSE_MAX]
    out.append("## Слишком длинные (разрезать)")
    out += big or ["- нет"]
    out.append("")

    rows = []
    for u in units:
        if u.kind != "improvement" or u.status == "archived":
            continue
        rec = usage.get(u.name, {})
        acc, rej = len(_voted(rec, "accepted", u.revised)), len(_voted(rec, "rejected", u.revised))
        rating = _rating(rec, u.revised)
        if rej >= 2 and acc == 0:
            rows.append(f"- {u.name}: отклонено в {rej} проектах, не принято нигде — в архив или переформулировать")
        if rating is not None and rating <= 2:
            rows.append(f"- {u.name}: оценка владельца {_fmt_num(rating)} — переформулировать или в архив")
        if len(_live(rec, u.revised)) >= 3 and acc == 0 and rej == 0:
            rows.append(f"- {u.name}: {len(_live(rec, u.revised))} раз отложено или не применимо, не принято нигде — сузь триггеры или в архив")
    out.append("## Улучшения: продвинуть или убрать")
    out += rows or ["- нет"]
    out.append("")

    local = sum(1 for rec in project_copies() for t in rec["texts"] if t.get("kind") == "lesson" and not t.get("arch"))
    out.append("## Уроки проектов: что повторилось в двух и больше")
    out.append(f"- {local} в проектах: прочитай заголовки одним списком — knowledge.py titles" if local else "- на этом компьютере их нет")
    out.append("")
    out.append(stats_text(units, usage))
    return "\n".join(out)


def stats_text(units: list[Unit] | None = None, usage: dict | None = None) -> str:
    units = units or load_units()
    usage = usage if usage is not None else load_usage()
    lessons = [u for u in units if u.kind == "lesson"]
    by_status: dict[str, int] = {}
    for u in lessons:
        by_status[u.status or "?"] = by_status.get(u.status or "?", 0) + 1
    shown = sum(r.get("shown", 0) for r in usage.values())
    applied = sum(r.get("applied", 0) for r in usage.values())
    top = sorted(usage.items(), key=lambda kv: -kv[1].get("applied", 0))[:5]
    lines = [
        "## Сводка",
        f"- уроков: {len(lessons)} ({', '.join(f'{k}: {v}' for k, v in sorted(by_status.items()))}); стеков: {sum(u.kind == 'stack' for u in units)}; скиллов: {sum(u.kind == 'skill' for u in units)}",
        f"- показов хуками всего: {shown}; применений: {applied}",
    ]
    imps = [u for u in units if u.kind == "improvement"]
    if imps:
        acc = sum(len(_voted(usage.get(u.name, {}), "accepted", u.revised)) for u in imps)
        rej = sum(len(_voted(usage.get(u.name, {}), "rejected", u.revised)) for u in imps)
        rated = [r for r in (_rating(usage.get(u.name, {}), u.revised) for u in imps) if r is not None]
        lines.append(
            f"- улучшений: {len(imps)} ({sum(u.status == 'mature' for u in imps)} зрелых); голосов: принято {acc}, отклонено {rej}"
            + (f"; средняя оценка владельца {sum(rated) / len(rated):.1f}" if rated else "")
        )
    if top and top[0][1].get("applied", 0):
        lines.append("- чаще всего применялись: " + ", ".join(f"{n} ({r.get('applied', 0)})" for n, r in top if r.get("applied", 0)))
    return "\n".join(lines)


# --------------------------------------------------------------------------- new


TEMPLATE = """---
name: {name}
description: {description}
stack: [{stack}]
status: {status}
created: {today}
seen_in: [{seen_in}]
triggers:
  keywords: [{keywords}]
  commands: []
  errors: []
  paths: []
---
# {title}

Контекст: <одна-две строки: где и при чём это всплыло, без имён проекта и путей>

Урок:
- <что делать в следующий раз — действие, а не рассуждение>
- <признак, по которому ситуацию узнать заранее>
"""


IMPROVEMENT_TEMPLATE = """---
name: {name}
description: {description}
kind: {kind}
stack: [{stack}]
status: {status}
created: {today}
seen_in: [{seen_in}]
benefit: {benefit}
rating:
triggers:
  keywords: [{keywords}]
  commands: []
  errors: []
  paths: []
---
# {title}

Когда: <признак, по которому улучшение применимо, — одна-две строки, без имён проекта и путей>

Предложение: <вопрос владельцу его словами: что изменить, что он получит, цена — «… Делаем?»>

Выгода: <что получит владелец или пользователь>. Цена: <~строк / файлов / минут>.
"""


def new_unit(name: str, description: str, stack: list[str], seen_in: list[str], keywords: list[str], title: str | None,
             improvement: bool = False, kind: str = "", benefit: int = 0) -> Path:
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", name):
        raise SystemExit("имя единицы — латиница, цифры и дефис (kebab-case)")
    fields = dict(
        name=name, description=description, stack=", ".join(stack or ["any"]), today=dt.date.today().isoformat(),
        seen_in=", ".join(seen_in), status=_maturity(seen_in), keywords=", ".join(keywords), title=title or description,
    )
    if improvement:
        if kind not in IMPROVEMENT_KINDS:
            raise SystemExit(f"--kind — один из: {', '.join(sorted(IMPROVEMENT_KINDS))} (решение, модуль, код)")
        if not 1 <= benefit <= 5:
            raise SystemExit("--benefit — оценка выгоды агентом, от 1 до 5")
        path = KB / "improvements" / f"{name}.md"
        text = IMPROVEMENT_TEMPLATE.format(kind=kind, benefit=benefit, **fields)
    else:
        path = KB / "lessons" / f"{name}.md"
        text = TEMPLATE.format(**fields)
    if path.exists():
        raise SystemExit(f"{path} уже существует — дописывай в него, а не создавай дубль")
    path.parent.mkdir(exist_ok=True)
    path.write_text(text, encoding="utf-8")
    if improvement and seen_in:  # проект-источник уже принял улучшение — это его первый голос
        with usage_change() as data:
            for proj in seen_in:
                _record_decision(data, name, proj, "accepted")
    return path


# --------------------------------------------------------------------------- cli


def _csv(s: str) -> list[str]:
    return [x.strip() for x in s.split(",") if x.strip()]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("lint")
    p = sub.add_parser("index")
    p.add_argument("--check", action="store_true", help="не писать, а сравнить с текущим INDEX.md")
    p = sub.add_parser("match")
    p.add_argument("--prompt", default="")
    p.add_argument("--command", default="")
    p.add_argument("--files", default="")
    p.add_argument("--stack", default="")
    p.add_argument("--limit", type=int, default=3)
    p.add_argument("--threshold", type=int, default=3)
    p.add_argument("--exclude", default="")
    p.add_argument("--format", choices=("text", "json", "names"), default="text")
    p.add_argument("--brief", action="store_true", help="тело не длиннее 12 строк")
    p.add_argument("--no-keywords", action="store_true", help="только шаблоны команд/ошибок (режим хука команд)")
    p = sub.add_parser("hit")
    p.add_argument("name")
    p.add_argument("--project", default="")
    p = sub.add_parser("new")
    p.add_argument("name")
    p.add_argument("--description", required=True)
    p.add_argument("--stack", default="any")
    p.add_argument("--seen-in", default="")
    p.add_argument("--keywords", default="")
    p.add_argument("--title", default="")
    p.add_argument("--improvement", action="store_true", help="улучшение (knowledge/improvements/), а не урок")
    p.add_argument("--kind", default="", help="улучшение: solution | module | code")
    p.add_argument("--benefit", type=int, default=0, help="улучшение: оценка выгоды агентом 1–5")
    p = sub.add_parser("improvements")
    p.add_argument("--project", default="", help="без решённых в этом проекте (отложенное — снова через 30 дней, «не применимо» — через полгода)")
    p.add_argument("--stack", default="")
    p.add_argument("--prompt", default="", help="цель задачи — совпавшие по триггерам идут первыми")
    p.add_argument("--files", default="", help="изменённые файлы через запятую")
    p.add_argument("--all", action="store_true", help="показать и решённые в проекте, с их ответом")
    p.add_argument("--full", action="store_true", help="с телом единицы (блоки «Когда», «Предложение», «Выгода»)")
    p = sub.add_parser("vote")
    p.add_argument("name")
    p.add_argument("--project", required=True)
    p.add_argument("--answer", required=True, choices=VOTES)
    p.add_argument("--score", type=float, default=None, help="оценка владельца 1–5 после того, как он увидел результат")
    p.add_argument("--reason", default="", help="причина, если владелец назвал: в историю и в память проекта")
    p.add_argument("--memory", default="", help="путь к .claude/simplify-memory.md проекта — строка ответа допишется сама")
    p = sub.add_parser("find")
    p.add_argument("query", nargs="+", help="два-три слова по теме")
    p.add_argument("--limit", type=int, default=5, help="сколько показать в каждом разделе: общее, проекты, память")
    p = sub.add_parser("news")
    p.add_argument("--project-dir", default=".", help="папка проекта; по умолчанию текущая")
    p = sub.add_parser("gc")
    p.add_argument("--done", action="store_true", help="уборка закончена: записать дату, чтобы о следующей напомнить через месяц")
    sub.add_parser("titles")
    sub.add_parser("stats")
    p = sub.add_parser("show")
    p.add_argument("name")
    a = ap.parse_args(argv)

    if a.cmd == "lint":
        errs = lint()
        for e in errs:
            print(e)
        print(f"{'ОК' if not errs else 'ОШИБКИ'}: {len(load_units())} единиц, {len(errs)} замечаний")
        return 1 if errs else 0
    if a.cmd == "index":
        text = build_index()
        if a.check:
            same = INDEX.exists() and INDEX.read_text(encoding="utf-8") == text
            print("INDEX.md актуален" if same else "INDEX.md устарел — запусти index")
            return 0 if same else 1
        INDEX.write_text(text, encoding="utf-8")
        print(f"INDEX.md пересобран: {text.count(chr(10))} строк")
        return 0
    if a.cmd == "match":
        res = match(
            prompt=a.prompt, command=a.command, files=_csv(a.files), stack=_csv(a.stack), limit=a.limit,
            threshold=a.threshold, exclude=set(_csv(a.exclude)), use_keywords=not a.no_keywords,
        )
        if a.format == "json":
            print(json.dumps([{"name": u.name, "score": s, "why": w, "path": u.rel} for u, s, w in res], ensure_ascii=False))
        elif a.format == "names":
            print("\n".join(u.name for u, _, _ in res))
        else:
            for u, s, w in res:
                print(render_hint(u, full=not a.brief, max_lines=12))
        return 0
    if a.cmd == "hit":
        if not find_unit(a.name):
            print(f"единицы '{a.name}' нет", file=sys.stderr)
            return 1
        record_usage([a.name], "applied", a.project or None)
        print(f"{a.name}: применение записано")
        return 0
    if a.cmd == "new":
        if (a.kind or a.benefit) and not a.improvement:
            raise SystemExit("--kind и --benefit — только вместе с --improvement")
        path = new_unit(
            a.name, a.description, _csv(a.stack), _csv(a.seen_in), _csv(a.keywords), a.title or None,
            improvement=a.improvement, kind=a.kind, benefit=a.benefit,
        )
        print(f"создан {path.relative_to(ROOT)} — заполни тело и триггеры, потом lint + index")
        return 0
    if a.cmd == "improvements":
        rows = improvements(project=a.project, stack=_csv(a.stack), prompt=a.prompt, files=_csv(a.files), include_all=a.all)
        if not rows:
            print("в базе нет улучшений под этот проект" + (" (решённые скрыты: --all)" if a.project else ""))
        for r in rows:
            print(render_improvement(r, full=a.full))
        return 0
    if a.cmd == "vote":
        print(vote(a.name, a.project, a.answer, a.score, a.reason, a.memory))
        return 0
    if a.cmd == "find":
        print(find(" ".join(a.query), max(1, a.limit)))
        return 0
    if a.cmd == "news":
        print(news(Path(a.project_dir).resolve()))
        return 0
    if a.cmd == "titles":
        print(titles())
        return 0
    if a.cmd == "gc":
        if a.done:
            with usage_change() as data:
                data["_gc"] = {"last": dt.date.today().isoformat()}
            print("уборка отмечена, напоминание — через месяц")
            return 0
        print(gc_report())
        return 0
    if a.cmd == "stats":
        print(stats_text())
        return 0
    if a.cmd == "show":
        text = show(a.name)
        if text is None:
            print(f"'{a.name}' нет ни в базе, ни в проектах", file=sys.stderr)
            return 1
        print(text)
        return 0
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (BrokenUsage, TimeoutError) as err:
        sys.exit(str(err))
