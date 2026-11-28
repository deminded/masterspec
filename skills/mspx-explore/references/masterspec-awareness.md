# Осведомлённость об артефактах masterspec

Как лид-скил (`mspx-explore` или его вызывающий) должен сориентироваться в директории фабрики перед запуском ресеча.

---

## 1. Проверка наличия фабрики

Перед началом работы выполни:

```bash
ls openspec/specs/ 2>/dev/null
```

Ориентируйся на маркеры:

| Признак | Что значит |
|---------|-----------|
| Есть `openspec/specs/00-masterspec-index.md` | Фабрика уже описана. Read его — получишь карту существующих slug'ов по слоям. |
| Есть `openspec/specs/01-requirements/` | Частично описаны требования. |
| Есть `openspec/specs/02-specifications/` | Есть спецификации компонентов/сценариев. |
| Есть `openspec/specs/03-codemap/` | Есть codemap — можно переиспользовать как стартовую точку. |
| Есть `openspec/changes/` | Есть история изменений. Проверь `changes/<name>/` — возможно, есть активный change. |
| Ничего из вышеперечисленного | Фабрика ещё не описана — `target=factory-spec` должен создавать артефакты с нуля через вызывающий скил. |

Если `openspec/specs/` отсутствует — предложи сначала запустить `mspx-derive layer=req` (создать слой требований и индекс).

---

## 2. Активные changes

```bash
ls openspec/changes/ 2>/dev/null | grep -v "^archive$"
```

Для каждого активного change прочитай шапку `change.md` и возьми статус. Если пользователь запустил исследование без явного указания — предложи уточнить:

| Ситуация | Вопрос к пользователю |
|----------|-----------------------|
| Есть один активный change в статусе `Согласовано`/`В реализации` | «Картируем зону этого change?» (`target=factory-change`, `name=<имя>`) |
| Несколько активных changes | «Какой change картируем?» — перечислить имена и статусы |
| Нет активных changes | «Картируем всю фабрику или конкретную зону?» (`target=factory-spec` vs `factory-change` с явным anchor) |

---

## 3. Переиспользование существующего codemap

Если в `openspec/specs/03-codemap/` уже есть артефакты (`repo-map`, `cmap-*`, `trace-*`, `dmap-*`), прочитай `00-repo-map.md` и **не перезапускай `codemap-scope`** полностью. Запусти его только в режиме «обновить» (передай существующие slug'и в `anchor_paths`).

Обрати внимание на поле `updated:` в YAML-фронтматтере — если старше 90 дней, предупреди пользователя: «Codemap старый, код мог уйти вперёд, предлагаю перезапустить».

---

## 4. Свежий `.research-notes.md`

Если `.research-notes.md` уже есть рядом с целевым артефактом:

- `openspec/specs/.research-notes.md` для `target=factory-spec`
- `openspec/changes/<name>/.research-notes.md` для `target=factory-change`

Проверь `mtime`:

```bash
stat -c '%Y' openspec/specs/.research-notes.md 2>/dev/null || stat -f '%m' openspec/specs/.research-notes.md 2>/dev/null
```

Переиспользуй ТОЛЬКО если выполнены все условия reuse из `mspx-explore/SKILL.md` шаг 1 (тот же target/roots/anchor, код не менялся, mtime < 24 ч): верни путь к `.research-notes.md` и сводку. Иначе — пересобери.

При любом расхождении условий — пересобирай (устаревший research молча подавать оркестратору нельзя).

---

## 5. После исследования: что делать с результатом

Лид-скил (`mspx-explore` standalone) возвращает пользователю:

1. Путь к `.research-notes.md` + `.research/_aggregate.yaml`.
2. Краткую сводку (N fn-кандидатов, M cmp-кандидатов, K scn-кандидатов, L apis, P data_schemas).
3. Список `gaps[]` как приоритизированные вопросы для Этапа 2 интервью.

Затем предлагает следующий шаг:

| Ситуация | Следующий скил |
|----------|----------------|
| `target=factory-spec`, фабрики ещё нет | `derive layer=req` (использует `.research-notes.md` как черновой материал) |
| `target=factory-spec`, фабрика есть, но не актуальна | `mspx-review` (аудит) или `recover source=code` |
| `target=factory-change`, `source=docs` | `mspx-propose` (только требования/контракты из research) |
| `target=factory-change`, `source=code` | `recover source=code` → проверка восстановленных контрактов; mspx-propose получает проверенные артефакты `01-`/`02-`, не кодовый research |

---

## 6. Запреты

- **Не создавай артефакты фабрики.** Единственное, что пишет `mspx-explore`, — это файлы в `.research/`.
- **Не удаляй старые `.research/`** без подтверждения пользователя — там могут быть несохранённые инсайты.
- **Не читай `openspec/changes/archive/`** без явного запроса — это исторический аудит, не источник текущей картины.
