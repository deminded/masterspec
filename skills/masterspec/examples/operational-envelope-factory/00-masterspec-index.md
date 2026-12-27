---
type: masterspec-index
factory: oe-example
updated: 2026-12-17
---
# Индекс фабрики oe-example

## 1. Паспорт
- Фабрика: oe-example (учебный фрагмент).
- Раскладка (layout): openspec.
- Владелец: notification-qa.
- Статус описания: черновик. Условия и численные пороги взяты для демонстрации.

## 3. Слой требований

### 3.2. Функции АС/ФП
 - `01-requirements/02-functions/fn-calculate-checksum.md` # Вычислить контрольную сумму
 - `01-requirements/02-functions/fn-send-notification.md` # Отправить уведомление

### 3.3. Нефункциональные требования
 - `01-requirements/03-nfr/nfr-notification.md` # Эксплуатация отправки уведомлений

### 3.5. Диаграмма окружения и функциональная диаграмма
 - `01-requirements/05-landscape/context-oe-example.md` # Окружение

### 3.8. Приёмочные тесты
 - `01-requirements/08-test-cases/tc-acc-checksum.md` # Повторяемость контрольной суммы
 - `01-requirements/08-test-cases/tc-acc-notification-retry.md` # Повтор после временной недоступности
 - `01-requirements/08-test-cases/tc-acc-notification-source.md` # Отказ неизвестному отправителю
 - `01-requirements/08-test-cases/tc-acc-notification-volume.md` # Сохранность заданий после простоя
 - `01-requirements/08-test-cases/tc-acc-send-notification.md` # Приём и доставка

## 4. Слой спецификаций

### 4.2. Сценарии
 - `02-specifications/02-scenarios/scn-send-notification.md` # Отправить уведомление

### 4.5. Внешние API
 - `02-specifications/04-apis/external/api-notification-channel.md` # Канал уведомлений

### 4.8. Профили нагрузки
 - `02-specifications/07-load-profiles/lp-send-notification.md` # Профиль отправки уведомлений

### 4.9. Интеграционные тесты и каталоги отказов
 - `02-specifications/08-test-cases/tc-flt-send-notification.md` # Каталог отказов
 - `02-specifications/08-test-cases/tc-int-channel-error.md` # Техническая ошибка доступного канала
 - `02-specifications/08-test-cases/tc-int-channel-unavailable.md` # Недоступность публикации
 - `02-specifications/08-test-cases/tc-int-channel-unknown-outcome.md` # Потеря ответа после публикации
 - `02-specifications/08-test-cases/tc-int-channel-duplicate.md` # Повтор одного задания
 - `02-specifications/08-test-cases/tc-int-channel-restart.md` # Восстановление после перезапуска
 - `02-specifications/08-test-cases/tc-int-notification-contract.md` # Контракт конечного подтверждения
 - `02-specifications/08-test-cases/tc-int-notification-load.md` # Разбор очереди после простоя
 - `02-specifications/08-test-cases/tc-int-send-notification.md` # Принятие и подтверждение доставки

## 7. Белые пятна и открытые вопросы
Пример демонстрирует один путь доставки и внутреннюю функцию. Средства запуска,
фактические измерения и доступность стендов требуют отдельной проверки.
