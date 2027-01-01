import pytest

from pitwall.turns import InvalidTurn, State, advance, replay
from thread_helpers import msg


def play(*messages) -> State:
    """Replay messages, numbering them msg-1, msg-2, ... as the thread does."""
    return replay(m.model_copy(update={"id": f"msg-{i}"}) for i, m in enumerate(messages, 1))


def owes(state: State) -> tuple[str, str]:
    return state.turn.owner, state.turn.kind


# msg-1 opened, msg-2 diagnosis, msg-3 accepted, msg-4 patch, msg-5 accepted
DIAGNOSED = (msg("opened"), msg("diagnosis"))
ACCEPTED = (*DIAGNOSED, msg("no_objection", about="msg-2"))
PATCHED = (*ACCEPTED, msg("patch"))
APPROVED = (*PATCHED, msg("no_objection", about="msg-4"))
GREEN = (*APPROVED, msg("gate_result"))
READY = (*GREEN, msg("release", status="ready"))
RED = msg("gate_result", green=False)

CREDENTIAL = {
    "category": "auth.credential_expired",
    "resolution_types": ["human_action"],
    "human_step": {"action": "rotate the API token", "target": "billing"},
}


@pytest.mark.parametrize(
    ("messages", "owner", "kind"),
    [
        ((msg("opened"),), "investigator", "diagnose"),
        (DIAGNOSED, "reviewer", "review"),
        (ACCEPTED, "fixer", "patch"),
        (PATCHED, "reviewer", "review"),
        (APPROVED, "gate", "run"),
        (GREEN, "release", "announce"),
        (READY, "human", "decide"),
        ((*READY, msg("human_decision", decision="deploy")), "release", "deploy"),
        ((*APPROVED, RED), "fixer", "patch"),
    ],
)
def test_who_owes_the_next_message(messages, owner, kind):
    assert owes(play(*messages)) == (owner, kind)


# Handing work back


def test_reviewer_hands_the_diagnosis_back():
    state = play(*DIAGNOSED, msg("objection", about="msg-2"))
    assert owes(state) == ("investigator", "defend")


def test_new_diagnosis_after_an_objection_is_reviewed_again():
    state = play(*DIAGNOSED, msg("objection", about="msg-2"), msg("diagnosis"))
    assert owes(state) == ("reviewer", "review")
    assert state.turn.about == "msg-4"


def test_defended_diagnosis_returns_to_the_one_who_objected():
    state = play(
        *DIAGNOSED, msg("objection", about="msg-2"), msg("answer", about="msg-3")
    )
    assert owes(state) == ("reviewer", "review")
    assert state.turn.about == "msg-2"


def test_reviewer_hands_the_patch_back():
    state = play(*PATCHED, msg("objection", about="msg-4"))
    assert owes(state) == ("fixer", "defend")


def test_fixer_hands_the_diagnosis_back_and_a_new_one_restarts_the_review():
    state = play(*ACCEPTED, msg("objection", **{"from": "fixer"}, about="msg-2"))
    assert owes(state) == ("investigator", "defend")
    state = advance(state, msg("diagnosis", id="msg-5"))
    assert owes(state) == ("reviewer", "review")


def test_fixer_resumes_the_patch_after_withdrawing_an_objection():
    state = play(
        *ACCEPTED,
        msg("objection", **{"from": "fixer"}, about="msg-2"),
        msg("answer", about="msg-4"),
        msg("no_objection", **{"from": "fixer"}, about="msg-2"),
    )
    assert owes(state) == ("fixer", "patch")


def test_fixer_can_blame_the_diagnosis_after_a_red_gate():
    state = play(*APPROVED, RED, msg("objection", **{"from": "fixer"}, about="msg-2"))
    assert owes(state) == ("investigator", "defend")


def test_new_diagnosis_voids_the_patch():
    state = play(*PATCHED, msg("objection", about="msg-2"), msg("diagnosis"))
    assert state.patch is None
    state = advance(state, msg("no_objection", about="msg-6", id="msg-7"))
    assert owes(state) == ("fixer", "patch")


def test_patch_cannot_bury_an_objection_to_the_diagnosis():
    state = play(
        *PATCHED,
        msg("objection", about="msg-2"),
        msg("question", **{"from": "investigator"}, to="fixer"),
    )
    with pytest.raises(InvalidTurn, match="diagnosis"):
        advance(state, msg("patch", id="msg-7"))


def test_patch_without_an_accepted_diagnosis_is_refused():
    asked = msg("question", **{"from": "investigator"}, to="fixer")
    with pytest.raises(InvalidTurn, match="no diagnosis"):
        advance(play(msg("opened"), asked), msg("patch", id="msg-3"))
    under_review = play(*DIAGNOSED, msg("question", **{"from": "reviewer"}, to="fixer"))
    with pytest.raises(InvalidTurn, match="under review"):
        advance(under_review, msg("patch", id="msg-4"))


