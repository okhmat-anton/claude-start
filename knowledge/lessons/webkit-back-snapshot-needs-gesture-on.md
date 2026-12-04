---
name: webkit-back-snapshot-needs-gesture-on
description: Белый экран при свайпе «назад» в WKWebView — снимки есть, только пока жест включён: выключай распознаватели края, а не свойство
stack: [capacitor]
status: candidate
created: 2026-12-03
seen_in: [babber-music]
triggers:
  keywords: [allowsBackForwardNavigationGestures, свайп назад белый экран, WKWebView back gesture, UIScreenEdgePanGestureRecognizer, Capacitor iOS назад]
  commands: []
  errors: [allowsBackForwardNavigationGestures]
  paths: ["ios/App/App/*.swift"]
---
# Белый экран при свайпе «назад» в WKWebView: снимки страниц WebKit делает, только пока allowsBackForwardNavigationGestures включён — выключай распознаватели края, а не свойство

Контекст: в гибридном приложении iOS (WKWebView, Capacitor) системный свайп «назад» от края включали и выключали
свойством `allowsBackForwardNavigationGestures` по состоянию экрана (открыта шторка, корень вкладки). Под пальцем
вместо прошлого экрана был белый, потом страница подгружалась: WebKit снимает страницу для жеста, только пока свойство
включено, — снимков экранов, пройденных с выключенным жестом, у него нет.

Урок:
- Свойство `allowsBackForwardNavigationGestures` держи включённым всегда; «выключить жест» — это
  `isEnabled = false` у `UIScreenEdgePanGestureRecognizer` среди `webView.gestureRecognizers` (запасной путь —
  само свойство, если распознавателей не нашлось).
- Вернувшийся экран SPA рисуй сразу из памяти последних данных и обновляй тихо — иначе после снимка мелькает «Loading».
- Признак: белый экран или пустой фон под пальцем при свайпе назад только на части экранов.
