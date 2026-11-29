# MasterSpec 4.0 для GigaCode

MasterSpec помогает команде ответить на два вопроса: какое требование объясняет поведение кода и какие изменения вошли в конкретный релиз. Расширение добавляет 23 команды GigaCode и схему OpenSpec `masterspec-v4`. «Фабрика» в шаблонах — автоматизированная система, которую вы описываете. Версия её метамодели — **3.0**.

**Мастер-спека** — действующие требования, спецификации и карта кода в `openspec/specs/` выбранной ветки. **Чендж-пакет** (change) — каталог одного изменения в `openspec/changes/`. В нём `change.md` задаёт нормативную правку, `proposal.md` кратко описывает её для OpenSpec, а отчёты фиксируют согласование и проверку.

![В каждой feature-ветке готовят и согласуют пакет с планом. PR вливают в ветку релиза. По общему плану пакеты синхронизируют, затем сверяют с кодом и сертифицируют. Они остаются активными в этой ветке. Архив создаётся в ветке следующего релиза.](masterspec.png)

Ветка `release/r1` сохраняет собственный список пакетов и после открытия `release/r2`. [Пример двух релизов в плейбуке](PLAYBOOK.md).

## Структура мастер-спеки

![Метамодель фабрики 3.0. В слое требований находятся функции и критерии приёмки, в спецификациях — компоненты, сценарии и контракты, в карте кода — привязки к реализации.](skills/masterspec/examples/factory-metamodel.png)

[Увеличить карту слоёв (SVG)](skills/masterspec/examples/factory-metamodel.svg) · [Описание элементов](skills/masterspec/meta_model.md).

