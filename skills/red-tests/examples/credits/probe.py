"""Local credits example. B1 tests the new lower bound, R1 covers existing behavior."""
import json
from pathlib import Path
from queue import Queue
from threading import Thread
import shutil
import subprocess
import sys
import tempfile

TARGETS = {"TP:B1"}
deployment = service = None
responses = Queue()


def read_responses():
    for line in service.stdout:
        responses.put(line)
    responses.put("")


def up(run_id):
    global deployment, service
    deployment = tempfile.TemporaryDirectory(prefix="credits-" + run_id)
    shutil.copyfile("credits.py", Path(deployment.name) / "credits.py")
    service = subprocess.Popen([sys.executable, "-B", "credits.py"], cwd=deployment.name,
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    Thread(target=read_responses, daemon=True).start()
    if responses.get(timeout=5).strip() != "ready":
        raise RuntimeError("Local credits service did not start")


def check(run_id, tp, row):
    inputs, expected = {"TP:B1": ([-2], [0]), "TP:R1": ([0, 2], [0, 2])}[tp]
    print(json.dumps(inputs), file=service.stdin, flush=True)
    observed = json.loads(responses.get(timeout=5))
    if not isinstance(observed, list) or len(observed) != len(inputs) or any(type(n) is not int for n in observed):
        raise RuntimeError("Invalid response from local credits service")
    return expected, observed


def down(run_id):
    try:
        if service:
            try:
                service.stdin.close()
                service.wait(timeout=5)
            except subprocess.TimeoutExpired:
                service.kill()
                service.wait()
                raise
            if service.returncode:
                raise RuntimeError("Local credits service failed")
    finally:
        if deployment:
            deployment.cleanup()
