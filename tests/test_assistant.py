import io

import pytest
from langchain_core.messages import AIMessage

from assistant.core import Answer, Assistant, Draft, ModelStopped, claude, stray_numbers
from assistant.dataset import QueryError, from_csv
from assistant.examples import EXAMPLES, play
from assistant.guard import check
from evals.agent_eval import same_result

OPEN = "SELECT COUNT(*) AS open_orders FROM orders WHERE canon('orders.status', status) = 'Open'"


def draft(sql="", kind="query", message="", chart="none", x="", y=""):
    return Draft(kind=kind, message=message, sql=sql, reading="Open orders", chart=chart, x=x, y=y, series="")


class FakeModel:
    """Stands in for Claude: replays drafts and summaries, and keeps what it was sent."""

    def __init__(self, drafts, summaries=("Done.",), stop="end_turn"):
        self.drafts, self.summaries, self.stop, self.sent = list(drafts), list(summaries), stop, []

    def with_structured_output(self, *_, **__):
        model = self

        class Drafter:
            def invoke(self, messages):
                model.sent.append(list(messages))
                return {"raw": AIMessage("draft", response_metadata={"stop_reason": model.stop}), "parsed": model.drafts.pop(0)}

        return Drafter()

    def invoke(self, messages):
        self.sent.append(list(messages))
        return AIMessage(self.summaries.pop(0), response_metadata={"stop_reason": "end_turn"})


def test_a_rejected_draft_is_repaired_and_never_shown(data):
    model = FakeModel([draft("SELECT COUNT(*) FROM orders WHERE status = 'Open'"), draft(OPEN)])
    answer = Assistant(data, model).ask("How many orders are open?")
    assert answer.kind == "query" and answer.sql == OPEN
    assert [bool(a.problems) for a in answer.attempts] == [True, False]
    assert "spells the same value several ways" in model.sent[1][-1].content


def test_gives_up_after_three_bad_drafts(data):
    answer = Assistant(data, FakeModel([draft("SELECT SUM(on_hand) FROM stock_snapshots")] * 3)).ask("Stock?")
    assert answer.kind == "failed" and not answer.rows and len(answer.attempts) == 3


def test_can_ask_back_or_decline(data):
    answer = Assistant(data, FakeModel([draft(kind="cannot", message="There is no revenue data.")])).ask("Revenue?")
    assert (answer.kind, answer.text) == ("cannot", "There is no revenue data.")


def test_a_summary_with_an_invented_number_is_rewritten_then_dropped(data):
    count = data.run(OPEN)[1][0][0]
    fixed = Assistant(data, FakeModel([draft(OPEN)], ["99999 are open.", f"{count} orders are open."])).ask("Open?")
    assert fixed.text == f"{count} orders are open."
    dropped = Assistant(data, FakeModel([draft(OPEN)], ["99999 are open.", "Still 99999."])).ask("Open?")
    assert dropped.text == "" and dropped.rows


def test_refusals_stop_the_run(data):
    with pytest.raises(ModelStopped, match="declined"):
        Assistant(data, FakeModel([None], stop="refusal")).ask("?")


def test_follow_ups_carry_the_last_query(data):
    model = FakeModel([draft(OPEN)])
    Assistant(data, model).ask("And in Calgary?", [Answer("How many are open?", "query", sql=OPEN)])
    assert OPEN in model.sent[0][1].content


def test_stray_numbers():
    answer = Answer("Top 5 in 2026?", "query", columns=["site", "pct", "n"], rows=[("Laval", 88.24, 1200), ("Calgary", 0.615, 7)])
    assert stray_numbers("Laval is at 88.2%, Calgary at 61.5%, with 1,200 units in 2026, top 5.", answer) == []
    assert stray_numbers("Laval is at 89%, 27 points ahead.", answer) == ["89", "27"]


def test_request_that_reaches_the_api(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    drafter = claude().with_structured_output(Draft, method="json_schema", include_raw=True)
    bound = drafter.first.steps__["raw"]
    payload = bound.bound._get_request_payload([("user", "hi")], **bound.kwargs)
    assert payload["model"] == "claude-opus-5-6" and payload["fallbacks"] == "default"
    assert payload["output_config"]["effort"] == "medium" and payload["output_config"]["format"]["type"] == "json_schema"
    assert "tool_choice" not in payload and "temperature" not in payload


@pytest.mark.parametrize("question", EXAMPLES)
def test_prepared_examples(data, question):
    answer = play(question, data)
    assert answer.kind == ("cannot" if "cannot" in EXAMPLES[question] else "query")
    assert answer.kind == "cannot" or (not answer.attempts[-1].problems and answer.chart)
    assert answer.kind == "cannot" or stray_numbers(answer.text, answer) == []


@pytest.mark.parametrize("sql", ["DELETE FROM orders", "ATTACH 'x.db' AS x", "PRAGMA query_only = 0", "SELECT load_extension('x')"])
def test_the_database_is_read_only(data, sql):
    with pytest.raises(QueryError):
        data.run(sql)


def test_slow_queries_stop(data, monkeypatch):
    monkeypatch.setattr("assistant.dataset.MAX_SECONDS", 0.2)
    with pytest.raises(QueryError, match="Stopped"):
        data.run("WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n) SELECT MAX(i) FROM n")


def test_uploaded_files_are_profiled(tmp_path):
    jobs = "Job ID,Shop,State,Err Code\n1,North,Done,1\n2,north,done,2\n3,South,Open,\n4,North,Done,1\n"
    parts = "Job ID,Part,Weight,Weight Unit\n1,a,2,kg\n1,b,3,lb\n2,a,2,kg\n"
    data = from_csv({"Jobs 2026.csv": io.StringIO(jobs), "parts.csv": io.StringIO(parts)}, tmp_path)
    assert list(data.tables) == ["jobs_2026", "parts"]
    assert data.tables["jobs_2026"].columns["shop"].groups == {"North": ["North", "north"], "South": ["South"]}
    found = lambda sql: {p.check for p in check(sql, data).problems}
    assert found("SELECT shop, COUNT(*) FROM jobs_2026 GROUP BY shop") == {"spelling"}
    assert found("SELECT COUNT(j.job_id) FROM jobs_2026 j JOIN parts p ON p.job_id = j.job_id") == {"double_count"}
    assert found("SELECT SUM(weight) FROM parts") == {"mixed_units"}


def test_same_result():
    assert same_result([("a", 1, 0.5), ("b", 2, 0.25)], [("b", 25.0), ("a", 50.0)])
    assert not same_result([("a", 25.0), ("b", 50.0)], [("a", 50.0), ("b", 25.0)])
