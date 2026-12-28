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

    def test_scope_and_projection_share_the_captured_bytes(self):
        target = self.factory / FN
        staged = self.change / "new/tc-acc-quote-breakdown.md"
        draft = self.change / "change.md"
        paths = {path: path.read_bytes() for path in (draft, target, staged)}
        check = project.SCOPE.check
        project_plan = project.project_plan

        def replace_while_reading(function):
            def wrapped(*args, **kwargs):
                try:
                    for path in paths:
                        path.write_bytes(b"not the review input")
                    return function(*args, **kwargs)
                finally:
                    for path, data in paths.items():
                        path.write_bytes(data)
            return wrapped

        with patch.object(project.SCOPE, "check", side_effect=replace_while_reading(check)), \
                patch.object(project, "project_plan", side_effect=replace_while_reading(project_plan)):
            _, _, before, after = project.checked_review_plan(self.change, self.factory)
        self.assertEqual(before[FN], paths[target])
        self.assertEqual(after["01-requirements/08-test-cases/" + staged.name], paths[staged])

    def test_incomplete_native_import_cannot_enter_either_projection(self):
        for name in ("source-inventory.json", "import-map.json"):
            with self.subTest(name=name):
                path = self.change / name
                path.write_bytes(b"{}")
                with self.assertRaisesRegex(ValueError, "both import-map.json and source-inventory.json"):
                    project.checked_review_plan(self.change, self.factory)
                path.unlink()

    def test_invalid_normative_paths_are_not_silently_excluded(self):
        # Exercise the Windows check on every OS without creating a device path.
        with self.assertRaisesRegex(ValueError, "reserved"):
            project.SCOPE.target_path("01-requirements/aux/fn-lost.md")
        validate = project.SCOPE.target_path

        def reject(path):
            if path == "01-requirements/02-functions/fn-independent.md":
                return validate("01-requirements/aux/fn-lost.md")
            return validate(path)

        (self.factory / FN).with_name("fn-independent.md").write_bytes(b"requirement")
        with patch.object(project.SCOPE, "target_path", side_effect=reject), self.assertRaisesRegex(ValueError, "reserved"):
            project.review_projection(self.change)

    def test_legacy_schema_cannot_pull_a_service_file_into_review(self):
        owner = self.factory / "02-specifications/04-apis/internal/api-obsolete.md"
        owner.parent.mkdir(parents=True, exist_ok=True)
        for name in (".git", ".work", ".research", "changes", "tasks.md"):
            self.assertIsNone(project.declared_review_sidecar(
                f"---\ntype: api\nschema:\n  file: {name}\n---\n".encode()))
        owner.write_bytes(b"---\ntype: api\nschema:\n  file: tasks.md\n---\n")
        service = owner.with_name("tasks.md")
        service.write_bytes(b"service")
        original = Path.open

        def no_service(path, *args, **kwargs):
            if path == service:
                self.fail("read tasks.md through schema.file")
            return original(path, *args, **kwargs)

        with patch.object(Path, "open", no_service):
            result = project.review_projection(self.change)
        for label in ("baseline", "after"):
            self.assertFalse((Path(result[label]) / service.relative_to(self.factory)).exists())

    def test_machine_only_summary_loads_owner_without_opening_the_full_tree(self):
        directory = "02-specifications/04-apis/internal/"
        owner = directory + "api-policy.md"
        machine = directory + "api-policy.yaml"
        (self.factory / owner).parent.mkdir(parents=True, exist_ok=True)
        (self.factory / owner).write_bytes(b"---\ntype: api\nslug: api-policy\nscope: internal\n"
                                            b"sidecar: api-policy.yaml\nsidecar_format: yaml\n---\n")
        (self.factory / machine).write_bytes(b"version: old")
        replacement = self.change / "new/api-policy.yaml"
        replacement.write_bytes(b"version: new")
        draft = self.change / "change.md"
        text = draft.read_text(encoding="utf-8").replace(
            "### 2.2.", f"| 4 | api | api-policy | {machine} | schema |\n\n### 2.2."
        ).replace("## 6. REMOVED", "- `new/api-policy.yaml`\n\n## 6. REMOVED")
        draft.write_text(text, encoding="utf-8")
        extra = (self.factory / FN).with_name("fn-independent.md")
        extra.write_bytes(b"not a target")
        _, _, before, after = project.checked_review_plan(self.change, self.factory)
        self.assertIn(owner, before)
        self.assertNotIn(extra.relative_to(self.factory).as_posix(), before)
        self.assertEqual(after[machine], b"version: new")
        conflict = text.replace("### 2.3. REMOVED\nНет изменений.", "### 2.3. REMOVED\n"
                                "| # | Тип | Slug | Путь | Причина |\n|---|---|---|---|---|\n"
                                f"| 1 | api | api-policy | {owner} | retired |")
        draft.write_text(conflict, encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "conflicts with MODIFIED"):
            project.checked_review_plan(self.change, self.factory)
        draft.write_text(text, encoding="utf-8")
        replacement.write_bytes(b"version: old")
        with self.assertRaisesRegex(ValueError, "MODIFIED target is unchanged"):
            project.checked_review_plan(self.change, self.factory)

    def test_local_yaml_tag_does_not_hide_the_removed_pair(self):
        owner = "02-specifications/04-apis/internal/api-retired.md"
        machine = owner.removesuffix(".md") + ".custom"
        (self.factory / owner).parent.mkdir(parents=True, exist_ok=True)
        (self.factory / owner).write_bytes(b"---\ntype: api\nslug: api-retired\nscope: internal\n"
                                          b"sidecar: api-retired.custom\nother: !local value\n---\n")
        (self.factory / machine).write_bytes(b"legacy")
        draft = self.change / "change.md"
        text = draft.read_text(encoding="utf-8").replace(
            "### 2.3. REMOVED\nНет изменений.", "### 2.3. REMOVED\n| # | Тип | Slug | Путь | Причина |\n"
            f"|---|---|---|---|---|\n| 1 | api | api-retired | {owner} | retired |")
        draft.write_text(text, encoding="utf-8")
        _, _, before, after = project.checked_review_plan(self.change, self.factory)
        self.assertEqual(before.keys() - after.keys(), {owner, machine})
        info = project.review_projection(self.change)
        self.assertIn(machine, info["changed_files"])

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
        for name in ("import-map.json", "source-inventory.json"):
            shutil.copyfile(EXAMPLE / "prepared/from-openspec-quote-breakdown" / name, self.change / name)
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
