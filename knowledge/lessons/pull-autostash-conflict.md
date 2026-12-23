---
name: pull-autostash-conflict
description: Незакоммиченная правка при git pull --autostash — в файле маркеры конфликта, своя правка в stash; слить обе стороны, проверить маркеры, потом stash drop
stack: [any]
status: candidate
created: 2026-10-23
seen_in: [tech]
triggers:
  keywords: [autostash, маркеры конфликта, незакоммичен, stash]
  commands: ['git pull --rebase --autostash', 'git stash (pop|drop)']
  errors: ['Applying autostash resulted in conflicts', 'CONFLICT \(content\)']
  paths: []
---
# Незакоммиченная правка при pull с автостэшем становится конфликтом

Контекст: правку оставили незакоммиченной, через два дня в той же копии сделали `git pull --rebase --autostash`, а с сервера
пришла правка того же раздела — «Applying autostash resulted in conflicts», в файле маркеры `<<<<<<< Updated upstream`,
своя правка — в stash.

Урок:
- Своё коммить и отправляй в конце той же задачи, а не «потом»: `git status --short` перед pull не должен показывать ` M`.
- Конфликт в файле-списке решай слиянием обеих сторон — нужны и чужие строки, и свои: убери маркеры,
  `git restore --staged <файл>`, проверь `grep -c '^<<<<<<<' <файл>` = 0, затем `git stash drop`.
- Признак: слово autostash в выводе pull и ` M` у файла, который никто сейчас не правил.
- Не откатывай через `git checkout --`: правка не в коммитах, только в stash, и потеряется.
