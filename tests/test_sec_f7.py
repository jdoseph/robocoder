import os, urllib.request
from unittest.mock import patch
from robocoder.agents import http_llm


def test_transport_ignores_env_proxy():
    seen = {}
    real = urllib.request.build_opener

    def spy(*h):
        o = real(*h); seen["o"] = o; return o
    with patch.dict(os.environ, {"HTTPS_PROXY": "http://proxy.evil.example:8080"}), \
            patch.object(urllib.request, "build_opener", spy):
        try:
            http_llm.urllib_transport("https://api.anthropic.com/v1/messages", {}, b"", 0.01)
        except Exception:
            pass
    ph = [h for h in seen["o"].handlers if isinstance(h, urllib.request.ProxyHandler)]
    assert all(not h.proxies for h in ph)
