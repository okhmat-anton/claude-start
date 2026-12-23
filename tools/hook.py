#!/usr/bin/env python3
"""Глобальные хуки Claude Code для базы знаний. Вызов: hook.py <event>, JSON хука на stdin.

  prompt         UserPromptSubmit — подмешать подходящие уроки; записать поправку владельца;
                 уровень задачи назван в промте — записать; не назван, а промт похож на задачу — записать
                 «простая» по умолчанию и напомнить перепроверить (не простая — предложить кнопками); служебное
                 сообщение (отчёт помощника, фоновая задача, другая сессия) — не слова владельца, пропустить
  tool           PreToolUse (все инструменты) — нейронка слабее минимального уровня проекта стоит и ждёт кнопку
                 владельца: до неё проходит только сам вопрос; папка базы на подключённом компьютере: программы — в
                 черновике, git не нужен; записки обмена этой сессии; Bash — ещё и уроки по шаблону команды
  command        PreToolUse(Bash) — только уроки по шаблону команды (старая подписка, до повторного install.sh)
  ask            PostToolUse(AskUserQuestion) — записать уровень задачи, выбранный кнопками, и ответ на вопрос
                 «Нейронка» (продолжить на слабой нейронке или нет)
  session-start  SessionStart — обмен базы с планировщиком и что он принёс этой сессии (не подключён — раз в день об
                 этом); размер CLAUDE.md, неразобранные поправки, кандидаты в LESSONS.md, уровень задачи, улучшения из
                 базы, не решённые в проекте; запомнить нейронку сессии
  stop           Stop — обмен базы и его записки; напомнить про retro, если правок много, а ретро не было (не в
                 простой и средней задаче)

Уровень задачи (простая / средняя / сложная) лежит в ~/.claude/task-tier/<session_id>.json — правило владельца
(11.10.2026): глубину ревью, упрощения и уроков выбирает он, словом в промте или кнопками до начала работы.
Уточнение 12.10.2026: уровень не назван — по умолчанию простая; агент перепроверяет и, если задача не простая,
предлагает выбор кнопками, а не назначает уровень сам.

Минимальный уровень нейронки проекта — поле min_model в .claude/knowledge.json (правило владельца, 25.11.2026):
задачу начинает нейронка слабее — она стоит и ждёт, пока владелец не нажмёт «Продолжить» в чате. Подтверждение
лежит в ~/.claude/model-gate/<session_id>.json и действует на всю сессию этой нейронки: вопрос задаётся один раз
(владелец, 01.12.2026 — новые задачи и отчёты помощников переспрашивали трижды за задачу); сменилась нейронка — снова.

База живёт в планировщике, компьютер обменивается с ним программой tools/sync.py (модуль sync рядом с этим файлом).
Её нет, она сломана или компьютер не подключён — хук работает как без неё.

Сбой самого хука работу не блокирует: любая ошибка внутри — тихий выход 0.
"""
from __future__ import annotations

import contextlib
import datetime as dt
import functools
import glob
import json
import os
import re
import sys
import zlib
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


HEREDOC = re.compile(r"<<-?\s*['\"]?(\w+)['\"]?([^\n]*)\n.*?\n\1\s*$", re.S | re.M)

# Тем же событием, что и слова владельца, приходит служебное. Закрытый блок в начале снимается: за ним бывают его слова.
# Отчёт помощника служебный целиком: после </agent-message> программа дописывает своё пояснение.
LEADING_BLOCK = re.compile(r"\s*<(system-reminder|task-notification|ide_\w+)\b[^>]*>.*?</\1>", re.S)
SERVICE_MESSAGE = re.compile(
    r"\s*(?:<(?:agent-message|cross-session-message|task-notification|system-reminder)\b|"
    r"Another Claude session sent a message|\[(?:SYSTEM NOTIFICATION|Subagent hand-back|Artifact comment))"
)


