# Целевая архитектура интеграции Mac Control (`mac_control`)

## 1. Общая схема компонентов

```
Home Assistant (Config Flow / Options Flow / Entities)
        │
        ▼
MacControlCoordinator (координатор операций и блокировки от повторного запуска)
        ├──► AppDiscovery (получение списка и статусов приложений по SSH)
        ├──► AppHandlerRegistry (реестр приоритетных обработчиков)
        │       ├── [Priority 1] ParallelsHandler (com.parallels.desktop.console)
        │       ├── [Priority 2] StandardAppHandler (обычные GUI-приложения)
        │       └── [Priority 3] SleepInhibitorHandler (Amphetamine, KeepingYouAwake и др.)
        └──► MacSSHClient (AsyncSSH: подключение, host key verification, тайм-ауты)
                    │
                    ▼
             macOS Host(s) (SSH / Remote Login)
```

## 2. Реализованные модули интеграции (`custom_components/mac_control/`)

- `__init__.py`, `const.py`, `models.py`, `exceptions.py`, `state_store.py`: инициализация, миграция (`v1 -> v2`), постоянное хранение `HostControlState` (`Store` с `_write_lock` и защитой `seq` от поздних устаревших записей), сохранение защитной блокировки при удалении `uncertain`-устройства, `validate_vm_state()`, освобождение SSH-ресурсов при ошибке `async_setup_entry`.
- `config_flow.py`, `repairs.py`: `MacControlConfigFlow` (`VERSION = 2`), `MacControlOptionsFlow` и `MacControlRepairFlow` (обязательное явное ручное подтверждение восстановления).
- `ssh_client.py` (`MacSSHClient`): `asyncssh` с `import_known_hosts`, ожиданием `_conn_lock` в пределах общего `deadline`, `fetch_host_key()`, `check_capabilities()`.
- `discovery.py` (`AppDiscovery`): zero-Python JXA (`running`, `stopped`, `not_installed`, `unknown`).
- `handlers/` (`BaseAppHandler`, `AppHandlerRegistry`, `ParallelsHandler`, `StandardAppHandler`, `SleepInhibitorHandler`): строгий разбор `lsappinfo`, строгий regex `prlctl status` + `validate_vm_state()`, обязательный полный алгоритм Parallels (включая 10 с проверку даже при закрытом GUI).
- `operation_manager.py` (`OperationManager`): состояния `ready`/`running`/`uncertain`/`recovering`, сохранение в `Store` с учётом `deadline` до первой изменяющей команды, атомарный `_transition_to_ready()` (коммит `ready` только после подтверждения записи, сохранение контекста при сбое), `_save_state_bounded(deadline)`, единый `_finalize_exception()`, `recover_control()` только с явным ручным подтверждением и проверкой `prlctl`.
- `coordinator.py` (`MacControlCoordinator`): безопасный мониторинг без автоматического снятия `uncertain`, интеграция с Repairs API.
- `binary_sensor.py`, `sensor.py`, `button.py`, `strings.json`, `translations/{en,ru}.json`: устройства, сущности и локализация.
