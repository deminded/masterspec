---
name: continue
description: Продолжить активный change на один шаг планирования или возобновить прерванный прогон.
argument-hint: "[<change>]"
---

# Один следующий шаг

Выбери заявку по правилам `/mspx-status`. Из проекта вызови `python "<kernel>/scripts/workflow.py" --root "<project>" status <change>`. При необходимости получи описание артефакта командой `openspec instructions <artifact-id> --change <change> --json`.

При подготовке пакета дополняй [резюме](../masterspec/references/change-summary.md) в рамках того же действия. После записи источника перечитай `status`. Из `summary.pending` бери части своего шага. Перед согласованием проверь также устаревшие части предыдущих шагов. При `edited` сначала сверь ручные правки и только затем используй `--reconcile` вместе с `--patch` и свежим `summary.token`.

| next | Действие |
|---|---|
| resolve-inputs | Покажи пути и причины из `blockers`, а также связанные предупреждения из `warnings`. Уточни, какую редакцию или объявление контракта исправить. После исправления снова прочитай status. |
| proposal, change | Вызови `/mspx-propose <change> step=proposal` или `step=change` согласно статусу. |
| test-plan | Вызови `/mspx-test-plan <change>`. Сверь основания с `clauses` и §8, укажи шаги кейсов или причины их отсутствия. Покажи предупреждения рецензенту. |
| review | Вызови `/mspx-review <change> layer=change`. После независимой вычитки перенеси открытые вопросы в `questions`. При PASS перед показом пакета проверь резюме по строке `approval`, при FAIL покажи блокеры. |
| approval | Если `summary.state = stale`, сначала обнови устаревшие части по их источникам. Сверь `questions` с отчётом и покажи владельцу `summary.md` вместе с проверенной редакцией `change.md`. Для пакета 4.2 приложи `test-plan.md` и список `test_plan_debt`. Если остались `major`, укажи последствия каждого и дождись решения владельца по [порядку в playbook](../../PLAYBOOK.md#если-после-pass-остались-major). При явном согласовании редакции запиши решение через `python "<kernel>/scripts/workflow.py" --root "<project>" record <change> approve --basis "<решение и его источник>"`. Уточни `questions` с учётом этого решения. |
| design, tasks | Выполни указанный шаг `/mspx-impl-plan <change> step=design` или `step=tasks`. Для spec-only нужен план задач по спецификации. |
| feature-pr | При `pr_ready=false` сверь ручные правки, восстанови недостающие и устаревшие части из `summary.pending` по их источникам и перечитай статус. При `pr_ready=true` покажи `summary.md`, ветки и файлы. Подготовь [описание PR](../masterspec/references/change-summary.md#передача-в-pr). Публикуй только по поручению. |
| release-plan, wait-sync | Покажи порядок из `/mspx-release status` или предложи `/mspx-release plan`. Назови пакет, который требуется опубликовать первым. |
| sync | Назови `/mspx-sync <change>` для публикации выбранного пакета. |
| wait-release-sync, commit-sync | Покажи оставшиеся пакеты или перечисли результаты публикации, которые требуется зафиксировать в Git. Сверка кода начинается после всех публикаций и коммитов. |
| apply, verify, certify | Назови следующий явный вызов: `/mspx-apply`, `/mspx-verify` или `/mspx-sync <change> certify`. |
| release-complete | Покажи результат сертификации. Пакет остаётся в активном списке текущего релиза. |
| archive | Для унаследованного сертифицированного пакета используй `/mspx-archive` в новой релизной ветке. |
| recover-sync, inspect-sync, switch-branch, use-original-version | Покажи состояние журнала, расхождение либо исходную схему и требуемое действие. |

После одного шага перечитай status и покажи результат. Если для текущего перехода нужно решение, остановись и дождись ответа. Исполнение кода, sync, сертификация и архивирование вызываются явно.
