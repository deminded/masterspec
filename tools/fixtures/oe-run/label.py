"""UTF-8 label preview, a WSGI service with no dependencies."""
import json
from urllib.parse import parse_qs


def preview(environ, start_response):
    if environ["REQUEST_METHOD"] != "GET" or environ["PATH_INFO"] != "/preview":
        start_response("404 Not Found", [])
        return []
    values = parse_qs(environ["QUERY_STRING"], keep_blank_values=True).get("text", [])
    if len(values) != 1:
        start_response("400 Bad Request", [])
        return []
    text = values[0]
    start_response("200 OK", [("Content-Type", "application/json")])
    return [json.dumps({"text": text, "length": len(text)}).encode()]
