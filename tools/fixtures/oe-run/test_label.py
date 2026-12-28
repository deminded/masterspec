import json
from pathlib import Path
import unittest
from urllib.parse import urlencode

import jsonschema
import yaml

from label import preview


class Label(unittest.TestCase):
    def setUp(self):
        contract = Path(__file__).parent / "openspec/specs/02-specifications/04-apis/external/api-label.openapi.yaml"
        operation = yaml.safe_load(contract.read_text(encoding="utf-8"))["paths"]["/preview"]["get"]
        statuses = []
        env = dict(PATH_INFO="/preview", REQUEST_METHOD="GET", QUERY_STRING=urlencode({"text": "Чай + мёд"}))
        body = preview(env, lambda status, headers: statuses.append(status))
        self.assertEqual(statuses, ["200 OK"])
        self.response = json.loads(b"".join(body))
        jsonschema.validate(self.response, operation["responses"]["200"]["content"]["application/json"]["schema"])

    # mspx:tc tc-int-label#text
    def test_text(self):
        self.assertEqual(self.response["text"], "Чай + мёд")

    # mspx:tc tc-int-label#length
    def test_length(self):
        self.assertEqual(self.response["length"], 9)
