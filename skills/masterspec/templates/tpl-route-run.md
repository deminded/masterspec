---
type: route-run
factory: <factory-slug>
flow: generation | change        # генерация (derive) | изменение (mspx:propose)
layer_or_entry: <layer=req|spec ИЛИ entry=req|rule|ext>
pass: linear | parallel
ts: YYYYMMDDTHHMMZ
route_input: "<route_run.input>"  # только flow=change, из workflow.py coverage до вычитки
---
# Route-run: <factory> / <layer|entry>

Отчуждаемый аудит-след прогона derive/mspx:propose. Метрики выносимы без содержания фабрики — для приёмки и сравнения прогонов.

> **Расположение** (зависит от потока): генерация (`derive`) — `<specs-root>/route-run-<ts>.md` (в корне фабрики, change'а нет); изменение (`mspx:propose`) — `<changes-root>/<name>/route-run-<ts>.md`.
> `<ts>` — UTC в формате `YYYYMMDDTHHMMZ`, например `route-run-20260828T1700Z.md`;
> совпадает с `ts` в шапке. При коллизии добавь суффикс, не перезаписывай отчёт.
> Общие правила и переименование старых файлов — [file-naming.md](../references/file-naming.md).

## Вход
<!-- бизнес-запрос / зона изменения / якоря скоупа -->

## По элементам
<!-- Для change перечисли все slug из §2.1, §2.2 и §2.3 ровно по одному разу, включая удалённые. -->
| Элемент (slug) | Узел | Дозапросы | Оси с дефектами | Итераций |
|---|---|---|---|---|
| <slug> | решение / исполнение | 0 | — | 1 |

## Для потока изменения (mspx:propose)
<!-- Опустить для генерации. -->
- **граница mspx:propose:** spec-only; нижние зависимости — `deferred-to-implementation`
- **подъёмы вверх:** <узел → материализован каскад? да/нет>
- **открытые развилки (узлы-решения):** <slug → adr-/dr->

## Покрытие норм
<!-- Только flow=change. На каждый исход добавь строку по references/norm-coverage.md.
     Учитывай также NFR-*. Для новых и изменённых кейсов укажи ту же ссылку
     -> slug#ключ в ожидаемом результате соответствующего шага.
     Если ключей нет, оставь шапку без строк. Удали образцы. -->
| Пункт | Шаг | Вход и ожидаемый результат или обоснование | Отказ |
|---|---|---|---|
| <slug#ключ> | <tc-slug#id> | <условие → результат на указанной границе> | <tc-flt-slug/FLT-id или —> |

## Scope-fence
<!-- Только flow=change. Учти каждого соседа, включая владельцев отказов. -->
| Сосед | Вердикт и обоснование |
|---|---|
| <slug> | <не затронут, потому что…> |

## Метрики (отчуждаемо)
<!-- Для change фиксируй только проверки, выполненные до begin review.
     Последующую телеметрию, находки и вердикт записывай в verify-report.md. -->
- точность: тронуто / в каскаде = N / M
- полнота: забытых узлов = 0
- немые вердикты: 0 · немые подъёмы: 0 · немые решения: 0
- OE: <дословная строка `OE metrics:` из check-operational-envelope.py; не вести второй реестр>
- OE-покрытие: <scope → exit code только реально выполненных проверок>; fidelity gaps = N
<!-- mspx:propose не запускает scope=code; N/A не означает PASS. -->
- критерий (generation): spec_ready | codegen_ready = yes/no
- scope gate (mspx:propose): <check-change-scope.py exit code или ручная сверка с основанием>
- coverage (change): <workflow.py coverage exit code>
- verify-report (generation): <путь и результат проверки телеметрии>

## Открытые вопросы человеку
- <вопрос>

## Кто принял
<!-- Только generation. Для change согласование регистрирует workflow.py record approve. -->
