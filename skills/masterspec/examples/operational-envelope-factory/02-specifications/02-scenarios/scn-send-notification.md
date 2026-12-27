---
type: scenario
slug: scn-send-notification
factory: oe-example
status: draft
notation: yaml-graph
updated: 2026-12-17
---
# Сценарий: отправить уведомление

## Последовательность шагов
1. Принять валидное задание и зафиксировать статус «принято».
2. Передать уведомление договорному каналу. -> api-notification-channel/publishNotification [write]
3. Зафиксировать конечный статус канала в истории заказчика.

## Ошибки и таймауты
Если на шаге 2 публикация недоступна, показать «ожидает повтора» с причиной
«канал недоступен». Если доступный канал вернул техническую ошибку, показать
то же состояние с причиной «техническая ошибка». Срок задан в -> fn-send-notification,
пункт AC-02. Регистрация попытки описана в -> nfr-notification, пункт NFR-OBS-01.
Подтверждение приёма не означает доставки. Если ответ потерян, статус «ожидает сверки»
сохраняется до подтверждения. После перезапуска отправитель сверяет тот же номер
с историей канала. Повтор с тем же номером не порождает второго уведомления.

## Реализация контракта живой эксплуатации
| Грань | Владелец |
|---|---|
| -> fn-send-notification/OE-LOAD | -> lp-send-notification |
| -> fn-send-notification/OE-INPUT | этот сценарий |
| -> fn-send-notification/OE-EVIDENCE | этот сценарий |
| -> fn-send-notification/OE-SOURCES | этот сценарий |
| -> fn-send-notification/OE-SECURITY | этот сценарий |
| -> fn-send-notification/OE-RESILIENCE | этот сценарий |
| -> fn-send-notification/OE-DELIVERY | -> api-notification-channel |

## Проверка
- Интеграционный тест: -> tc-int-send-notification
- Отказы: -> tc-int-channel-unavailable и -> tc-int-channel-error
- Нагрузка: -> tc-int-notification-load
