import json
from robocoder.redact import redact, redact_bytes

K = 'mykey/with"quote-12345678'


def test_json_escaped_forms_redacted():
    assert K not in redact(json.dumps({"error": "bad key " + K}), [K])
    assert "quote-12345678" not in redact(json.dumps({"e": K}).replace("/", "\\/"), [K])
    k2 = "kéy/üñí-12345678"
    assert "12345678" not in redact(json.dumps({"e": k2}), [k2])
    assert "12345678" not in redact_bytes(json.dumps({"e": k2}).encode(), [k2]).decode()
    assert "12345678" not in redact_bytes(json.dumps({"e": K}).encode(), [K]).decode()
