"""The installed GigaCode skill and slash-command registries must agree."""

import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from zipfile import ZipFile

import yaml


SCRIPT = Path(__file__).resolve().parents[1] / "build_extension.py"
SPEC = importlib.util.spec_from_file_location("build_extension", SCRIPT)
builder = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(builder)

OPERATIONS = set("""
    accept apply archive cases continue derive explore expose ff impl-plan import-from-openspec
    init migrate new pack propose recover red-tests release review status sync test-plan testgen update verify
""".split())


class ExtensionNamesTest(unittest.TestCase):
    def test_installed_registries(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = builder.build(builder.ROOT, Path(tmp) / "candidate.zip")
            with ZipFile(path) as package:
                manifest = json.loads(package.read("gigacode-extension.json"))
                names = package.namelist()
                services = {}
                for filename in names:
                    parts = filename.split("/")
                    if len(parts) == 3 and parts[0] == manifest["skills"] and parts[2] == "SKILL.md":
                        header = package.read(filename).decode().split("---\n", 2)[1]
                        local_name = yaml.safe_load(header)["name"]
                        self.assertEqual(parts[1], local_name)
                        services[f"{manifest['name']}:{local_name}"] = filename
                self.assertEqual(set(services), {f"mspx:{op}" for op in OPERATIONS | {"gen", "masterspec"}})

                prefix = manifest["commands"] + "/"
                commands = {name for name in names if name.startswith(prefix) and name.endswith(".md")}
                self.assertEqual(commands, {f"{prefix}mspx-{op}.md" for op in OPERATIONS})
                for op in OPERATIONS:
                    with self.subTest(op=op):
                        self.assertIn(f"`mspx:{op}`", package.read(f"{prefix}mspx-{op}.md").decode())

    def test_rejects_duplicated_prefix_and_wrong_delegation(self):
        for skill, target, error in [
            ("mspx-review", "mspx:mspx-review", "unprefixed local skill"),
            ("review", "mspx:verify", "must delegate to mspx:review"),
            ("review", "masterspec:mspx-review", "must delegate to mspx:review"),
        ]:
            with self.subTest(skill=skill, target=target), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                (root / "gigacode-extension.json").write_bytes((builder.ROOT / "gigacode-extension.json").read_bytes())
                for name in {"gen", "masterspec", skill}:
                    folder = root / "skills" / name
                    folder.mkdir(parents=True)
                    (folder / "SKILL.md").write_text(f"---\nname: {name}\ndescription: Test\n---\n", encoding="utf-8")
                (root / "commands").mkdir()
                wrapper = root / "commands" / f"mspx-{skill}.md"
                wrapper.write_text(f"---\ndescription: Test\n---\nUse `{target}`.\n", encoding="utf-8")
                with self.assertRaisesRegex(ValueError, error):
                    builder.inventory(root)
