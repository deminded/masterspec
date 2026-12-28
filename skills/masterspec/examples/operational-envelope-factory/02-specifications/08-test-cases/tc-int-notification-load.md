---
type: test-integration
slug: tc-int-notification-load
factory: oe-example
status: draft
criticality: medium
owner: notification-qa
updated: 2026-12-17
---
# Проверка разбора очереди после простоя

## Проверяет
- Сценарий -> scn-send-notification, профиль -> lp-send-notification.
- Объём -> fn-send-notification/OE-LOAD, след -> fn-send-notification/OE-EVIDENCE.

## Классификация
- scope: integration
- objectives: [performance, data-integrity]
- path: recovery
- techniques: [load]
- impact: isolated

## Условия и границы проверки
Изолированный поток с очередью из 40 000 уникальных заданий после двух часов простоя.
Потоки CRM и billing равны. Канал доступен. Для вывода о сроке нужен полный объём.

## Поверхности
| Шаг | Роль | Поверхность | Условие |
|---|---|---|---|
| backlog | prepare | -> lp-send-notification | К началу обработки в очереди 40 000 заданий |
| peak | stimulate | -> lp-send-notification | Пиковый поток в первую минуту |
| drain | observe | -> fn-send-notification/OE-EVIDENCE | Множество номеров с конечным исходом |

## Шаги выполнения
1. **Действие:** Подготовьте очередь к моменту возобновления обработки. <!-- step:backlog -->
   **Тестовые данные:** 20 000 заданий CRM и 20 000 заданий billing за два часа простоя.
   **Ожидаемый результат:** в очереди 40 000 разных номеров из исходного перечня, конечных исходов ещё нет.

2. **Действие:** Подайте пик при возобновлении обработки. <!-- step:peak -->
   **Тестовые данные:** 3 000 новых заданий за минуту, поровну от двух источников.
   **Ожидаемый результат:** приняты 3 000 новых номеров. -> fn-send-notification/OE-LOAD

3. **Действие:** Сравните номера заданий с конечным исходом с исходным множеством. <!-- step:drain -->
   **Тестовые данные:** 43 000 номеров, окно 30 минут от возобновления.
   **Ожидаемый результат:** к концу окна множества совпадают. -> nfr-notification#NFR-PERF-01 -> fn-send-notification#AC-01
