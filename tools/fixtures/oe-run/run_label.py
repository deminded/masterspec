"""Export successes from the test runner, including marker addresses of executed methods."""
import inspect
import json
from pathlib import Path
import subprocess
import sys
import unittest
import uuid

from test_label import Label


class Results(unittest.TextTestResult):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.tests = {}

    def addSuccess(self, test):
        super().addSuccess(test)
        method = getattr(test, test._testMethodName)
        source = Path(inspect.getsourcefile(method))
        lines = source.read_text(encoding="utf-8").splitlines()
        number = inspect.getsourcelines(method)[1] - 1
        markers = []
        while number and lines[number - 1].lstrip().startswith("#"):
            if lines[number - 1].lstrip().startswith("# mspx:tc "):
                markers.append(f"{source.name}:{number}")
            number -= 1
        self.tests[test.id()] = {"result": "PASS", "markers": markers}


if __name__ == "__main__":
    checked_input = sys.argv[1]
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(Label)
    result = unittest.TextTestRunner(resultclass=Results).run(suite)
    exit_code = int(not result.wasSuccessful())
    run = dict(id=uuid.uuid4().hex, command="python -B run_label.py " + checked_input,
               environment="local-wsgi", exit_code=exit_code, tests=result.tests)
    print(json.dumps(dict(checked_input=checked_input, revisions={".": revision}, runs=[run])))
    sys.exit(exit_code)
