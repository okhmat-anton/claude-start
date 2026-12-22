---
name: webview-localstorage-lost-on-kill
description: Запись в localStorage WebView перед «убить приложение» на Android теряется: сначала свернуть и подождать, потом force-stop
stack: [web-ui, any]
status: candidate
created: 2026-12-22
seen_in: [babber-music]
triggers:
  keywords: [localStorage, force-stop, webview, эмулятор android, состояние не сохранилось, перезапуск приложения]
  commands: ['am force-stop']
  errors: []
  paths: []
---
# localStorage WebView и убитое приложение

Контекст: проверка подкладывала в `localStorage` старое время и тут же убивала приложение на эмуляторе — после запуска
значения не было, и проверка «прошла», ничего не проверив.

Урок:
- Перед `am force-stop` сверни приложение (`input keyevent KEYCODE_HOME`) и подожди пару секунд — WebView сбросит запись.
- После запуска сначала прочти значение обратно и только потом судить о поведении.
- Важное для человека (деньги, вход, место в песне) держи не только в `localStorage`.
