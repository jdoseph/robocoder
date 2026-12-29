"""The OpenRouter key in two halves, one in the OS keychain and one in a private file: saving, moving what older versions kept,
Disconnect, and the audit that the key never gets out. What a real macOS jail can read of it is tested in test_seatbelt.py.

No real keychain is used: Linux gets a stand-in for the `keyring` package, macOS a stand-in for the `security` program."""
from __future__ import annotations

import base64
import fcntl
import json
import os
import subprocess
import sys
import threading
import time
import types

import pytest

from robocoder import keychain, openrouter
from robocoder.agents import base
from tests.fake_llm import FakeTransport
from tests.test_openrouter_connect import KEY, RUN, Exchange, callback, config, connect, connected, mk  # noqa: F401
from tests.test_serve import post, req
from tests.test_serve_runs import start_run, wait_done

OLD = "sk-or-v1-OLDCANARY0123456789abcdef"
# Reads its commands like Apple's tool: the key as hex in a line of stdin under -i, never in argv.
SECURITY = """#!{python}
import json, os, shlex, sys
here = {here!r}
store, args = os.path.join(here, "store.json"), sys.argv[1:]
with open(os.path.join(here, "argv"), "a") as log:
    log.write(json.dumps(args) + "\\n")
if os.path.exists(os.path.join(here, "locked")) and not (args[0] == "find-generic-password" and args[-1] != "-w"):
    sys.exit("security: User interaction is not allowed. " + sys.stdin.read())
items = json.load(open(store)) if os.path.exists(store) else {{}}
if args == ["-i"]:
    args = shlex.split(sys.stdin.readline())
opt = lambda name: args[args.index(name) + 1]
item = opt("-s") + "/" + opt("-a")
if args[0] == "add-generic-password":
    assert "-U" in args or item not in items
    items[item] = bytes.fromhex(opt("-X")).decode()
elif item not in items:
    sys.exit(44)
elif args[0] == "delete-generic-password":
    del items[item]
elif args[0] == "find-generic-password":
    print(items[item] if args[-1] == "-w" else "attributes only")
else:
    sys.exit(2)
json.dump(items, open(store, "w"))
"""


class Chain:
    """What a test sees of a stand-in keychain: `items()` is {"service/account": value}. read() and put() are the item of older
    versions, which holds the whole key."""

    def __init__(self, kept_in, items, put, lock):
        self.kept_in, self.items, self.put, self.lock = kept_in, items, put, lock

    def read(self):
        return self.items().get("robocoder/openrouter")


def assert_split(chain, config, key):  # noqa: F811
    """The key is stored, and neither the keychain nor the file alone has it."""
    assert openrouter.load_key() == key and openrouter.kept_in() == chain.kept_in
    half = json.loads(config.read_text())
    assert list(half) == ["half"] and os.stat(config).st_mode & 0o777 == 0o600
    assert list(chain.items()) == ["robocoder/openrouter-half"]
    for part in (half["half"], *chain.items().values()):
        raw = base64.b64decode(part, validate=True)
        assert len(raw) == len(key) and key not in part and key.encode() not in raw


def linux(monkeypatch) -> Chain:
    items, state = {}, {"locked": False}

    class Keyring:
        viable = True

        def _check(self):
            if state["locked"]:
                raise RuntimeError(f"locked {KEY}")

        def get_password(self, service, user):
            self._check()
            return items.get((service, user))

        def set_password(self, service, user, password):
            self._check()
            items[service, user] = password

        def delete_password(self, service, user):
            self._check()
            del items[service, user]

    service = types.ModuleType("keyring.backends.SecretService")
    service.Keyring = Keyring
    backends = types.ModuleType("keyring.backends")
    backends.SecretService = service
    package = types.ModuleType("keyring")
    package.backends = backends
    storage = types.ModuleType("secretstorage")  # what keyring uses; its search also gives locked items and asks for nothing
    storage.dbus_init = lambda: open(os.devnull)
    storage.search_items = lambda bus, query: iter([1] if (query["service"], query["username"]) in items else [])
    for name, module in (("secretstorage", storage), ("keyring", package), ("keyring.backends", backends), ("keyring.backends.SecretService", service)):
        monkeypatch.setitem(sys.modules, name, module)
    monkeypatch.setattr(keychain, "PLATFORM", "linux")
    return Chain("secret_service", lambda: {"/".join(k): v for k, v in items.items()},
                 lambda key: items.__setitem__(("robocoder", "openrouter"), key), lambda on=True: state.update(locked=on))


