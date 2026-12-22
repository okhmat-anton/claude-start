---
name: mixed-items-string-prototype-props
description: Список «строка или объект» в шаблоне: поле link, big, sub, at, search есть у любой строки — v-if сработает у всех; имена полей проверяй по String.prototype
stack: [vue, any]
status: candidate
created: 2026-12-22
seen_in: [babber-music]
triggers:
  keywords: [v-if у всех абзацев, пустая ссылка, undefined в тексте, список строк и объектов, String.prototype, paragraph.link]
  commands: []
  errors: []
  paths: []
---
# Поле объекта, которое уже есть у строки

Контекст: абзацы текста — строки, а некоторые — объекты со ссылкой `{ text, link }`. Условие `v-if="item.link"` сработало у
каждого абзаца: `link` — старый метод `String.prototype`, он есть у любой строки. Поймал тест, который считал ссылки.

Урок:
- В списке «строка или объект» не называй поля именами методов строки: `link`, `anchor`, `big`, `small`, `bold`, `sub`, `sup`,
  `at`, `search`, `match`, `repeat`, `length`.
- Либо приводи всё к объектам до шаблона (`typeof item === "string" ? { text: item } : item`).
- Тест — на число элементов («ссылок ровно две»), а не только на то, что нужная есть.
