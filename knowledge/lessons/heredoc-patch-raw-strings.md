---
name: heredoc-patch-raw-strings
description: Патч кода через Python heredoc: обычная строка превращает \n внутри JS-регулярки в перевод строки — только raw-строки и node --check после записи
stack: [any]
status: candidate
created: 2026-12-01
seen_in: [gym-bro-3]
triggers:
  keywords: [heredoc, patch, regex, raw string, node --check, invalid escape sequence]
  commands: []
  errors: ['SyntaxWarning: invalid escape sequence', 'test failed']
  paths: []
---
# Патч кода через heredoc: `\n` внутри регулярки стал переводом строки

Контекст: тест экрана с регуляркой `\n\s+` вставлялся Python-скриптом из обычной тройной строки — `\n` превратился
в настоящий перевод строки внутри литерала `/…/`, файл теста не разобрался целиком («test failed» на весь файл), а
предупреждение «invalid escape sequence» при запуске скрипта прошло мимо.

Урок:
- Куски кода с косыми вставлять только из raw-строк `r'''…'''`; после записи теста — `node --check файл` (или
  `python -m py_compile`).
- «SyntaxWarning: invalid escape sequence» при прогоне патч-скрипта — стоп и проверка, что именно легло в файл.
- Признак заранее: в патче есть регулярка или строка с `\n` внутри кавычек.
