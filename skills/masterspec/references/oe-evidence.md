# Свидетельства исполнения для OE

Возьми `evidence_scenarios` из результата `workflow.py gate <name> verify` для своего пакета
реализации. Для каждой применимой грани этих сценариев нужна цепочка от проверяющего
шага до результата на конкретном стенде. Проверяй свидетельства по своим `code_roots`.
Общий список `affected_scenarios` охватывает все пакеты и служит для проверки полноты
спецификаций. Укажи адрес грани в ожидаемом результате шага, например `-> fn-label/OE-INPUT`. Ссылка на сценарий в начале кейса задаёт область шага.

## Автоматический прогон

1. После `begin verify` передай в запуск значение `report_inputs.verify`. Получи список меток командой [test_links.py](test-links.md). Проверяй интегрированную версию. Сохрани результаты релизного GREEN для строк тест-плана отдельно.
2. Адаптер тестового фреймворка пишет в `<change>/oe-runs.json` фактические результаты. По событиям запуска он определяет ID исполненных тестов и адреса их меток. Экспортируй данные из раннера. Копирование списка тестов из плана не доказывает запуск.
3. В `implementation-verification.md` добавь строку `OE-RUN-SHA256: <sha256>` и отдельную строку `OE-EVIDENCE: <JSON>` на каждую проверенную пару сценария и грани. Строки размещай за пределами блоков кода и комментариев. Оставь заголовок `checked_input`, общее резюме `EVIDENCE` и вердикт по процедуре verify.

Пример файла `oe-runs.json`. Укажи реальные SHA всех `code_roots` и отпечаток текущего пакета.

```json
{
  "checked_input": "<report_inputs.verify>",
  "revisions": {".": "<git-sha>"},
  "runs": [{
    "id": "attempt-42",
    "command": "python -B run_label.py <report_inputs.verify>",
    "environment": "local-wsgi",
    "exit_code": 0,
    "tests": {
      "test_label.Label.test_text": {"result": "PASS", "markers": ["test_label.py:23"]}
    }
  }]
}
```

Для SHA-256 используй байты JSON с переводами строк LF. В каталоге пакета выполни

```sh
python -c "from hashlib import sha256; from pathlib import Path; print(sha256(Path('oe-runs.json').read_bytes().replace(b'\r\n', b'\n')).hexdigest())"
```

Пример строки отчёта. Поле `location` обозначает файл кода или настройки относительно указанного корня и номер непустой строки с единицы. В `markers` пути считаются от каталога проекта по правилам `test_links.py`.

```text
OE-EVIDENCE: {"scenario":"scn-label","facet":"fn-label/OE-INPUT","step":"tc-int-label#text","run_id":"attempt-42","test":"test_label.Label.test_text","result":"PASS","root":".","revision":"<git-sha>","location":"label.py:16","environment":"local-wsgi"}
```

Скрипт сверяет ID и результат теста, хотя бы одну его метку для данного шага, код возврата, стенд, ревизии и наличие строки в Git. В репозитории фабрики допустим последующий коммит отчётов без изменения кода. Любое изменение проверенной версии требует повторного запуска. Достоверность адаптера, смысл проверяемого условия и соответствие адреса реализации проверяет рецензент.

## Ручная проверка

Укажи проверяющего, вход и два сопоставимых значения в одной форме и единицах. Запиши точное наблюдение. Для порогов задай в `expected` оператор `<`, `>`, `≤`, `≥`, `<=` или `>=` и число с единицей измерения. Пример — `expected="≤ 9 символов"` и `observed="9 символов"`. Для остальных значений проверяется точное совпадение. Если оно расходится с ожидаемым значением, зафиксируй FAIL. При ручной проверке поля `run_id` и `test` опускаются.

```text
OE-EVIDENCE: {"scenario":"scn-label","facet":"fn-label/OE-INPUT","step":"tc-int-label#text","manual":{"reviewer":"Иван Петров","input":"Чай + мёд","expected":"Чай + мёд","observed":"Чай + мёд"},"result":"PASS","root":".","revision":"<git-sha>","location":"label.py:16","environment":"редактор на стенде 2"}
```

## Повторная сверка

Команды `record verify` и `record certify` передают затронутые сценарии автоматически. Для независимой проверки всех сценариев укажи каждый кодовый корень отдельным параметром.

```sh
python "<kernel>/scripts/check-operational-envelope.py" "<project>/openspec/specs" --layer code --project "<project>" --code-root=. --verify-report "<change>/implementation-verification.md"
```
