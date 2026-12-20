---
name: global-timer-breaks-fake-timers
description: Модуль с вечным таймером ломает runAllTimers в чужих тестах (10000 timers): сброс модуля и подменяемая зависимость в общем setup
stack: [vue]
status: candidate
created: 2026-12-20
seen_in: [babber-music]
triggers:
  keywords: [runAllTimers, 10000 timers, фейковые таймеры, useFakeTimers, вечный таймер, setInterval, проба сети]
  commands: []
  errors: ['Aborting after running \d+ timers', 'infinite loop']
  paths: []
---
# Модуль с вечным таймером ломает runAllTimers в чужих тестах

Контекст: модуль состояния связи заводил пробный запрос раз в 15 секунд прямо при работе приложения; тесты других
модулей с `vi.runAllTimers()` упёрлись в бесконечную цепочку таймеров и упали.

Урок:
- у модуля с повторяющимся таймером — функция сброса и подменяемая зависимость (сброс состояния, подмена пробы);
- в общем setup тестов сбрасывай модуль перед каждым тестом и подменяй пробу промисом, который не разрешается;
- в своих тестах двигай время на нужный шаг (`vi.advanceTimersByTime`), а не «до конца»;
- признак: после нового модуля падают чужие тесты с `Aborting after running 10000 timers`.