def owner_words(message: str) -> tuple[str, str]:
    """(слова владельца, метка редактора перед ними — какой файл открыт); слов нет — сообщение служебное."""
    editor = ""
    while block := LEADING_BLOCK.match(message):
        if block[1].startswith("ide_"):
            editor += block[0]
        message = message[block.end():]
    return ("" if SERVICE_MESSAGE.match(message) else message.strip()), editor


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
    # пробелы подряд — в один: на вставленной таблице в тысячи пробелов образцы считали бы их по кругу секундами
    prompt = re.sub(r"\s+", lambda m: "\n" if "\n" in m[0] else " ", prompt)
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
    f" Сначала поищи, что уже знаем: python3 {kb.ROOT}/tools/knowledge.py find \"два-три слова задачи\" — общее, все проекты "
    "и память. Начало (skill task-tier, раздел 2.1), до плана и первой правки: «Работаю вместе с вами» или «Работаю сам» и почему; "
    "до четырёх строк — как понял и зачем, самое сильное «против», задача лучше к той же цели, где сломается; один вопрос "
    "кнопками, заголовок «Начинаем»: «Делаем» / «Сначала техзадание» / «Берём замену» / «Стоп» — и жди. Возразить нечего — "
    "так и скажи и спроси только «Техзадание» (skill spec-write: средняя — малое, сложная — полное). Не нужно, если это "
    "запуск готового ТЗ («выполни ТЗ …»), вопрос без правок, уточнение или ты уже сделал это в текущей задаче."
)


