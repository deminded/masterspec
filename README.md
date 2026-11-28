# MasterSpec 4.0 для GigaCode

MasterSpec ведёт требования, спецификации и их связь с кодом. Расширение добавляет в GigaCode 22 команды и подключает к проекту схему OpenSpec `masterspec-v4`. Версия метамодели фабрики — **3.0**.

![Три слоя MasterSpec 4.0 и два маршрута изменения. После согласования спецификацию можно синхронизировать. Для изменения с кодом сначала выполняют план, реализацию и проверку. Архивирование доступно после полной сертификации.](masterspec.png)

В полном режиме `/mspx-propose` сам вызывает показанный на схеме этап вычитки. После правки документов его можно повторить командой `/mspx-review`.

Как пройти от требования до кода и теста, показано на отдельной схеме метамодели 3.0. [Открыть схему](skills/masterspec/examples/metamodel-trace.png) · [Разобрать пример доставки уведомления](skills/masterspec/meta_model.md#пример-трассировки-доставки-уведомления).

## Установка

1. Распакуйте ZIP в постоянный каталог. В выбранном каталоге должны лежать `gigacode-extension.json`, `skills/` и `commands/`.
2. Для работы с проектом нужны GigaCode с менеджером расширений, Git, Bash, Python с зависимостями и OpenSpec CLI. Для воспроизведения проверок используйте OpenSpec 1.13.2. Из каталога распакованного расширения выполните:

   ```sh
   python -m pip install -r skills/masterspec/scripts/requirements.txt
   openspec --version
   ```

3. Откройте GigaCode в корне проекта. Установите каталог через менеджер расширений, подставив полный путь. В списке расширений появится `masterspec`.

   ```text
   /extensions install /полный/путь/к/masterspec
   /extensions manage
   /mspx-init
   ```

4. Проверьте схему из корня проекта командой `openspec schema validate masterspec-v4`. Для первой заявки выполните `/mspx-new add-retry spec-only`, затем `/mspx-status add-retry`.

Init размещает схему в `openspec/schemas/masterspec-v4/`. Постоянная модель находится в `openspec/specs/`, активные заявки и архив — в `openspec/changes/`. При смене схемы существующего проекта init показывает правку конфигурации и запрашивает решение владельца. Init перечисляет активные заявки без закреплённой схемы. После смены default native OpenSpec может выбрать для них другую схему. Заявки с явно указанной схемой сохраняют её.

## Выбор команды

| Задача | Команды |
|---|---|
| Подключить проект и начать заявку | `/mspx-init`, `/mspx-new` |
| Узнать состояние, продолжить на один шаг или пройти несколько шагов подготовки | `/mspx-status`, `/mspx-continue`, `/mspx-ff` |
| Подготовить предложение, пересмотреть материалы, вычитать документы | `/mspx-propose`, `/mspx-update`, `/mspx-review` |
| Изучить источники, построить или восстановить слой, принять слой | `/mspx-explore`, `/mspx-derive`, `/mspx-recover`, `/mspx-accept` |
| Спланировать разработку, выполнить задачи, проверить поведение | `/mspx-impl-plan`, `/mspx-apply`, `/mspx-verify` |
| Внести изменения в действующую спецификацию и архивировать заявку | `/mspx-sync`, `/mspx-archive` |
| Перенести native OpenSpec delta, преобразовать артефакт, собрать проекцию | `/mspx-import-from-openspec`, `/mspx-migrate`, `/mspx-expose` |
| Собрать пакет правил, сгенерировать исполняемые тесты | `/mspx-pack`, `/mspx-testgen` |

Каноническое описание изменения — `change.md`. `proposal.md` даёт OpenSpec краткое представление. Команда `/mspx-review` вычитывает документы, `/mspx-verify` проверяет реализацию по критериям приёмки. Решение о принятии предметного слоя оформляется через `/mspx-accept`. Согласование конкретной заявки фиксируется в её собственном процессе.

Пошаговые примеры и действия при повторной проверке описаны в [плейбуке](PLAYBOOK.md). Соответствие команд v3 и v4 приведено в [изменениях версии](CHANGELOG.md). Правила трёх слоёв, форматы документов и машинных контрактов собраны в [справочнике](skills/masterspec/SKILL.md).

## Сборка и проверки из исходников

```sh
python -m pip install -r skills/masterspec/scripts/requirements.txt
python -m pip install pytest
python tools/build_extension.py
python -m pytest -q skills/masterspec/scripts/tests
python tools/smoke_release.py dist/masterspec-4.0.0.zip
```

Сборщик проверяет соответствие команд скиллам и создаёт `dist/masterspec-4.0.0.zip`. Для тестов интеграции с OpenSpec CLI добавьте `openspec` в PATH.

На Windows для проверок графа используйте Git Bash. При запуске из PowerShell поставьте каталог `Git/bin` перед `Windows/System32` в PATH текущей сессии.
