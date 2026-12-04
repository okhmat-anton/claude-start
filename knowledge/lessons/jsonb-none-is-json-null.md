---
name: jsonb-none-is-json-null
description: SQLAlchemy JSONB по умолчанию пишет Python None как JSON null, а не SQL NULL — фильтр IS NOT NULL ловит «пустые»: none_as_null=True у колонки
stack: [sqlalchemy]
status: candidate
created: 2026-12-03
seen_in: [babber-music]
triggers:
  keywords: [JSONB, none_as_null, IS NOT NULL, JSON null, is_not(None)]
  commands: []
  errors: []
  paths: []
---
# JSONB: None становится JSON null, а не SQL NULL

Контекст: «правка на проверке» хранилась в JSONB-колонке; после применения правки ей присваивали `None`, а сторож
искал незаконченные проверки фильтром `pending_edit IS NOT NULL` — и находил все когда-либо правленные записи:
SQLAlchemy по умолчанию сохраняет Python `None` в JSON-колонку как JSON `null`.

Урок:
- У nullable JSON/JSONB-колонки, которую проверяют на пустоту в SQL, ставь `JSONB(none_as_null=True)` — тогда
  `None` пишется как SQL NULL; миграция не нужна, это поведение Python-стороны.
- Без флага пустоту в SQL проверяй `jsonb_typeof(колонка) = 'object'`, а не `IS NOT NULL`.
- Тест: присвоить `None`, перечитать запросом с фильтром `is_not(None)` — записи быть не должно.
- Признак заранее: `mapped_column(JSONB)` с типом `dict | None` и фильтр по `is_not(None)`.
