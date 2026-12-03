---
name: testclient-other-address-patch
description: Другой адрес в тесте FastAPI — подмена client_ip в модуле контроллера, а не второй TestClient (свой цикл событий ломает async-базу)
stack: [fastapi]
status: candidate
created: 2026-12-03
seen_in: [babber-music]
triggers:
  keywords: [TestClient, client=, другой адрес, другой IP, attached to a different loop, asyncpg, client_ip]
  commands: [pytest]
  errors: [attached to a different loop, connection was closed in the middle of operation]
  paths: [tests/*.py]
---
# Другой адрес в тесте FastAPI — подмена client_ip, а не второй TestClient

Контекст: тест «с другого адреса вход открыт» создавал второй `TestClient(app, client=("203.0.113.9", 50000))`.
Запросы второго клиента шли в его собственном цикле событий, а пул async-соединений базы принадлежал циклу первого
клиента: `RuntimeError … attached to a different loop` и обрыв соединений в teardown.

Урок:
- Другой сетевой адрес — `monkeypatch.setattr(<модуль контроллера>, "client_ip", lambda request: "203.0.113.9")`:
  модуль импортировал функцию к себе, подменять нужно там, где её зовут.
- Второй `TestClient` без `with` не запускает lifespan и живёт в своём цикле — с async-движком базы так нельзя.
- Признак: в тесте второй TestClient рядом с фикстурой `client`, и падение с «different loop» или
  «connection was closed in the middle of operation».
