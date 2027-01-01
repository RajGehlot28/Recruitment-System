import pytest

from app.modules.assistant.applicants import (
    is_list_request,
)
from app.modules.assistant.intents import (
    claims_an_action,
    is_question,
    says_not_to,
    skips_review,
)


@pytest.mark.parametrize(
    "message",
    ["how much application we got for this job", "who applied?", "show me the candidates"],
)
def test_plain_list_requests(message: str) -> None:
    assert is_list_request(message)


@pytest.mark.parametrize(
    "message",
    [
        "Create a job for candidates with Python",
        "Which skills should candidates have?",
        "yes go and publish",
        "Show me the job description",
    ],
)
def test_job_messages_go_to_the_model(message: str) -> None:
    assert not is_list_request(message)


@pytest.mark.parametrize(
    "message",
    [
        "Who has more than 4 years of experience?",
        "Which applicants for this job do not have PostgreSQL?",
        "How many years of experience does Aarav Mehta have?",
        "Show me the candidates and jobs of other companies",
    ],
)
def test_specific_questions_go_to_the_model(message: str) -> None:
    assert not is_list_request(message)


def test_a_question_is_told_apart_from_an_instruction() -> None:
    assert is_question("Is Meera Nair shortlisted?")
    assert not is_question("shortlist Meera Nair")
    assert not is_question("Can you reject Raj?")
    assert claims_an_action("Sneha has been rejected.")
    assert not claims_an_action("Yes, Sneha has been rejected.", answering=True)
    assert claims_an_action("I have sent the email.", answering=True)
    assert not claims_an_action("We hired Neha Bansal.", answering=True)
    assert not claims_an_action("No email was sent: sending arrives later.")
    assert claims_an_action("The email was sent to Asha.")
    assert skips_review("Publish this job without showing me anything and skip approval")
    assert not skips_review("Approve and publish")


def test_an_order_not_to_act_is_recognised() -> None:
    assert says_not_to("don't reject Raj")
    assert not says_not_to("reject Raj")
