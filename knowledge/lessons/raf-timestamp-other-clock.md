---
name: raf-timestamp-other-clock
description: Анимация на requestAnimationFrame: время кадра и performance.now — разные шкалы (jsdom), прогресс улетает; брать performance.now в кадре
stack: [vue, web-ui]
status: candidate
created: 2026-12-03
seen_in: [babber-music]
triggers:
  keywords: [requestAnimationFrame, анимац, доводк, улетает, performance.now, jsdom]
  commands: []
  errors: []
  paths: []
---
# Анимация на requestAnimationFrame: время из кадра и performance.now — разные шкалы

Контекст: доводка жеста считала прогресс как `(now из колбэка кадра − performance.now() в начале) / длительность`.
В браузере шкалы совпадают, в jsdom (vitest) — нет: прогресс уходил в минус, кривая давала сотни пикселей, цикл
не заканчивался, тест «элемент вернулся на место» падал со сдвигом +471px.

Урок:
- внутри кадра бери время тем же источником, что и в начале: `performance.now()` в обоих местах, аргумент колбэка — не трогай;
- `stop()` анимации должен разрешать её промис, иначе ожидающий код висит вечно;
- признак: анимация в тестах «улетает» или не кончается, а в браузере работает.
