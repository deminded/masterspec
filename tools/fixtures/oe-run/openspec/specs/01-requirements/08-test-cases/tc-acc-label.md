---
type: test-acceptance
slug: tc-acc-label
factory: label
criticality: low
owner: warehouse
status: actual
updated: 2026-12-27
---
# Предпросмотр надписи для набора

## Проверяет
- Функция -> fn-label, AC-01 и AC-02.
- Грани -> fn-label/OE-INPUT и -> fn-label/OE-EVIDENCE.

## Классификация
- scope: function
- objectives: [functional]
- path: happy

## Шаги выполнения
1. **Действие:** Запросите предпросмотр комплекта. <!-- step:preview -->
   **Тестовые данные:** надпись «Чай + мёд».
   **Ожидаемый результат:** сотрудник видит «Чай + мёд» и длину 9. -> fn-label#AC-01 -> fn-label#AC-02
