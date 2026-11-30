"""Convert kubectl's Secret JSON stream to a validated data-only manifest."""
import base64
import json
import re
import sys


def main():
    remaining = sys.stdin.read().lstrip()
    decoder = json.JSONDecoder()
    items = []
    while remaining:
        secret, end = decoder.raw_decode(remaining)
        remaining = remaining[end:].lstrip()
        fields = secret.pop("stringData", {})
        if secret.get("kind") != "Secret" or not fields:
            raise SystemExit("Expected a Secret containing stringData")
        if any(not isinstance(value, str) or not value.strip() or re.search(r"<[a-z][a-z0-9-]*>", value)
               or "example.invalid" in value for value in fields.values()):
            raise SystemExit("Fill every configuration placeholder before applying")
        secret["data"] = {key: base64.b64encode(value.encode()).decode() for key, value in fields.items()}
        items.append(secret)
    if not items:
        raise SystemExit("No configuration provided")
    print(json.dumps({"apiVersion": "v1", "kind": "List", "items": items}))


if __name__ == "__main__":
    main()
