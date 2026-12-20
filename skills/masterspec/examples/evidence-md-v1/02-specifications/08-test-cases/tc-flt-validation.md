---
type: test-fault-catalog
slug: tc-flt-validation
factory: demo
status: draft
owner: example
criticality: high
coverage: pairwise
derived_from_scenario: -> scn-validation
updated: 2026-12-20
---
# Отказ при проверке запроса

Сценарий -> scn-validation. В этом фрагменте разбирается один отказ до обращения к другим компонентам.

## Матрица отказов

| fault-id | Точка инъекции | Модус | Состояние прочих | Ожидаемый результат | Источник результата | Реализуемость | TC |
|---|---|---|---|---|---|---|---|
| FLT-003 | Размер страницы | business-reject | healthy | HTTP 403 из-за недопустимого размера страницы | -> alg-page#rule-9 | feasible | -> tc-int-demo |
