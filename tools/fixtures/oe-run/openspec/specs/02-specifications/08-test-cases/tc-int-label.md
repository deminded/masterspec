---
type: test-integration
slug: tc-int-label
factory: label
criticality: low
owner: warehouse
status: actual
updated: 2026-12-27
---
# Предпросмотр в редакторе

## Проверяет
- Сценарий -> scn-label и функция -> fn-label.

## Классификация
- scope: integration
- objectives: [functional]
- path: happy
- techniques: [contract]
- impact: isolated

## Поверхности
| Шаг | Роль | Поверхность | Условие |
|---|---|---|---|
| text | stimulate | -> api-label/preview | Надпись с плюсом и пробелами |
| length | observe | -> api-label/preview | Длина той же надписи |

## Шаги выполнения
1. **Действие:** Передайте надпись на предпросмотр. <!-- step:text -->
   **Тестовые данные:** «Чай + мёд».
   **Ожидаемый результат:** ответ содержит исходную надпись «Чай + мёд». -> fn-label#AC-01 -> fn-label/OE-INPUT

2. **Действие:** Проверьте длину надписи в ответе. <!-- step:length -->
   **Тестовые данные:** надпись «Чай + мёд».
   **Ожидаемый результат:** длина равна 9, включая пробелы и плюс. -> fn-label#AC-02 -> fn-label/OE-EVIDENCE
