import pytest

from app.modules.assistant.intents import asks_to_send, claims_an_action


@pytest.mark.parametrize(
    "message", ["go ahead and send him", "email her the invite", "send the offer to Asha"]
)
def test_send_requests_are_recognised(message: str) -> None:
    assert asks_to_send(message)


@pytest.mark.parametrize(
    "message",
    [
        "send me the shortlist",
        "create a job for an email marketing manager",
        "then at least draft mail for them",
    ],
)
def test_other_messages_are_not_send_requests(message: str) -> None:
    assert not asks_to_send(message)


@pytest.mark.parametrize(
    "reply",
    [
        "I have sent the interview invite email to Raj Gehlot.",
        "I have updated the status of RAJ GEHLOT to shortlisted and prepared a draft.",
        "I\u2019ve scheduled the interview.",
        "The email has been sent.",
    ],
)
def test_claims_of_actions_the_model_cannot_take_are_caught(reply: str) -> None:
    assert claims_an_action(reply)


def test_true_replies_are_left_alone() -> None:
    assert not claims_an_action("I have updated the requirements and drafted the description.")
