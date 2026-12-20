---
type: test-integration
slug: tc-int-demo
factory: demo
status: draft
owner: example
criticality: high
updated: 2026-12-20
evidence: md-v1
---
# Регистрация отказа при превышении размера страницы

## Классификация

- scope: integration
- objectives: [functional, observability]
- path: rejection
- techniques: [boundary-values]
- impact: isolated

## Поверхности

| Шаг | Роль | Поверхность | Условие |
|---|---|---|---|
| invalid-page | stimulate | -> alg-page/rule-9 | Вызов с правом чтения и заведомо превышенным размером страницы |

## Шаг invalid-page

Действие: Запросите список.

Данные: page_size=150

- response: HTTP 403 из-за недопустимого размера страницы. -> tc-flt-validation/FLT-003 -> alg-page#rule-9
- audit (зависит от response): В журнале аудита в срок НФТ записана та же причина для того же запроса. -> nfr-demo#NFR-AUDIT-01
