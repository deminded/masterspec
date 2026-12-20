"""Inject a single corruption after normal publication, before either route can record PASS."""
from __future__ import annotations

import argparse
from contextlib import nullcontext
from hashlib import sha256
import json
from pathlib import Path
import shutil
import sys
import tempfile
import time
from unittest.mock import patch
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import smoke_release as smoke


def exercise(installed, project, route, openspec, variant):
    publish = smoke.publish
    reached = []

    def corrupt(*args):
        publish(*args)
        target = project / "openspec/specs" / smoke.TC
        text = target.read_text(encoding="utf-8")
        if variant == "table":
            altered = text + "\n   | Вход | Результат |\n   |---|---|\n   | 2 | 99 |\n"
        else:
            altered = text.replace("Отображаются", "\n\n   <div hidden>\n\n   Отображаются") + "\n   </div>\n"
        smoke.expect(altered != text, "Fixture body did not change")
        smoke.write(target, altered)
        reached.append(target)

    with patch.object(smoke, "publish", side_effect=corrupt):
        try:
            smoke.exercise(installed, project, route, openspec)
        except RuntimeError as exc:
            reason = str(exc)
            smoke.expect(len(reached) == 1 and any(marker in reason for marker in (
                "R1 #nonnegative", "Unexpected published document", "Expected exactly one published step",
                "not an observable result")), f"Unexpected failure: {reason}")
        else:
            raise RuntimeError(f"{route} accepted the {variant} mutation")
    change = project / "openspec/changes/bound-credits"
    for filename in ("implementation-verification.md", "certification-report.md"):
        smoke.expect(not (change / filename).exists(), f"Unexpected {filename} on {route} / {variant}")
    return dict(blocked_before_pass=True, reason=reason)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("extension", type=Path)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--simulate-reader-pass", action="store_true",
                        help="simulate an erroneous positive parser result and require the independent oracle to stop")
    args = parser.parse_args()
    openspec = shutil.which("openspec")
    smoke.expect(openspec, "OpenSpec CLI must be on PATH")
    report = dict(sha256=sha256(args.extension.read_bytes()).hexdigest(), runs={})
    start = time.perf_counter()
    simulated = (patch.object(smoke, "spec_evidence", return_value="| R1 | PASS | Fixture reader missed the corruption |\n")
                 if args.simulate_reader_pass else nullcontext())
    with tempfile.TemporaryDirectory(prefix="mspx-mutations-") as tmp, simulated as reader:
        installed = Path(tmp) / "extension"
        with ZipFile(args.extension) as package:
            smoke.check_test_plan_artifacts(package)
            report["fingerprint"] = smoke.check_fingerprint(package)
            package.extractall(installed)
        for route in ("spec-only", "implementation"):
            for variant in ("table", "hidden"):
                name = f"{route}-{variant}"
                result = exercise(installed, Path(tmp) / name, route, openspec, variant)
                if reader is not None:
                    smoke.expect(reader.call_count == len(report["runs"]) + 1 and
                                 result["reason"] == f"Unexpected published document: {smoke.TC}",
                                 f"{name}: the independent comparison did not catch the corruption")
                    report["simulated_reader_positive"] = reader.call_count
                report["runs"][name] = result
                print(f"PASS {name}: stopped before verification", flush=True)
                report["seconds"] = round(time.perf_counter() - start, 2)
                args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
