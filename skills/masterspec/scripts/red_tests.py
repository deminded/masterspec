"""Self-contained red/run.py. Only an explicit invocation loads project probe.py."""
import argparse
from contextlib import redirect_stdout
from copy import deepcopy
import json
import os
from pathlib import Path
import re
import runpy
import sys
import tempfile
import uuid


def runner_bytes():
    return Path(__file__).read_bytes()


def require(condition, message):
    if not condition:
        raise ValueError(message)


def encode(value):
    # Compare JSON types too (in Python True == 1).
    return json.dumps(value, sort_keys=True, allow_nan=False)


def read_json(path):
    def unique(pairs):
        obj = dict(pairs)
        require(len(obj) == len(pairs), f"Duplicate JSON key in {path.name}")
        return obj

    data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique)
    require(isinstance(data, dict), f"Expected an object in {path.name}")
    encode(data)
    return data


def measurement(target, expected, observed, green=False):
    require(expected is not None and observed is not None, "Missing measurement; wrap an explicit null in its field")
    match = encode(expected) == encode(observed)
    verdict = "PASS" if match else "RED" if target and not green else "FAIL"
    return dict(target=target, expected=expected, observed=observed, verdict=verdict,
                exit_code=0 if match else 4, cause="match" if match else "product")


def validate(plan, result):
    """Recompute every RED/control verdict without importing the project."""
    require(isinstance(result, dict) and result.keys() == {"mode", "run_id", "checked_input", "up", "down", "checks"}
            and result["mode"] == "red" and result["run_id"] == plan["run_id"]
            and result["checked_input"] == plan["checked_input"], "Wrong RED run or inputs")
    require(all(type(result.get(stage)) is int and result[stage] == 0 for stage in ("up", "down")),
            "RED environment startup or cleanup failed")
    checks = result.get("checks")
    require(isinstance(checks, dict) and checks.keys() == plan["checks"].keys(),
            "RED results must cover exactly the test-plan IDs")
    targets = 0
    for tp, item in checks.items():
        require(isinstance(item, dict) and type(item.get("target")) is bool
                and "observed" in item and "expected" in item, f"{tp}: missing RED measurement")
        target = item["target"]
        row = measurement(target, item["expected"], item["observed"])
        needed = "RED" if target else "PASS"
        require(encode(row) == encode(item) and row["verdict"] == needed, f"{tp}: expected {needed}")
        targets += target
    require(targets, "At least one RED target is required")


def stage(function, run_id):
    try:
        code = function(run_id)
        require(code is None or type(code) is int, "Expected None or integer exit code")
        return 0 if code is None else code
    except (Exception, SystemExit) as exc:
        print(f"{getattr(function, '__name__', 'stage')}: {type(exc).__name__}", file=sys.stderr)
        return 6


def execute(plan, probe, green):
    targets = probe["TARGETS"]
    require(isinstance(targets, (set, frozenset)) and targets and targets <= plan["checks"].keys(),
            "TARGETS must be a non-empty subset of test-plan IDs")
    run_id = uuid.uuid4().hex if green else plan["run_id"]
    checks = {tp: dict(target=tp in targets, verdict="NOT CHECKED", exit_code=6, cause="environment")
              for tp in plan["checks"]}
    result = dict(mode="green" if green else "red", run_id=run_id,
                  checked_input=plan["checked_input"], checks=checks)
    up, check, down = probe["up"], probe["check"], probe["down"]
    try:
        result["up"] = stage(up, run_id)
        if result["up"] == 0:
            for tp, row in plan["checks"].items():
                try:
                    pair = check(run_id, tp, deepcopy(row))
                    require(isinstance(pair, tuple) and len(pair) == 2, "Expected (expected, observed)")
                    checks[tp] = measurement(tp in targets, *deepcopy(pair), green=green)
                except (Exception, SystemExit) as exc:
                    print(f"{tp}: {type(exc).__name__}", file=sys.stderr)
    finally:
        result["down"] = stage(down, run_id)
    return result


def save(path, data):
    handle = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    tmp = Path(handle.name)
    try:
        with handle:
            handle.write((encode(data) + "\n").encode("utf-8"))
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def main(result_stream):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--green", action="store_true")
    green = parser.parse_args().green
    here = Path(__file__).absolute()
    require(here.name == "run.py" and here == here.resolve(), "Use the generated red/run.py")
    folder = here.parent
    plan_path, script, output = (folder / name for name in ("plan.json", "probe.py", "results.json"))
    for path in (plan_path, script, output):
        require(path == path.resolve() and (not path.exists() or path.is_file()), f"Invalid path: {path}")
    plan = read_json(plan_path)
    require(re.fullmatch(r"[a-f0-9]{32}", plan["run_id"])
            and re.fullmatch(r"[a-f0-9]{64}", plan["checked_input"]), "Invalid run_id or checked_input")
    if green:
        baseline = read_json(output)
        validate(plan, baseline)
    else:
        journal = folder.parent / ".mspx-state.json"
        if journal.exists():
            require(journal == journal.resolve() and journal.is_file(), "Invalid workflow journal path")
            receipt = read_json(journal).get("red-tests", {})
            require(receipt.get("run_id") != plan["run_id"], "RED already recorded. Use --green")
        # A failed or interrupted retry must not leave the previous success in place.
        save(output, {"run_id": plan["run_id"], "mode": "in-progress"})
    with redirect_stdout(sys.stderr):
        try:
            result = execute(plan, runpy.run_path(str(script)), green)
        except SystemExit as exc:
            raise ValueError("probe.py exited before completing the run") from exc
    if not green:
        save(output, result)
    print(encode(result), file=result_stream)
    if not green:
        validate(plan, result)
        return
    require(result["up"] == result["down"] == 0, "GREEN environment startup or cleanup failed")
    for tp, item in result["checks"].items():
        previous = baseline["checks"][tp]
        require(item["verdict"] == "PASS" and item["target"] == previous["target"]
                and encode(item["expected"]) == encode(previous["expected"]), f"{tp}: expected GREEN with same oracle")


if __name__ == "__main__":
    sys.dont_write_bytecode = True
    try:
        # redirect_stdout only affects Python. Reserve the original stdout for
        # one JSON result and give subprocesses the diagnostic stream on fd 1.
        with os.fdopen(os.dup(1), "w", encoding="utf-8") as result_stream:
            os.dup2(2, 1)
            main(result_stream)
    except (KeyError, OSError, TypeError, ValueError) as error:
        sys.exit(str(error))
