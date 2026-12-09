# Mac Control (`mac_control`)

Интеграция для Home Assistant (HACS) для безопасного удалённого завершения приложений macOS через SSH, включая сохранение состояния виртуальных машин Parallels Desktop (`Suspend`) и закрытие `KeepingYouAwake` в последнюю очередь.

Репозиторий: [https://github.com/lybkov/mac_controle_ha](https://github.com/lybkov/mac_controle_ha)

## Возможности (v0.1.5)

- Настройка исключительно через GUI Home Assistant (`Config Flow` / `Options Flow` / `Reauth`).
- Поддержка нескольких компьютеров Mac с независимыми ключами, списками приложений и блокировками на уровне компьютера.
- Маскировка пароля в формах (`TextSelectorType.PASSWORD`) и сохранение текущего пароля при пустом поле в настройках.
- Подтверждение отпечатка SSH host key при первом подключении (TOFU), без `known_hosts=None`.
- Обнаружение приложений и их состояний (`running`, `stopped`, `not_installed`, `unknown`) без Python и агента на Mac (JXA через `/usr/bin/osascript`).
- Специальный обработчик Parallels Desktop (`prlctl suspend` всех работающих VM -> проверка -> закрытие Parallels -> обязательная 10-секундная проверка).
- Приоритет `close_last` для `KeepingYouAwake` / `Amphetamine`.
- Полная русская и английская локализация (`ru`, `en`).

## Пошаговая установка и настройка

### 1. Включение SSH на Mac
1. Откройте **Системные настройки → Основные → Общий доступ**.
2. Включите **Удалённый вход (Remote Login)** для пользователя, под которым открыта графическая сессия Mac.

### 2. Установка через HACS
1. В Home Assistant откройте **HACS → Integrations → ⋮ → Custom repositories**.
2. Добавьте `https://github.com/lybkov/mac_controle_ha`, категория **Integration**.
3. Установите **Mac Control** и перезапустите Home Assistant.

### 3. Добавление компьютера и выбор приложений
1. Перейдите в **Настройки → Устройства и службы → Добавить интеграцию → Mac Control**.
2. Введите название Mac, IP-адрес (или hostname), порт (`22`), логин и пароль.
3. Проверьте отображённый SHA-256 отпечаток SSH-сервера и подтвердите его.
4. Отметьте галочками приложения, которые должны завершаться, и нажмите **Отправить**.

## Пример автоматизации и HomeKit

### Автоматизация по расписанию

```yaml
alias: "Завершить рабочие приложения на Mac перед сном"
trigger:
  - platform: time
    at: "23:30:00"
action:
  - action: button.press
    target:
      entity_id: button.macbook_pro_quit_selected_apps
```

### Подключение к Apple Home (HomeKit) через вспомогательный переключатель

1. Создайте вспомогательный переключатель `input_boolean.macbook_pro_shutdown` (Настройки → Устройства и службы → Вспомогательные → Переключатель) и пробросьте его в интеграцию HomeKit.
2. Добавьте автоматизацию (запуск только при переходе `off -> on`, гарантированный сброс в `off` даже при ошибке):

```yaml
alias: "HomeKit: Завершить приложения MacBook Pro"
mode: single
trigger:
  - platform: state
    entity_id: input_boolean.macbook_pro_shutdown
    from: "off"
    to: "on"
action:
  - action: button.press
    target:
      entity_id: button.macbook_pro_quit_selected_apps
    continue_on_error: true
  - wait_template: "{{ is_state('binary_sensor.macbook_pro_operation_running', 'off') }}"
    timeout: "00:05:10"
    continue_on_error: true
  - action: input_boolean.turn_off
    target:
      entity_id: input_boolean.macbook_pro_shutdown
```

> [!NOTE]
> Стандартное хранилище `ConfigEntry` Home Assistant сохраняет параметры подключения (включая пароль) в JSON без шифрования на диске.

## Восстановление управления после прерванной операции

Причины перехода в защищённое состояние **`uncertain`** (датчик **Управление заблокировано** включён, управляющие команды запрещены, безопасный мониторинг работает):
- обрыв SSH, тайм-аут или исключение после отправки изменяющей состояние команды;
- отмена задачи или аварийный перезапуск Home Assistant во время выполнения операции;
- повреждение файла постоянного состояния;
- удаление и повторное добавление компьютера, находившегося в состоянии `uncertain`.

Порядок ручного восстановления:
1. Убедитесь, что Mac доступен по сети, предыдущая операция на компьютере завершилась и виртуальные машины не находятся в процессе сохранения состояния.
2. Нажмите кнопку **Восстановить управление** (`button.<mac>_recover_control`) — интеграция создаст запрос в разделе **Настройки → Система → Исправления (Repairs)**.
3. Откройте уведомление, отметьте подтверждение и нажмите **Отправить**. Интеграция повторно проверит SSH, состояния приложений и VM (работающие приложения и VM допустимы, переходные состояния запрещены) и разблокирует управление.

## Документация

- [AGENTS.md](AGENTS.md)
- [REQUIREMENTS.md](REQUIREMENTS.md)
- [ARCHITECTURE.md](ARCHITECTURE.md)
- [ROADMAP.md](ROADMAP.md)
- [reports/M1_5_REPORT.md](reports/M1_5_REPORT.md)
