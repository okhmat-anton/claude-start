---
name: native-plugin-hidden-dependencies
description: Плагин с нативным кодом: до установки смотри Package.swift и build.gradle — новая версия может тянуть чужую закрытую библиотеку со скрытыми API iOS
stack: [any, web-ui]
status: candidate
created: 2026-12-22
seen_in: [babber-music]
triggers:
  keywords: [плагин capacitor, admob, Package.swift, npm install плагина, приватные api, не примет app store, нативная зависимость, xcframework]
  commands: ['npm (install|i|pack) .*(capacitor|admob|cordova)']
  errors: []
  paths: ['**/Package.swift', '**/build.gradle']
---
# Нативный плагин тянет больше, чем видно в npm

Контекст: рекламный плагин для Capacitor в свежей версии завёл обязательную чужую библиотеку двухмесячной давности —
готовый двоичный файл и обращения к недокументированным свойствам слоёв iOS. Нужна она была одному виду рекламы, которого
в приложении нет, а отклонить за неё магазин мог всё приложение.

Урок:
- До `npm install` плагина распакуй его (`npm pack`) и прочти `Package.swift`, `*.podspec`, `android/build.gradle`: каждый
  новый адрес репозитория — вопрос «что это и зачем нам».
- В чужом нативном коде ищи `valueForKey`, `NSSelectorFromString`, `NSClassFromString`, `dlopen`, `binaryTarget`.
- Лишнее появилось недавно — возьми последнюю версию до него и сравни `diff` нужные тебе файлы: часто меняется другое.
- Плавающие версии (`25.4.+`, `[1.0,2.0)`, `from:`) закрепи точными: иначе сборка завтра другая без единой правки.
