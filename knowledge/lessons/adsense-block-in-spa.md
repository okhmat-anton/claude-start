---
name: adsense-block-in-spa
description: AdSense в SPA: место точного размера занять сразу, data-ad-status=unfilled прячет блок, код — только бесплатным; проверка — образцовым номером Google
stack: [web-ui, vue]
status: candidate
created: 2026-12-22
seen_in: [babber-music]
triggers:
  keywords: [adsense, adsbygoogle, баннер на сайте, data-ad-status, unfilled, googlefc, согласие на рекламу, реклама в spa]
  commands: []
  errors: ['No slot size for availableWidth']
  paths: []
---
# Баннер AdSense в одностраничном приложении

Контекст: блок рекламы внутри страниц Vue-сайта; подписчику код Google грузить нельзя вовсе.

Урок:
- Размер выбери сам по ширине места (728×90, 468×60, 320×100) и дай его `<ins>` до загрузки: страница не прыгает.
- После вставки — `adsbygoogle.push({})`; ответ — атрибут `data-ad-status` (`MutationObserver`): `unfilled` — убрать весь
  блок с подписью; скрипт не загрузился (блокировщик) — тоже убрать.
- Скрипт вставляй кодом, когда ясно, что человек без подписки; на свой стенд — нарисованный блок, без запроса к Google.
- Согласие в Европе показывает сам код Google; «передумать» — `googlefc.callbackQueue.push({ CONSENT_API_READY: () =>
  googlefc.showRevocationMessage() })`, нужна ли ссылка — `gdprApplies` из `__tcfapi`.
- «Auto ads» в кабинете выключи: Google поставит рекламу к кнопкам. Подпись над блоком — «Advertisements».
- Живую проверку делай образцовым издателем Google `ca-pub-3940256099942544`: настоящий ответ «рекламы нет», свой счёт цел.
