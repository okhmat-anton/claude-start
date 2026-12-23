---
name: storekit-test-session-without-connect
description: Код StoreKit 2 проверяется без App Store Connect: маленький проект с .storekit и SKTestSession в симуляторе — покупка, отмена, возврат, продление
stack: [any]
status: candidate
created: 2026-12-22
seen_in: [babber-music]
triggers:
  keywords: [storekit, sktestsession, покупка в приложении, проверить подписку, песочница apple, нет товаров, app store connect]
  commands: []
  errors: ['SKError']
  paths: []
---
# Покупки Apple — проверить раньше, чем заведены товары

Контекст: код подписки на StoreKit 2 готов, а товаров и договора в App Store Connect ещё нет: настоящая песочница молчит.

Урок:
- Вынеси работу с магазином в отдельный тип без моста и экрана; в стороне собери маленький проект: этот файл, файл
  `.storekit` с товарами и тест с `SKTestSession` (`disableDialogs`, `clearTransactions`) — идёт в симуляторе из командной
  строки.
- Проверь покупку, «восстановить», отмену, возврат, продление и чек с меткой аккаунта (`appAccountToken`).
- Сервер проверяй отдельно: своя цепочка сертификатов с тем же строением и настоящий корень Apple по отпечатку.
- В отчёте честно: песочница Apple с настоящими товарами не проверена.
