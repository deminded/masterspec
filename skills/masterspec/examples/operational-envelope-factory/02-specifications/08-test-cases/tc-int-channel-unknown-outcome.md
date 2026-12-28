---
type: test-integration
slug: tc-int-channel-unknown-outcome
factory: oe-example
status: draft
criticality: medium
owner: notification-qa
updated: 2026-12-17
---
# Потеря ответа после публикации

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
| submit | stimulate | -> scn-send-notification | Канал принял уведомление, ответ потерян |
| reconcile | observe | -> fn-send-notification/OE-EVIDENCE | История и число доставок для одного номера |

## Шаги выполнения
1. **Действие:** Передайте задание в заданных условиях. <!-- step:submit -->
   **Тестовые данные:** CRM, N5. Канал принял уведомление, ответ потерян.
   **Ожидаемый результат:** канал принял исходный номер N5.

2. **Действие:** Сверьте историю с результатом у получателя. <!-- step:reconcile -->
   **Тестовые данные:** N5, с момента первой попытки.
   **Ожидаемый результат:** В истории указан статус «ожидает сверки», доставка не заявлена. -> tc-flt-send-notification/FLT-003 -> fn-send-notification/OE-RESILIENCE
