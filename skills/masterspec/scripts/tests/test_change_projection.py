"""Normal change review projects only the specification layers, without a native import."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
import change_projection as project
sys.path.pop(0)
EXAMPLE = SCRIPTS.parents[1] / "import-from-openspec/examples/code-factory"
FN = "01-requirements/02-functions/fn-calculate-quote.md"


class ReviewProjectionTests(unittest.TestCase):
    def test_code_and_comments_keep_original_line_numbers_and_separate_boundaries(self):
        source = ("Вход `<!--` и ``a ` <!--`` <!-- скрыто -->\r\n"
                  "## Видимый раздел\r\n`-->`\r\n"
                  "<!--\r\n~~~\r\n## Комментарий\r\n-->\r\n"
                  "```text\r\n<!--\r\n```\r\n\\<!--\r\n## Второй раздел\r\n")
        original, lines = project.visible_lines(source)
        self.assertEqual(len(lines), len(original))
        self.assertEqual(lines, ["Вход `<!--` и ``a ` <!--`` ", "## Видимый раздел", "`-->`",
                                 "", "", "", "", "", "", "", r"\<!--", "## Второй раздел"])
        for ambiguous in ("Текст <!--\n\n## Видимый\n-->", "<!--\n## Скрытый", "~~~\n## Скрытый"):
            with self.subTest(ambiguous=ambiguous), self.assertRaises(ValueError):
                project.visible_lines(ambiguous)

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.factory = root / "openspec/specs"
        self.change = root / "openspec/changes/normal-change"
        shutil.copytree(EXAMPLE / "before/openspec/specs", self.factory)
        shutil.copytree(EXAMPLE / "prepared/from-openspec-quote-breakdown", self.change,
                        ignore=shutil.ignore_patterns("import-*", "source-inventory.json"))
        self.misplaced = self.factory / "03-codemap/trace-wrong.md"
        self.misplaced.parent.mkdir(exist_ok=True)
        self.misplaced.write_text("---\ntype: scenario-trace\n---\n# Wrong placement\n", encoding="utf-8")

    def test_normal_cli_creates_evidence_without_import_or_writes_to_the_factory(self):
        original = (self.factory / FN).read_bytes()
        result = subprocess.run([sys.executable, str(SCRIPTS / "change_projection.py"), str(self.change),
                                 "--run", "test-review"], check=True, capture_output=True, encoding="utf-8")
        info = json.loads(result.stdout)
        self.assertIn(FN, info["changed_files"])
        self.assertEqual(original, (Path(info["baseline"]) / FN).read_bytes())
        self.assertNotEqual(original, (Path(info["after"]) / FN).read_bytes())
        self.assertEqual(original, (self.factory / FN).read_bytes())
        for key in ("baseline", "after"):
            self.assertFalse((Path(info[key]) / "03-codemap").exists())
        with self.assertRaisesRegex(ValueError, "already exists"):
            project.review_projection(self.change, "test-review")

    def test_conflicting_before_cannot_publish_partial_output(self):
        path = self.factory / FN
        path.write_text(path.read_text(encoding="utf-8").replace("целой единицы", "двух значащих цифр"), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "must match exactly once"):
            project.review_projection(self.change, "broken")
        self.assertFalse((self.change / ".work/broken").exists())

    def test_marked_up_heading_selector_edits_only_the_exact_section(self):
        path = self.factory / FN
        plain = "## Результат\nВнутренний потребитель получает итоговую сумму."
        marked = plain.replace("Результат", "**Результат**")
        original = path.read_text(encoding="utf-8")
        self.assertIn(plain, original)
        path.write_text(original.replace(plain, plain + "\n\n" + marked), encoding="utf-8")
        draft = self.change / "change.md"
        text = draft.read_text(encoding="utf-8")
        for label in ("**Раздел**:", "- **Раздел:**", "Раздел:"):
            with self.subTest(label=label):
                draft.write_text(text.replace("**Раздел**: `## Результат`", label + " `## **Результат**`"),
                                 encoding="utf-8")
                projection = project.review_projection(self.change)
                actual = (Path(projection["after"]) / FN).read_text(encoding="utf-8")
                self.assertIn(plain + "\n\n## **Результат**\nВнутренний потребитель получает исходную", actual)

    def test_check_layout_selects_layers_before_opening_files(self):
        cmd = [sys.executable, str(SCRIPTS / "check-layout.py"), str(self.factory), "--check"]
        full = subprocess.run(cmd, capture_output=True)
        self.assertEqual(full.returncode, 0, full.stdout + full.stderr)
        self.assertNotIn(b"trace-wrong.md", full.stdout)
        self.misplaced.write_bytes(bytes([255]))  # A scoped check must not even decode this file.
        checked = subprocess.run(cmd + ["--scope", "spec-only"], capture_output=True)
        self.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)

    def test_noncanonical_legacy_dependency_survives_identically_in_both_copies(self):
        api = self.factory / "02-specifications/04-apis/internal/api-unchanged.md"
        api.parent.mkdir(parents=True, exist_ok=True)
        api.write_text("---\ntype: api\nsidecar: legacy-shared.yml\nsidecar_format: yaml\n---\n", encoding="utf-8")
        machine = api.with_name("legacy-shared.yml")
        machine.write_bytes(b"legacy: unchanged\n")
        malformed = api.with_name("api-incomplete.md")
        malformed.write_bytes(b"---\ntype: api\n")
        undecodable = api.with_name("api-unknown.md")
        undecodable.write_bytes(b"# Old Unicode: \xff")
        result = project.review_projection(self.change)
        for tree in ("baseline", "after"):
            for item in (machine, malformed, undecodable):
                self.assertEqual((Path(result[tree]) / item.relative_to(self.factory)).read_bytes(), item.read_bytes())

    def test_source_and_service_directories_are_outside_the_read_scope(self):
        forbidden = []
        for name in ("01-requirements/hidden.py", "02-specifications/04-apis/hidden.py",
                     "01-requirements/.work/log.md", "03-codemap/trace-wrong.md"):
            path = self.factory / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"must never open")
            forbidden.append(path)
        reader = Path.open
        def observe(path, *args, **kwargs):
            if path in forbidden:
                self.fail(f"read forbidden input: {path}")
            return reader(path, *args, **kwargs)
        with patch.object(Path, "open", observe):
            result = project.review_projection(self.change)
        for path in forbidden:
            self.assertFalse((Path(result["after"]) / path.relative_to(self.factory)).exists())

    def test_glossary_h1_is_addressable_for_its_table(self):
        text = "# Глоссарий\n\n| Термин | Значение |\n|---|---|\n| A | One |\n".encode()
        block = dict(path="00-glossary.md", section="# Глоссарий", operation="modify-bullet",
                     before="| A | One |", after="| A | Two |")
        self.assertIn(b"| A | Two |", project.apply_block(text, block))
        with self.assertRaisesRegex(ValueError, "invalid heading route"):
            project.apply_block(text, dict(block, path=FN))

    def test_review_inserts_one_h2_group_after_the_complete_anchor_section(self):
        relative = "01-requirements/04-rules/rules-business.md"
        target = self.factory / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        anchor = "## Постраничная выдача"
        group = "## Нормализация выдачи реквизитов сертификата"
        payload = group + "\n\n- R-PAYLOAD-01. Номер выдаётся в нормализованном виде."
        original = ("---\ntype: rules\nslug: rules-business\n" + group + "\n---\n# Правила\n\n" + anchor +
                    "\n\n### Примеры\n```md\n" + group + "\n```\n\n---\n\nКонец примеров.\n\n## Архив\n")

        def encoded(text):
            return text.replace("\n", "\r\n").encode("utf-8-sig")

        target.write_bytes(encoded(original))
        draft = self.change / "change.md"
        text = draft.read_text(encoding="utf-8").replace(
            "\n### 2.2.", f"\n| 4 | rules | rules-business | {relative} | Новая группа |\n\n### 2.2."
        ).replace("## 5. Файлы", f"### 4.7. rules-business\n**Файл**: {relative}\n**Раздел**: {anchor}\n"
                  f"**Тип правки**: add-section\nПОСЛЕ:\n```md\n{payload}\n```\n\n## 5. Файлы")
        draft.write_text(text, encoding="utf-8")
        result = project.review_projection(self.change)
        self.assertIn(relative, result["changed_files"])
        self.assertEqual((Path(result["after"]) / relative).read_bytes(),
                         encoded(original.replace("## Архив", payload + "\n\n## Архив")))
        self.assertEqual((Path(result["baseline"]) / relative).read_bytes(), target.read_bytes())
        self.assertEqual(target.read_bytes(), encoded(original))

    def test_add_section_at_eof_and_duplicate_detection(self):
        block = dict(path=FN, section="## Last", operation="add-section", after="## New\n### Child\nRule.")
        for ending in (b"", b"\n"):
            with self.subTest(ending=ending):
                data = b"# Rules\n<!--\n## New\n-->\n## Last\nOld." + ending
                result = project.apply_block(data, block)
                self.assertEqual(result, data.rstrip(b"\n") + b"\n\n## New\n### Child\nRule." + ending)
                with self.assertRaisesRegex(ValueError, "already exists"):
                    project.apply_block(result, block)

    def test_add_section_rejects_invalid_payload_or_anchor(self):
        data = b"# Rules\n## Parent\n### Child\n  ## Taken ##\n"
        block = dict(path=FN, section="## Parent", operation="add-section", after="## New")
        for after in ("", "intro\n## New", "### Child", "# Root", "## ###", "## New\n## Second",
                      "## New\n  # Escapes", "```\nexample\n```\n## New", "## Taken"):
            with self.subTest(after=after), self.assertRaises(ValueError):
                project.apply_block(data, dict(block, after=after))
        for anchor in ("# Rules", "### Child", "## Missing"):
            with self.subTest(anchor=anchor), self.assertRaises(ValueError):
                project.apply_block(data, dict(block, section=anchor))
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            project.apply_block(data + b"## Parent\n", block)

    def test_ownership_updates_are_local_and_require_declared_evidence(self):
        text = b"---\r\ntype: api\r\ncontract_origin: imported  # policy\r\n---\r\n# API\r\n"
        block = dict(field="contract_origin", before="imported", after="authored", basis="-> dr-adopt-api")
        declared = [("decision-record", "dr-adopt-api", None)]
        self.assertEqual(project.update_ownership(text, block, declared), text.replace(b"imported",b"authored"))
        with self.assertRaisesRegex(ValueError, "requires imported"):
            project.update_ownership(text, block, [])
        with self.assertRaisesRegex(ValueError, "unsupported set-frontmatter"):
            project.update_ownership(text, dict(block, field="sidecar"), declared)

    def test_reimport_projects_the_pair_only_with_the_declared_digest(self):
        from hashlib import sha256
        import yaml

        api = "02-specifications/04-apis/external/api-demo.md"
        machine = "02-specifications/04-apis/external/api-demo.openapi.yaml"
        owner = self.factory / api
        owner.parent.mkdir(parents=True, exist_ok=True)
        before = b"openapi: 3.0.1\n"
        after = b"openapi: 3.0.2\n"
        old = {"uri": "example:demo", "revision": "r1", "sha256": sha256(before).hexdigest()}
        new = dict(old, revision="r2", sha256=sha256(after).hexdigest())
        owner.write_text("---\ntype: api\nslug: api-demo\nscope: external\nsidecar: api-demo.openapi.yaml\n"
                         "sidecar_format: openapi\ncontract_origin: imported\ncontract_source:\n"
                         + "".join(f"  {key}: {value}\n" for key, value in old.items()) + "---\n# Demo\n", encoding="utf-8")
        (self.factory / machine).write_bytes(before)
        (self.change / "new/api-demo.openapi.yaml").write_bytes(after)
        draft = self.change / "change.md"
        text = draft.read_text(encoding="utf-8").replace(
            "\n### 2.2.", f"\n| 4 | api | api-demo | {api} | source |\n| 5 | api | api-demo | {machine} | schema |\n\n### 2.2."
        ).replace("## 5. Файлы", "#### 4.9. api-demo — source\n**Файл**: " + api +
                  "\n- **Тип:** set-frontmatter\n- **Поле:** contract_source\n- **Было:** " + json.dumps(old) +
                  "\n- **Стало:** " + json.dumps(new) + "\n- **Основание:** новая ревизия источника\n\n## 5. Файлы")
        text = text.replace("## 6. REMOVED", "- `new/api-demo.openapi.yaml` — schema\n\n## 6. REMOVED")
        quoted = text.replace("**Поле:** contract_source", "**Поле:** `contract_source`")
        for variant in (text, quoted):
            with self.subTest(quoted=variant == quoted):
                draft.write_text(variant, encoding="utf-8")
                result = project.review_projection(self.change)
                root = Path(result["after"])
                self.assertEqual((root / machine).read_bytes(), after)
                metadata = yaml.safe_load(project.header_text((root / api).read_text(encoding="utf-8")))
                self.assertEqual(metadata["contract_source"], new)
                draft.write_text(variant.replace(new["sha256"], "f" * 64), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "digest differs"):
                    project.review_projection(self.change)
        # Revisions may change while the machine file stays byte-for-byte identical.
        metadata_only = quoted.replace(f"| 5 | api | api-demo | {machine} | schema |\n", "").replace(
            "- `new/api-demo.openapi.yaml` — schema\n", "")
        (self.change / "new/api-demo.openapi.yaml").unlink()
        draft.write_text(metadata_only, encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "digest differs"):
            project.review_projection(self.change)
        draft.write_text(metadata_only.replace(new["sha256"], old["sha256"]), encoding="utf-8")
        result = project.review_projection(self.change)
        self.assertEqual((Path(result["after"]) / machine).read_bytes(), before)
        (self.change / "new/api-demo.openapi.yaml").write_bytes(after)
        draft.write_text(text, encoding="utf-8")
        shutil.copyfile(EXAMPLE / "prepared/from-openspec-quote-breakdown/import-map.json",
                        self.change / "import-map.json")
        with self.assertRaisesRegex(ValueError, "unsupported projection operation: set-frontmatter"):
            project.checked_review_plan(self.change, self.factory)

    def test_changed_input_during_projection_is_rejected_before_publication(self):
        orig = project.project_plan

        def race(*args, **kwargs):
            result = orig(*args, **kwargs)
            with (self.change / "change.md").open("a", encoding="utf-8") as stream:
                stream.write("\nnew revision\n")
            return result
        with patch.object(project, "project_plan", side_effect=race), self.assertRaisesRegex(ValueError, "inputs changed"):
            project.review_projection(self.change, "race")
        self.assertFalse((self.change / ".work/race").exists())
