---
type: test-fault-catalog
slug: tc-flt-send-notification
factory: oe-example
status: draft
criticality: medium
coverage: dependent-pairs
derived_from_scenario: -> scn-send-notification
derived_from_apis: [-> api-notification-channel]
updated: 2026-12-17
---
# Каталог отказов: отправка уведомления

## Область
- Сценарий: -> scn-send-notification
- Функция: -> fn-send-notification
- API: -> api-notification-channel
- Стратегия покрытия: dependent-pairs

## Матрица отказов
| fault-id | Точка инъекции (шаг → api) | Модус | Состояние прочих | Ожидаемый результат | Источник результата | Реализуемость | TC |
|---|---|---|---|---|---|---|---|
| FLT-000 | — | happy-path | healthy | Статусы «принято» и «доставлено» различимы | -> scn-send-notification | feasible | -> tc-int-send-notification |
| FLT-001 | шаг 2 → -> api-notification-channel/publishNotification | unavailable | healthy | История показывает «ожидает повтора» и причину недоступности | -> scn-send-notification | feasible | -> tc-int-channel-unavailable |
| FLT-002 | шаг 2 → -> api-notification-channel/publishNotification | tech-error | healthy | История показывает «ожидает повтора» и техническую причину | -> scn-send-notification | feasible | -> tc-int-channel-error |
| FLT-003 | шаг 2 → -> api-notification-channel/publishNotification | unknown-outcome | healthy | В истории указан статус «ожидает сверки», доставка не заявлена | -> scn-send-notification | feasible | -> tc-int-channel-unknown-outcome |
| FLT-004 | шаг 2 → -> api-notification-channel/publishNotification | duplicate | healthy | У получателя одно уведомление, второй записи о доставке нет | -> scn-send-notification | feasible | -> tc-int-channel-duplicate |
| FLT-005 | шаг 2 → -> api-notification-channel/publishNotification | restart | healthy | После сверки истории канала номер получает конечный статус, повторной доставки нет | -> scn-send-notification | feasible | -> tc-int-channel-restart |

## Сводка генерации
- Строк всего: 6
- Результат взят из спецификации: 6
- TC-TODO: 0
- Infeasible с причиной: 0
- Покрыто tc-int: 6
- Deferred: 0
