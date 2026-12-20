---
type: scenario
notation: yaml-graph
slug: scn-validation
factory: demo
status: draft
owner: example
criticality: high
updated: 2026-12-20
---
# Проверка запроса списка

## Последовательность шагов

1. Клиент с правом чтения запрашивает список.
2. Сервис проверяет размер страницы по -> alg-page.
3. При превышении предела сервис сообщает об отказе и регистрирует его причину в срок -> nfr-demo.