# Questions


def test_question_is_answered_before_the_work_resumes():
    state = play(*ACCEPTED, msg("question", to="investigator"))
    assert owes(state) == ("investigator", "answer")
    state = advance(state, msg("answer", about="msg-4", id="msg-5"))
    assert owes(state) == ("fixer", "patch")


def test_newest_question_comes_first():
    state = play(
        *ACCEPTED,
        msg("question", to="investigator"),
        msg("question", **{"from": "investigator"}, to="reviewer"),
    )
    assert owes(state) == ("reviewer", "answer")
    state = advance(state, msg("answer", **{"from": "reviewer"}, about="msg-5", id="msg-6"))
    assert owes(state) == ("investigator", "answer")
    assert state.turn.about == "msg-4"


# What is refused


@pytest.mark.parametrize(
    ("before", "message"),
    [
        (DIAGNOSED, msg("patch")),  # not the Fixer's turn
        (ACCEPTED, msg("no_objection", about="msg-2")),  # the Reviewer already spoke
        (DIAGNOSED, msg("no_objection", about="msg-1")),  # accepts something else
        (DIAGNOSED, msg("objection", about="msg-9")),  # attacks a message that does not exist
        (PATCHED, msg("gate_result")),  # no agent or code can skip the review
        (GREEN, msg("human_decision")),  # the button is not on screen yet
        (READY, msg("release", status="deployed")),  # nobody pressed it
        (APPROVED, msg("release", status="ready")),  # the gate has not run
        (DIAGNOSED, msg("opened")),
    ],
)
def test_message_out_of_turn_is_refused(before, message):
    with pytest.raises(InvalidTurn):
        advance(play(*before), message.model_copy(update={"id": "msg-99"}))


def test_thread_must_start_with_the_opener():
    with pytest.raises(InvalidTurn):
        play(msg("diagnosis"))


# How it ends


def test_deployed_fix_resolves_the_incident():
    state = play(
        *READY, msg("human_decision", decision="deploy"), msg("release", status="deployed")
    )
    assert (state.end, state.turn) == ("resolved", None)


def test_failed_deploy_escalates():
    state = play(*READY, msg("human_decision", decision="deploy"), msg("release", status="failed"))
    assert state.end == "escalated"


def test_rejected_by_the_human():
    assert play(*READY, msg("human_decision", decision="reject")).end == "rejected"


def test_accepted_diagnosis_without_a_repair_waits_for_a_human():
    state = play(
        msg("opened"), msg("diagnosis", **CREDENTIAL), msg("no_objection", about="msg-2")
    )
    assert state.end == "action_needed"


def test_agent_can_call_a_human():
    assert play(msg("opened"), msg("call_human")).end == "escalated"


def test_two_rounds_without_agreement_call_a_human():
    two_rounds = (
        *DIAGNOSED,
        msg("objection", about="msg-2"),
        msg("answer", about="msg-3"),
        msg("objection", about="msg-2"),
        msg("answer", about="msg-5"),
    )
    assert play(*two_rounds).end is None  # the Reviewer may still agree
    state = play(*two_rounds, msg("objection", about="msg-2"))
    assert state.end == "escalated"
    assert "msg-2" in state.reason


def test_agreement_after_two_rounds_continues():
    state = play(
        *DIAGNOSED,
        msg("objection", about="msg-2"),
        msg("answer", about="msg-3"),
        msg("objection", about="msg-2"),
        msg("answer", about="msg-5"),
        msg("no_objection", about="msg-2"),
    )
    assert owes(state) == ("fixer", "patch")


def chatter(count: int) -> list:
    """`count` agent messages that settle nothing: questions and answers."""
    messages = []
    for i in range(count):
        number = i + 2
        if i % 2 == 0:
            messages.append(msg("question", **{"from": "investigator"}, to="reviewer"))
        else:
            messages.append(
                msg("answer", **{"from": "reviewer"}, about=f"msg-{number - 1}")
            )
    return messages


def test_message_16_calls_a_human():
    assert play(msg("opened"), *chatter(15)).end is None
    state = play(msg("opened"), *chatter(16))
    assert state.end == "escalated"
    assert "16" in state.reason


def test_patch_approved_by_message_16_still_reaches_the_gate():
    # 12 of chatter, then diagnosis, approval, patch, approval
    messages = [
        msg("opened"),
        *chatter(12),
        msg("diagnosis"),
        msg("no_objection", about="msg-14"),
        msg("patch"),
        msg("no_objection", about="msg-16"),
    ]
    state = play(*messages)
    assert owes(state) == ("gate", "run")
    assert play(*messages, RED).end == "escalated"


def test_third_red_gate_calls_a_human():
    def attempt(number):  # patch, approval, red
        return (msg("patch"), msg("no_objection", about=f"msg-{number}"), RED)

    two = (*ACCEPTED, *attempt(4), *attempt(7))
    assert owes(play(*two)) == ("fixer", "patch")
    state = play(*two, *attempt(10))
    assert state.end == "escalated"
    assert "gate" in state.reason


