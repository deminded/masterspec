## Why

Сохранять копейки в итоговой сумме и предоставлять объяснимую разбивку налога.
Источник: native OpenSpec `quote-breakdown`, capability `pricing/quotes`.

## What Changes

### 2.1. MODIFIED
| # | Тип | Slug | Путь | Что меняется |
|---|-----|------|------|--------------|
| 1 | function | fn-calculate-quote | 01-requirements/02-functions/fn-calculate-quote.md | Точность, состав результата и AC |
| 2 | test-acceptance | tc-acc-taxed-quote | 01-requirements/08-test-cases/tc-acc-taxed-quote.md | Ожидаемый результат AC-01 |
| 3 | component | cmp-quote-policy | 02-specifications/01-components/cmp-quote-policy.md | Состав выхода возможности |

### 2.2. ADDED
| # | Тип | Slug | Путь | Шаблон |
|---|-----|------|------|--------|
| 1 | test-acceptance | tc-acc-quote-breakdown | 01-requirements/08-test-cases/tc-acc-quote-breakdown.md | tpl-test-acceptance.md |

### 2.3. REMOVED
Нет изменений.

## Impact

Новый приёмочный тест ссылается на fn-calculate-quote в пределах требований.
Компонент сохраняет ссылку вверх на функцию. Обратных ссылок нет.
