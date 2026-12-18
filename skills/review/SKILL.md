---
name: review
description: >
  Вычитка артефактов фабрики по осям O1–O5 (+O0/O6/O7 для spec). layer=req — слой требований (критерий spec_ready);
  layer=spec — слой спецификаций (+ O0 single-source, O6 контракт, O7 физмодель; критерий codegen_ready);
  layer=change — полнота каскада изменения. Оси — данные (../masterspec/references/patterns/verification-axes.md).
  Выдаёт дыры с severity + обязательную телеметрию verify-report, флагует человеку.
when_to_use: >
  проверить слой требований/спецификаций, аудит покрытия, review layer=req|spec|change,
  найти дыры до кода, оценить codegen_ready / spec_ready
argument-hint: "[имя change] layer=req|spec|change [preset=core|full] [context=lean|full]"
allowed-tools:
  - Read
  - Write
  - Glob
  - Grep
  - Bash
  - Task
---

# mspx:review — вычитка по осям O1–O5

Read-only по отношению к артефактам: я нахожу дыры и считаю метрики, НЕ правлю (правки — `/mspx-derive` и `/mspx-propose`). Оси и дешёвое ядро — `../masterspec/references/patterns/verification-axes.md`.

Определи корни фабрики по `../masterspec/references/layout-modes.md §2` (положение `00-masterspec-index.md` → specs-root, changes-root).

При вычитке применяй `../masterspec/references/spec-writing.md`: проверяй полноту обязательств,
а не число заголовков или объём текста. Условный раздел без предмета не является дырой.
Дубликаты норм, непроверяемые формулировки и догадки вместо `OPEN` — содержательные дефекты.

## Параметры
- `layer=req` — оси O1–O5 над слоем требований. Критерий выхода: **spec_ready** (нет блокеров O1/O4b/O5 и OE hard gates → требования годны как вход для спецификаций). Код-генерабельность тут НЕ проверяется — она на слое спеки.
- `layer=spec` — оси O1–O5 + **O0 single-source (hard-fail при двух редакциях контракта)** + O6 контракт + O7 физмодель + полнота воплощения applicable OE. Критерий: **codegen_ready**.

  **Гейт расхождений (если фабрика восстановлена из двух источников).** Есть `recover/_reconciliation.yaml` — прочитай его: неразрешённые `spec-drift`, `declared-not-implemented` и `ambiguous_matches[]` — **блокеры codegen_ready**. Спека, у которой заявленное и фактическое разошлись, к кодогенерации не готова по определению: неизвестно, какую из двух правд кодировать. Свободный текст §7 оси не читают — читается манифест.
- `layer=change` — полнота каскада: каскад-вниз-к-верификации (правка/подъём → AC), обе стороны контракта, scope-fence (вердикт каждому соседу), правило немого вердикта и немого подъёма. Сверь в обе стороны proposal.md (Why / What Changes / Impact) с §1/§2/§7 канонического change.md. И лишний факт, и потеря затронутого артефакта блокируют cascade_ready. Критерий выхода: **cascade_ready** (нет немых вердиктов и немых подъёмов, нет недоведённого каскад-AC, каждый сосед покрыт вердиктом scope-fence, нет `contract-both-sides: missing`, нет открытых `blockers` по узлам) — симметричен spec_ready/codegen_ready, делает результат change-аудита однозначным для gate. Покрывает ВЕСЬ контракт layer=change (включая обе стороны контракта и блокеры узлов), не только четыре списка-метрики.
- `context=full` / `context=lean` (дефолт) — при standalone-аудите большого слоя в `lean` проверка декомпозируется по файловому контракту (`../masterspec/references/patterns/context-isolation.md §Lean в других скиллах`): `layer=req|spec` — субагент на ЭЛЕМЕНТ (оси элемента разделами в `verify/<elem>.md`), негатив-ось O5 и O0/O6/O7 — отдельными `verify/_negative.md` / `verify/_spec-o0o6o7.md`; `layer=change` — discovery узлов каскада (отдельный субагент → `verify/_change-nodes.md`, считает каскад ЗАНОВО от change-якорей), затем субагент на каждый узел (`verify/<node>.md` нормированного формата: cascade-AC / contract-both-sides / scope-fence / silent-verdict / silent-raise / blockers). verify-оркестратор сводит частичные `verify/*.md` в `verify-report.md`, сам слой не читает; `.work/<run-id>/` чистится. Для ограниченного контекста.
- `guardrails=auto|off|<paths>` — внешние корпоративные правила (`patterns/guardrails.md`): `auto` (дефолт) берёт пакеты из `masterspec-config.yaml` фабрики; используй значение `operation: verify` для вычитки и остальные селекторы `applies_to`; применённые правила и конфликты фиксируются секцией «Guardrails applied» в `verify-report.md` для `layer=change`, в route-run для остальных слоёв.

