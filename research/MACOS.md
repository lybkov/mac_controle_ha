# Исследование управления приложениями macOS

## 1. Сравнение механизмов обнаружения приложений

| Механизм | Плюсы | Минусы | Вердикт |
| --- | --- | --- | --- |
| **JXA (`osascript -l JavaScript`) + `NSWorkspace`** | Штатный инструмент macOS, нативный JSON, точный `bundleIdentifier`, `localizedName`, `activationPolicy` (отделяет GUI `0` и меню-бар `1` от фоновых `2`), поддержка кириллицы, не запускает приложения, не требует TCC Automation | Показывает только запущенные приложения | **Выбран для определения `running`** |
| **Сканирование `/Applications`, `~/Applications`, `/System/Applications` + `plistlib`** | Находит все установленные `.app` (включая вложенные каталоги вроде `CrossOver/` и `1cv8.localized/`), читает `CFBundleIdentifier` и `CFBundleDisplayName` напрямую из `Info.plist`, работает быстро и детерминированно | Не видит запущенные приложения вне стандартных папок (дополняется данными `NSWorkspace`) | **Выбран для списка установленных приложений** |
| `lsappinfo list` | Быстрый CLI-вывод без TCC, показывает PID и `bundleID` | Текстовый формат, сложнее парсить; только запущенные процессы | Резервный источник |
| `mdfind` (Spotlight) | Находит `.app` по всей системе | Зависит от индексации Spotlight, возвращает много служебных `.app` внутри фреймворков | Не выбран |
| `System Events` (AppleScript) | Стандартный AppleScript | Требует TCC Automation, медленнее, хуже работает с локализованными/фоновыми приложениями | Не выбран |

## 2. Результаты эксперимента (`discover_apps.py` — zero-Python через SSH)

Скрипт [discover_apps.py](file:///Users/andrey/Develop/mac_controle_ha/research/scripts/discover_apps.py) передаёт чистый JXA-код на вход `/usr/bin/osascript -l JavaScript -` по SSH, **не требуя Python или сторонних утилит на управляемом Mac** (F11, T21):
- На тестовом Mac по SSH обнаружено **115 уникальных приложений** (115 уникальных `bundle_id`, 9 запущенных), формат ответа соответствует спецификации (`applications[]` с полями `handler`, `close_last`).
- Корректно обработаны пробелы и кириллица (`"Терминал"`, `"/Users/andrey/Applications/CrossOver/Базис.WorkPlace/Клиент Базис.WorkPlace.app"`).
- Отфильтрованы внутренние helper-бандлы Parallels (`com.parallels.vm`, `com.parallels.winapp.<uuid>.VM`) и критические системные компоненты (`/System/Library/...`, `Finder`, `Dock`, `loginwindow`, `WindowManager` и др.).
- Приложения меню-бара (`activationPolicy == 1`), такие как `KeepingYouAwake` (`info.marcel-dierkes.KeepingYouAwake`), обнаруживаются с флагом `"close_last": true`.

## 3. Определение состояния и безопасное завершение по Bundle ID

### Проверка состояния без запуска (T05, T07)
Проверено на незапущенном приложении `com.apple.Chess`:
```bash
osascript -e 'application id "com.apple.Chess" is running'
# Вывод: false (процесс Chess не запускался)
```

### Безопасное завершение без случайного запуска (T06, T07)
Чтобы исключить запуск уже закрытого приложения при отправке `quit`, используется guard-условие:
```applescript
if application id "<BUNDLE_ID>" is running then
    tell application id "<BUNDLE_ID>" to quit
end if
```
Проверено на `com.apple.Chess`: команда завершилась с кодом `0`, приложение не запустилось.

### Проверка фактического завершения и обработка диалогов
- После отправки `quit` интеграция выполняет polling статуса (`application id "<BUNDLE_ID>" is running` или JXA `NSWorkspace`) с шагом 0.5–1.0 сек до наступления тайм-аута (например, 15–30 сек).
- Если приложение показывает модальный диалог сохранения документа или подтверждения выхода, оно остаётся `running = true` до истечения тайм-аута; интеграция фиксирует ошибку тайм-аута и **не применяет** принудительное завершение (`kill`/`pkill`).

## 4. Результаты практической проверки по SSH (M0.1–M0.2)

Проверено через SSH в [m02_shutdown.py](file:///Users/andrey/Develop/mac_controle_ha/research/scripts/m02_shutdown.py) с передачей AppleScript/JXA через `stdin` (`/usr/bin/osascript -` / `-l JavaScript -`):
- **Проверка закрытия**: комбинируются два независимых источника — `NSWorkspace.sharedWorkspace.runningApplications` (`terminated === false`) и `/usr/bin/lsappinfo find bundleID=<bid>` (плюс `pgrep -f prl_client_app` для Parallels).
- **Основной способ закрытия**: AppleScript `if application id "<bid>" is running then tell application id "<bid>" to quit` с резервным штатным `NSRunningApplication.terminate()` (без `forceTerminate()`).
- **KeepingYouAwake (`info.marcel-dierkes.KeepingYouAwake`)**: закрывается последним только после успешного завершения всех предыдущих этапов (`running: false`), при ошибках не закрывается.
- **Идемпотентность (T08, T09)**: повторный запуск при уже закрытых приложениях возвращает `already_stopped: true` и не запускает приложения.
