#!/bin/bash
# Подключает глобальные хуки и скиллы базы знаний к ~/.claude. Повторный запуск ничего не портит.
#   install.sh           рассказывает, что сделано
#   install.sh --quiet   на успехе молчит; остальное — в stderr
# Код выхода: 0 — всё стоит; 3 — стоит всё, кроме навыков, чьё имя в ~/.claude/skills занято своим; другой — ничего не менял.
set -euo pipefail
KB="$(cd "$(dirname "$0")/.." && pwd)"
QUIET=""
if [ "${1:-}" = "--quiet" ]; then QUIET=1; fi

KB="$KB" QUIET="$QUIET" python3 - <<'PY'
import json, os, re, sys, tempfile

claude = os.path.expanduser("~/.claude")
kb = os.path.join(claude, "knowledge-repo", "claude-start")  # хуки и ссылки ведут только сюда
if not os.path.isdir(kb) or not os.path.samefile(kb, os.environ["KB"]):
    sys.exit(f"запускать из папки базы: bash ~/.claude/knowledge-repo/claude-start/tools/install.sh — здесь её копия ({os.environ['KB']}); ничего не менял")
say = (lambda _: None) if os.environ["QUIET"] else print
base, links = os.path.join(kb, "knowledge", "skills"), os.path.join(claude, "skills")
# «|| true»: без него пропавший hook.py — код 2 — запретил бы любое действие во всех сессиях. На начале сессии вместо
# пропавшего хука идёт сам обмен: он и вернёт файл на место.
hook = lambda ev, instead="": f'python3 "{kb}/tools/hook.py" {ev}{instead} || true'
WANT = {
    "UserPromptSubmit": (None, hook("prompt"), 10),
    "PreToolUse": ("*", hook("tool"), 10),  # все инструменты: уровень нейронки, папка базы, записки обмена; Bash — ещё и уроки
    "PostToolUse": ("AskUserQuestion", hook("ask"), 10),
    "SessionStart": (None, hook("session-start", f' || python3 "{kb}/tools/sync.py" _round'), 10),
    "Stop": (None, hook("stop"), 15),
}


def is_global(name):
    try:
        with open(os.path.join(base, name, "SKILL.md"), encoding="utf-8") as fh:
            head = fh.read().split("\n---", 1)[0]
        return "\nscope: global" in head
    except OSError:
        return False


# Папка базы неполная (обмен прерван, стёрт файл) — не трогаем ничего: пустой список навыков снял бы все ссылки.
wanted = sorted(name for name in (os.listdir(base) if os.path.isdir(base) else []) if is_global(name))
if not wanted or not os.path.isfile(os.path.join(kb, "tools", "hook.py")):
    sys.exit(f"папка базы неполная: {kb} — нет tools/hook.py или общих навыков; ничего не менял")

os.makedirs(links, exist_ok=True)
path = os.path.realpath(os.path.join(claude, "settings.json"))  # настройки бывают ссылкой: подменяем то, на что она ведёт
try:
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
except FileNotFoundError:
    text = ""
try:
    data = json.loads(text) if text.strip() else {}
    hooks = data.setdefault("hooks", {})
    added = 0
    for event, (matcher, cmd, timeout) in WANT.items():
        entries = hooks.setdefault(event, [])
        # убрать старые версии этого же хука (другой путь базы, другой вид команды), оставить чужие
        for e in entries:
            e["hooks"] = [h for h in e.get("hooks", []) if "claude-start/tools/hook.py" not in h.get("command", "") or h["command"] == cmd]
        entries[:] = [e for e in entries if e.get("hooks")]
        if any(h.get("command") == cmd for e in entries for h in e["hooks"]):
            continue
        entries.append({"hooks": [{"type": "command", "command": cmd, "timeout": timeout}], **({"matcher": matcher} if matcher else {})})
        added += 1
except (ValueError, AttributeError, TypeError) as ex:
    sys.exit(f"{path} не разобрать ({ex}) — хуки не подключены, файл не тронут")
if not text.strip() or json.loads(text) != data:
    # подмена, а не запись поверх: оборванная запись оставила бы все сессии без настроек
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".settings.")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    if text:
        os.chmod(tmp, os.stat(path).st_mode & 0o777)
    os.replace(tmp, path)
say(f"hooks: добавлено {added}, всего событий подключено {len(WANT)} → {path}")

troubles = []
for name in wanted:
    link, target = os.path.join(links, name), os.path.join(base, name)
    if os.path.lexists(link):
        # своё под этим именем — папка или ссылка не в базу — не трогаем; прежняя ссылка в базу (другой её путь) — наша
        own = "папка" if not os.path.islink(link) else "" if re.search(r"claude-start/knowledge/skills/[^/]+/?$", os.readlink(link)) else "ссылка"
        if own:
            troubles.append(f"навык {name}: в ~/.claude/skills лежит своя {own} с этим именем, общий не подключён — переименуй её или убери")
            continue
    if not os.path.islink(link) or os.readlink(link) != target:
        tmp = os.path.join(links, f".{name}.new")
        if os.path.lexists(tmp):
            os.unlink(tmp)
        os.symlink(target, tmp)
        os.replace(tmp, link)
    say(f"skill (global): {name} → ~/.claude/skills/{name}")
for name in sorted(os.listdir(links)):  # навыка в базе больше нет — убрать ссылку; чужие ссылки и папки не трогаем
    link = os.path.join(links, name)
    if os.path.islink(link) and name not in wanted and os.path.dirname(os.readlink(link)) in (base, os.path.realpath(base)):
        os.unlink(link)
        say(f"skill (global): {name} — в базе больше нет, ссылка убрана")
if troubles:
    print("\n".join(troubles), file=sys.stderr)
    sys.exit(3)
PY

if [ -z "$QUIET" ]; then
  python3 "$KB/tools/knowledge.py" lint >/dev/null && echo "lint: ок" || echo "lint: есть замечания — python3 tools/knowledge.py lint"
  echo "готово. Проверка: echo '{\"prompt\":\"файлы падают в корень репо, command not found\"}' | python3 $KB/tools/hook.py prompt"
fi
