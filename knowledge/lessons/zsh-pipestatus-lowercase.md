---
name: zsh-pipestatus-lowercase
description: В zsh ${PIPESTATUS[0]} пусто: код возврата звена конвейера — $pipestatus[1]; надёжнее вывод в файл и echo exit=$? сразу после команды
stack: [any]
status: candidate
created: 2026-11-30
seen_in: [babber-music]
triggers:
  keywords: [PIPESTATUS, pipestatus, exit=, код возврата, конвейер, zsh]
  commands: ['PIPESTATUS']
  errors: []
  paths: []
---
# В zsh код возврата конвейера — $pipestatus, а не ${PIPESTATUS[0]}

Контекст: проверку гоняли через конвейер с фильтром и следом печатали `exit=${PIPESTATUS[0]}`. Оболочка — zsh:
напечаталось пустое «exit=», статус проверки остался неизвестным, а судили по строке текста в выводе.

Урок:
- В zsh массив кодов возврата конвейера называется `pipestatus` (нижний регистр), счёт с единицы: `$pipestatus[1]`.
  Запись из bash `${PIPESTATUS[0]}` в zsh молча даёт пустую строку.
- Надёжнее не зависеть от оболочки: вывод в файл, `echo exit=$?` сразу после команды, фильтровать уже файл.
- Признак: в выводе «exit=» без числа — это не ноль, а отсутствие ответа; зелёным такой прогон не считается.
