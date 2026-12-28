---
type: test-fault-catalog
slug: tc-flt-<scenario-slug>
factory: <factory-slug>
status: draft            # actual только без TC-TODO и непокрытых feasible-строк
criticality: <high | medium | low>
owner: <team or person>
coverage: <single-fault | dependent-pairs | pairwise>
derived_from_scenario: -> scn-<slug>
derived_from_apis: [-> api-<slug>]
updated: YYYY-MM-DD
---
# Каталог отказов: <сценарий>

<!-- СЛОЙ: спецификации. Один каталог на один scn с вызовами API или внутренними границами.
     Детерминированная основа — точки вызова scn + модусы api; результат только из явной
     ветки scn/alg/api, НФТ или правила, иначе TC-TODO. Criticality задаёт минимум глубины:
     low=single-fault, medium=dependent-pairs, high=pairwise.
     Каталог задаёт состояния и исходы. Шаги воздействия и восстановления
     находятся в tc-int, доступность на стендах — в плане. Сохраняй восемь
     колонок и ID строк. Не переиспользуй ID для другого отказа. -->

## Область
- Сценарий: -> scn-...
- Функция: -> fn-...
- API: -> api-...
- Стратегия покрытия: single-fault / dependent-pairs / pairwise

## Матрица отказов
<!-- Для каждой точки обязательны unavailable и tech-error. Для [write] добавь
     unknown-outcome, duplicate, restart. Для операции с кодами, включая чтение,
     добавь unknown-code и business-reject:CODE на каждый код операции.
     Каждый вызов учитывается отдельно. Для внутренней границы пиши «шаг N → internal:history».
     Формат ID для всех нотаций — ../references/scenario-coverage.md. FLT-000 — happy path.
     В результате укажи границу наблюдения. При разных границах и результатах
     выдели отдельные строки. Шаг проверяющего кейса ссылается на свою строку FLT.
     `TC` содержит -> tc-int-* либо `DEFERRED — <владелец, причина, срок>`; для codegen_ready
     deferred и TC-TODO блокируют. -->
| fault-id | Точка инъекции (шаг → операция) | Модус | Состояние прочих | Ожидаемый результат | Источник результата | Реализуемость | TC |
|---|---|---|---|---|---|---|---|
| FLT-000 | — | happy-path | healthy | <результат основного пути> | -> scn-... | feasible | -> tc-int-... |
| FLT-001 | шаг <N> → -> api-.../<operationId> | unavailable | healthy | <точный внешний и OE-EVIDENCE исход> | -> scn-... | feasible | -> tc-int-... |
| FLT-002 | шаг <N> → -> api-.../<operationId> | tech-error | healthy | <!-- TC-TODO: обработка не специфицирована --> | — | feasible | DEFERRED — <владелец, причина, срок> |

## Сводка генерации
- Строк всего:
- Результат взят из спецификации:
- TC-TODO:
- Infeasible с причиной:
- Покрыто tc-int:
- Deferred:

## Чек-лист O_T
- [ ] O_T1: все обязательные модусы для каждой точки с учётом операции, кодов и [read]/[write].
- [ ] O_T2: нет одинакового состояния с разными результатами (unique hit policy).
- [ ] O_T3: стратегия соответствует criticality; infeasible/deferred имеют предметную причину.
- [ ] O_T4: каждая строка резолвится в существующий шаг scn и его операцию API либо внутреннюю границу.
- [ ] O_T5: `derived_from_*` совпадает с текущими источниками; после их изменения каталог обновлён.
- [ ] O_T6. Каждая feasible-строка, включая FLT-000, ведёт к отдельному `tc-int-*`.
      В самой строке указаны наблюдаемый исход и ссылка на его источник в scn, alg, api, nfr или rules.
      Ожидаемый результат проверяющего шага содержит `-> tc-flt-<slug>/FLT-...`.
      TC-TODO и deferred блокируют codegen_ready.

## Связи
- Сценарий: -> scn-...
- Функция: -> fn-...
- API: -> api-...
- Интеграционные тесты: -> tc-int-...
