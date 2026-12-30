import pytest

from app.modules.assistant.intents import allows_publish, allows_status, demands_publish


@pytest.mark.parametrize(
    "message", ["Approve and publish it.", "Looks good, publish it", "publish the job now"]
)
def test_clear_publish_instructions(message: str) -> None:
    assert allows_publish(message)
    assert demands_publish(message)


@pytest.mark.parametrize(
    "message",
    [
        "Don't publish yet. What is the current status?",
        "Do not approve this",
        "Draft the job description",
        "Add Redis and update the description",
    ],
)
def test_publish_is_refused(message: str) -> None:
    assert not allows_publish(message)
    assert not demands_publish(message)


def test_status_changes_need_the_matching_words() -> None:
    assert allows_status("Close this job.", "closed")
    assert not allows_status("please pause it", "paused")
    assert allows_status("unpublish it for now", "draft")
    assert not allows_status("Don't close it", "closed")
    assert not allows_status("What is the current status?", "draft")
    assert not allows_status("Draft the job description", "draft")