def test_limits_come_from_the_first_message():
    limits = {"agent_messages": 2, "rounds": 2, "gate_runs": 3}
    assert play(msg("opened", limits=limits), *chatter(2)).end == "escalated"


def test_only_one_postmortem_after_the_end():
    ended = (msg("opened"), msg("call_human"))
    state = play(*ended, msg("postmortem"))
    assert state.end == "escalated"
    with pytest.raises(InvalidTurn):
        play(*ended, msg("answer", about="msg-1"))
    with pytest.raises(InvalidTurn):
        play(*ended, msg("postmortem"), msg("postmortem"))


# Nested work: the newest debt is paid, and the one below it is never skipped


def test_withdrawn_objection_to_the_diagnosis_does_not_approve_the_patch():
    state = play(
        *PATCHED,
        msg("objection", about="msg-2"),
        msg("answer", about="msg-5"),
        msg("no_objection", about="msg-2"),
    )
    assert owes(state) == ("reviewer", "review")
    assert state.turn.about == "msg-4"


def test_reviewer_settles_the_diagnosis_before_attacking_the_patch():
    state = play(*PATCHED, msg("objection", about="msg-2"), msg("answer", about="msg-5"))
    with pytest.raises(InvalidTurn):
        advance(state, msg("objection", about="msg-4", id="msg-7"))


def test_rounds_on_one_message_are_shared_by_everyone_who_objects():
    state = play(
        *DIAGNOSED,
        msg("objection", about="msg-2"),
        msg("answer", about="msg-3"),
        msg("objection", about="msg-2"),
        msg("answer", about="msg-5"),
        msg("no_objection", about="msg-2"),
        msg("objection", **{"from": "fixer"}, about="msg-2"),
    )
    assert state.end == "escalated"


ASKED_REVIEWER = (*ACCEPTED, msg("question", to="reviewer"))


@pytest.mark.parametrize(
    ("before", "message"),
    [
        # owes an answer, not a verdict
        (ASKED_REVIEWER, msg("no_objection", about="msg-4")),
        (ASKED_REVIEWER, msg("objection", about="msg-2")),
        # owes a verdict, not an answer
        (DIAGNOSED, msg("answer", **{"from": "reviewer"}, about="msg-2")),
        # answers another message
        (ASKED_REVIEWER, msg("answer", **{"from": "reviewer"}, about="msg-2")),
        # owes a patch, not a verdict
        (ACCEPTED, msg("no_objection", **{"from": "fixer"}, about="msg-2")),
        # owes an answer to the Investigator
        (
            (msg("opened"), msg("diagnosis"), msg("no_objection", about="msg-2"),
             msg("question"), msg("question", **{"from": "investigator"}, to="fixer")),
            msg("objection", **{"from": "fixer"}, about="msg-2"),
        ),
        # attacks its own patch
        (
            (*PATCHED, msg("objection", about="msg-4")),
            msg("objection", **{"from": "fixer"}, about="msg-4"),
        ),
        (GREEN, msg("release", status="failed")),
        ((*READY, msg("human_decision")), msg("release", status="ready")),
    ],
)  # fmt: skip
def test_right_speaker_with_the_wrong_kind_of_message_is_refused(before, message):
    with pytest.raises(InvalidTurn):
        advance(play(*before), message.model_copy(update={"id": "msg-99"}))


def test_every_limit_comes_from_the_first_message():
    limits = {"agent_messages": 16, "rounds": 1, "gate_runs": 1}
    opened = msg("opened", limits=limits)
    objected = (opened, msg("diagnosis"), msg("objection", about="msg-2"))
    state = play(*objected, msg("answer", about="msg-3"), msg("objection", about="msg-2"))
    assert state.end == "escalated"
    assert play(opened, *APPROVED[1:], RED).end == "escalated"


@pytest.mark.parametrize("resolution", ["code_fix", "config_fix", "data_backfill"])
def test_every_kind_of_repair_goes_to_the_fixer(resolution):
    diagnosis = msg("diagnosis", resolution_types=[resolution])
    state = play(msg("opened"), diagnosis, msg("no_objection", about="msg-2"))
    assert owes(state) == ("fixer", "patch")


def test_fixer_can_blame_the_diagnosis_while_defending_the_patch():
    state = play(
        *PATCHED,
        msg("objection", about="msg-4"),
        msg("objection", **{"from": "fixer"}, about="msg-2"),
    )
    assert owes(state) == ("investigator", "defend")


def test_objection_before_any_diagnosis_is_refused():
    asked = play(msg("opened"), msg("question", **{"from": "investigator"}, to="reviewer"))
    with pytest.raises(InvalidTurn):
        advance(asked, msg("objection", about="msg-1", id="msg-3"))
