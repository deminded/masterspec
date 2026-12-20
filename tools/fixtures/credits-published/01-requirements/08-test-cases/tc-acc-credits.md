---
type: test-acceptance
slug: tc-acc-credits
criticality: low
factory: billing
status: actual
---
# Отображение баланса

## Проверяет
- Функция: -> fn-credits
- AC: AC-01

## Классификация
- scope: function
- objectives: [functional]
- path: happy

## Шаги выполнения
1. **Действие:** Запросите баланс. <!-- step:zero -->
   **Тестовые данные:** Баланс -2.
   **Ожидаемый результат:** Отображается баланс 0. -> fn-credits#AC-01

2. **Действие:** Запросите баланс для каждого значения. <!-- step:nonnegative -->
   **Тестовые данные:** Баланс 0 и 2.
   **Ожидаемый результат:** Отображаются 0 и 2 соответственно. -> fn-credits#AC-01
