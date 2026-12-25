"""The web app: ask questions, try to fool the checks, and see what is known about the data."""

from __future__ import annotations

import os
import tempfile

import altair as alt
import pandas as pd
import streamlit as st

from assistant import dataset
from assistant.core import MODEL, Answer, Assistant, ModelStopped, claude
from assistant.examples import EXAMPLES, play
from assistant.guard import check

MAX_QUESTIONS = int(os.environ.get("MAX_QUESTIONS_PER_VISIT", "20"))
CHECK_NAMES = {
    "syntax": "Not a valid query", "unknown_name": "Table or column does not exist", "spelling": "Inconsistent spelling",
    "unknown_value": "Value does not exist", "unknown_code": "Undocumented code", "repeated_snapshot": "Weekly counts added together",
    "double_count": "Join counts rows twice", "mixed_units": "Mixed units",
}
MISTAKES = {
    "Stock added up over every week": "SELECT site_id, SUM(on_hand) AS units\nFROM stock_snapshots\nGROUP BY site_id",
    "Status spelled several ways": "SELECT COUNT(*) AS shipped\nFROM orders\nWHERE status = 'Shipped'",
    "Join counts orders twice": "SELECT COUNT(o.order_id) AS orders\nFROM orders AS o\nJOIN order_lines AS l ON l.order_id = o.order_id",
    "Pounds mixed with kilograms": "SELECT ROUND(AVG(unit_weight), 2) AS average_weight\nFROM items",
    "A query that is fine": "SELECT area, ROUND(1.0 * SUM(units) / SUM(hours), 1) AS units_per_hour\nFROM labour\nGROUP BY area\nORDER BY 2 DESC",
}


@st.cache_resource
def demo_data() -> dataset.Dataset:
    return dataset.demo(tempfile.mkdtemp())


def words(name: str) -> str:
    return name.replace("_pct", " (%)").replace("_", " ").capitalize()


def draw_chart(answer: Answer):
    spec, frame = answer.chart, pd.DataFrame(answer.rows, columns=answer.columns)
    x, y, series = spec["x"], spec["y"], spec["series"]
    value = alt.Y(field=y, type="quantitative", title=words(y))
    tips = [alt.Tooltip(field=c, title=words(c)) for c in dict.fromkeys([x, *([series] if series else []), y])]
    if spec["type"] == "line":
        chart = alt.Chart(frame).mark_line(point=alt.OverlayMarkDef(size=60), strokeWidth=2).encode(
            x=alt.X(field=x, type="ordinal", title=words(x), axis=alt.Axis(labelAngle=0, labelOverlap=True)),
            y=value.scale(zero=False), tooltip=tips,
            **({"color": alt.Color(field=series, type="nominal", title=words(series))} if series else {}))
        st.altair_chart(chart.properties(height=300))
    else:
        base = alt.Chart(frame).encode(
            y=alt.Y(field=x, type="nominal", title=None, sort=None, axis=alt.Axis(labelLimit=220)),
            x=alt.X(field=y, type="quantitative", title=words(y)), tooltip=tips)
        bars = base.mark_bar(cornerRadiusEnd=4, height={"band": 0.6})
        st.altair_chart(bars.properties(height=60 + 38 * len(frame)))


def show_problems(problems):
    for p in problems:
        st.markdown(f"**{CHECK_NAMES[p.check]}.** {p.message}".replace("$", "\\$"))


def show_answer(answer: Answer):
    if answer.kind != "query":
        (st.error if answer.kind == "failed" else st.info)(answer.text)
    else:
        st.markdown((answer.text or "Here is the result. No summary passed the number check, so read it from the table.").replace("$", "\\$"))
        if answer.reading:
            st.caption(f"Measured: {answer.reading}")
        if answer.chart:
            draw_chart(answer)
        table = pd.DataFrame(answer.rows, columns=answer.columns).rename(columns=words)
        if answer.chart:
            with st.expander("Table"):
                st.dataframe(table, hide_index=True)
        else:
            st.dataframe(table, hide_index=True)
        for note in answer.notes:
            st.caption(f"Note: {note}")
    rejected = [a for a in answer.attempts if a.problems]
    if rejected:
        with st.expander(f"{len(rejected)} draft{'s' if len(rejected) > 1 else ''} stopped by the checks"):
            for attempt in rejected:
                st.code(attempt.sql, language="sql")
                show_problems(attempt.problems)
    if answer.sql and answer.kind == "query":
        with st.expander("Query behind this answer"):
            st.code(answer.sql, language="sql")


