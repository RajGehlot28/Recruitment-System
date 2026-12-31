import pytest

from app.modules.assistant.applicants import (
    is_applicant_question,
    is_ranking_request,
    requested_status,
)


@pytest.mark.parametrize(
    "message",
    ["how much application we got for this job", "who applied?", "show me the candidates"],
)
def test_applicant_questions(message: str) -> None:
    assert is_applicant_question(message)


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
    assert not is_applicant_question(message)
    assert not is_ranking_request(message)


def test_ranking_and_status_wording() -> None:
    assert is_ranking_request("find me the best candidate for this")
    assert requested_status("shortlist Raj Gehlot") == "shortlisted"
    assert requested_status("move Raj to under review") == "under_review"
    assert requested_status("don't reject Raj") is None
    assert requested_status("should I hire Raj?") is None