def macos(monkeypatch, tmp_path) -> Chain:
    here = tmp_path / "mac"
    here.mkdir()
    tool = here / "security"
    tool.write_text(SECURITY.format(python=sys.executable, here=str(here)))
    tool.chmod(0o700)
    monkeypatch.setattr(keychain, "PLATFORM", "darwin")
    monkeypatch.setattr(keychain, "SECURITY", str(tool))
    store = here / "store.json"
    items = lambda: json.loads(store.read_text()) if store.exists() else {}  # noqa: E731
    return Chain("macos_keychain", items, lambda key: store.write_text(json.dumps({**items(), "robocoder/openrouter": key})),
                 lambda on=True: (here / "locked").touch() if on else (here / "locked").unlink())


@pytest.fixture(params=["linux", "macos"])
def chain(request, monkeypatch, tmp_path, config):  # noqa: F811
    monkeypatch.delenv("ROBOCODER_KEYCHAIN")
    return linux(monkeypatch) if request.param == "linux" else macos(monkeypatch, tmp_path)


def write_file(path, key=OLD):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"key": key}))
    path.chmod(0o600)


def test_connect_splits_the_key_and_the_key_never_gets_out(mk, chain, config, tmp_path, capfd):  # noqa: F811
    srv = mk()
    _, q = connect(srv)
    status, headers, body = callback(srv, f"code=a&state={q['state']}")
    assert (status, body) == (302, b"") and headers["location"].endswith("openrouter=connected")
    assert_split(chain, config, KEY)
    assert connected(srv) == {"available": True, "connected": True, "kept_in": chain.kept_in}
    for path in ("/api/session", "/api/agents", "/api/health"):
        assert KEY.encode() not in req(srv, "GET", path)[2]
    out = capfd.readouterr()
    assert KEY not in out.out + out.err + str(headers)
    argv = tmp_path / "mac" / "argv"
    if argv.exists():  # any program of this computer can read a command line
        said = argv.read_text()
        assert not any(v in said or v.encode().hex() in said for v in (KEY, *chain.items().values()))


def test_a_run_uses_the_stored_key(mk, chain, config):  # noqa: F811
    openrouter.save_key(KEY)
    llm = FakeTransport()
    srv = mk(Exchange(llm=llm))
    status, d = start_run(srv, body=RUN, key=None)
    assert status == 202
    wait_done(srv, d["run_id"])
    assert llm.seen_headers[0]["Authorization"] == f"Bearer {KEY}"


def test_a_server_start_splits_an_older_key_file(mk, chain, config):  # noqa: F811
    chain.put(KEY)  # the file is newer: it was written while there was no keychain
    write_file(config)
    srv = mk()
    srv.key_move.join(20)
    assert connected(srv) == {"available": True, "connected": True, "kept_in": chain.kept_in}
    assert_split(chain, config, OLD)


def test_a_server_start_splits_a_key_that_is_whole_in_the_keychain(mk, chain, config):  # noqa: F811
    chain.put(OLD)
    srv = mk()
    srv.key_move.join(20)
    assert connected(srv) == {"available": True, "connected": True, "kept_in": chain.kept_in}
    assert_split(chain, config, OLD)


def test_a_whole_key_left_beside_the_halves_is_deleted(chain, config):  # noqa: F811
    """An earlier move stopped before its last step."""
    openrouter.save_key(KEY)
    chain.put(OLD)
    openrouter.move_file()
    assert_split(chain, config, KEY)


def test_halves_that_do_not_fit_are_no_key(chain, config):  # noqa: F811
    openrouter.save_key(KEY)
    first = config.read_text()
    openrouter.save_key(KEY)
    assert config.read_text() != first  # a new random half every time
    config.write_text(first)
    assert openrouter.load_key() == ""
    for text in ('{"half": 1}', '{"half": "%"}', '{"half": "AAAA"}', '{"half": ""}', "[]"):
        config.write_text(text)
        assert openrouter.load_key() == ""


def test_two_programs_do_not_move_the_key_at_the_same_time(chain, config):  # noqa: F811
    chain.put(KEY)
    config.parent.mkdir(parents=True)
    fd = os.open(config.parent, os.O_RDONLY)
    fcntl.flock(fd, fcntl.LOCK_EX)  # as another robocoder does
    move = threading.Thread(target=openrouter.move_file)
    move.start()
    move.join(1)
    assert move.is_alive() and chain.read() == KEY and not config.exists()
    os.close(fd)
    move.join(20)
    assert_split(chain, config, KEY)


# ---- before an agent starts in a jail that can reach the keychain

