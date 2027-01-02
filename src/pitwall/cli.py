"""The `pitwall` command."""

import argparse
import shutil
import sys
import time
from pathlib import Path

import yaml

from pitwall.agent_container import TurnFailed
from pitwall.docker import DockerError
from pitwall.egress import Egress, EgressError
from pitwall.keychain import KeyMissing, read_key
from pitwall.messages import Message, Opened, parse
from pitwall.terminal import clean, render, render_state
from pitwall.thread import Thread
from pitwall.turns import State, advance

THREADS = Path("work/threads")
EXAMPLE_PREFIX = "example-"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="pitwall")
    commands = parser.add_subparsers(dest="command", required=True)
    play_parser = commands.add_parser("play", help="play a scripted thread, without any AI")
    play_parser.add_argument("script", type=Path)
    play_parser.add_argument("--delay", type=float, default=1.0, help="seconds between messages")
    thread_parser = commands.add_parser("thread", help="print a saved thread")
    thread_parser.add_argument("incident_id")
    egress_parser = commands.add_parser("egress", help="the agents' only way out, which holds the API key")
    egress_parser.add_argument("action", choices=["start", "stop"])
    args = parser.parse_args(argv)

    try:
        if args.command == "play":
            play(args.script, args.delay)
        elif args.command == "egress":
            switch_egress(args.action)
        else:
            show(args.incident_id)
    except (ValueError, OSError, yaml.YAMLError, KeyMissing, EgressError, DockerError, TurnFailed) as error:
        print(f"pitwall: {clean(str(error))}", file=sys.stderr)
        return 1
    return 0


def play(script: Path, delay: float) -> None:
    items = yaml.safe_load(script.read_text(encoding="utf-8"))
    if not isinstance(items, list) or not items:
        raise ValueError(f"{script} is not a list of messages")
    messages = [parse(item) for item in items]
    first = messages[0]
    if not isinstance(first, Opened) or not first.incident_id.startswith(EXAMPLE_PREFIX):
        raise ValueError(f"a script must open an incident named `{EXAMPLE_PREFIX}...`")
    path = THREADS / f"{first.incident_id}.jsonl"
    path.unlink(missing_ok=True)  # only ever an earlier run of the same example
    thread = Thread.create(path)
    for message in messages:
        _print(thread.post(message), thread.state)
        time.sleep(delay)


def show(incident_id: str) -> None:
    state = None
    for message in Thread.open(THREADS / f"{incident_id}.jsonl").messages:
        state = advance(state, message)
        _print(message, state)


def switch_egress(action: str) -> None:
    if action == "start":
        Egress.start(read_key)
        print("Squid is running, and holds the key in memory. `pitwall egress stop` removes both.")
    else:
        Egress().stop()
        print("Squid is gone, and the key with it.")


def _print(message: Message, state: State) -> None:
    width = shutil.get_terminal_size().columns
    print(render(message, width), render_state(state, width), sep="\n", end="\n\n", flush=True)
