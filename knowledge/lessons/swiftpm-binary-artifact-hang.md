---
name: swiftpm-binary-artifact-hang
description: xcodebuild виснет на загрузке бинарных пакетов SwiftPM (Capacitor.xcframework) — zip curl-ом в кэш swiftpm/artifacts, затем -resolvePackageDependencies
stack: [any]
status: candidate
created: 2026-12-02
seen_in: [babber-music]
triggers:
  keywords: [xcodebuild, SwiftPM, xcframework, capacitor-swift-pm, зависла сборка, Checking out, cap sync ios]
  commands: ['xcodebuild', 'npx cap (sync|add|run) ios']
  errors: ['Checking out .* of package', 'Unable to find a device matching the provided destination']
  paths: ['ios/App/CapApp-SPM/**', '**/Package.swift']
---
# xcodebuild виснет на скачивании бинарных пакетов SwiftPM — положи zip в кэш сам

Контекст: первая сборка iOS-проекта Capacitor через SwiftPM в среде агента 10 минут стояла на «Checking out … of
package capacitor-swift-pm» при 0 % процессора: git-часть пакета скачалась, бинарные цели (Capacitor.xcframework,
Cordova.xcframework с релизов GitHub) — нет. curl тот же адрес скачивал за секунду.

Урок:
- Висит больше пары минут на «Checking out» без нагрузки — останови сборку и скачай бинарные цели curl-ом прямо
  в кэш SwiftPM: `~/Library/Caches/org.swift.swiftpm/artifacts/<адрес, где : / . - заменены на _>` (адреса —
  строки `url:` в Package.swift пакета, `SourcePackages/checkouts/<пакет>`); контрольную сумму SwiftPM сверит сам.
- Потом `xcodebuild -resolvePackageDependencies` отдельным коротким шагом и только затем сборка — зависание видно
  за минуту, а не за десять.
- Назначение сборки — по id устройства из свежей среды (`xcrun simctl list devices available`): имя без OS
  ищется в `OS:latest`, и модель, которая есть только в старой среде, даёт «Unable to find a device».
- Признак заранее: первая сборка проекта со SwiftPM-зависимостями, у которых есть binaryTarget.