def agent(monkeypatch, tmp_path, chain, jail=None):  # noqa: F811
    """Runs a CLI that prints the keychain, in a jail that lets it."""
    jail = jail or ("seatbelt" if chain.kept_in == "macos_keychain" else "bwrap")
    seen = []

    def spawn(*a, **kw):
        seen.append(dict(chain.items()))
        return ["/bin/echo", *chain.items().values()]
    monkeypatch.setattr(base, "resolve_jail_mode", lambda mode: jail)
    monkeypatch.setattr(base, "_agent_seatbelt_cmd", spawn)
    monkeypatch.setattr(base, "_agent_bwrap_cmd", spawn)
    return base.run_cli_ex(["x"], tmp_path, 20, egress_hosts=None, mac_services=["keychain"]), seen


def test_an_agent_never_starts_beside_a_whole_key(chain, config, monkeypatch, tmp_path):  # noqa: F811
    """`robocoder run` after an update, with no server start in between."""
    chain.put(KEY)
    run, seen = agent(monkeypatch, tmp_path, chain)
    assert run.ok and seen and KEY not in run.output and KEY not in str(seen)
    assert_split(chain, config, KEY)


def test_an_agent_is_refused_while_the_whole_key_cannot_be_moved(chain, config, monkeypatch, tmp_path):  # noqa: F811
    from robocoder.agents.claude import ClaudeAgent
    from robocoder.explain import explain_agent_error

    chain.put(KEY)
    chain.lock()
    run, seen = agent(monkeypatch, tmp_path, chain)
    assert not run.ok and not seen and "keychain" in run.output and "Disconnect" in run.output and KEY not in run.output
    cause = explain_agent_error(ClaudeAgent(), "agent_failed", run.failure, run.output)
    assert cause["stage"] == "before_model" and "OpenRouter key" in cause["headline"] and "Disconnect" in cause["fix"]


def test_the_file_stays_until_the_keychain_gives_the_key_back(chain, config, monkeypatch):  # noqa: F811
    write_file(config)
    monkeypatch.setattr(keychain.find().__class__, "set", lambda self, *a: None)  # says yes, keeps nothing
    openrouter.move_file()
    assert (openrouter.load_key(), openrouter.kept_in()) == (OLD, "file")
    assert json.loads(config.read_text())["key"] == OLD


def test_the_file_stays_whole_until_then_and_an_old_item_too(chain, config, monkeypatch):  # noqa: F811
    chain.put(OLD)
    monkeypatch.setattr(openrouter, "_write_file", lambda data: (_ for _ in ()).throw(OSError("disk full")))
    openrouter.move_file()
    assert chain.read() == OLD and openrouter.load_key() == OLD


def test_a_locked_keychain_keeps_the_file_in_use(mk, chain, config):  # noqa: F811
    write_file(config)
    chain.lock()
    srv = mk()
    srv.key_move.join(20)
    assert connected(srv)["kept_in"] == "file" and openrouter.load_key() == OLD and config.exists()


def test_the_page_never_reads_the_key_and_does_not_wait_for_an_unlock(mk, chain, config, monkeypatch):  # noqa: F811
    openrouter.save_key(KEY)
    srv = mk()
    srv.key_move.join(20)
    asked = threading.Event()
    monkeypatch.setattr(keychain.find().__class__, "get", lambda self, *a: asked.set() or time.sleep(5))  # the system shows its unlock dialog
    run = threading.Thread(target=openrouter.load_key)
    run.start()
    assert asked.wait(5)
    began = time.monotonic()
    assert connected(srv) == {"available": True, "connected": True, "kept_in": chain.kept_in}
    assert time.monotonic() - began < 3
    run.join()


def test_a_locked_keychain_does_not_get_a_plain_file_instead(mk, chain, config, capfd):  # noqa: F811
    chain.lock()
    srv = mk()
    _, q = connect(srv)
    assert callback(srv, f"code=a&state={q['state']}")[1]["location"].endswith("openrouter=not_saved")
    assert not config.exists() and connected(srv)["connected"] is False
    assert KEY not in "".join(capfd.readouterr())


def test_a_new_key_replaces_the_old_ones(chain, config):  # noqa: F811
    chain.put(OLD)
    write_file(config)
    openrouter.save_key(KEY)
    assert_split(chain, config, KEY)


def test_a_save_that_fails_keeps_the_key_before_it(chain, config, monkeypatch):  # noqa: F811
    openrouter.save_key(OLD)
    with monkeypatch.context() as m:
        m.setattr(openrouter, "_write_file", lambda data: (_ for _ in ()).throw(OSError("disk full")))
        with pytest.raises(OSError):
            openrouter.save_key(KEY)
    assert_split(chain, config, OLD)


