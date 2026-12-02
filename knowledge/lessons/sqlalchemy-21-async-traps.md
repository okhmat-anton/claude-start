---
name: sqlalchemy-21-async-traps
description: SQLAlchemy 2.1 async: greenlet ставить явно, select(Model) — Select[Model], contains — у postgresql.ARRAY; session.begin() после зависимости входа падает
stack: [python, fastapi]
status: candidate
created: 2026-12-02
seen_in: [babber-music]
triggers:
  keywords: [sqlalchemy 2.1, greenlet, session.begin, autobegin, ARRAY contains, Select[tuple, asyncpg]
  commands: ['alembic revision --autogenerate', 'pip install .*sqlalchemy==2\.1']
  errors: ['requires that the Python .greenlet. library', 'A transaction is already begun', 'ARRAY\.contains\(\) not implemented', 'Select\[tuple\[']
  paths: ['app/core/db.py', 'app/models/**']
---
# SQLAlchemy 2.1 с asyncio и FastAPI: четыре ловушки нового выпуска

Контекст: новый сервер на SQLAlchemy 2.1.x + asyncpg + Alembic под FastAPI; каждая ловушка стоила прогона и правки.

Урок:
- `greenlet` 2.1 сам не ставит: `sqlalchemy.ext.asyncio` падает «requires that the Python greenlet library» —
  запинь `greenlet` в requirements рядом с sqlalchemy.
- Типы: `select(Model)` — это `Select[Model]`, а не `Select[tuple[Model]]`; помощник «все строки запроса» —
  `def fetch_all[T](query: Select[T]) -> list[T]`.
- `contains` у массива есть только у `sqlalchemy.dialects.postgresql.ARRAY`; базовый `sqlalchemy.ARRAY` бросает
  NotImplementedError — колонку объявляй типом диалекта (DDL тот же, миграцию не трогать).
- Одна сессия на запрос: зависимость входа (`Depends(get_session)`) уже выполнила SELECT, сессия открыла
  транзакцию сама, и `async with session.begin()` в экшене падает «A transaction is already begun». Пиши в экшене
  и в конце `await session.commit()` — исключение до коммита всё равно откатит всё.
