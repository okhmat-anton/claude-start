---
name: ios-range-input-no-tap-to-seek
description: Перемотка «не работает» на iPhone: родной input type=range в WebKit не прыгает в место нажатия — своя обработка pointer, скрытый input для клавиатуры
stack: [web-ui]
status: candidate
created: 2026-12-03
seen_in: [babber-music]
triggers:
  keywords: [input type=range, перемотка, не прыгает, iPhone ползунок, перемотка не работает, tap to seek, полоса перемотки]
  commands: []
  errors: []
  paths: ["frontend/src/**/*.vue"]
---
# Перемотка «не работает» на iPhone: родной input type=range в WebKit не прыгает в место нажатия — своя обработка pointer, скрытый input для клавиатуры

Контекст: полоса перемотки и громкости — родной `<input type="range">`. На iPhone (WebKit, и в Safari, и в WKWebView)
нажатие на полосу не ставит значение в место касания: надо попасть в невидимый маленький кружок и тащить его. Слушатель
жалуется «перемотка не работает по всему приложению»; на компьютере всё в порядке, поэтому в Chrome не видно.

Урок:
- Полосу перемотки делай своей обработкой pointer на обёртке: `pointerdown` — значение по `(clientX − rect.left) /
  rect.width`, `setPointerCapture`, `preventDefault`; `pointermove` — `input`; `pointerup` — `change`; `pointercancel` —
  сброс. Зона нажатия выше самой полосы (псевдоэлемент с отрицательным inset), `touch-action: pan-y`.
- Скрытый `input range` оставь (с `pointer-events: none`) — стрелки, Home/End и экранный диктор работают как раньше.
- Признак: жалобы на перемотку только с телефона; проверяй касанием в мобильном виде, а не мышью.
