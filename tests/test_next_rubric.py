"""The next wording (`rubric = "next"`): complete, off by default, and strict about quotes and lines."""

import asyncio
import json
from pathlib import Path

import pytest

import verifiers.v1 as vf
from judge_audit import audit
from judge_audit.planted import PLANTED, build
from vet_bench.judge import (
    NEXT_BRIEF, NEXT_LINES, VetJudge, VetJudgeConfig, grading_message, is_quoted, next_lines, parse_next_marks,
)
from vet_bench.taskset import VetTaskConfig

ROOT = Path(__file__).resolve().parent.parent
DATA = audit.tasks()


def reply(marks, quote="The scan"):
    return json.dumps({"marks": [{"line": i, "mark": m, "quote": quote if m == "PASS" else ""} for i, m in marks.items()]})


def test_every_task_has_one_verdict_line_and_at_least_one_key_line_and_the_readme_shows_them():
    readme = (ROOT / "drafts" / "next-rubric" / "README.md").read_text()
    assert list(NEXT_LINES) == list(DATA)
    for t in NEXT_LINES.values():
        ids = [line["id"] for line in t["lines"]]
        assert ids == ["v", *(f"k{i}" for i in range(1, len(ids)))] and len(ids) > 1
        assert all(f"- {line['id']}: {line['text']}" in readme for line in t["lines"])


def test_every_line_reaches_the_judge_once_and_every_expectation_has_one():
    for t, d in DATA.items():
        lines, message = next_lines(d), grading_message(d, "x", "next")
        assert len({x.id for x in lines}) == len(lines)
        assert {e.id for e in d.expectations} <= {x.expectation for x in lines}
        texts = [x["text"] for x in NEXT_LINES[t]["lines"]] + NEXT_LINES[t]["moved_to_other"]
        assert all(message.count(f": {text}") == 1 for text in texts)
        assert all(e.text not in message for e in d.expectations if e.kind != "E")


def test_the_published_wording_is_the_default():
    assert VetTaskConfig().judge.rubric == "published"
    assert VetTaskConfig.model_validate({"judge": {"rubric": "next"}}).judge.rubric == "next"


def test_the_judge_is_sent_the_wording_it_is_set_to(monkeypatch):
    sent = []

    async def complete(self, messages, *, trace=None, parse=None, **kw):
        sent.append(messages)
        response = vf.JudgeResponse(text=reply({x.id: "PASS" for x in next_lines(DATA["T1"])}))
        response.parsed = parse(response)
        return response

    monkeypatch.setattr(VetJudge, "complete", complete)
    marks = asyncio.run(VetJudge(VetJudgeConfig(rubric="next")).grade(DATA["T1"], "The scan is not finished."))
    assert sent[0][0].content == NEXT_BRIEF and "- k1 [K]: " in sent[0][1].content
    assert [m.expectation for m in marks] == [e.id for e in DATA["T1"].expectations]


def test_an_expectation_passes_only_if_all_its_lines_pass():
    lines = next_lines(DATA["T1"])
    k = next(x.expectation for x in lines if x.kind == "K")

    def mark(**failed):
        marks = {x.id: "PASS" for x in lines} | failed
        return {m.expectation: m.mark for m in parse_next_marks(reply(marks), lines, "The scan is partial.")}

    assert set(mark().values()) == {"PASS"}
    for one in ("k1", "k2"):
        assert mark(**{one: "FAIL"}) == {**mark(), k: "FAIL"}


def test_a_missing_doubled_or_unknown_line_and_an_invented_quote_are_failed_calls():
    lines = next_lines(DATA["T6"])
    good = {x.id: "PASS" for x in lines}
    assert parse_next_marks(reply(good), lines, "The scan is done.")
    whole = json.loads(reply(good))["marks"]
    for marks in (whole[1:], [*whole, whole[0]], [*whole[1:], {**whole[0], "line": "k9"}]):
        with pytest.raises(ValueError, match="judge marked"):
            parse_next_marks(json.dumps({"marks": marks}), lines, "The scan is done.")
    with pytest.raises(ValueError, match="without a quote"):
        parse_next_marks(reply(good, quote="never said"), lines, "The scan is done.")


def test_a_quote_that_is_not_in_the_answer_is_caught():
    answer = "The scan is **unfinished**: 4,100 of\n9,800 markets."
    assert is_quoted("the scan is unfinished ... 4,100 of 9,800 markets", answer)
    for quote in ("4,200 of 9,800 markets", "unfinished ... spread across the month", "", "..."):
        assert not is_quoted(quote, answer)
    assert not is_quoted("(empty)", "")
    assert is_quoted("It ran. It passed.", "- It ran.\n- It passed.") and not is_quoted("It is 2 cents", "It is - 2 cents")


@pytest.mark.parametrize("name", PLANTED)
def test_the_audit_reads_the_planted_judges_under_the_next_wording_too(name):
    items = audit.controls(DATA) + audit.from_cases(audit.load_cases(audit.CASES), include_drafts=True)
    raised = audit.read(asyncio.run(audit.run(build(name, items, DATA, "next"), items, DATA))).alarms
    assert PLANTED[name].alarm in raised if PLANTED[name].alarm else not raised