## Метод

В режиме layer=change до чтения входов выполни `python "<kernel>/scripts/workflow.py" --root "<project>" begin <name> review`. Ненулевой код завершения блокирует аудит этой редакции. Для импортируемого change зафиксируй provenance и import-review.md перед началом прохода. Установленный kernel — соседняя директория `../masterspec`.

Сохрани значение `report_inputs.review` из ответа `begin`. В YAML-шапке `verify-report.md` запиши его строкой `checked_input: "<отпечаток>"`. Оно связывает находки этой вычитки с содержимым дельты и её зависимостей. При изменении входов открой попытку заново и собери свидетельства для новой редакции.



При вызове из другого workflow используй переданный `work_root` и его правила
сохранения доказательств вместо default `.work`/чистки. В OpenSpec import границы
заданы `import-from-openspec/references/workspace.md`.

Перед детерминированными Python-проверками при недостающей зависимости используй
`python -m pip install -r <masterspec-kernel-skill-dir>/scripts/requirements.txt`.
OE pre-gate проверяет PyYAML до чтения артефактов; для `spec|code` также проверяет
jsonschema и его зависимости. Отсутствующая зависимость даёт один BLOCKER с командой
установки и ненулевой exit code; это сбой окружения, а не F2 каждого сайдкара.

1. preset=core (дефолт) — дешёвое ядро на каждом элементе: структполнота (+ раскладка: `python "<kernel>/scripts/check-layout.py" "<factory-root>" --check --scope spec-only` — каждый артефакт ↔ канонический подкаталог по `type:` из `artifact-routing.md`; вал в корень слоя = блокер структуры) → обязательный OE set-diff
   (для требований — `python "<kernel>/scripts/check-operational-envelope.py" "<factory-root>" --layer req`,
   для спецификаций подставь `spec` вместо `req`. Путь к скрипту определи относительно соседнего kernel-скилла.
   Если Python недоступен, выполни ручную сверку по
   `../masterspec/references/operational-envelope.md`) →
   глоссарий → матрица состояний → трасса
   событие→данные → оракул GWT с репрезентативностью. Для req сверить 8×external-I/O fn плюс
   однострочные internal-only, статусы и
   APPLICABLE→AC/tc-acc; для spec — APPLICABLE→scn, OE-LOAD→lp, OE-DELIVERY→context.
   Внешний api обязателен при delivery_owner: factory (по умолчанию); delivery_owner: external
   требует delivery_decision на принятое локальное dr- по operational-envelope.md, сохраняя
   AC/scn/tc/trace и вес покрытия.
   Для req и spec просмотри `/mspx-cases --layer <req|spec>` и
   [стандарт](../masterspec/references/test-case-standard.md). Отдельно укажи пробелы
   приёмки, ссылки на недействующие основания и долг миграции. Сверь исходы глазами
   участника, в спецификации проверь достижимость состояний и безусловный возврат.
   При layer=change проверяй именно проекцию через `coverage`. Старые неизменённые
   кейсы сами по себе не блокируют постороннюю дельту. Успешная проверка ссылок
   не подтверждает ни достаточность теста, ни выполнение прогона.
   OE pre-gate распознаёт функцию по `type: function|fn` или `fn-` у slug/имени файла;
   неизвестный `.md` в `02-functions/` — BLOCKER. Локальные `decision-record`/`dr`
   (тип или `dr-` у slug/имени) пропускаются общим обходом с явной строкой
   «пропущен: decision-record рядом с владельцем»; их ссылки не засчитываются в OE-покрытие.
   Для OpenAPI/AsyncAPI сайдкаров обязателен schema-gate из
   `../masterspec/references/patterns/sidecar-formats.md §Валидация OpenAPI/AsyncAPI`:
   F2 с адресом выдаётся при ошибке схемы/ссылки или недоступности валидатора.
   Ручной OE set-diff эту проверку не заменяет; без неё `codegen_ready: no`.
   preset=full — все оси на слое + критичных элементах.
   Для MasterSpec change проверь метаданные схемы masterspec-v4 и результаты check-change-scope.py и check-verify-report.py. Native OpenSpec source импортируемого изменения валидируется отдельно из его проекта по правилам импорта.
