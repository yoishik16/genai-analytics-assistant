from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from .test_assistant import OPEN, FakeModel, draft

APP = str(Path(__file__).parent.parent / "app.py")


@pytest.fixture
def app(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    return AppTest.from_file(APP, default_timeout=60).run()


def test_examples_play_without_a_key(app):
    assert not app.exception and "No API key is set" in app.info[0].value
    app.button_group[0].set_value("How full is each warehouse?").run()
    assert not app.exception
    assert any("is the fullest" in m.value for m in app.markdown)
    assert any("stopped by the checks" in e.label for e in app.expander)


def test_checks_tab_reacts_to_sql(app):
    assert "Stopped" in app.error[0].value
    app.selectbox[0].set_value("A query that is fine").run()
    assert not app.error and "Passed" in app.success[0].value


def test_a_live_question_is_answered_and_kept(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    monkeypatch.setattr("assistant.core.claude", lambda: FakeModel([draft(OPEN)], ["Here is the count."]))
    app = AppTest.from_file(APP, default_timeout=60).run()
    app.chat_input[0].set_value("How many orders are open?").run()
    assert not app.exception and not app.info
    assert any(m.value == "Here is the count." for m in app.markdown)
    assert len(app.session_state["history"]) == 1


def test_a_failing_service_does_not_break_the_page(monkeypatch):
    def broken():
        raise ConnectionError

    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    monkeypatch.setattr("assistant.core.claude", broken)
    app = AppTest.from_file(APP, default_timeout=60).run()
    app.chat_input[0].set_value("How many orders are open?").run()
    assert not app.exception and "could not answer (ConnectionError)" in app.error[0].value
