"""A later feature edits an actual scenario published by the preceding feature."""
from importlib.util import module_from_spec, spec_from_file_location
import json
from pathlib import Path
import unittest


spec = spec_from_file_location("sequential_fixture", Path(__file__).with_name("test_workflow_v4.py"))
fixture = module_from_spec(spec)
spec.loader.exec_module(fixture)
flow = fixture.flow

SCENARIO = "02-specifications/02-scenarios/scn-new.md"
INDEX = "00-masterspec-index.md"
ORIGINAL = """---
type: scenario
slug: scn-new
notation: yaml-graph
status: actual
---
# Выдача
## Последовательность шагов
1. Сотрудник видит список ожидающих заявок.
## Цель
Резерв
"""
REVISED = ORIGINAL.replace("Резерв\n", "Резерв выдачи\n")


class SequentialReleaseTest(unittest.TestCase):
    def setUp(self):
        self.c = fixture.WorkflowTest()
        self.addCleanup(self.c.doCleanups)
        self.c.fixture()

    def prepare_feature(self, *, adding):
        c = self.c
        c.cli("new")
        c.write(c.change / "proposal.md", "Уточнить назначение резерва.")
        row = ("| # | Тип | Slug | Путь | Описание |\n|---|---|---|---|---|\n"
               f"| 1 | scenario | scn-new | {SCENARIO} | Цель |")
        if adding:
            c.write(c.change / "new/scn-new.md", ORIGINAL)
        diff = (f"### 4.1. change\n**Файл**: `{SCENARIO}`\n**Раздел**: `## Цель`\n"
                "**Тип правки**: replace-section\nПОСЛЕ:\n```\nРезерв выдачи\n```")
        c.write(c.change / "change.md", f"""# Change: {c.change.name}
> **Статус**: Черновик
> **Область**: spec-only
## 2. Затронутые артефакты
### 2.1. MODIFIED
{'' if adding else row}
### 2.2. ADDED
{row if adding else ''}
### 2.3. REMOVED

## 4. MODIFIED
{'Нет изменений.' if adding else diff}
## 5. ADDED
{'- `new/scn-new.md` — добавить' if adding else 'Нет изменений.'}
""")
        c.planned(slugs=("scn-new",), basis="scn-new")
        self.assertEqual(c.cli("status")["checks"]["approval"], "pass")
        c.commit(f"Review and plan {c.change.name}")
        c.git("switch", "release/one")
        c.git("merge", "--no-ff", f"feature/one/{c.change.name}", "-m", f"Merge {c.change.name}")

    def publish(self, *, adding):
        c = self.c
        self.assertEqual(c.cli("gate", "sync")["next_action"], "sync")
        outputs = {SCENARIO: ORIGINAL if adding else REVISED}
        if adding:
            outputs[INDEX] = f"## 4. Спецификации\n### 4.2. Сценарии\n+ `{SCENARIO}`\n"
        targets = []
        for name, content in outputs.items():
            path = c.specs / name
            before = flow.file_hash(path) if path.exists() else None
            c.write(path, content)
            targets.append(dict(path=name, before_sha256=before, after_sha256=flow.file_hash(path)))
        c.write(c.change / "apply-transaction.json",
                json.dumps(dict(baseline_sha=c.git("rev-parse", "HEAD"), targets=targets)))
        c.write(c.change / "apply-report.md", "Published\ncertification: pending\n")
        self.assertEqual(c.cli("record", "sync")["checks"]["sync"], "pass")
        c.commit(f"Publish {c.change.name}")
        return targets[0]

    def test_extend_plan_after_sync_and_certify_both_versions(self):
        c = self.c
        self.prepare_feature(adding=True)
        flow.release.plan_release(c.root, ["send"], [], [])
        c.commit("First release plan")
        first = self.publish(adding=True)
        self.assertIsNone(first["before_sha256"])

        flow.release.feature(c.root, "clarify")
        c.change = c.changes / "clarify"
        self.assertEqual((c.specs / SCENARIO).read_text(encoding="utf-8"), ORIGINAL)
        self.prepare_feature(adding=False)
        self.assertEqual(c.cli("status")["next"], "release-plan")
        order = ["send", "clarify"]
        plan = flow.release.plan_release(c.root, order, ["clarify:send"],
                                         [SCENARIO + "=Уточнить цель после публикации"])
        self.assertEqual(plan["overlaps"], {SCENARIO: order})
        c.commit("Extend the release plan after the first publication")
        second = self.publish(adding=False)
        self.assertEqual(second["before_sha256"], first["after_sha256"])
        self.assertEqual((c.specs / SCENARIO).read_text(encoding="utf-8"), REVISED)

        for name in order:
            c.change = c.changes / name
            self.assertEqual(c.verified()["next"], "certify")
            status = c.certified()
            self.assertEqual(status["next"], "release-complete")
            c.commit(f"Certify {name}")
        for name in order:
            self.assertEqual(c.cli("status", name=name)["checks"]["certify"], "pass")
