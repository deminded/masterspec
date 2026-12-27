---
type: test-integration
slug: tc-int-channel-restart
factory: oe-example
status: draft
criticality: medium
owner: notification-qa
updated: 2026-12-17
---
# Восстановление после перезапуска

## Проверяет
Сценарий -> scn-send-notification, шаг 2. История -> fn-send-notification/OE-EVIDENCE.

## Классификация
- scope: integration
- objectives: [resilience, data-integrity]
- path: recovery
- techniques: [state-transition]
- impact: isolated

## Условия и границы проверки
Изолированная отправка через управляемую модель канала. Остальные участники исправны.

## Поверхности
| Шаг | Роль | Поверхность | Условие |
|---|---|---|---|
| submit | stimulate | -> scn-send-notification | Публикация подтверждена каналом, отправитель перезапущен до обновления истории |
| reconcile | observe | -> fn-send-notification/OE-EVIDENCE | История и число доставок для одного номера |

## Шаги выполнения
1. **Действие:** Передайте задание в заданных условиях. <!-- step:submit -->
   **Тестовые данные:** CRM, N7. Публикация подтверждена каналом, отправитель перезапущен до обновления истории.
   **Ожидаемый результат:** канал принял исходный номер N7.

2. **Действие:** Сверьте историю с результатом у получателя. <!-- step:reconcile -->
   **Тестовые данные:** N7, с момента первой попытки.
   **Ожидаемый результат:** После сверки истории канала номер получает конечный статус, повторной доставки нет. -> tc-flt-send-notification/FLT-005 -> fn-send-notification/OE-RESILIENCE
