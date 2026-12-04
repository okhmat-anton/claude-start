---
name: sqlalchemy-rollback-expires-objects
description: Async SQLAlchemy: rollback посреди экшена устаревает загруженные объекты — следующее обращение к полю падает MissingGreenlet
stack: [python]
status: candidate
created: 2026-12-04
seen_in: [babber-music]
triggers:
  keywords: [rollback, MissingGreenlet, async session, expire, greenlet_spawn]
  commands: []
  errors: ['MissingGreenlet', 'greenlet_spawn has not been called']
  paths: []
---
# Rollback посреди экшена ломает загруженные объекты

Контекст: экшен загрузки проверял дубль и откатывал сессию, чтобы «ничего не записать», — все загруженные объекты
устарели, и следующее обращение к полю (автор, исполнитель) в async SQLAlchemy упало MissingGreenlet.

Урок:
- Не откатывай сессию посреди экшена ради проверки: проверяй до записи, а записанное фиксируй (commit) или клади
  в savepoint (`begin_nested`), который откатывается отдельно.
- После rollback перечитай нужные объекты заново (`session.get`, `refresh`) — старые ссылки пустые.
- Признак: в экшене `await session.rollback()` не последней строкой, а дальше по коду — чтение полей ORM-объектов.
