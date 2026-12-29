"""The OS keychain, for one half of the key that robocoder stores (robocoder/openrouter.py). Never the whole key: a coding CLI
that keeps its login in the same keychain can read all of this from inside its jail (issue #150).

macOS: the login keychain, through Apple's `security`. Linux: the Secret Service (GNOME Keyring, KWallet), through the optional
`keyring` package. Only these two: the other backends of `keyring` include plain files. No value is ever in a command
line, which other programs can read, and no error has its text. ROBOCODER_KEYCHAIN=off turns the keychain off."""
from __future__ import annotations

import os
import subprocess
import sys
from contextlib import closing

PLATFORM = sys.platform
SECURITY = "/usr/bin/security"
SERVICE = "robocoder"
HALF = "openrouter-half"
WHOLE = "openrouter"  # where older versions kept the whole key: only read to move it, and deleted
MAX_COPIES = 10  # of one item, in several keychains
TIMEOUT_S = 60.0  # the system may ask the user to unlock the keychain
NOT_FOUND = 44  # the exit status of `security` for errSecItemNotFound
MAX_LINE = 4095  # `security -i` reads its commands into a buffer of 4096 bytes


class KeychainError(OSError):
    """The keychain refused, is locked, or did not answer."""


class MacKeychain:
    kept_in = "macos_keychain"

    def _run(self, *args: str, stdin: str = "") -> tuple[int, str]:
        try:
            done = subprocess.run([SECURITY, *args], input=stdin, capture_output=True, text=True, timeout=TIMEOUT_S)
        except (OSError, ValueError, subprocess.SubprocessError):  # its output could have the key
            raise KeychainError("the macOS Keychain did not answer") from None
        return done.returncode, done.stdout

    def get(self, account: str) -> str | None:
        status, out = self._run("find-generic-password", "-s", SERVICE, "-a", account, "-w")
        if status not in (0, NOT_FOUND):
            raise KeychainError("the macOS Keychain could not be read")
        return None if status else out.removesuffix("\n")

    def has(self, account: str) -> bool:
        """Without -w only the attributes are read, which needs no unlocking."""
        return self._run("find-generic-password", "-s", SERVICE, "-a", account)[0] == 0

    def set(self, account: str, value: str) -> None:
        line = f"add-generic-password -U -s {SERVICE} -a {account} -X {value.encode().hex()}\n"
        if len(line) > MAX_LINE:
            raise KeychainError("the key is too long for the macOS Keychain")
        if self._run("-i", stdin=line)[0]:
            raise KeychainError("the macOS Keychain could not be written")

    def delete(self, account: str) -> None:
        for _ in range(MAX_COPIES):
            status = self._run("delete-generic-password", "-s", SERVICE, "-a", account)[0]
            if status == NOT_FOUND:
                return
            if status:
                break
        raise KeychainError("the key could not be deleted from the macOS Keychain")


class SecretService:
    kept_in = "secret_service"

    def __init__(self, backend) -> None:
        self._backend = backend

    def _call(self, name: str, account: str, *args: str) -> str | None:
        try:
            return getattr(self._backend, name)(SERVICE, account, *args)
        except Exception:  # of keyring, secretstorage or D-Bus
            raise KeychainError("the system keyring refused or is locked") from None

    def get(self, account: str) -> str | None:
        return self._call("get_password", account)

    def has(self, account: str) -> bool:
        """keyring itself can only read the value, which unlocks the keyring; this search does not."""
        try:
            import secretstorage  # keyring needs it here
            with closing(secretstorage.dbus_init()) as bus:
                return any(True for _ in secretstorage.search_items(bus, {"service": SERVICE, "username": account}))
        except Exception:
            raise KeychainError("the system keyring did not answer") from None

    def set(self, account: str, value: str) -> None:
        self._call("set_password", account, value)

    def delete(self, account: str) -> None:
        for _ in range(MAX_COPIES):
            if self.get(account) is None:  # deleting what is not there is an error in keyring
                return
            self._call("delete_password", account)
        raise KeychainError("the key could not be deleted from the system keyring")


def find(even_if_off: bool = False) -> MacKeychain | SecretService | None:
    """The keychain of this computer, or None: then the key is kept in a private file."""
    if not even_if_off and os.environ.get("ROBOCODER_KEYCHAIN") == "off":
        return None
    if PLATFORM == "darwin":
        return MacKeychain() if os.access(SECURITY, os.X_OK) else None
    if PLATFORM == "linux":
        try:
            from keyring.backends import SecretService as backend
            return SecretService(backend.Keyring()) if backend.Keyring.viable else None  # viable: the service answers on D-Bus
        except Exception:
            return None
    return None
