from app.core.agent_client import AgentJDResultDTO


def test_escaped_line_breaks_are_restored() -> None:
    result = AgentJDResultDTO(title="T", content_markdown="# Role\\n\\n- Python")
    assert result.content_markdown == "# Role\n\n- Python"


def test_normal_text_is_untouched() -> None:
    text = "# Role\n\nPrint with `\\n` at the end.\n"
    assert AgentJDResultDTO(title="T", content_markdown=text).content_markdown == text
