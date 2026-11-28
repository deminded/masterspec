---
name: mspx-continue
description: Продолжить активный change на один шаг планирования или возобновить прерванный прогон.
argument-hint: "[<change>]"
---

# /mspx-continue

Примени правила выбора change из `mspx-status`, запусти `python <kernel>/scripts/workflow.py --root <project> status <change>`. Если нужны инструкции артефакта из проектной схемы, получи их через `openspec instructions <artifact-id> --change <change> --json` в корне проекта. Порядок из `next` учитывает проверки, маршрут и решение владельца.

Выполни **одну** строку диспетчера:

| next | Действие |
|---|---|
| proposal | `mspx-propose step=proposal` в открытом change |
| change | `mspx-propose step=change` в том же change: канон, new/ и проекция |
| review | `mspx-review layer=change` по текущим источникам; для отрицательного вердикта сообщи дефекты |
| approval | Покажи предмет и существующее основание. При явном решении человека именно для этой редакции вызови `record <change> approve --basis "<ссылка или точное сообщение и условия>"`. Для другого объёма или невыполненного условия нужен новый выбор |
| design / tasks | `mspx-impl-plan step=design` или `step=tasks`: ровно один выход с записью результата через workflow.py |
| apply / verify / sync / archive / certify | Планирование дошло до явной операции. Покажи соответствующую команду; её выполнение начинается по запросу владельца |
| recover-sync / inspect-sync / use-original-version | Покажи диагностику и состояние транзакции или схему change |

В конце перечитай status и покажи созданное и следующий шаг. Открытый выбор, FAIL или устаревший отчёт предъяви с причиной. Нет второго комплекта файлов для возобновления.