def ask_tab(data: dataset.Dataset, live: bool, is_demo: bool):
    history: list[Answer] = st.session_state.setdefault("history", [])
    if not live:
        st.info("No API key is set, so this copy plays prepared examples. Their queries and first-draft mistakes were written by "
                "hand. The checks, results and charts are live.")
    if not live and not is_demo:
        st.warning("Asking questions about your own files needs an API key. The other two tabs work without one.")
        return
    question = st.pills("Examples", list(EXAMPLES), key=f"pill_{len(history)}") if is_demo else None
    if live:
        question = st.chat_input("Ask about the data") or question
    for past in history:
        show_turn(past)
    if not question:
        return
    if live and len(history) >= MAX_QUESTIONS:
        st.warning(f"This demo allows {MAX_QUESTIONS} questions per visit.")
        return
    if live:
        with st.chat_message("user"):
            st.write(question)
        try:
            with st.status("Reading the question") as status:
                answer = Assistant(data, claude()).ask(question, history, lambda step: status.update(label=step))
                status.update(label="Done", state="complete")
        except ModelStopped as exc:
            st.error(str(exc))
            return
        except Exception as exc:  # noqa: BLE001  network, key or rate limit: the page must survive all of them
            st.error(f"The AI service could not answer ({type(exc).__name__}). Check the API key and try again.")
            return
    else:
        answer = play(question, data)
    history.append(answer)
    st.rerun()


def show_turn(answer: Answer):
    with st.chat_message("user"):
        st.write(answer.question)
    with st.chat_message("assistant"):
        show_answer(answer)


def checks_tab(data: dataset.Dataset, is_demo: bool):
    st.write("Every query passes these checks before it runs. Pick a common mistake, or write your own SQL.")
    if is_demo:
        picked = st.selectbox("Start from", list(MISTAKES))
        start = MISTAKES[picked]
    else:
        picked, start = "own", f"SELECT *\nFROM {next(iter(data.tables))}\nLIMIT 10"
    sql = st.text_area("SQL", start, height=150, key=f"sql_{picked}")
    report = check(sql, data)
    if report.ok:
        st.success("Passed. This query would run.")
    else:
        st.error("Stopped. This query would not reach the reader.")
        show_problems(report.problems)
    for note in report.notes:
        st.caption(f"Note: {note}")
    try:
        columns, rows, _ = data.run(sql)
    except dataset.QueryError as exc:
        st.caption(f"The database would also refuse it: {exc}")
        return
    if not report.ok:
        st.write("What the database returns without the checks:")
    st.dataframe(pd.DataFrame(rows, columns=columns), hide_index=True)


def data_tab(data: dataset.Dataset):
    st.write("The assistant sees this description, not the full tables. Spelling variants, missing values and keys are found "
             "automatically.")
    for table in data.tables.values():
        with st.expander(f"{table.name}, {table.rows:,} rows"):
            if table.about:
                st.write(table.about)
            rows = []
            for c in table.columns.values():
                finding = []
                if c.clean:
                    finding.append("; ".join(f"{k}: {', '.join(map(repr, v))}" for k, v in c.groups.items() if len(v) > 1))
                if c.unknown_codes:
                    finding.append(f"No meaning documented for {', '.join(map(str, c.unknown_codes))}")
                if c.unit_column:
                    finding.append(f"Mixed units, see {c.unit_column}")
                if c.nulls:
                    finding.append(f"{c.nulls / table.rows:.0%} missing" + (f" ({c.null_means})" if c.null_means else ""))
                rows.append({"Column": c.name, "Type": c.type.lower(), "Meaning": c.about, "Found in the data": ". ".join(finding)})
            st.dataframe(pd.DataFrame(rows), hide_index=True)


def main():
    st.set_page_config(page_title="GenAI Analytics Assistant", page_icon=":material/query_stats:", layout="centered")
    live = bool(os.environ.get("ANTHROPIC_API_KEY"))
    with st.sidebar:
        st.header("Data")
        uploads = st.file_uploader("Use your own CSV files", type="csv", accept_multiple_files=True)
        st.caption("Files stay on the server for this visit. Column names, sample values and query results are sent to the AI model.")
        st.caption(f"Model: {MODEL}" if live else "Model: none connected")
    data, source = demo_data(), "demo"
    if uploads:
        source = "|".join(u.file_id for u in uploads)
        if st.session_state.get("source") != source:
            try:
                folder = st.session_state["folder"] = tempfile.TemporaryDirectory()
                st.session_state["upload"] = dataset.from_csv({u.name: u for u in uploads}, folder.name)
            except (ValueError, UnicodeDecodeError, dataset.sqlite3.Error) as exc:
                st.error(f"Those files could not be read as CSV: {exc}")
                st.stop()
        data = st.session_state["upload"]
    if st.session_state.get("source") != source:
        st.session_state["history"] = []
        st.session_state["source"] = source

    st.title("GenAI Analytics Assistant")
    st.write("Ask an operations question in plain English. The assistant writes the SQL, checks it for mistakes that would give "
             "a wrong number, and shows the answer with its limits.")
    if source == "demo":
        st.caption("Demo data: 26 weeks at Kestrel Fulfilment, a fictional company. All of it is generated.")
    ask, checks, about = st.tabs(["Ask", "Test the checks", "The data"])
    with ask:
        ask_tab(data, live, source == "demo")
    with checks:
        checks_tab(data, source == "demo")
    with about:
        data_tab(data)


main()
