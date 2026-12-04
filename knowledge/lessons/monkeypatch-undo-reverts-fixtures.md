---
name: monkeypatch-undo-reverts-fixtures
description: monkeypatch.undo() в тесте откатывает и подмены фикстур conftest — возвращай одну подмену setattr'ом
stack: [python]
status: candidate
created: 2026-12-04
seen_in: [babber-music]
triggers:
  keywords: [monkeypatch.undo, conftest, фикстура, подмена]
  commands: []
  errors: []
  paths: []
---
# monkeypatch.undo() откатывает и фикстуры

Контекст: тест вернул свою подмену через `monkeypatch.undo()` — откатились и подмены фикстур conftest, сделанные
тем же `monkeypatch` (временная папка хранилища, настройки), и следующий шаг теста писал в настоящую папку.

Урок:
- Возвращай одну подмену явным `monkeypatch.setattr(obj, name, прежнее)`; `monkeypatch.undo()` внутри теста не
  вызывай — он общий с фикстурами.
- Признак: в conftest автоматическая фикстура принимает `monkeypatch` и подменяет пути или настройки.
