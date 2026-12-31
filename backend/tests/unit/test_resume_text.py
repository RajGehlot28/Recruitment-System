from app.modules.assistant.intents import allows_status
from app.modules.documents.parsers import tidy_text
from app.modules.matching.scoring import prepare_resume


def test_extracted_text_is_cleaned() -> None:
    assert tidy_text("Develop-\ner\x00   with  Python\n\n\nSQL") == "Developer with Python\nSQL"


def test_model_cannot_change_a_status_nobody_asked_for() -> None:
    assert not allows_status("Do not publish yet. What is the status?", "draft")
    assert not allows_status("What skills have we listed?", "closed")


def test_the_model_sees_the_same_text_whatever_the_candidate_is_called() -> None:
    resume = "{name}\n{email}\nPython developer with 4 years of experience."
    seen = {
        prepare_resume(resume.format(name=name, email=email), name)[0]
        for name, email in (("Asha Rao", "asha@example.com"), ("John Smith", "js@example.com"))
    }
    assert len(seen) == 1, seen
