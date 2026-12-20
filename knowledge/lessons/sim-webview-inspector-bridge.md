---
name: sim-webview-inspector-bridge
description: JS в WebView приложения в симуляторе iPhone — через сокет webinspectord_sim: сторы, роутер, нажатия скриптом без Safari и ручных касаний
stack: [any]
status: candidate
created: 2026-12-20
seen_in: [babber-music]
triggers:
  keywords: [симулятор, WebView, Capacitor, webinspectord, Safari Web Inspector, выполнить JS, Pinia в симуляторе, simctl]
  commands: ['xcrun simctl (launch|io|terminate)']
  errors: []
  paths: []
---
# JS в WebView приложения в симуляторе iPhone — скриптом через сокет webinspectord_sim

Контекст: проверки гибридного приложения в симуляторе (вход, переходы, плеер, подмена времени, кадры) нужно было
делать скриптом — без Safari Web Inspector и ручных касаний.

Урок:
- подключайся к сокету `/private/tmp/com.apple.launchd.*/com.apple.webinspectord_sim.socket`: сообщение — бинарный
  plist `{"__selector", "__argument"}` с длиной впереди (4 байта big-endian);
- путь: `_rpc_reportIdentifier:` → список приложений (Capacitor видно как `process-App`) → `_rpc_forwardGetListing:`
  → `_rpc_forwardSocketSetup:` → `_rpc_forwardSocketData:` с `Runtime.evaluate` (через `Target.sendMessageToTarget`,
  если страница отдаёт цель);
- промис инспектор не ждёт: итог клади в `window.__x` и забирай опросом;
- звук и всё, что требует касания, — `emulateUserGesture: true` в `Runtime.evaluate`;
- стор и роутер Vue — `document.querySelector("#app").__vue_app__.config.globalProperties`;
- кадр — `xcrun simctl io booted screenshot <файл>`;
- признак: «проверь в симуляторе», а нажимать пальцем некому.

```python
data = plistlib.dumps({"__selector": sel, "__argument": {**arg, "WIRConnectionIdentifierKey": conn}},
                      fmt=plistlib.FMT_BINARY)
sock.sendall(struct.pack(">I", len(data)) + data)
```
