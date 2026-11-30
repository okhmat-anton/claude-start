---
name: swiftui-timer-text-hidden-template
description: Отсчёт Text(timerInterval:) в SwiftUI обрезается при ширине «по расчёту» — место держит невидимый шаблон той же длины, отсчёт поверх
stack: [any]
status: candidate
created: 2026-11-30
seen_in: [gym-bro-3]
triggers:
  keywords: [timerInterval, живая активность, live activity, отсчёт обрез, SwiftUI, monospacedDigit]
  commands: []
  errors: []
  paths: []
---
# Отсчёт Text(timerInterval:) в SwiftUI обрезается при ширине «по расчёту» — место держит невидимый шаблон той же длины, отсчёт поверх

Контекст: отсчёту `Text(timerInterval:)` в живой активности задали ширину числом, посчитанным от размера шрифта: текст-отсчёт занимает всю ширину, какую дадут. «9:59» помещалось, а «12:34» и «1:02:05» обрезались многоточием — поймала страница галереи с длинными значениями.

Урок:
- место держит невидимый шаблон той же длины и тем же шрифтом: `Text("00:00").hidden().overlay(alignment: .leading) { Text(timerInterval: …) }`, оба с `monospacedDigit()`, сверху `.fixedSize()`;
- шаблон — по остатку: «0:00», «00:00», «0:00:00»;
- в наборе проверочных состояний всегда есть «10 минут и больше» и «час и больше».
