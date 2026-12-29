"""The model lists that the New run form offers (robocoder/agents/models.py), and their copy in GET /api/session."""
import http.client
import json
import threading

import pytest

from robocoder.agents.http_llm import ENDPOINTS
from robocoder.agents.models import MODELS, default_model, models_payload
from robocoder.runs import AGENT_BODY_KEYS, MODEL_RE, RunManager
from robocoder.serve import make_server
from robocoder.specdraft import DEFAULT_MODELS

WITH_MODEL = sorted(set(ENDPOINTS) | {name for name, keys in AGENT_BODY_KEYS.items() if "model" in keys})


def test_every_provider_and_agent_that_takes_a_model_has_a_list():
    assert sorted(MODELS) == WITH_MODEL


@pytest.mark.parametrize("name", WITH_MODEL)
def test_each_listed_model_is_accepted_by_the_run_api(name, tmp_path):
    ids = [m for m, _ in MODELS[name]]
    assert ids and len(set(ids)) == len(ids)
    assert all(label.strip() for _, label in MODELS[name])
    manager = RunManager(tmp_path)
    for model in ids:
        assert MODEL_RE.fullmatch(model)
        who = {"agent": name} if name in AGENT_BODY_KEYS else {"provider": name}
        assert manager.validate({"task_id": "arm_reach", "model": model, **who}).model == model


def test_the_first_model_is_the_default_and_task_drafts_use_the_same():
    assert DEFAULT_MODELS == {p: MODELS[p][0][0] for p in ENDPOINTS}
    assert default_model("claude") == default_model("agy") == "default"  # the CLI chooses, as in `robocoder run`


def test_models_that_the_provider_shut_down_are_not_offered():
    # https://developers.openai.com/api/docs/deprecations: shut down on 2026-12-11
    assert not {m for m, _ in MODELS["openai"]} & {"gpt-5", "gpt-5-mini", "gpt-5-nano", "gpt-5-pro"}


def test_retired_ids_of_the_other_providers_are_not_offered():
    # read 2026-12-28: aistudio.google.com/docs/models, docs.mistral.ai/getting-started/models/models_overview,
    # api-docs.deepseek.com, console.groq.com/docs/deprecations
    gone = {"google": {"gemini-4-argon", "gemini-2.5-pro", "gemini-2.5-flash"}, "deepseek": {"deepseek-v4-flash", "deepseek-chat", "deepseek-reasoner"},
            "mistral": {"mistral-medium-latest", "mistral-large-2512", "codestral-latest"}, "groq": {"llama-3.3-70b-versatile", "llama-3.1-8b-instant"}}
    for provider, ids in gone.items():
        assert not {m for m, _ in MODELS[provider]} & ids


@pytest.mark.parametrize("allow_non_loopback", [False, True])
def test_session_sends_the_lists(tmp_path, allow_non_loopback):
    server = make_server(root=tmp_path, port=0, allow_non_loopback=allow_non_loopback)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    try:
        conn = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=10)
        conn.request("GET", "/api/session")
        data = json.loads(conn.getresponse().read())
    finally:
        server.shutdown()
        server.server_close()
    assert data["models"] == models_payload()
    assert data["models"]["anthropic"][0] == {"id": DEFAULT_MODELS["anthropic"], "label": MODELS["anthropic"][0][1]}
    assert set(data["providers"]) <= set(data["models"])
