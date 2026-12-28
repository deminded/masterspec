---
type: test-integration
slug: tc-int-send-notification
factory: oe-example
status: draft
criticality: medium
owner: notification-qa
updated: 2026-12-17
---
# Интеграционный тест. Принятие и подтверждение доставки

## Проверяет
- Сценарий -> scn-send-notification, функция -> fn-send-notification.
- Внешний результат -> fn-send-notification/OE-EVIDENCE.

## Классификация
- scope: integration
- objectives: [functional]
- path: happy
- techniques: []
- impact: isolated

## Условия и границы проверки
Разрешённый отправитель, исправный канал. Порядок подтверждений соответствует
договорному каналу. Сам факт получения адресатом проверяется на сквозном пути.

## Поверхности
| Шаг | Роль | Поверхность | Условие |
|---|---|---|---|
| submit | stimulate | -> scn-send-notification | Одно задание от CRM |
| status | observe | -> fn-send-notification/OE-EVIDENCE | История отправки |

## Шаги выполнения
1. **Действие:** Отправьте одно задание. <!-- step:submit -->
   **Тестовые данные:** CRM v3 без необязательного поля, отправка N1, текст «Принято».
   **Ожидаемый результат:** отправитель аутентифицирован, задание принято без необязательного поля, конечного подтверждения ещё нет. -> fn-send-notification/OE-INPUT -> fn-send-notification/OE-SECURITY -> fn-send-notification/OE-SOURCES

2. **Действие:** Сверьте историю после конечного подтверждения канала. <!-- step:status -->
   **Тестовые данные:** N1, подтверждённая доставка.
   **Ожидаемый результат:** после «принято» появилось «доставлено», получатель видит «Принято». -> fn-send-notification/OE-EVIDENCE -> fn-send-notification/OE-DELIVERY -> tc-flt-send-notification/FLT-000 -> fn-send-notification#AC-02
