import pytest

from app.modules.assistant.applicants import is_report_request


@pytest.mark.parametrize(
    "message",
    ["generate the shortlist report", "report for Asha Rao", "give me a report", "final report"],
)
def test_report_requests(message: str) -> None:
    assert is_report_request(message)


@pytest.mark.parametrize(
    "message",
    [
        "Create a job description: the engineer will report to the CTO",
        "Create a job for a reporting analyst who can build reports",
        "show the job description",
    ],
)
def test_job_messages_mentioning_reports_go_to_the_model(message: str) -> None:
    assert not is_report_request(message)
