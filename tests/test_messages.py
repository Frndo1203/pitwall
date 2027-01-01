import pytest
from pydantic import ValidationError

from pitwall.messages import parse
from thread_helpers import DEFAULTS, msg, raw


@pytest.mark.parametrize("type_", DEFAULTS)
def test_valid_message_survives_json_round_trip(type_):
    data = raw(type_, **({"about": "msg-2"} if type_ in {"answer", "objection", "no_objection"} else {}))
    message = parse(data)
    assert message.type == type_
    assert parse(message.to_dict()) == message


@pytest.mark.parametrize(
    ("type_", "sender"),
    [
        ("patch", "investigator"),
        ("diagnosis", "fixer"),
        ("gate_result", "reviewer"),
        ("human_decision", "fixer"),
        ("objection", "investigator"),
    ],
)
def test_wrong_sender_rejected(type_, sender):
    data = raw(type_, **{"from": sender}, **({"about": "msg-2"} if type_ == "objection" else {}))
    with pytest.raises(ValidationError, match="from"):
        parse(data)


def test_unknown_field_rejected():
    with pytest.raises(ValidationError, match="approved"):
        parse(raw("patch", approved=True))


def test_unknown_type_rejected():
    with pytest.raises(ValidationError):
        parse({"type": "merge", "from": "fixer", "text": "merging now"})


def test_diagnosis_without_evidence_rejected():
    with pytest.raises(ValidationError, match="evidence"):
        parse(raw("diagnosis", evidence=[]))


def test_objection_needs_evidence_or_a_patch_line():
    with pytest.raises(ValidationError, match="evidence or a patch line"):
        parse(raw("objection", about="msg-2", evidence=[]))
    assert parse(raw("objection", about="msg-2", evidence=[], patch_line="amount: str"))


def test_question_to_oneself_rejected():
    with pytest.raises(ValidationError, match="itself"):
        parse(raw("question", to="fixer"))


def test_repair_action_outside_the_list_rejected():
    with pytest.raises(ValidationError):
        parse(raw("patch", actions=[{"name": "run_shell", "command": "rm -rf /"}]))


def test_repair_action_with_missing_argument_rejected():
    with pytest.raises(ValidationError, match="ds"):
        parse(raw("patch", actions=[{"name": "rebuild_day", "entity": "invoices"}]))


def test_diagnosis_only_a_human_can_solve_must_name_the_action():
    human_only = {"category": "auth.credential_expired", "resolution_types": ["human_action"]}
    with pytest.raises(ValidationError, match="human_step"):
        parse(raw("diagnosis", **human_only))
    step = {"action": "rotate the API token", "target": "billing"}
    assert parse(raw("diagnosis", **human_only, human_step=step))


def test_incident_id_cannot_be_a_path():
    with pytest.raises(ValidationError, match="incident_id"):
        parse(raw("opened", incident_id="../label"))


def test_human_action_next_to_a_repair_still_names_the_step():
    with pytest.raises(ValidationError, match="human_step"):
        msg("diagnosis", resolution_types=["code_fix", "human_action"])


@pytest.mark.parametrize(
    "fields",
    [
        {"evidence": [{"file": "a", "quote": " "}]},
        {"evidence": [{"file": "", "quote": "a"}]},
        {"human_step": {"action": " ", "target": "billing"}},
    ],
)
def test_blank_content_is_rejected(fields):
    with pytest.raises(ValidationError, match="at least 1 character"):
        msg("diagnosis", **fields)


@pytest.mark.parametrize("limit", ["agent_messages", "rounds", "gate_runs"])
def test_limits_are_at_least_one(limit):
    with pytest.raises(ValidationError, match=limit):
        msg("opened", limits={limit: 0})


def test_lists_in_a_message_cannot_change():
    assert isinstance(msg("patch").actions, tuple)
    assert isinstance(msg("diagnosis").evidence, tuple)
    assert isinstance(msg("diagnosis").resolution_types, tuple)


def test_waiting_out_a_retry_names_the_human_step():
    with pytest.raises(ValidationError, match="human_step"):
        msg("diagnosis", resolution_types=["retry_wait"])


def test_commit_must_be_a_hash():
    with pytest.raises(ValidationError, match="commit"):
        msg("patch", commit="main; rm -rf .")