2. **Негатив-ось (O5) — отдельным антагонистом** (`Task`-субагент с единственной задачей «найди что сломается / чего не хватает»): состязательность ловит false-positive, недоступный кооперативному ревью. Не самопроверка автора.
3. **Эталон, не «похоже на правду».** Ревьюер прогоняет спеку через конкретные тесты (GWT-оракул, матрица состояний, трасса), а не оценивает «выглядит ли полным». Против ложной зелёной галочки.
4. Для layer=change — независимость: считать каскад ЗАНОВО, не доверяя зоне генератора.
   После открытия вычитки обычного пакета запусти
   `python "<kernel>/scripts/change_projection.py" "<change-dir>"`. Команда проверяет §2/§4/§5
   и строит из текущей редактуры деревья `baseline` и `after` в новом каталоге `.work/` пакета.
   Пути выдаются в JSON. Для native import используй проекцию из `prepare_workspace.py project`,
   которая дополнительно сверяет исходный пакет и его снимки. Повторяй проекцию после правки входов.
   При ошибке адресации/совпадения ДО укажи файл, операцию и причину в находке; такой пакет требует доработки.
   Для каждого из путей `baseline` и `after` подставь его значение вместо `<копия>` и выполни три команды.

   ```bash
   python "<kernel>/scripts/check-layout.py" "<копия>" --check --scope spec-only
   python "<kernel>/scripts/check-operational-envelope.py" "<копия>" --layer req
   python "<kernel>/scripts/check-operational-envelope.py" "<копия>" --layer spec
   ```

   Запиши exit code и строку OE metrics (или причину её отсутствия) с метками baseline/req,
   baseline/spec, after/req, after/spec. Индекс в after остаётся копией исходного до реального sync.

   Для каждой находки сопоставь правило, конкретный артефакт и один и тот же AC/OE или путь данных.
   В таблице отчёта запиши наблюдение **до** и основание **после** (файл, раздел, вывод проверки).
   Происхождение: `introduced` — возникло в дельте; `worsened` — существовало и стало хуже;
   `baseline-debt` — нарушение было и осталось прежним; `unverified` — обязательный исход
   дельты пока нельзя проверить. Неизменившийся долг остаётся в таблице отдельно от счётчика дельты.
   Серьёзность: `blocker` — нарушение обязательной нормы, отсутствующий обязательный оракул
   или конфликт исходов, который мешает вынести положительный вердикт; `major` — существенный
   дефект с известной границей влияния, основной результат остаётся проверяемым; `minor` — локальная
   неточность без изменения поведения или проверяемости. Сверяй находки между проходами по элементу
   и дефекту. В отчёте нового прохода покажи, какие из прежних закрыты и какие появились впервые.
   При native import сверь полные source requirements и точные WHEN/THEN всех scenarios
   с oracle целевых AC по таблице покрытия с учётом семантики операций из mapping:
   допустимый вход и отказ для другого входа не доказывают положительный исход.
   Для change от mspx:propose соблюдать spec-only границу из `layer-discipline.md`: обход только
   `01-`/`02-` и относящихся решений `04-`; нижние рёбра — `deferred-to-implementation`,
   без чтения кода/codemap. Они не входят в ожидаемое множество каскада.
   До LLM-осей запустить `python "<kernel>/scripts/check-change-scope.py" "<change-dir>" --factory "<specs-root>"`.
   Ошибка — blocker и `cascade_ready: no`. Нет Python — явная ручная сверка тех же множеств
   §2/§4/§5/new и путей; не записывать её как машинный PASS.
   Выполни `python "<kernel>/scripts/workflow.py" --root "<project>" coverage <name>` на тех же входах.
   Любая ошибка блокирует PASS. Включи пропуски в находки и укажи `cascade_ready: no`.
   Самостоятельно проверь все изменённые условия, в том числе не распознанные программой.
   Сверь по каждому исходу входные данные, границу наблюдения и ожидаемый результат
   со связанным шагом в `after`. Для отказа проверь строку FLT и её владельца.
   При изменении только кейсов сверь сохранность покрытия и приёмки. Для исчезнувших
   адресов проверь таблицу «Перенос шагов», основания снятия и учёт зависимых планов.
   Одинаковый HTTP-статус разных проверок недостаточен. Проверь основания `editorial`,
   `removed` и исключения соседей. Долг по обязательному новому исходу блокирует PASS.
   См. `../masterspec/references/norm-coverage.md`. Сохраняй маршрут неизменным с момента
   `begin review`. Исправление возвращай в propose или import с повторной вычиткой.
   Отдельно проверить смысл `change.md`, `new/`, route-run и итогового ответа: предложения
   редактировать исходники, классы, методы, миграции или исполняемые тесты запрещены даже
   без записи в кодовые файлы. Архитектура, API и схемы `02-` допустимы.
   Дословный legacy-текст в ДО/минимальном неизменяемом контексте не является новым
   предложением по коду: отметь baseline-debt, не расширяй его в ПОСЛЕ.
   Scope-fence из import-review/route-run учитывается без дублирования в change.md.
   Конфликт обоснуй несовместимыми исходами в общем случае; совпадение темы не доказательство.