def test_an_agent_is_refused_beside_a_whole_key_also_when_the_keychain_is_turned_off(chain, config, monkeypatch, tmp_path):  # noqa: F811
    """Turned off means that robocoder does not use it. The jail still opens it."""
    chain.put(KEY)
    monkeypatch.setenv("ROBOCODER_KEYCHAIN", "off")
    run, seen = agent(monkeypatch, tmp_path, chain)
    assert not run.ok and not seen and "robocoder" in run.output and chain.read() == KEY


def test_disconnect_removes_every_copy(mk, chain, config):  # noqa: F811
    srv = mk()
    srv.key_move.join(20)
    for _ in range(2):  # again: already gone is fine
        assert post(srv, path="/api/openrouter/disconnect")[0] == 200
        assert chain.items() == {} and not config.exists() and connected(srv)["connected"] is False
        openrouter.save_key(KEY)
        chain.put(OLD)
    assert post(srv, path="/api/openrouter/disconnect")[0] == 200
    assert chain.items() == {} and not config.exists()
    write_file(config)
    assert post(srv, path="/api/openrouter/disconnect")[0] == 200
    assert chain.items() == {} and not config.exists()


def test_disconnect_says_when_the_keychain_refuses_and_still_deletes_the_file(mk, chain, config):  # noqa: F811
    srv = mk()
    srv.key_move.join(20)
    chain.put(KEY)
    write_file(config)
    chain.lock()
    status, _, data = post(srv, path="/api/openrouter/disconnect")
    assert status == 500 and "could not be deleted" in json.loads(data)["error"]
    assert not config.exists() and KEY not in data.decode()


def test_a_non_loopback_server_does_not_touch_the_keychain(mk, chain, config, monkeypatch):  # noqa: F811
    chain.put(KEY)
    monkeypatch.setattr(keychain, "find", lambda: pytest.fail("asked the keychain"))
    srv = mk(allow_non_loopback=True)
    assert srv.key_move is None
    assert connected(srv) == {"available": False, "connected": False, "kept_in": None}
    assert start_run(srv, body=RUN, key=None)[0] == 400


@pytest.mark.parametrize("why", ["off", "no package", "not viable", "no tool", "windows"])
def test_without_a_keychain_the_private_file_is_used(monkeypatch, tmp_path, config, why):  # noqa: F811
    monkeypatch.delenv("ROBOCODER_KEYCHAIN")
    fake = linux(monkeypatch)
    if why == "off":
        monkeypatch.setenv("ROBOCODER_KEYCHAIN", "off")
    elif why == "no package":
        for name in ("keyring", "keyring.backends", "keyring.backends.SecretService"):
            monkeypatch.setitem(sys.modules, name, None)  # `import` fails
    elif why == "not viable":
        monkeypatch.setattr(sys.modules["keyring.backends.SecretService"].Keyring, "viable", False)
    elif why == "no tool":
        monkeypatch.setattr(keychain, "PLATFORM", "darwin")
        monkeypatch.setattr(keychain, "SECURITY", str(tmp_path / "missing"))
    else:
        monkeypatch.setattr(keychain, "PLATFORM", "win32")
    openrouter.save_key(KEY)
    assert (openrouter.load_key(), openrouter.kept_in()) == (KEY, "file") and fake.items() == {}
    assert os.stat(config).st_mode & 0o777 == 0o600


def test_a_key_too_long_for_the_macos_tool_is_refused_not_cut(monkeypatch, tmp_path, config):  # noqa: F811
    monkeypatch.delenv("ROBOCODER_KEYCHAIN")
    chain = macos(monkeypatch, tmp_path)
    with pytest.raises(OSError):
        openrouter.save_key("k" * 3000)  # `security -i` reads lines of 4096 characters
    assert chain.items() == {} and not config.exists()


def test_a_macos_tool_that_hangs_is_an_error_without_the_key(monkeypatch, tmp_path, config):  # noqa: F811
    monkeypatch.delenv("ROBOCODER_KEYCHAIN")
    macos(monkeypatch, tmp_path)

    def hang(*a, **kw):
        raise subprocess.TimeoutExpired(a[0], 1, output=KEY.encode())
    monkeypatch.setattr(keychain.subprocess, "run", hang)
    with pytest.raises(keychain.KeychainError) as e:
        openrouter.save_key(KEY)
    assert KEY not in str(e.value) and e.value.__suppress_context__
