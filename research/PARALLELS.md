# Исследование Parallels Desktop (`prlctl`)

## 1. Результаты проверки CLI на тестовом Mac

Проверено скриптом [check_parallels.py](file:///Users/andrey/Develop/mac_controle_ha/research/scripts/check_parallels.py) (только чтение):
- Расположение CLI: `/usr/local/bin/prlctl`
- Версия: `prlctl version 27.0.3 (58680)`
- Bundle ID приложения: `com.parallels.desktop.console` (`/Applications/Parallels Desktop.app`)
- Обнаружена 1 виртуальная машина:
  - `uuid`: `591cf88d-c8da-48c1-9244-bd239fe3ac7e`
  - `name`: `Windows 11`
  - `status` (из `prlctl list -a -j`): `running`
  - `prlctl status "{591cf88d-c8da-48c1-9244-bd239fe3ac7e}"`: `VM {591cf88d-c8da-48c1-9244-bd239fe3ac7e} exist running`

## 2. Поддержка редакций и доступность через SSH

- Утилита `prlctl` входит в состав Parallels Desktop (включая Pro / Business Edition; в Standard Edition CLI-управление виртуальными машинами может быть ограничено — необходимо учитывать при проверке `prlctl list -a -j` и корректно обрабатывать код возврата/сообщение об ошибке).
- `/usr/local/bin/prlctl` доступен обычному пользователю без `root` и `sudo`. При вызове через неинтерактивный SSH может потребоваться явный путь `/usr/local/bin/prlctl` (если `/usr/local/bin` отсутствует в default `PATH` SSH-сессии).
- Управление по UUID работает надёжно и не зависит от пробелов/кириллицы в имени VM.
- Команда `prlctl suspend "<VM_UUID>"` сохраняет состояние RAM и устройств на диск на уровне гипервизора, **не взаимодействуя с гостевой ОС** (Windows не получает сигнал завершения работы и не показывает диалоги закрытия программ).

## 3. Формат данных и состояния виртуальных машин

`prlctl list -a -j` возвращает JSON-массив объектов:
```json
[
  {
    "uuid": "591cf88d-c8da-48c1-9244-bd239fe3ac7e",
    "status": "running",
    "ip_configured": "-",
    "name": "Windows 11"
  }
]
```

Таблица обработки состояний:

| Состояние (`status`) | Действие | Примечание |
| --- | --- | --- |
| `running` | Выполнить `prlctl suspend "<UUID>"` и ждать `suspended` | Основной рабочий сценарий |
| `stopped` | Пропустить | VM уже выключена |
| `suspended` | Пропустить | Состояние уже сохранено |
| `paused` | Проверить / выполнить `prlctl suspend "<UUID>"` | В Parallels `suspend` из `paused` переводит VM в `suspended` (требует подтверждения в M4 или с разрешением пользователя) |
| `suspending`, `stopping`, `starting`, `pausing`, `resuming` | Ожидать завершения переходного состояния с тайм-аутом | Polling через `prlctl status` / `prlctl list -a -j` |
| Любое неизвестное / ошибка | Прервать операцию | Parallels Desktop и KeepingYouAwake/Amphetamine остаются открытыми |

## 4. Алгоритм безопасного завершения Parallels Desktop

1. Получить список всех VM: `/usr/local/bin/prlctl list -a -j`.
2. Если команда вернула ошибку или невалидный JSON — прервать операцию.
3. Для каждой VM в состоянии `running` (или переходном):
   - Если переходное — дождаться стабильного состояния.
   - Если `running` — выполнить `/usr/local/bin/prlctl suspend "<UUID>"`.
4. Ожидать (polling через `prlctl status "<UUID>"` каждые 1–2 сек), пока **все** обрабатываемые VM не перейдут в состояние `suspended`. Одного exit code `0` недостаточно.
5. Повторно выполнить `prlctl list -a -j` и убедиться, что ни одна VM не осталась в `running` или переходном состоянии.
6. Только после этого отправить корректный `quit` приложению `com.parallels.desktop.console` через `osascript` и дождаться его завершения.
7. При любой ошибке на шагах 1–6 — немедленно прервать сценарий, **не закрывать** Parallels Desktop и **не закрывать** приложения предотвращения сна (Amphetamine / KeepingYouAwake).

## 5. Результаты практической проверки по SSH (M0.2)

### Причина, по которой Parallels оставался открытым в M0.1
В M0.1 сразу после закрытия Parallels Desktop (`T13`) сценарий принудительно выполнял `open -b com.parallels.desktop.console` (`T14`) для проверки возобновления Windows, поэтому по завершении M0.1 Parallels оставался открытым. Кроме того, проверка закрытия опиралась только на `osascript is running` без независимой проверки процесса `prl_client_app` и 10-секундной паузы.

### Финальная проверка в M0.2 ([m02_shutdown.py](file:///Users/andrey/Develop/mac_controle_ha/research/scripts/m02_shutdown.py))
- **Динамическое обнаружение (F13, F14)**: `/usr/local/bin/prlctl list -a -j` со строгой проверкой `exit_status == 0`, JSON и обязательных полей (`uuid`, `status`, `name`).
- **Suspend и повторная проверка**: `prlctl suspend` перевёл `Windows 11` в `suspended`, повторный `prlctl list -a -j` подтвердил безопасное состояние всех VM.
- **Устойчивое закрытие Parallels (F12, F15, F18)**: AppleScript `quit` закрыл `com.parallels.desktop.console` (`method: "applescript"`), независимая проверка (`NSWorkspace` + `lsappinfo` + `pgrep prl_client_app`) подтвердила отсутствие GUI-приложения как сразу, так и **через 10 секунд** (`parallels_running_after_10s: false`). Фоновые службы (`prl_disp_service`, `prl_naptd`) не затрагиваются.
- **Без повторного запуска**: Parallels Desktop, Windows 11 и KeepingYouAwake после финального сценария не запускались.
- **Повторный запуск при закрытых приложениях (T09)**: отработал с `already_stopped: true`, без запуска Parallels или VM.