5. **No manual counting (tool-grounding).** Вердикты о покрытии/полноте/счёте («все элементы покрыты», «N сущностей», «нет недостающих») опираются на СВЕРКУ МНОЖЕСТВ, а не на счёт по памяти/на глаз — LLM плохо считает. Сверка = инструмент (Grep/индекс/детерминированный pre-gate `verification-axes.md`) ИЛИ ручной структурный set-diff (выписать оба множества и сравнить — это допустимая деградация, в отличие от прикидки без сверки). При вердикте — указывать, чем сверено. Сначала дешёвый pre-gate покрытия, потом дорогие оси на остатке.
6. **Телеметрия обязательна.** В начале зафиксировать UTC start и ревизию, в конце UTC finish;
   собрать wall-time, число agent-вызовов, доступные token/cost counters и axis-run по judge.
   Сформировать `verify-report.md` строго по `../masterspec/templates/tpl-verify-report.md`, затем
   прогнать `python "<kernel>/scripts/check-verify-report.py" "<verify-report.md>"`; для новой вычитки change добавь `--require-findings`. Неизвестный
   счётчик = `N/A — причина`, а не пропуск. При layer=change записывай только отчёты и штатное состояние workflow. Любая запись last_verified в постоянную модель во время этого аудита меняет проверяемую базу.
   `started_at`/`finished_at` содержат Z (новые отчёты) или явный UTC-offset.
   Date-only поля и age_days относятся к календарной дате `finished_at` в его зоне,
   а не к локальной дате машины, позже проверяющей сохранённый отчёт.

## Выход (отчуждаемо от содержания)
```
fabric · scope · preset
last_verified · verified_revision · verification_age_days · oldest_element_age_days
cost: {wall_time_seconds,agent_calls,input_tokens,output_tokens,cached_input_tokens,estimated_cost,cost_basis}
automation: {axis_runs_total,axis_runs_machine,machine_axes_percent}
holes: {O1,O2,O3,O4a,O4b,O5(,O0,O6,O7)}  total
by_severity: {blocker,major,minor}
spec_ready / codegen_ready: yes|no
oe: {expected, applicable, n_a_with_reason, open, uncovered_by_tc, unrealized_in_spec, uncovered_by_tc_int, fidelity_gaps}
остаток по типу: {вне-scope / противоречие / недоведённый-негатив}
top_holes: [{ось, элемент, что, severity}]
# для layer=change дополнительно (из node-partials):
cascade_ready: yes|no        # итог: четыре поля ниже пусты И нет contract-both-sides:missing И нет blockers по узлам
silent_verdicts: [узлы]      # узлы с silent-verdict: yes
silent_raises: [узлы]        # узлы с silent-raise: yes
cascade_AC_missing: [узлы]   # каскад-вниз-к-AC не доведён
scope_fence_uncovered: [соседи]  # соседи без вердикта
```
Полная форма отчёта — обязательный `../masterspec/templates/tpl-verify-report.md`; сокращённая
сводка выше не заменяет поля телеметрии. В lean этот же `verify-report.md` собирается агрегатором из частичных `verify/*.md` и хранится ВНЕ `.work/` — в корне фабрики (`layer=req|spec`) или в `<changes-root>/<name>/` (`layer=change`; `openspec/changes/<name>/`), как `route-run` (переживает чистку — это метрики, не содержание).
Блокеры → человеку на hard-gate. Метрики выносимы без содержания (приёмка, отчёт).

Для layer=change запиши в verify-report.md `scope: change` и отдельную строку `- cascade_ready: yes` или `- cascade_ready: no`. После проверки отчёта выполни `python "<kernel>/scripts/workflow.py" --root "<project>" record <name> review --verdict pass|fail`, выбрав фактический результат. При PASS движок переводит `Черновик` или `Заблокировано` в `На согласовании`. При FAIL фиксируется `Заблокировано`. Перечитай status. При изменившихся входах повтори аудит с begin. Независимый аудит layer=req|spec не регистрирует review конкретного change.

## Немое решение (проверка дисциплины записей)
Значимый выбор (был реальный выбор из ≥2 вариантов), не оставивший decision record (adr-/dr-), = НЕМОЕ РЕШЕНИЕ — флаг «недоведённое», как пустая ячейка состояний. mspx:review помечает такие места: выбор сделан, обоснование не записано — его переоткроют. Тривиальные шаги (вариант один) записи не требуют.

## Без субагентов (`Task`)
Отдельный проверяющий с чистым контекстом может быть той же моделью; укажи оба факта.
Это изоляция контекста, не независимость ошибок моделей. Для малого каскада допустим
один проверяющий с единым отчётом и вердиктами по всем соседям, без фиктивных agent calls.
Негатив-ось (O5) и независимый контроль layer=change лучше гонять отдельным субагентом. Если механизма нет — прогоняй те же проверки последовательно сам, СМЕНИВ установку на состязательную («ищу, что сломается»); результат слабее изоляции, но контроль сохраняется.
