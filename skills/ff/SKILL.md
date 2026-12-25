---
name: ff
description: Подготовить последовательно все доступные плановые артефакты change, используя тот же маршрут, что и continue.
argument-hint: "<change>"
---

# Подготовка пакета до PR

При `next=resolve-inputs` покажи диагностику файлов из `blockers` и останови подготовку до исправления входов.

Работай в ветке фичи. Получи `python "<kernel>/scripts/workflow.py" --root "<project>" status <change>`. Выполняй по одной строке таблицы `mspx:continue` для proposal, change, test-plan, review, approval, design и tasks. При `checks.test_plan=legacy` пропусти тест-план и согласуй только дельту. На каждом шаге дополняй [резюме пакета](../masterspec/references/change-summary.md) по правилам этого шага и перечитывай состояние. При approval используй действующее явное согласование владельца именно на эту редакцию дельты и тест-плана. При открытом вопросе, FAIL или повторе прежнего шага остановись и покажи причину.

Для spec-only подготовь задачи публикации и проверки нормы. Для implementation дополнительно нужен технический проект. При `feature-pr` и `pr_ready=false` восстанови пропущенные и устаревшие части по строке `feature-pr` в `mspx:continue`. Перечитай статус. Когда `pr_ready=true`, выдай базовую ветку, перечень файлов с `summary.md` и [текст для PR](../masterspec/references/change-summary.md#передача-в-pr). Для `implementation` с тест-планом после открытия PR предложи `/mspx-continue <имя>` для регистрации PR. Затем в этой же ветке выполняют `/mspx-red-tests` и `/mspx-apply`. Публикация в постоянное дерево, сверка с опубликованной нормой и сертификация остаются в релизной ветке.
