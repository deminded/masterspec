---
type: route-run
factory: <factory-slug>
flow: generation | change        # генерация (derive) | изменение (mspx-propose)
layer_or_entry: <layer=req|spec ИЛИ entry=req|rule|ext>
pass: linear | parallel
ts: YYYYMMDDTHHMMZ
---
# Route-run: <factory> / <layer|entry>

Отчуждаемый аудит-след прогона derive/mspx-propose. Метрики выносимы без содержания фабрики — для приёмки и сравнения прогонов.

> **Расположение** (зависит от потока): генерация (`derive`) — `<specs-root>/route-run-<ts>.md` (в корне фабрики, change'а нет); изменение (`mspx-propose`) — `<changes-root>/<name>/route-run-<ts>.md`.
> `<ts>` — UTC в формате `YYYYMMDDTHHMMZ`, например `route-run-20260828T1700Z.md`;
> совпадает с `ts` в шапке. При коллизии добавь суффикс, не перезаписывай отчёт.
> Общие правила и переименование старых файлов — [file-naming.md](../references/file-naming.md).

## Вход
<!-- бизнес-запрос / зона изменения / якоря скоупа -->

## По элементам
<!-- На каждый порождённый/правленый элемент: -->
| Элемент (slug) | Узел | Дозапросы | Оси с дефектами | Итераций |
|---|---|---|---|---|
| <slug> | решение / исполнение | 0 | — | 1 |

## Для потока изменения (mspx-propose)
<!-- Опустить для генерации. -->
- **scope-fence:** <сосед → вердикт «не затронут, потому что…»>
- **граница mspx-propose:** spec-only; нижние зависимости — `deferred-to-implementation`
- **подъёмы вверх:** <узел → материализован каскад? да/нет>
- **открытые развилки (узлы-решения):** <slug → adr-/dr->

## Метрики (отчуждаемо)
- точность: тронуто / в каскаде = N / M
- полнота: забытых узлов = 0
- немые вердикты: 0 · немые подъёмы: 0 · немые решения: 0
- OE: <дословная строка `OE metrics:` из check-operational-envelope.py; не вести второй реестр>
- OE-покрытие: <scope → exit code только реально выполненных проверок>; fidelity gaps = N
<!-- mspx-propose не запускает scope=code; N/A не означает PASS. -->
- критерий: spec_ready | codegen_ready | cascade_ready = yes/no
- scope gate (mspx-propose): <check-change-scope.py exit code или ручная сверка с основанием>
- verify-report: <путь>; telemetry gate (`check-verify-report.py`) = <exit code>

## Открытые вопросы человеку
- <вопрос>

## Кто принял
<!-- заполняется человеком на гейте: merge PR, кем, когда -->
