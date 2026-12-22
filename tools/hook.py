#!/usr/bin/env python3
"""Глобальные хуки Claude Code для базы знаний. Вызов: hook.py <event>, JSON хука на stdin.

  prompt         UserPromptSubmit — подмешать подходящие уроки; записать поправку владельца;
                 уровень задачи назван в промте — записать; не назван, а промт похож на задачу — записать
                 «простая» по умолчанию и напомнить перепроверить (не простая — предложить кнопками)
  tool           PreToolUse (все инструменты) — нейронка слабее минимального уровня проекта стоит и ждёт кнопку
                 владельца: до неё проходит только сам вопрос; Bash — ещё и уроки по шаблону команды
  command        PreToolUse(Bash) — только уроки по шаблону команды (старая подписка, до повторного install.sh)
  ask            PostToolUse(AskUserQuestion) — записать уровень задачи, выбранный кнопками, и ответ на вопрос
                 «Нейронка» (продолжить на слабой нейронке или нет)
  session-start  SessionStart — размер CLAUDE.md, неразобранные поправки, кандидаты в LESSONS.md, уровень задачи,
                 улучшения из базы, не решённые в проекте; запомнить нейронку сессии
  stop           Stop — напомнить про retro, если правок много, а ретро не было (не в простой и средней задаче)

Уровень задачи (простая / средняя / сложная) лежит в ~/.claude/task-tier/<session_id>.json — правило владельца
(11.10.2026): глубину ревью, упрощения и уроков выбирает он, словом в промте или кнопками до начала работы.
Уточнение 12.10.2026: уровень не назван — по умолчанию простая; агент перепроверяет и, если задача не простая,
предлагает выбор кнопками, а не назначает уровень сам.

Минимальный уровень нейронки проекта — поле min_model в .claude/knowledge.json (правило владельца, 25.11.2026):
задачу начинает нейронка слабее — она стоит и ждёт, пока владелец не нажмёт «Продолжить» в чате. Подтверждение
лежит в ~/.claude/model-gate/<session_id>.json и действует на всю сессию этой нейронки: вопрос задаётся один раз
(владелец, 01.12.2026 — новые задачи и отчёты помощников переспрашивали трижды за задачу); сменилась нейронка — снова.

Сбой самого хука работу не блокирует: любая ошибка внутри — тихий выход 0.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import knowledge as kb  # noqa: E402

SHOWN_DIR = Path.home() / ".claude" / "knowledge-shown"
CLAUDE_MD_MAX = int(os.environ.get("KNOWLEDGE_CLAUDE_MD_MAX", "80"))
RETRO_MIN_EDITS = int(os.environ.get("KNOWLEDGE_RETRO_MIN_EDITS", "5"))
CORRECTION_MARKERS = re.compile(
    r"(^|\s)(нет[,.!]|не так|не то[,.! ]|неправильно|опять|снова не|я же (говорил|писал|просил)|не надо было|"
    r"зачем ты|ты сломал|верни как было|откати|wrong|not what i|revert)",
    re.I,
)


HEREDOC = re.compile(r"<<-?\s*['\"]?(\w+)['\"]?[^\n]*\n.*?\n\1\s*$", re.S | re.M)

# --------------------------------------------------------------------------- уровень задачи

TIER_DIR = Path.home() / ".claude" / "task-tier"
TIERS = {"simple": "простая", "medium": "средняя", "complex": "сложная"}
TIER_PROTOCOL = {
    "simple": "сделать → тесты и линт → проверка по ТЗ (spec-check) → коммит и push; без разбора, плана, ревью, "
    "упрощения и retro",
    "medium": "начало (возражение, один вопрос) → краткий разбор → план и список «Готово, когда…» → правки → самопроверка → "
    "1 круг урезанного ревью, оно же сверяет список → упрощение только по диффу, улучшения по модулю → done-check и "
    "проверка по ТЗ (spec-check) → коммит; без retro",
    "complex": "начало (возражение, один вопрос) → полный разбор → план и список «Готово, когда…» от субагента → правки → "
    "самопроверка → до 3 кругов взгляда Джобса, он же сверяет список → упрощение по файлам и окружению, улучшения по "
    "модулю → done-check и проверка по ТЗ (spec-check) → коммит → retro и knowledge-sync",
}
_TIER_WORDS = {  # единственное число: «сложные задачи у нас долгие» — не уровень; «средней сложности» — средняя
    "medium": r"средн(?:яя|юю|ей)(?:\s+сложност\w*)?",
    "simple": r"прост(?:ая|ую|ой)",
    "complex": r"сложн(?:ая|ую|ой)",
}
# Слово уровня само по себе ничего не значит («сделай простую форму», «Сложная формула считает неверно») —
# только с якорем: первое слово промта с разделителем после него, метка [..]/#.., рядом со словом «задача»,
# после «сложность:» / «уровень —». Английское слово — только первым с разделителем, меткой или после «tier:».
_TIER_ANCHORS = (
    r"\A\s*[\[\(#]?\s*(?:{w}|{en})[ \t]*(?:[:—\-,.!\]\)\n]|\Z)",
    r"[\[#](?:{w}|{en})\b",
    r"\b(?:{w})\s+(?:по\s+сложности\s+)?задач",
    r"\bзадач\w*\s*(?:[—:\-]\s*)?(?:{w})\b",
    r"\b(?:сложност\w*|уровень|complexity|tier)\s*[:—\-]?\s*(?:{w}|{en})\b",
)
TIER_RE = {t: re.compile("|".join(a.format(w=w, en=t) for a in _TIER_ANCHORS), re.I) for t, w in _TIER_WORDS.items()}  # ключ = английское слово
# Промт похож на задачу с правками: глагол в повелительном наклонении или инфинитиве целым словом
# («удали», но не «удалённый»; «add», но не «addresses»); вопрос («…?») задачей не считается.
TASK_VERBS = re.compile(
    r"\b(?:сдела(?:й|ть)|добав(?:ь|ить)|исправ(?:ь|ить)|поправ(?:ь|ить)|почин(?:и|ить)|напиш(?:и)|написать|"
    r"реализ(?:уй|овать)|внедр(?:и|ить)|передел(?:ай|ать)|убер(?:и)|убрать|замен(?:и|ить)|созда(?:й|ть)|"
    r"настро(?:й|ить)|перенес(?:и|ти)|обнов(?:и|ить)|доработа(?:й|ть)|допиш(?:и)|дописать|вынес(?:и|ти)|"
    r"удал(?:и|ить)|перепиш(?:и)|переписать|постро(?:й|ить)|собер(?:и)|собрать|подключ(?:и|ить)|прикрут(?:и|ить)|"
    r"fix|add|implement|refactor|build|create|rewrite|remove)\b",
    re.I,
)
QUESTION = re.compile(r"\?|\A\s*(?:как|почему|зачем|что|где|когда|какой|какая|какие|сколько|можно ли|why|how|what|where)\b", re.I)


def looks_like_task(prompt: str) -> bool:
    """Промт с глаголом правки и без признаков вопроса — повод напомнить про уровень; это подсказка, не решение."""
    return len(prompt) >= 25 and not QUESTION.search(prompt) and bool(TASK_VERBS.search(prompt))


def detect_tier(prompt: str) -> str | None:
    """Уровень, названный в промте; None — не назван или назван двусмысленно (в обоих случаях — спросить)."""
    found = [t for t, rx in TIER_RE.items() if rx.search(prompt)]
    return found[0] if len(found) == 1 else None


def tier_of_label(label: str) -> str | None:
    """Уровень из подписи кнопки («Средняя (Recommended)», «сложная, но без retro»); два уровня в подписи — None."""
    found = [t for t, pat in (("medium", r"средн|medium"), ("simple", r"прост|simple"), ("complex", r"сложн|complex"))
             if re.search(pat, label, re.I)]
    return found[0] if len(found) == 1 else None


def _tier_file(session: str) -> Path:
    return _session_file(TIER_DIR, session, ttl_days=14)  # дольше, чем показы уроков: сессию возобновляют и через неделю


def load_tier(session: str) -> dict:
    try:
        return json.loads(_tier_file(session).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def save_tier(session: str, tier: str, source: str, project: str) -> None:
    rec = {"tier": tier, "source": source, "project": project, "at": dt.datetime.now().isoformat(timespec="seconds")}
    try:
        _tier_file(session).write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


# Средняя и сложная задача начинается с возражения и одного вопроса: делать, писать техзадание, заменить или стоп
# (правила владельца, 13.11 и 22.12.2026). Подробности — в навыке: строка уходит в контекст каждой такой задачи.
START_STEP = (
    " Начало (skill task-tier, раздел 2.1), до плана и первой правки: «Работаю вместе с вами» или «Работаю сам» и почему; "
    "до четырёх строк — как понял и зачем, самое сильное «против», задача лучше к той же цели, где сломается; один вопрос "
    "кнопками, заголовок «Начинаем»: «Делаем» / «Сначала техзадание» / «Берём замену» / «Стоп» — и жди. Возразить нечего — "
    "так и скажи и спроси только «Техзадание» (skill spec-write: средняя — малое, сложная — полное). Не нужно, если это "
    "запуск готового ТЗ («выполни ТЗ …»), вопрос без правок, уточнение или ты уже сделал это в текущей задаче."
)


def tier_line(tier: str, how: str, offer: bool = False) -> str:
    """offer — задача только что получила уровень (назван в промте или выбран кнопками): время возразить и спросить."""
    return (f"Уровень задачи: {TIERS[tier]} ({how}). Протокол: {TIER_PROTOCOL[tier]}. "
            "Ход задач (skill task-log): записи ещё нет — заведи сейчас; этапы отмечай по ходу, закрой в конце."
            + (START_STEP if offer and tier != "simple" else ""))


TIER_SOURCE_HOW = {"prompt": "назван в промте", "buttons": "выбран кнопками", "default": "по умолчанию"}
RECHECK = (
    "Перепроверь (skill task-tier): новый экран или окно, несколько модулей или больше 3–4 файлов, деньги, доступ "
    "или данные, неясные требования — тогда не назначай уровень сам, а предложи владельцу кнопками простая / "
    "средняя / сложная, свою оценку первым вариантом. Признаков нет — назови одной строкой «Уровень: простая "
    "(по умолчанию)» и делай. Вопрос, уточнение по текущей задаче или ответ на твой вопрос — уровень не трогай."
)


def resolve_tier(prompt: str, saved: dict) -> tuple[str | None, str | None, str]:
    """(уровень для записи, его источник, строка агенту) по промту и записи сессии; уровень None — не писать.

    Назван в промте — он и пишется. Не назван, а промт похож на задачу — «простая» по умолчанию, но уровень,
    названный раньше в промте или выбранный кнопками, не перезаписывается: хук не отличает новую задачу от
    уточнения по текущей, а молча потерять «сложная» дороже, чем лишний раз напомнить.
    """
    tier = detect_tier(prompt)
    if tier:
        # начало с возражением — только задаче: «Сложная задача вчера упала — почему?» называет уровень, но это вопрос
        return tier, "prompt", tier_line(tier, TIER_SOURCE_HOW["prompt"], offer=looks_like_task(prompt))
    if not looks_like_task(prompt):
        return None, None, ""
    prev = saved.get("tier")
    if prev in TIERS and saved.get("source") != "default":
        return None, None, (
            f"Уровень текущей задачи: {TIERS[prev]} (задан ранее в этой сессии). Это новая задача, а не уточнение "
            f"по текущей — уровень определяется заново: по умолчанию простая. {RECHECK}"
        )
    return "simple", "default", f"{tier_line('simple', TIER_SOURCE_HOW['default'] + ': в промте не назван')} {RECHECK}"


# --------------------------------------------------------------------------- минимальный уровень нейронки

GATE_DIR = Path.home() / ".claude" / "model-gate"
MODEL_FAMILIES = {  # ступени шкалы, по возрастанию; русские названия — для ответа владельца («Опус 5.5»)
    "haiku": 1, "sonnet": 2, "opus": 3, "fable": 4, "mythos": 4,
    "хайку": 1, "сонет": 2, "соннет": 2, "опус": 3, "фейбл": 4, "фэйбл": 4, "мифос": 4,
}
GATE_ANY = re.compile(r"люб|\bany\b|\bнет\b|без\s+огранич|\A\W*\Z", re.I)  # «любая», пусто, прочерк — без ограничения
_VERSION = r"(\d{1,2})(?!\d)(?:[-_.](\d{1,2})(?!\d))?"  # «5-5», «5.5», «4»; дата «20250929» версией не считается
GATE_FREE_TOOLS = ("AskUserQuestion", "ToolSearch")  # сам вопрос владельцу и загрузка его описания
GATE_HEADER = re.compile(r"нейронк", re.I)
GATE_YES = re.compile(r"\A\W*(?:продолж|continue|да\b|yes\b)", re.I)
GATE_TAIL = 400_000  # байт с конца журнала сессии: журнал долгой сессии — десятки мегабайт
GATE_ASK = (
    "Нейронка сессии — {model}, она слабее минимального уровня проекта ({minimum}). Стой и жди ответа владельца: "
    "ничего не читай, не планируй и не правь. Задай один вопрос кнопками (AskUserQuestion), заголовок «Нейронка»: "
    "«Задачу начинает {model} — она слабее минимального уровня проекта ({minimum}). Продолжить?» — варианты "
    "«Продолжить на {model}» и «Стоп — сменю нейронку». Работай только после «Продолжить»; иначе остановись."
)


def model_level(text: str) -> tuple[int, tuple[int, ...]] | None:
    """(ступень семейства, версия) по идентификатору модели или ответу владельца: «claude-opus-5-5», «Opus 5.5»,
    «claude-3-5-haiku-20241022»; None — семейство не из шкалы («любая», пусто, чужая модель)."""
    low = re.sub(r"\[.*?\]", "", text.lower())  # «claude-fable-5-2[1m]»: метка окна контекста — не версия
    # названо несколько семейств («Opus 5.5, не Sonnet») — берётся первое в тексте, а не слабейшее
    family = min((f for f in MODEL_FAMILIES if f in low), key=low.index, default=None)
    if not family:
        return None
    head, tail = low.split(family, 1)
    m = re.match(r"[\s\-_.v]*" + _VERSION, tail) or re.search(_VERSION + r"[\s\-_.]*\Z", head)
    return MODEL_FAMILIES[family], tuple(int(g) for g in (m.groups() if m else ()) if g)


def model_below(model: str, minimum: str) -> bool | None:
    """True — нейронка слабее минимума проекта; None — минимума нет («любая», пусто) или нейронка неизвестна.

    Семейство ниже — слабее; то же семейство — по версии, если она названа с обеих сторон; семейство выше проходит
    при любой версии. Нейронка не из шкалы (другой поставщик, локальная) считается слабее.
    """
    need = model_level(minimum)
    if not need or not model.strip():
        return None
    have = model_level(model)
    if not have:
        return True
    if have[0] != need[0]:
        return have[0] < need[0]
    return bool(have[1] and need[1]) and have[1] < need[1]


def min_model_understood(minimum: str) -> bool:
    """Запись минимума понятна хуку: семейство из шкалы либо «любая» / пусто. Непонятная запись («Sonet», «самая
    умная») молча выключала бы защиту — о ней говорит строка на старте сессии."""
    return bool(model_level(minimum) or GATE_ANY.search(minimum))


def gate_ask(model: str, minimum: str, confirmed: str) -> str:
    """Текст «стой и спроси»: нейронка слабее минимума проекта, а «Продолжить» для неё в этой сессии не нажато;
    "" — работать можно."""
    if model_below(model, minimum) is not True or model == confirmed:
        return ""
    return GATE_ASK.format(model=model, minimum=minimum)


def min_model_of(inp: dict) -> str:
    """Минимальный уровень нейронки проекта из .claude/knowledge.json; "" — не задан. Корень проекта — из окружения
    хука: рабочая папка сессии после cd бывает подпапкой."""
    root = Path(os.environ.get("CLAUDE_PROJECT_DIR") or inp.get("cwd") or os.getcwd())
    try:
        return str(json.loads((root / ".claude" / "knowledge.json").read_text(encoding="utf-8")).get("min_model") or "")
    except (OSError, json.JSONDecodeError, AttributeError):
        return ""


def load_gate(session: str) -> dict:
    try:
        rec = json.loads(_session_file(GATE_DIR, session, ttl_days=14).read_text(encoding="utf-8"))
        return rec if isinstance(rec, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def save_gate(session: str, rec: dict) -> None:
    try:
        _session_file(GATE_DIR, session, ttl_days=14).write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


def session_model(inp: dict, fallback: str = "") -> str:
    """Нейронка основной сессии — из журнала сессии: во входе хуков её нет, а посреди сессии она меняется.

    Берётся последняя запись запроса к модели (api-request, params.model — она есть уже до первого ответа сессии)
    или ответа (assistant, message.model); записи субагентов и служебная «<synthetic>» не считаются. Формат журнала
    не документирован: таких записей в хвосте нет — fallback, и хук никого не останавливает.
    """
    try:
        with open(str(inp.get("transcript_path") or ""), "rb") as fh:
            fh.seek(0, os.SEEK_END)
            fh.seek(max(0, fh.tell() - GATE_TAIL))
            lines = fh.read().decode("utf-8", "ignore").splitlines()
    except OSError:
        return fallback
    for line in reversed(lines):
        if '"model"' not in line:
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:  # первая строка хвоста обрезана
            continue
        if not isinstance(rec, dict) or rec.get("isSidechain") or rec.get("agentId"):
            continue
        holder = rec.get({"assistant": "message", "api-request": "params"}.get(str(rec.get("type")), ""))
        model = holder.get("model") if isinstance(holder, dict) else None
        if isinstance(model, str) and model and not model.startswith("<"):
            return model
    return fallback


def _gate_state(inp: dict) -> tuple[str, dict, str]:
    """(сессия, её запись, нейронка сессии): журнал сессии, а без записей в нём — нейронка, запомненная раньше."""
    session = str(inp.get("session_id", ""))
    gate = load_gate(session)
    return session, gate, session_model(inp, str(gate.get("model") or ""))


def gate_reason(inp: dict) -> str:
    """Почему инструмент не проходит (текст для нейронки) или "" — пропустить. Помощники (субагенты) не проверяются:
    сравнивается нейронка самой сессии."""
    minimum = min_model_of(inp)
    if not minimum or inp.get("tool_name") in GATE_FREE_TOOLS or inp.get("agent_id"):
        return ""
    _, gate, model = _gate_state(inp)
    return gate_ask(model, minimum, str(gate.get("confirmed") or ""))


def gate_on_prompt(inp: dict, prompt: str) -> str:
    """Строка агенту на промт. Подтверждение живёт всю сессию этой нейронки: новое задание, ответ владельца и отчёт
    помощника (он приходит промтом и похож на задание) его не снимают — вопрос «Нейронка» задаётся один раз (владелец,
    01.12.2026). Сменилась нейронка — gate_ask спросит снова: подтверждение записано на имя прежней."""
    minimum = min_model_of(inp)
    if not minimum:
        return ""
    session, gate, model = _gate_state(inp)
    fresh = {**gate, "model": model}
    if fresh != gate:
        save_gate(session, fresh)
    return gate_ask(model, minimum, str(fresh.get("confirmed") or ""))


def gate_on_answer(inp: dict, label: str) -> str:
    """Ответ владельца на вопрос «Нейронка»: «Продолжить» — записать подтверждение для этой нейронки.

    "" — вопрос не про подтверждение: нейронка сессии не слабее минимума проекта (у проекта свой вопрос с таким же
    заголовком, например «какую нейронку подключить») или минимума нет.
    """
    session, _, model = _gate_state(inp)
    if model_below(model, min_model_of(inp)) is not True:
        return ""
    if not GATE_YES.search(label):
        return ("Владелец не подтвердил работу на этой нейронке: остановись и ничего не делай. Он сменит нейронку "
                "(/model) и повторит задачу.")
    save_gate(session, {"model": model, "confirmed": model})
    return (f"Владелец подтвердил: работай на {model} в этой сессии. Вопрос «Нейронка» больше не задаётся, пока "
            "не сменится нейронка.")


def strip_heredocs(cmd: str) -> str:
    """Тела heredoc — это содержимое файлов, а не команда: по ним уроки не подбираем."""
    return HEREDOC.sub("<<heredoc>", cmd)


def read_input() -> dict:
    try:
        raw = sys.stdin.read()
        return json.loads(raw) if raw.strip() else {}
    except (json.JSONDecodeError, OSError):
        return {}


TEMP_ROOTS = ("/tmp/", "/private/tmp/", "/var/folders/")


def is_project(root: Path) -> bool:
    """Проект — папка со своим .claude/ или корнем git. Временные папки и рабочие копии в scratchpad проектом
    не считаются: иначе их имена оседают в статистике usage.json (решение владельца, 21.10.2026)."""
    if "scratchpad" in root.parts or f"{root}/".startswith(TEMP_ROOTS):
        return False
    return (root / ".claude").is_dir() or (root / ".git").exists()


def project_of(cwd: str) -> tuple[Path, str, list[str]]:
    root = Path(cwd or os.getcwd())
    name = root.name if is_project(root) else ""
    stack: list[str] = []
    cfg = root / ".claude" / "knowledge.json"
    if cfg.exists():
        try:
            stack = [str(s) for s in json.loads(cfg.read_text(encoding="utf-8")).get("stack", [])]
        except (json.JSONDecodeError, OSError):
            pass
    return root, name, stack


def _session_file(d: Path, session: str, ttl_days: int = 2) -> Path:
    """Файл этой сессии в папке d; файлы старше ttl_days убираются по пути."""
    d.mkdir(parents=True, exist_ok=True)
    now = dt.datetime.now().timestamp()
    for f in d.glob("*.json"):
        try:
            if now - f.stat().st_mtime > ttl_days * 86400:
                f.unlink()
        except OSError:
            pass
    return d / f"{session or 'nosession'}.json"


def shown_set(session: str) -> tuple[Path, set[str]]:
    f = _session_file(SHOWN_DIR, session)
    try:
        return f, set(json.loads(f.read_text(encoding="utf-8")))
    except (OSError, json.JSONDecodeError):
        return f, set()


def remember_shown(f: Path, shown: set[str], names: list[str], project: str) -> None:
    shown.update(names)
    try:
        f.write_text(json.dumps(sorted(shown)), encoding="utf-8")
    except OSError:
        pass
    try:
        kb.record_usage(names, "shown", project)
    except OSError:
        pass


# --------------------------------------------------------------------------- events


def on_prompt(inp: dict) -> None:
    prompt = str(inp.get("prompt") or "")
    root, project, stack = project_of(inp.get("cwd", ""))
    # 1. поправка владельца → журнал для retro
    if (root / ".claude").is_dir() and CORRECTION_MARKERS.search(prompt) and len(prompt) < 2000:
        log = root / ".claude" / "corrections.log"
        excerpt = " ".join(prompt.split())[:240]
        try:
            with log.open("a", encoding="utf-8") as fh:
                fh.write(f"{dt.date.today().isoformat()} | {excerpt}\n")
        except OSError:
            pass
    # 2. уровень задачи: назван — записать; не назван, а промт похож на задачу — «простая» по умолчанию и напомнить
    #    перепроверить (не простая — предложить кнопками)
    session = str(inp.get("session_id", ""))
    tier, source, line = resolve_tier(prompt, load_tier(session))
    if tier and source:
        save_tier(session, tier, source, project)
    if line:
        print(line)
    # 2.1 минимальный уровень нейронки проекта: слабее — стоит и ждёт кнопку владельца
    gate_line = gate_on_prompt(inp, prompt)
    if gate_line:
        print(gate_line)
    # 3. подходящие уроки
    if len(prompt) < 25:
        return
    f, shown = shown_set(session)
    res = kb.match(prompt=prompt, stack=stack, limit=3, threshold=3, exclude=shown)
    if not res:
        return
    print("Из общей базы знаний, по теме запроса (применил — отметь в retro через knowledge.py hit):")
    for u, _, _ in res:
        print(kb.render_hint(u, full=True))
    remember_shown(f, shown, [u.name for u, _, _ in res], project)


def on_command(inp: dict) -> None:
    if inp.get("tool_name") != "Bash":
        return
    cmd = strip_heredocs(str((inp.get("tool_input") or {}).get("command") or ""))
    if not cmd or len(cmd) > 1500:  # длинная команда — это запись файла, не действие
        return
    root, project, stack = project_of(inp.get("cwd", ""))
    f, shown = shown_set(str(inp.get("session_id", "")))
    res = kb.match(command=cmd, stack=stack, limit=2, threshold=4, exclude=shown, use_keywords=False)
    if not res:
        return
    text = "Из базы знаний, по этой команде:\n" + "\n".join(kb.render_hint(u, full=False, max_lines=14) for u, _, _ in res)
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": text}}, ensure_ascii=False))
    remember_shown(f, shown, [u.name for u, _, _ in res], project)


def on_tool(inp: dict) -> None:
    """PreToolUse на все инструменты: сначала минимальный уровень нейронки, для Bash — ещё и уроки по команде."""
    reason = gate_reason(inp)
    if reason:
        out = {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": reason}
        print(json.dumps({"hookSpecificOutput": out}, ensure_ascii=False))
        return
    on_command(inp)


def _answers(tool_response) -> list[tuple[str, str]]:
    """Пары (вопрос, выбранный вариант) из результата AskUserQuestion: объект с answers или строка «"q"="a"»."""
    if isinstance(tool_response, dict) and isinstance(tool_response.get("answers"), dict):
        return [(str(q), str(a)) for q, a in tool_response["answers"].items()]
    text = tool_response if isinstance(tool_response, str) else json.dumps(tool_response, ensure_ascii=False)
    return re.findall(r'"((?:[^"\\]|\\.)*)"="((?:[^"\\]|\\.)*)"', text)


def on_ask(inp: dict) -> None:
    if inp.get("tool_name") != "AskUserQuestion":
        return
    tin = inp.get("tool_input") or {}
    answers = _answers(inp.get("tool_response"))
    headers = {str(q.get("question")): str(q.get("header") or "") for q in (tin.get("questions") or []) if isinstance(q, dict)}
    # вопросы одного вызова разбираются все: «Нейронка» и «Сложность» могут прийти вместе
    notes = [gate_on_answer(inp, label) for question, label in answers if GATE_HEADER.search(headers.get(question, ""))]
    about_tier = re.compile(r"сложност|уровень задач|complexity|tier", re.I)
    for question, label in answers:
        if not about_tier.search(headers.get(question, "")) and not about_tier.search(question):
            continue
        tier = tier_of_label(label)
        if not tier:
            continue
        _, project, _ = project_of(inp.get("cwd", ""))
        save_tier(str(inp.get("session_id", "")), tier, "buttons", project)
        notes.append(tier_line(tier, TIER_SOURCE_HOW["buttons"] + ", записан", offer=True))
        break
    notes = [n for n in notes if n]
    if notes:
        out = {"hookEventName": "PostToolUse", "additionalContext": " ".join(notes)}
        print(json.dumps({"hookSpecificOutput": out}, ensure_ascii=False))


def _tool_hook_installed() -> bool:
    """Подписка `hook.py tool` (PreToolUse на все инструменты) есть в ~/.claude/settings.json. Клон базы обновляется
    через git pull, а подписки ставит install.sh — на втором компьютере владельца они отстают. Не прочитали — True."""
    try:
        hooks = json.loads((Path.home() / ".claude" / "settings.json").read_text(encoding="utf-8")).get("hooks", {})
        return any(str(h.get("command", "")).endswith("hook.py\" tool")
                   for e in hooks.get("PreToolUse", []) for h in e.get("hooks", []))
    except (OSError, json.JSONDecodeError, AttributeError, TypeError):
        return True


def on_session_start(inp: dict) -> None:
    root, project, stack = project_of(inp.get("cwd", ""))
    notes: list[str] = []
    session = str(inp.get("session_id", ""))
    minimum = min_model_of(inp)
    if inp.get("model") and minimum:  # до первого запроса в журнале сессии нейронки ещё нет — запомнить отсюда
        save_gate(session, {**load_gate(session), "model": str(inp["model"])})
    if not min_model_understood(minimum):
        notes.append(f"Минимальный уровень нейронки проекта записан как «{minimum}» — хук его не понял, защита от "
                     "слабой нейронки не работает. Запиши в .claude/knowledge.json семейство из шкалы: haiku, sonnet, "
                     "opus или fable, можно с версией («opus 5.5»).")
    if not _tool_hook_installed():
        notes.append("Хуки базы знаний обновились, а на этом компьютере подключены старые — запрет инструментов для "
                     f"нейронки слабее минимума проекта не работает. Запусти: bash {kb.ROOT}/tools/install.sh")
    t = load_tier(session)
    if t.get("tier") in TIERS:
        notes.append(tier_line(t["tier"], TIER_SOURCE_HOW.get(str(t.get("source")), "выбран") + " ранее в этой сессии"))
    for name in ("CLAUDE.md", "Claude.md"):
        p = root / name
        if p.exists():
            n = sum(1 for _ in p.open(encoding="utf-8", errors="ignore"))
            if n > CLAUDE_MD_MAX:
                notes.append(f"{name}: {n} строк при норме 60. Процедуры и карты файлов вынеси в .claude/skills/ и .claude/rules/, оставь только постоянные факты.")
            break
    log = root / ".claude" / "corrections.log"
    if log.exists():
        lines = [ln for ln in log.read_text(encoding="utf-8", errors="ignore").splitlines() if ln.strip() and not ln.startswith("#")]
        if lines:
            notes.append(f"Поправок владельца, не разобранных в retro: {len(lines)} (см. .claude/corrections.log). Retro превращает их в уроки и очищает файл.")
    lessons = root / "LESSONS.md"
    if lessons.exists():
        txt = lessons.read_text(encoding="utf-8", errors="ignore")
        unsent = len(re.findall(r"Повторений:\**\s*1\b", txt))
        if unsent >= 8:
            notes.append(f"В LESSONS.md {unsent} незрелых уроков. Зрелость считается по проектам, а не по повторам внутри одного: отправь их кандидатами в базу знаний (skill knowledge-sync).")
    if project and (root / ".claude" / "knowledge.json").exists():  # база подключена — напомнить про улучшения, не решённые здесь
        pending = len(kb.improvements(project=project, stack=stack))
        if pending:
            notes.append(f"В базе улучшений {pending} не решённых в этом проекте — прогнать по слову владельца: skill improve-sweep.")
    if notes:
        print("Система самообучения:\n- " + "\n- ".join(notes))


def _iter_tool_uses(transcript: Path):
    try:
        with transcript.open(encoding="utf-8", errors="ignore") as fh:
            for line in fh:
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    continue
                msg = rec.get("message") if isinstance(rec, dict) else None
                content = msg.get("content") if isinstance(msg, dict) else None
                if not isinstance(content, list):
                    continue
                for block in content:
                    if isinstance(block, dict) and block.get("type") == "tool_use":
                        yield block.get("name") or "", block.get("input") or {}
    except OSError:
        return


def on_stop(inp: dict) -> None:
    if inp.get("stop_hook_active"):
        return
    root, _, _ = project_of(inp.get("cwd", ""))
    if not (root / "LESSONS.md").exists():
        return
    session = str(inp.get("session_id") or "nosession")
    if load_tier(session).get("tier") in ("simple", "medium"):
        return  # по уровню задачи уроки не пишутся — напоминать про retro нечего
    marker = root / ".claude" / f".retro-prompted-{session}"
    if marker.exists():
        return
    transcript = Path(str(inp.get("transcript_path") or ""))
    if not transcript.exists():
        return
    edits, files, retro_done = 0, set(), False
    journal = ("LESSONS.md", "simplify-memory.md", "DECISIONS.md")
    for name, tin in _iter_tool_uses(transcript):
        if name in ("Edit", "Write", "MultiEdit", "NotebookEdit"):
            fp = str(tin.get("file_path") or tin.get("notebook_path") or "")
            if any(fp.endswith(j) for j in journal):
                retro_done = True
            else:
                edits += 1
                files.add(fp)
        elif name == "Skill" and str(tin.get("skill") or "") in ("retro", "knowledge-sync"):
            retro_done = True
        elif name == "Bash" and "knowledge.py hit" in str(tin.get("command") or ""):
            retro_done = True
    if retro_done or edits < RETRO_MIN_EDITS:
        return
    try:
        marker.parent.mkdir(exist_ok=True)
        marker.write_text(dt.datetime.now().isoformat(), encoding="utf-8")
    except OSError:
        pass
    reason = (
        f"Контроль самообучения: в сессии {edits} правок в {len(files)} файлах, а retro не запускалось. "
        "Прогони skill retro (три вопроса: что пошло не так; что вышло быстрее ожидаемого и почему; "
        "где владелец поправил — см. .claude/corrections.log). Урок есть — запиши и отправь кандидатом в базу знаний; "
        "уроков нет — скажи это одной строкой и завершай."
    )
    print(json.dumps({"decision": "block", "reason": reason}, ensure_ascii=False))


def main() -> int:
    event = sys.argv[1] if len(sys.argv) > 1 else ""
    inp = read_input()
    try:
        handlers = {"prompt": on_prompt, "tool": on_tool, "command": on_command, "ask": on_ask,
                    "session-start": on_session_start, "stop": on_stop}
        handlers.get(event, lambda _: None)(inp)
    except Exception as ex:  # noqa: BLE001 — хук не должен ронять работу
        print(f"knowledge hook '{event}' failed: {ex}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