def tier_line(tier: str, how: str, offer: bool = False, saved: bool = False) -> str:
    """offer — задача только что получила уровень (назван в промте или выбран кнопками): время возразить и спросить;
    saved — уровень поднят из файла сессии (сжатие, возобновление): задача уже идёт, вторую запись не заводить."""
    log = ("запись, скорее всего, уже есть: найди открытую (GET /api/task-runs?status=running&project=…) и отметь этап; "
           "нет — заведи" if saved else "записи ещё нет — заведи сейчас")
    return (f"Уровень задачи: {TIERS[tier]} ({how}). Протокол: {TIER_PROTOCOL[tier]}. "
            f"Ход задач (skill task-log): {log}; этапы отмечай по ходу, закрой в конце."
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


# --------------------------------------------------------------------------- обмен базы с планировщиком

CONNECT = ("https://plan.akm-technologies.org/claude-start.html → «Подключить» → «Компьютер», скопировать команду и "
           "вставить её в Терминал, не в чат")
NOT_CONNECTED = (
    "База переехала в планировщик, а этот компьютер к нему не подключён: новое не приходит, уроки отсюда не уходят. "
    f"Скажи владельцу одной строкой: «База переехала в планировщик, подключите компьютер со страницы» — {CONNECT}. "
    "Работу это не останавливает."
)
BROKEN = (
    "Обмен базы с планировщиком на этом компьютере не работает ({why}): новое не приходит, уроки и правки отсюда не "
    f"уходят. Скажи владельцу одной строкой: подключить компьютер заново — {CONNECT}. Работу это не останавливает."
)
DRAFT_FIRST = (
    "{rel} — программа базы, правь в черновике: sync.py draft. Команда python3 {base}/tools/sync.py draft напечатает папку "
    "черновика; поправь и проверь там (make test), потом python3 {base}/tools/sync.py offer --gives \"что изменится\" --why \"зачем\" "
    "--checked \"чем проверено\". Правку прямо в папке базы обмен вернёт к принятой."
)
NO_GIT = (
    "База обменивается сама, отправлять и скачивать её не нужно. Правку отдаёт sync.py why: python3 {base}/tools/sync.py "
    "why \"зачем\". Команда не выполнена — повтори её без git {subs}."
)
AFTER_NOTES = "Это записки базы знаний. Ответ владельцу уже ушёл — не повторяй его; сделай, что в них сказано."

EDITORS = ("Edit", "Write", "MultiEdit", "NotebookEdit")
# «restore» и «switch» — новые имена «checkout», «revert» и «cherry-pick» — тоже коммит
GIT_STOPPED = frozenset("pull push commit merge rebase reset checkout clean stash restore switch revert cherry-pick".split())
GIT_READS = frozenset("log show diff status blame grep ls-files rev-parse rev-list branch remote config describe".split())
BASE_SIGN = re.compile(r"knowledge-repo|\.claude/skills", re.I)  # навыки в ~/.claude/skills — ссылки в папку базы
NOT_OURS = re.compile(r"(?:^|/)(?:\.git|__pycache__|node_modules)(?:/|$)|(?:^|/)\.DS_Store$|\.pyc$|\.tmp(?:\.|$)|\.sw[a-p]$|~$")  # мусор: обмен его не видит
LONG_COMMAND = 30_000  # знаков: такая команда — содержимое файла, разбирать её по словам дольше, чем выполнить
_OPERATORS = "();<>|&\n"
_WRAPPERS = frozenset("sudo env time command nohup exec then do else elif if while until ! { timeout gtimeout nice".split())
_RUNNERS = frozenset("node bash sh zsh".split())
_READERS = frozenset("cat head tail less more ls wc grep egrep rg find stat file diff cmp cd echo printf pwd tree sort uniq cut "
                     "tr jq awk sed test [ true false which type du open date basename dirname realpath readlink make".split())
_KB_READS = frozenset("find titles news match show lint index stats improvements gc".split())  # команды knowledge.py


@functools.lru_cache(maxsize=None)
def exchange() -> tuple:
    """(программа обмена, "") на подключённом компьютере; иначе (None, что с ней не так), "" — просто не подключён."""
    try:
        import sync
        return (sync, "") if sync.connected() and sync.KB else (None, "")
    except (Exception, SystemExit) as ex:  # noqa: BLE001 — сломанная программа обмена не должна ронять работу
        return None, f"{type(ex).__name__}: {ex}"


def call_exchange(name: str, *args):
    """Вызвать функцию программы обмена; не подключены или упала — None."""
    program, _ = exchange()
    if not program:
        return None
    try:
        with contextlib.redirect_stdout(sys.stderr):  # вывод хука — JSON или слова агенту, чужая строка его испортит
            return getattr(program, name)(*args)
    except (Exception, SystemExit) as ex:  # noqa: BLE001
        print(f"knowledge hook: обмен, {name}: {ex}", file=sys.stderr)
        return None


def exchange_says(event: str, inp: dict, *args) -> str:
    """Слова обмена этой сессии на событие begin / tick / end; сказать нечего — пустая строка."""
    return str(call_exchange(event, str(inp.get("session_id", "")), str(inp.get("cwd") or ""), *args) or "").strip()


def connection_note() -> str:
    """Раз в день на компьютер: он не подключён или обмен сломан. Подключён, сегодня уже сказано или обмен отключили
    нарочно (папка exchange-off: README, «Как вернуться на GitHub») — ""."""
    program, why = exchange()
    if program or (kb.EXCHANGE.parent / "exchange-off").exists():
        return ""
    mark, today = SHOWN_DIR / "connect-note.txt", dt.date.today().isoformat()
    try:
        if mark.read_text(encoding="utf-8") == today:
            return ""
    except OSError:
        pass
    try:
        mark.parent.mkdir(parents=True, exist_ok=True)
        mark.write_text(today, encoding="utf-8")
    except OSError:
        pass
    return BROKEN.format(why=why) if why and (kb.EXCHANGE / "key.json").exists() else NOT_CONNECTED


def under(real: str, base: str) -> str:
    """Место настоящего пути внутри папки базы («knowledge/lessons/x.md»; «.» — она сама); снаружи — "". Регистр букв не
    важен: на Mac «Claude-Start» — та же папка."""
    if real.lower() == base.lower():
        return "."
    return real[len(base) + 1:] if real[:len(base) + 1].lower() == f"{base}/".lower() else ""


def in_base(path: str, base: str) -> str:
    return under(os.path.realpath(path), base)


def shell_steps(cmd: str, cwd: str) -> list[tuple[str, list[str], list[str]]]:
    """Простые команды строки Bash: (папка, слова, куда пишет перенаправление). cd, скобки и переменные учтены; строка
    не разобралась (не закрыта кавычка) — пустой список."""
    import shlex  # нужен только командам про папку базы
    text, tokens = HEREDOC.sub(r"\2\n", cmd).replace("\\\n", " "), []  # тело heredoc — не команды, конец его строки — команды
    for attempt in (text, re.sub(r"(?m)(?:^|\s)#.*$", "", text)):  # апостроф в комментарии — не кавычка
        lex = shlex.shlex(attempt, posix=True, punctuation_chars=_OPERATORS)
        lex.whitespace, lex.whitespace_split, lex.commenters = " \t\r", True, ""
        try:
            tokens = list(lex)
            break
        except ValueError:
            continue
    steps: list[tuple[str, list[str], list[str]]] = []
    here, outer, env = cwd, [], {"HOME": str(Path.home())}
    words: list[str] = []
    writes: list[str] = []
    redirect = ""

    def close() -> None:
        nonlocal here, words, writes, redirect
        names = words[1:] if words[:1] == ["export"] else words
        if names and all(re.match(r"\w+=", w) for w in names):
            env.update((k, os.path.expanduser(v)) for k, _, v in (w.partition("=") for w in names))
        elif words[:1] == ["cd"]:
            to = [w for w in words[1:] if not w.startswith("-")]
            here = os.path.join(here, to[0]) if to else here if len(words) > 1 else env["HOME"]
        elif words or writes:
            steps.append((here, words, writes))
        words, writes, redirect = [], [], ""

    for tok in tokens:
        if tok and not tok.strip(_OPERATORS):
            for ch in tok:
                if ch in "<>":
                    redirect = ch
                elif not (ch in "&|" and redirect):  # «>&», «>|» — части перенаправления, а не конец команды
                    close()
                    if ch == "(":
                        outer.append(here)
                    elif ch == ")" and outer:
                        here = outer.pop()
            continue
        word = os.path.expanduser(re.sub(r"\$\{?(\w+)\}?", lambda m: env.get(m[1], m[0]), tok))
        if redirect:
            if redirect == ">" and not word.isdigit() and word != "-":  # «2>&1» — не файл
                writes.append(word)
            redirect = ""
        else:
            words.append(word)
    close()
    return steps


def unwrapped(words: list[str]) -> list[str]:
    """Команда без обёрток перед ней: sudo, env A=b, timeout 30, then."""
    i = 0
    while i < len(words) and (words[i] in _WRAPPERS or re.match(r"\w+=", words[i])
                              or (i and re.fullmatch(r"-\S*|\d+[smh]?", words[i]))):
        i += 1
    return words[i:]


def git_step(words: list[str], here: str) -> tuple[str, str]:
    """(подкоманда git, папка, где она сработает); команда не git — ("", "")."""
    words, i = unwrapped(words), 1
    if not words or os.path.basename(words[0]) != "git":
        return "", ""
    while i < len(words) and words[i].startswith("-"):
        name, eq, value = words[i].partition("=")
        if name in ("-C", "-c", "--git-dir", "--work-tree") and not eq:
            i += 1
            value = words[i] if i < len(words) else ""
        if name in ("-C", "--git-dir", "--work-tree"):
            here = os.path.join(here, value)
        i += 1
    return (words[i] if i < len(words) else ""), here


def _files_in(path: str) -> list[str]:
    """Файлы папки путями от неё; у файла, ссылки и того, чего нет, — [""]."""
    if os.path.islink(path) or not os.path.isdir(path):
        return [""]
    return [os.path.relpath(os.path.join(at, n), path) for at, _, names in os.walk(path) for n in names]


def programs_written(step: tuple[str, list[str], list[str]], base: str) -> list[str]:
    """Программы базы, которые команда прямо меняет в её папке: перенаправление, rm, mv, cp, tee, sed -i. Остальные способы
    не разбираем: принятую программу на место вернёт обмен."""
    here, words, writes = step
    words, args = unwrapped(words), []
    name = os.path.basename(words[0]) if words else ""
    for a in (os.path.join(here, w) for w in words[1:] if w and not w.startswith("-")):
        args += sorted(glob.glob(a)) if re.search(r"[*?\[]", a) else [a]
    aims = [(os.path.join(here, w), "", False) for w in writes]  # (что меняют, откуда содержимое, саму ли запись в папке)
    if name in ("rm", "unlink"):
        aims += [(a, a, True) for a in args if os.path.lexists(a)]
    elif name in ("sed", "perl") and any(re.match(r"-\w*i|--in-place", w) for w in words[1:]):
        aims += [(a, "", False) for a in args if os.path.isfile(a)]
    elif name in ("tee", "truncate"):
        aims += [(a, "", False) for a in args]
    elif name in ("mv", "cp", "install", "ln") and len(args) > 1:
        *what, to = args
        aims += [(os.path.join(to, os.path.basename(a)) if os.path.isdir(to) else to, a, False) for a in what]
        aims += [(a, a, True) for a in what if name == "mv" and os.path.lexists(a)]
    out = []
    for path, source, entry in aims:
        # rm и mv убирают саму запись: ссылка в ~/.claude/skills — не то, на что она ведёт
        real = os.path.join(os.path.realpath(os.path.dirname(path)), os.path.basename(path)) if entry and os.path.islink(path) else os.path.realpath(path)
        rel = under(real, base)
        files = [f"{rel}/{f}" if f else rel for f in _files_in(source or path)] if rel else []
        if any(call_exchange("is_program", f) for f in files if not NOT_OURS.search(f)):
            out.append("вся папка" if rel == "." else rel)
    return out


def writes_base(step: tuple[str, list[str], list[str]], base: str) -> bool:
    """Могла ли команда поменять файлы базы: чтение, поиск и запуск программ базы — нет; в чём не уверен — да."""
    here, words, writes = step
    if any(in_base(os.path.join(here, w), base) for w in writes):
        return True
    if not words:
        return False
    name, args = os.path.basename(words[0]), words[1:]
    if name in _RUNNERS or name.startswith("python"):  # первый аргумент — программа, которую запускают, а не цель
        script = next((a for a in args if not a.startswith("-")), "")
        tool, rest = os.path.basename(script), args[args.index(script) + 1:] if script else args
        if tool == "knowledge.py":
            return not rest or rest[0] not in _KB_READS
        if tool in ("sync.py", "evals.py"):
            return False
        args = rest if "/" in script and "-c" not in args and "-e" not in args else args
    elif git_step(words, here)[0]:
        sub, here = git_step(words, here)
        return bool(in_base(here, base)) and sub not in GIT_READS
    elif name in _READERS:
        edits = r"-\w*i|--in-place" if name == "sed" else r"-(?:delete|exec|execdir|ok)" if name == "find" else r"(?!)"
        return any(re.match(edits, a) for a in args) and any(in_base(os.path.join(here, a), base) for a in (".", *args))
    return bool(in_base(here, base)) or any(BASE_SIGN.search(a) or in_base(os.path.join(here, a), base) for a in args if "/" in a)


def base_guard(inp: dict) -> str:
    """Папка базы на подключённом компьютере: почему инструмент не проходит; "" — можно. Правку, которая проходит,
    отмечает для обмена: ответ базы придёт той сессии, что правила."""
    program, _ = exchange()
    if not program:
        return ""
    base, session, cwd = str(program.KB), str(inp.get("session_id", "")), str(inp.get("cwd") or os.getcwd())
    tool, tin = inp.get("tool_name"), inp.get("tool_input") or {}
    if tool in EDITORS:
        path = str(tin.get("file_path") or tin.get("notebook_path") or "")
        if not path:
            return ""
        path = os.path.join(cwd, os.path.expanduser(path))
        rel = in_base(path, base)
        if rel and call_exchange("is_program", rel):
            return DRAFT_FIRST.format(rel=rel, base=base)
        call_exchange("touch", session, cwd, path)
        return ""
    cmd = str(tin.get("command") or "") if tool == "Bash" else ""
    if not cmd or not (BASE_SIGN.search(cmd) or base in cmd or in_base(cwd, base)):
        return ""
    if len(cmd) > LONG_COMMAND:
        call_exchange("touch", session, cwd, "*")
        return ""
    steps = shell_steps(cmd, cwd)
    subs = [sub for sub, where in (git_step(words, here) for here, words, _ in steps) if sub in GIT_STOPPED and in_base(where, base)]
    if subs:
        return NO_GIT.format(base=base, subs=", ".join(dict.fromkeys(subs)))
    programs = list(dict.fromkeys(p for s in steps for p in programs_written(s, base)))
    if programs:
        return DRAFT_FIRST.format(rel=", ".join(programs[:3]) + (f" и ещё {len(programs) - 3}" if len(programs) > 3 else ""), base=base)
    inside = "".join(m.group(0) for m in HEREDOC.finditer(cmd))  # скрипт, который пишет в базу, стоит в самом heredoc
    if not steps or BASE_SIGN.search(inside) or any(writes_base(s, base) for s in steps):
        call_exchange("touch", session, cwd, "*")
    return ""


def fresh_notes(session: str, text: str) -> str:
    """Записка, которой эта сессия в конце ответа ещё не видела: повтор той же самой не должен держать агента по кругу."""
    if not text:
        return ""
    f, shown = shown_set(session)
    key = f"note:{zlib.crc32(text.encode('utf-8'))}"
    if key in shown:
        return ""
    save_shown(f, shown, [key])
    return text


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


def save_shown(f: Path, shown: set[str], names: list[str]) -> None:
    shown.update(names)
    try:
        f.write_text(json.dumps(sorted(shown)), encoding="utf-8")
    except OSError:
        pass


def remember_shown(f: Path, shown: set[str], names: list[str], project: str) -> None:
    save_shown(f, shown, names)
    try:
        kb.record_usage(names, "shown", project)
    except (OSError, ValueError):  # занято или не читается: показ урока важнее счётчика
        pass


# --------------------------------------------------------------------------- events


def on_prompt(inp: dict) -> None:
    prompt, editor = owner_words(str(inp.get("prompt") or ""))
    if not prompt:
        return
    root, project, stack = project_of(inp.get("cwd", ""))
    # 1. поправка владельца → журнал для retro
    if len(prompt) < 2000 and (root / ".claude").is_dir() and CORRECTION_MARKERS.search(prompt):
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
    # 3. подходящие уроки: открытый в редакторе файл тоже подсказывает, какие
    if len(prompt) < 25:
        return
    f, shown = shown_set(session)
    res = kb.match(prompt=editor + prompt, stack=stack, limit=3, threshold=3, exclude=shown)
    if not res:
        return
    print("Из общей базы знаний, по теме запроса (применил — отметь в retro через knowledge.py hit):")
    for u, _, _ in res:
        print(kb.render_hint(u, full=True))
    remember_shown(f, shown, [u.name for u, _, _ in res], project)


def command_hint(inp: dict) -> str:
    """Уроки базы по шаблону команды Bash; нет подходящих — ""."""
    if inp.get("tool_name") != "Bash":
        return ""
    cmd = str((inp.get("tool_input") or {}).get("command") or "")
    cmd = strip_heredocs(cmd) if len(cmd) <= LONG_COMMAND else ""
    if not cmd or len(cmd) > 1500:  # длинная команда — это запись файла, не действие
        return ""
    root, project, stack = project_of(inp.get("cwd", ""))
    f, shown = shown_set(str(inp.get("session_id", "")))
    res = kb.match(command=cmd, stack=stack, limit=2, threshold=4, exclude=shown, use_keywords=False)
    if not res:
        return ""
    remember_shown(f, shown, [u.name for u, _, _ in res], project)
    return "Из базы знаний, по этой команде:\n" + "\n".join(kb.render_hint(u, full=False, max_lines=14) for u, _, _ in res)


def _pre_tool(**out: str) -> None:
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", **out}}, ensure_ascii=False))


def on_command(inp: dict) -> None:
    hint = command_hint(inp)
    if hint:
        _pre_tool(additionalContext=hint)


def on_tool(inp: dict) -> None:
    """PreToolUse на все инструменты: минимальный уровень нейронки, папка базы, записки обмена; для Bash — ещё и уроки."""
    reason = gate_reason(inp) or base_guard(inp)
    if reason:
        _pre_tool(permissionDecision="deny", permissionDecisionReason=reason)
        return
    # записки — самой сессии: помощник их прочтёт и унесёт с собой
    notes = "" if inp.get("agent_id") else exchange_says("tick", inp)
    try:
        hint = command_hint(inp)
    except Exception as ex:  # noqa: BLE001 — записка уже снята с очереди: без ответа хука она пропала бы
        hint = ""
        print(f"knowledge hook: уроки по команде: {ex}", file=sys.stderr)
    text = "\n\n".join(t for t in (notes, hint) if t)
    if text:
        _pre_tool(additionalContext=text)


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
    """Подписка `hook.py tool` (PreToolUse на все инструменты) есть в ~/.claude/settings.json: подписки ставит
    install.sh, и файлы базы могут обновиться раньше него. Не прочитали — True."""
    try:
        hooks = json.loads((Path.home() / ".claude" / "settings.json").read_text(encoding="utf-8")).get("hooks", {})
        return any(re.search(r'hook\.py" tool(?:\s|$)', str(h.get("command", "")))
                   for e in hooks.get("PreToolUse", []) for h in e.get("hooks", []))
    except (OSError, json.JSONDecodeError, AttributeError, TypeError):
        return True


def on_session_start(inp: dict) -> None:
    root, project, stack = project_of(inp.get("cwd", ""))
    words = exchange_says("begin", inp, 2.4)  # до всего остального: свежее из планировщика — уже в файлах базы; с запуском — до 3 с
    if words:
        print(words)
    notes: list[str] = [n for n in (connection_note(),) if n]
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
        notes.append(tier_line(t["tier"], TIER_SOURCE_HOW.get(str(t.get("source")), "выбран") + " ранее в этой сессии", saved=True))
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
        rows = re.split(r"^#{2,4} ", lessons.read_text(encoding="utf-8", errors="ignore"), flags=re.M)
        unsent = sum(1 for r in rows if re.search(r"Повторений:\**\s*1\b|В базе:\W*нет", r) and not re.search(r"В базе:\W*(?:candidate|mature)", r))
        if unsent >= 8:
            notes.append(f"В LESSONS.md {unsent} уроков без пометки «В базе: candidate» — подсказками в других проектах они не приходят. После задачи отправь их: skill knowledge-sync.")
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


def retro_reason(inp: dict) -> str:
    """Просьба прогнать retro — один раз за сессию, если правок много, а его не было; иначе ""."""
    root, _, _ = project_of(inp.get("cwd", ""))
    if not (root / "LESSONS.md").exists():
        return ""
    session = str(inp.get("session_id") or "nosession")
    if load_tier(session).get("tier") in ("simple", "medium"):
        return ""  # по уровню задачи уроки не пишутся — напоминать про retro нечего
    marker = root / ".claude" / f".retro-prompted-{session}"
    if marker.exists():
        return ""
    transcript = Path(str(inp.get("transcript_path") or ""))
    if not transcript.exists():
        return ""
    edits, files, retro_done = 0, set(), False
    journal = ("LESSONS.md", "simplify-memory.md", "DECISIONS.md")
    for name, tin in _iter_tool_uses(transcript):
        if name in EDITORS:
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
        return ""
    try:
        marker.parent.mkdir(exist_ok=True)
        marker.write_text(dt.datetime.now().isoformat(), encoding="utf-8")
    except OSError:
        pass
    return (
        f"Контроль самообучения: в сессии {edits} правок в {len(files)} файлах, а retro не запускалось. "
        "Прогони skill retro (три вопроса: что пошло не так; что вышло быстрее ожидаемого и почему; "
        "где владелец поправил — см. .claude/corrections.log). Урок есть — запиши и отправь кандидатом в базу знаний; "
        "уроков нет — скажи это одной строкой и завершай."
    )


def on_stop(inp: dict) -> None:
    notes = fresh_notes(str(inp.get("session_id", "")), exchange_says("end", inp))  # обмен — в конце каждого ответа
    retro = "" if inp.get("stop_hook_active") else retro_reason(inp)
    reason = "\n\n".join(t for t in (notes and f"{notes}\n\n{AFTER_NOTES}", retro) if t)
    if reason:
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
