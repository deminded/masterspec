---
type: test-integration
slug: tc-int-channel-duplicate
factory: oe-example
status: draft
criticality: medium
owner: notification-qa
updated: 2026-12-17
---
# Повтор одного задания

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
| submit | stimulate | -> scn-send-notification | Повтор номера N6 после подтверждения первого приёма |
| reconcile | observe | -> fn-send-notification/OE-EVIDENCE | История и число доставок для одного номера |

## Шаги выполнения
1. **Действие:** Передайте задание в заданных условиях. <!-- step:submit -->
   **Тестовые данные:** CRM, N6. Повтор номера N6 после подтверждения первого приёма.
   **Ожидаемый результат:** канал принял исходный номер N6.

2. **Действие:** Сверьте историю с результатом у получателя. <!-- step:reconcile -->
   **Тестовые данные:** N6, с момента первой попытки.
   **Ожидаемый результат:** У получателя одно уведомление, второй записи о доставке нет. -> tc-flt-send-notification/FLT-004 -> fn-send-notification/OE-RESILIENCE