Как пройти от требования к конкретному методу и тесту, показано на примере доставки уведомления. [Схема трассировки](skills/masterspec/examples/metamodel-trace.png) · [Разбор примера](skills/masterspec/meta_model.md#пример-трассировки-доставки-уведомления).

## Установка

Понадобятся корпоративный GigaCode CLI с менеджером расширений, Git, Bash (на Windows — Git Bash), Python 3.10+ с модулем `venv` и Node.js 20.19+. Ниже используется проверенная версия OpenSpec CLI 1.13.2. Совместимость с 2.x пока не подтверждена. [Установка GigaCode](https://gitverse.ru/docs/ai/ai-assistant-gigacode/getting-started-with-gigacode/quick-start/) · [OpenSpec 1.13.2](https://github.com/Fission-AI/OpenSpec/tree/v1.13.2).

1. Возьмите исходники кандидата командой `git clone --branch feat/masterspec-v4 https://github.com/deminded/masterspec.git masterspec-extension` и перейдите в `masterspec-extension`. Также доступен [ZIP исходников этой ветки](https://github.com/deminded/masterspec/archive/refs/heads/feat/masterspec-v4.zip). Если у вас уже есть собранный `mspx-4.0.0.zip`, распакуйте его в постоянный каталог. Корень расширения содержит `gigacode-extension.json`, `skills/` и `commands/`.
2. Создайте виртуальное окружение для проверок. Выполняйте команды из корня расширения. На Linux и macOS:

   ```sh
   python3 -m venv ~/.venvs/masterspec-v4
   . ~/.venvs/masterspec-v4/bin/activate
   ```

   На Windows в PowerShell:

   ```powershell
   py -m venv "$env:LOCALAPPDATA\venvs\masterspec-v4"
   & "$env:LOCALAPPDATA\venvs\masterspec-v4\Scripts\Activate.ps1"
   ```

3. В том же терминале установите зависимости и проверьте CLI. Запускайте GigaCode из окружения, в котором доступен этот `python`.

   ```sh
   python -m pip install -r skills/masterspec/scripts/requirements.txt
   npm install -g @fission-ai/openspec@1.13.2
   openspec --version
   gigacode --version
   ```

4. Перейдите в Git-проект со спецификацией и запустите `gigacode`. Если вы испытывали предыдущую сборку v4, откройте `/extensions manage` и удалите из GigaCode прежнее расширение `masterspec`, чтобы у команд был один обработчик. Установите новую сборку по полному пути из шага 1, проверьте в менеджере расширений, что активно `mspx`, и подключите проект.

   ```text
   /extensions install /полный/путь/к/расширению
   /extensions manage
   /mspx-init
   ```

5. В терминале из корня проекта выполните `openspec schema validate masterspec-v4`. Успешная проверка завершится с кодом 0. Для проверки в чате GigaCode вызовите `/mspx-status`, а через сервис — скилл `mspx:status` в том же проекте. В новом проекте оба вызова должны сообщить об отсутствии активных пакетов.

Init устанавливает ресурсы в `openspec/schemas/masterspec-v4/`. При конфликте с настройками проекта он показывает различия. Пакеты без явно указанной схемы перечисляются до смены схемы по умолчанию. Порядок перехода описан в [изменениях версии](CHANGELOG.md). Перед первым feature-PR добавьте правила Git для рабочих каталогов и блокировок из [плейбука](PLAYBOOK.md).

## Выбор команды

Перед первым релизом существующей фабрики вызовите `/mspx-release preflight`. Для каждого файла отчёт показывает, что остановит вычитку при изменении самого файла или его использовании как зависимости. Исправьте и закоммитьте блокирующие декларации намеченных пакетов в исходной ветке до `/mspx-release start`. Для старого объявления `schema: {format, file}` можно отдельно посмотреть преобразование одного компаньона. [Порядок проверки и миграции](PLAYBOOK.md#проверка-существующей-фабрики).

В чате вычитка вызывается командой `/mspx-review`. Сервис GigaCode вызывает тот же скилл по имени `mspx:review`. Так же команда `/mspx-impl-plan` вызывает скилл `mspx:impl-plan`.

| Задача | Команды |
|---|---|
| Подключить проект, открыть релиз, выделить feature-ветку и спланировать синхронизацию | `/mspx-init`, `/mspx-release` |
| Создать пакет, узнать следующий шаг, выполнить один или несколько шагов | `/mspx-new`, `/mspx-status`, `/mspx-continue`, `/mspx-ff` |
| Подготовить предложение, пересмотреть материалы, вычитать документы | `/mspx-propose`, `/mspx-update`, `/mspx-review` |
| Подготовить план, реализовать код, сверить опубликованные критерии с реализацией | `/mspx-impl-plan`, `/mspx-apply`, `/mspx-verify` |
| Применить пакет к мастер-спеке, сертифицировать результат, архивировать унаследованный пакет в следующем релизе | `/mspx-sync`, `/mspx-archive` |
| Исследовать источники, создать слой, восстановить модель, оформить принятие слоя | `/mspx-explore`, `/mspx-derive`, `/mspx-recover`, `/mspx-accept` |
| Импортировать дельту OpenSpec, преобразовать артефакт, опубликовать представление для потребителя | `/mspx-import-from-openspec`, `/mspx-migrate`, `/mspx-expose` |
| Собрать пакет правил, создать исполняемые тесты | `/mspx-pack`, `/mspx-testgen` |

Область `change.md` у обоих маршрутов — `spec-only`: заявленные правки затрагивают нормативные артефакты. Маршрут `spec-only` планирует применение самой правки, `implementation` добавляет технический проект и задачи для кода. При сверке с реализацией в `03-codemap/` актуализируют ссылки на код и тесты. [Слои и правила модели](skills/masterspec/SKILL.md).

Решение о согласовании принимает владелец. Скилл записывает его основание для конкретной редакции. Если в GigaCode отсутствует `AskUserQuestion`, агент задаёт тот же вопрос текстом и ждёт ответа. При отсутствии `Task` независимые проверки выполняются последовательно.

## Сборка и проверка кандидата

В каталоге исходников с активированным окружением:

```sh
python -m pip install pytest
python tools/build_extension.py
python -m pytest -q skills/masterspec/scripts/tests tools/tests
python tools/smoke_release.py dist/mspx-4.0.0.zip
```

Собранный файл — `dist/mspx-4.0.0.zip`. Для интеграционных тестов `openspec` должен быть в PATH. На Windows поставьте каталог `Git/bin` перед `Windows/System32` в PATH текущего терминала для проверок с Git Bash.
