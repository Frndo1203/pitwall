from pathlib import Path

import pytest
import yaml

from pitwall.cli import main
from pitwall.terminal import render, render_state
from pitwall.thread import Thread
from pitwall.turns import replay
from thread_helpers import msg, raw

EXAMPLE = Path(__file__).parents[1] / "examples/threads/schema_mismatch_dlq.yaml"


@pytest.fixture(autouse=True)
def workdir(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    return tmp_path


def write_script(path: Path, *messages: dict) -> str:
    path.write_text(yaml.safe_dump(list(messages)))
    return str(path)


def test_example_ends_resolved(workdir, capsys):
    assert main(["play", str(EXAMPLE), "--delay", "0"]) == 0
    thread = Thread.open(workdir / "work/threads/example-7f3a.jsonl")
    assert thread.state.end == "resolved"
    assert thread.state.agent_messages == 10
    assert thread.messages[-1].type == "postmortem"
    out = capsys.readouterr().out
    assert "next: reviewer owes `review` about msg-2" in out
    assert "ended: resolved" in out


def test_example_can_be_played_again_and_reread(capsys):
    main(["play", str(EXAMPLE), "--delay", "0"])
    first = capsys.readouterr().out
    assert main(["play", str(EXAMPLE), "--delay", "0"]) == 0
    assert capsys.readouterr().out == first
    assert main(["thread", "example-7f3a"]) == 0
    assert capsys.readouterr().out == first


def test_play_never_replaces_a_real_thread(workdir, capsys):
    script = write_script(workdir / "s.yaml", raw("opened", incident_id="7f3a"))
    assert main(["play", script, "--delay", "0"]) == 1
    assert "example-" in capsys.readouterr().err
    assert not (workdir / "work").exists()


def test_script_out_of_turn_stops_with_an_error(workdir, capsys):
    script = write_script(workdir / "s.yaml", raw("opened", incident_id="example-x"), raw("patch"))
    assert main(["play", script, "--delay", "0"]) == 1
    assert "it is the turn of investigator" in capsys.readouterr().err


def test_unknown_thread_is_an_error(capsys):
    assert main(["thread", "nope"]) == 1
    assert "nope" in capsys.readouterr().err


def test_control_characters_are_removed():
    hostile = "\x1b[2J\x1b]0;owned\x07 pay\u202eload\r"
    out = render(msg("answer", about="msg-2", text=hostile, evidence=[{"file": "a", "quote": hostile}]))
    assert not any(c in out for c in "\x1b\x07\r\u202e")
    assert "payload" in out


def test_text_cannot_imitate_a_header_or_a_status_line():
    fake = "ok\nGate 09:19  gate_result\nended: resolved\n" + "x" * 76 + " Gate 09:19  gate_result"
    out = render(msg("answer", about="msg-2\nended: resolved", text=fake), width=80)
    header, *body = out.splitlines()
    assert header == "Investigator  answer"
    assert "ok" in body[0]
    assert all(line.startswith("  | ") and len(line) <= 80 for line in body)


def test_hostile_text_in_the_end_reason_is_harmless():
    hostile = "rotate\x1b[2J\nGate 09:19  gate_result (msg-4) " + "x " * 60
    diagnosis = msg(
        "diagnosis",
        id="msg-2",
        resolution_types=["human_action"],
        human_step={"action": hostile, "target": "billing"},
    )
    messages = [msg("opened", id="msg-1"), diagnosis, msg("no_objection", about="msg-2")]
    out = render_state(replay(messages), width=80)
    first, *rest = out.splitlines()
    assert first.startswith("  ended: action_needed")
    assert all(line.startswith("    ") and len(line) <= 80 for line in rest)
    assert "\x1b" not in out


def test_hostile_text_in_an_error_is_harmless(workdir, capsys):
    script = write_script(
        workdir / "s.yaml",
        raw("opened", incident_id="example-x"),
        raw("diagnosis"),
        raw("objection", about="\x1b[2Jx\nfake"),
    )
    assert main(["play", script, "--delay", "0"]) == 1
    err = capsys.readouterr().err
    assert "\x1b" not in err
    assert len(err.splitlines()) == 1


@pytest.mark.parametrize("content", ["", "5", "[]", "[5]"])
def test_script_that_is_not_a_list_of_messages_is_an_error(workdir, capsys, content):
    (workdir / "s.yaml").write_text(content)
    assert main(["play", "s.yaml", "--delay", "0"]) == 1
    assert capsys.readouterr().err.startswith("pitwall: ")


def test_message_text_and_fields_are_shown():
    out = render(msg("answer", about="msg-2", text="Cents, not euros."))
    assert "  | Cents, not euros." in out
    assert "  | about: msg-2" in out
