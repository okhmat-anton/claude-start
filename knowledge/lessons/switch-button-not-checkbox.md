---
name: switch-button-not-checkbox
description: Переключатель, которым управляет приложение, — кнопка role=switch с aria-checked: флажок с preventDefault Chrome откатывает после отрисовки
stack: [vue]
status: candidate
created: 2026-12-03
seen_in: [babber-music]
triggers:
  keywords: [переключатель, switch, checkbox, click.prevent, preventDefault, aria-checked, флажок]
  commands: []
  errors: []
  paths: [*.vue]
---
# Переключатель — кнопка с role=switch, не флажок с preventDefault

Контекст: переключатель «Hide AI music» был `<input type="checkbox" :checked="on" @click.prevent="toggle">`.
Сохранение проходило, сервер включал фильтр, а на экране переключатель оставался выключенным: Chrome откатывает
флажок после отменённого нажатия уже после того, как Vue выставил `checked`, и Vue не перерисовывает — по его
данным значение не менялось. Тесты в jsdom зелёные — там этого отката нет.

Урок:
- Переключатель, состоянием которого управляет приложение (сохранение, вход, отказ сервера), — `<button
  type="button" role="switch" :aria-checked="…">`, стиль — по `[aria-checked="true"]`, а не по `:checked`.
- Флажок оставляй только там, где браузер сам владеет состоянием (обычная форма без отмены нажатия).
- Проверка — кадром в настоящем браузере после нажатия и состоянием на сервере; тест — по `aria-checked`.
- Признак: `@click.prevent` или `event.preventDefault()` на `input[type=checkbox]` рядом с `:checked`.
