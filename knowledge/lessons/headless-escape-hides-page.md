---
name: headless-escape-hides-page
description: Escape через CDP в headless Chrome прячет страницу: переходы и таймеры замирают; сначала visibilityState, лечит Page.bringToFront
stack: [any]
status: candidate
created: 2026-12-01
seen_in: [gym-bro-3]
triggers:
  keywords: [headless, Escape, visibilityState, transition, rAF, look.js, CDP, dispatchKeyEvent, bringToFront]
  commands: []
  errors: []
  paths: []
---
# Escape через CDP в headless Chrome прячет страницу — переходы и таймеры замирают

Контекст: ревьюер интерфейса и автор трижды видели в кадрах headless Chrome, что после `press Escape` второе окно
«не закрывается» и «висит прозрачным». Два прогона с `console.warn` в компоненте окна показали, что закрытие эмитится
и состояние верное. Разгадали пробой хуков `<Transition>` и `visibilitychange`: `Input.dispatchKeyEvent` с Escape
переводит страницу в `document.visibilityState = hidden`; `requestAnimationFrame` и таймеры встают, переход Vue
замирает на первом кадре (`enter-from`, opacity 0) — следующее окно открывается невидимым, но перехватывает клики.

Урок:
- Странное поведение переходов, анимаций и таймеров в headless-кадрах — сначала `document.visibilityState` и событие
  `visibilitychange` (проба в одну строку), и только потом код приложения.
- Лечение в инструменте кадров: после отправки клавиши — `Page.bringToFront`; страница снова видима, переходы идут.
- Находку ревьюера «окна висят», «не закрывается» без живой мыши сперва проверять пробой инструмента, потом править
  приложение: три часа поисков в компоненте были лишними.
- Признак заранее: ломается только второе действие после Escape, первое закрытие проходит.
