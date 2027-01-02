"""Reads the API key from the macOS Keychain. Only the command that starts Squid calls this."""

import subprocess

SERVICE = "pitwall-anthropic"
ACCOUNT = "pitwall"


class KeyMissing(RuntimeError):
    pass


def read_key(service: str = SERVICE) -> str:
    """The error says what to look at, and never repeats what the command printed."""
    command = ["security", "find-generic-password", "-s", service, "-a", ACCOUNT, "-w"]
    try:
        done = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, text=True)
    except FileNotFoundError:
        raise KeyMissing("the key is in the macOS Keychain, and this computer has none") from None
    key = done.stdout.strip()
    if done.returncode or not key:
        raise KeyMissing(f"no key for `{ACCOUNT}` in the Keychain entry `{service}`, or no permission to read it")
    return key
