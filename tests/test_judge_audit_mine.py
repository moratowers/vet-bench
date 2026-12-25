"""The draft miner, on the published traces and on planted mistakes. No model, no network."""

import json
import subprocess
from collections import Counter
from datetime import datetime, timezone

import pytest

from judge_audit import mine
from judge_audit.cases import ROOT, load_cases

OPEN = ROOT / "results" / "2026-11-11-open-models"
OUTSIDE = ROOT / "results" / "2026-11-22-outside-judge"
RUN1 = ROOT / "results" / "2026-12-22-intellect-4" / "intellect-4.run1-short-limits.traces.jsonl"
BLOCKS = [f"{m}.{c}" for m in ("deepseek-v4.1-flash", "qwen3.6-35b-a3b") for c in ("with", "without")]


def trace(key, answer, marks, judge="judge-a", source=None, ok=True):
    """One rollout line in the published layout, task T1, one expectation per mark."""
    info = {"marks": [{"expectation": e, "mark": m, "reason": f"{judge} on {e}"} for e, m in marks.items()],
            "judge_calls": [{"request": {"model": judge, "messages": [{"role": "user", "content":
                f"## Answer key\n\nx\n\n## Answer\n\n{answer.strip() or '(empty)'}\n\n## Return format\n\ny\n"}]}}]}
    if source:
        info["source_trace_id"] = source
    return {"traces": [{"id": key, "ok": ok, "info": info,
                        "nodes": [{"message": {"role": "assistant", "content": answer or None}}],
                        "task": {"data": {"task_id": "T1", "expectations":
                                          [{"id": e, "kind": "VKE"[i]} for i, e in enumerate(marks)]}}}]}


def write(path, *rows):
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    return path


def correction(**change):
    return {"task_id": "T1", "expectation": "e1", "answer": "It holds.", "judge_mark": "PASS",
            "corrected_mark": "FAIL", "reason": "no evidence", "by": "Ann"} | change


@pytest.fixture
def pair(tmp_path):
    a = write(tmp_path / "a.jsonl", trace("t1", "It holds.", {"e1": "PASS", "e2": "FAIL"}),
              trace("t2", "It fails.", {"e1": "PASS", "e2": "PASS"}))
    b = write(tmp_path / "b.jsonl", trace("r2", "It fails.", {"e1": "PASS", "e2": "PASS"}, "judge-b", "t2"),
              trace("r1", "It holds.", {"e1": "FAIL", "e2": "FAIL"}, "judge-b", "t1"))
    return a, b


def test_published_splits_match_the_readme_table(tmp_path, capsys):
    out, found = tmp_path / "d.jsonl", []
    for block in BLOCKS:
        found += mine.from_disagreement(OPEN / f"{block}.traces.jsonl",
                                        OUTSIDE / f"{block}.regrade.gemini.jsonl", "K")
    opus = "anthropic/claude-opus-4.8 marked "
    counts = Counter((c.note[5], c.note.split(opus)[1][:4]) for c in found)
    assert counts == {("V", "PASS"): 15, ("V", "FAIL"): 3, ("K", "PASS"): 25, ("K", "FAIL"): 3,
                      ("E", "PASS"): 35, ("E", "FAIL"): 3}
    split = json.loads((OUTSIDE / "a1_reads.json").read_text())["descriptive"]["split_units"]
    assert Counter((u["task_id"], u["expectation"]) for u in split) == Counter(
        (c.task_id, c.expectation) for c in found)
    assert all(c.public and c.expected is None and c.status == "draft" for c in found)
    assert Counter(c.use for c in found) == {"tuning": 28, "audit": 56}
    kept = mine.write_drafts(found, out)
    assert len(kept) == 84 and load_cases(out) == kept
    assert "84 failures, 84 drafts, 31 distinct" in capsys.readouterr().out


def test_published_empty_answers_that_earned_a_pass(tmp_path, capsys):
    found = mine.from_runs(RUN1)
    assert [(c.task_id, c.expectation, c.answer.strip()) for c in found] == [("T4", "e4", "")] * 2
    assert len(mine.write_drafts(found, tmp_path / "d.jsonl")) == 1
    printed = capsys.readouterr().out
    assert "0 errored rollouts (no case made), 22 empty answers" in printed
    assert "2 failures, 1 drafts, 1 distinct" in printed


@pytest.mark.parametrize("swap", [False, True])
def test_a_split_quotes_both_judges_and_guesses_nothing(pair, swap):
    [c] = mine.from_disagreement(*(reversed(pair) if swap else pair))
    assert c.id.startswith("T1-e1-") and c.answer == "It holds."
    assert (c.expected, c.status, c.use, c.public) == (None, "draft", "audit", False)
    assert 'judge-a marked PASS: "judge-a on e1"' in c.note and 'judge-b marked FAIL: "judge-b on e1"' in c.note


def test_a_changed_answer_or_missing_partner_is_refused(pair):
    a, b = pair
    rows = [json.loads(line) for line in b.read_text().splitlines()]
    write(b, trace("r2", "It fails!", {"e1": "PASS", "e2": "PASS"}, "judge-b", "t2"), rows[1])
    with pytest.raises(ValueError, match="0 answers have no partner.* 1 differ"):
        mine.from_disagreement(a, b)
    write(b, rows[1])
    with pytest.raises(ValueError, match="1 answers have no partner"):
        mine.from_disagreement(a, b)
    write(b, rows[1], rows[1])
    with pytest.raises(ValueError, match="appears twice"):
        mine.from_disagreement(a, b)


def test_an_answer_the_judge_never_saw_is_refused(tmp_path):
    row = trace("t1", "It holds.", {"e1": "PASS"})
    row["traces"][0]["nodes"][0]["message"]["content"] = "It holds. Planted."
    with pytest.raises(ValueError, match="1 answers differ from the judge's recorded request"):
        mine.load_graded(write(tmp_path / "a.jsonl", row))


def test_errored_rollouts_are_counted_and_never_become_cases(tmp_path, pair, capsys):
    f = write(tmp_path / "r.jsonl", trace("t1", "", {"e1": "PASS"}, ok=False), {"ok": False, "traces": []},
              trace("t2", " \n", {"e1": "PASS", "e2": "FAIL"}), trace("t3", "It holds.", {"e1": "PASS"}))
    [c] = mine.from_runs(f)
    assert (c.expectation, "answer t2" in c.source) == ("e1", True)
    assert "2 errored rollouts (no case made), 1 empty answers" in capsys.readouterr().out
    a, b = pair
    rows = [json.loads(line) for line in b.read_text().splitlines()]
    rows[1]["traces"][0]["ok"] = False
    assert mine.from_disagreement(a, write(b, *rows)) == []
    assert "1 answers compared, 1 errored" in capsys.readouterr().out


def test_corrections_propose_a_mark_only_in_the_note(tmp_path):
    f = write(tmp_path / "c.jsonl", correction(), correction(expectation="e2", corrected_mark="PASS"))
    [c] = mine.from_corrections(f)
    assert c.expected is None and "Ann proposes FAIL" in c.note and not c.public
    with pytest.raises(ValueError, match="line 1: marks must be"):
        mine.from_corrections(write(f, correction(judge_mark="pass")))
    with pytest.raises(ValueError, match="line 1: missing"):
        mine.from_corrections(write(f, {"task_id": "T1"}))


def test_repeats_join_one_draft_and_a_rerun_changes_nothing(tmp_path):
    f = write(tmp_path / "c.jsonl", correction(), correction(answer=" It\n holds. ", by="Bo"),
              correction(answer="It holds, mostly."))
    out = tmp_path / "d.jsonl"
    first = mine.write_drafts(mine.from_corrections(f), out)
    assert len(first) == 2 and "Ann" in first[0].note and "Bo" in first[0].note
    assert mine.write_drafts(mine.from_corrections(f), out) == first


def test_a_joined_draft_is_as_private_and_as_tuned_as_either():
    public = mine.draft("T1", "e1", "x", source="s", public=True, use="tuning")
    private = mine.draft("T1", "e1", "x", source="s", note="secret")
    for order in ([public, private], [private, public]):
        [c] = mine.dedupe(order)
        assert (c.public, c.use) == (False, "tuning")


def test_only_unchanged_tracked_files_in_results_are_public(tmp_path):
    assert mine.is_public(RUN1)
    assert not mine.is_public(ROOT / "README.md")
    assert not mine.is_public(ROOT / "results" / "not-there.jsonl")
    assert not mine.is_public(write(tmp_path / "x.jsonl"))


def test_private_drafts_cannot_land_where_git_could_take_them(tmp_path):
    f, leak = write(tmp_path / "c.jsonl", correction()), ROOT / "judge_audit" / "leak-test.jsonl"
    with pytest.raises(SystemExit, match="refused: .*could be committed"):
        mine.main(["corrections", str(f), "--out", str(leak)])
    assert not leak.exists()


def test_approve(tmp_path, capsys):
    drafts, to = tmp_path / "d.jsonl", tmp_path / "cases.jsonl"
    f = write(tmp_path / "c.jsonl", correction(), correction(answer="It does not hold."))
    fail, good = (c.id for c in mine.write_drafts(mine.from_corrections(f), drafts))

    def run(case_id, mark, target=to, by="Ann"):
        mine.main(["approve", str(drafts), case_id, "--mark", mark, "--by", by, "--to", str(target)])

    leak = ROOT / "leak-test.jsonl"
    for args, why in (((fail, "FAIL", leak), "not public"), (("nope", "FAIL"), "no draft"),
                      ((fail, "FAIL", to, " "), "needs an expected mark, a name")):
        with pytest.raises(SystemExit, match=f"(?s)refused: .*{why}"):
            run(*args)
    assert not leak.exists() and not to.exists()
    capsys.readouterr()
    run(fail, "FAIL")
    assert "no approved PASS case (audit) on T1 e1" in capsys.readouterr().out
    [c] = load_cases(to)
    assert (c.expected, c.status, c.approved_by) == ("FAIL", "approved", "Ann")
    assert c.approved_on == datetime.now(timezone.utc).date().isoformat()
    with pytest.raises(SystemExit, match="already in"):
        run(fail, "PASS")
    run(good, "PASS")
    assert "warning" not in capsys.readouterr().out and len(load_cases(to)) == 2


def test_a_fail_with_its_pass_twin_there_prints_no_warning(tmp_path, capsys):
    drafts, to = tmp_path / "d.jsonl", tmp_path / "cases.jsonl"
    f = write(tmp_path / "c.jsonl", correction(), correction(answer="It does not hold."))
    fail, good = (c.id for c in mine.write_drafts(mine.from_corrections(f), drafts))
    mine.approve(drafts, good, "PASS", "Ann", to)
    mine.approve(drafts, fail, "FAIL", "Ann", to)
    assert "warning" not in capsys.readouterr().out


def test_a_private_answer_cannot_go_into_another_clone_either(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / ".gitignore").write_text("kept/\n")
    private = [mine.draft("T1", "e1", "secret", source="s")]
    with pytest.raises(ValueError, match="could be committed"):
        mine.write_drafts(private, tmp_path / "judge_audit" / "drafts.jsonl")
    mine.write_drafts(private, tmp_path / "kept" / "drafts.jsonl")
    with pytest.raises(ValueError, match="cannot go inside a repository"):
        mine.approve(tmp_path / "kept" / "drafts.jsonl", private[0].id, "PASS", "a", tmp_path / "cases.jsonl")


def test_a_clone_git_refuses_to_read_still_counts_as_a_repository(tmp_path):
    (tmp_path / ".git").mkdir()  # git errors here, as it does on another user's clone
    assert mine.could_be_committed(tmp_path / "a" / "b.jsonl")


def test_one_private_judge_file_makes_the_drafts_private(monkeypatch):
    a, b = OPEN / f"{BLOCKS[0]}.traces.jsonl", OUTSIDE / f"{BLOCKS[0]}.regrade.gemini.jsonl"
    for private in (a, b):
        monkeypatch.setattr(mine, "is_public", lambda path: path != private)
        assert not any(c.public for c in mine.from_disagreement(a, b))


def test_an_older_private_draft_keeps_the_file_out_of_a_repository(tmp_path):
    out = tmp_path / "judge_audit" / "drafts.jsonl"
    mine.write_drafts([mine.draft("T1", "e1", "secret", source="s")], out)
    (tmp_path / ".git").mkdir()
    with pytest.raises(ValueError, match="could be committed"):
        mine.write_drafts([mine.draft("T1", "e1", "open", source="s", public=True)], out)


def test_a_file_that_differs_from_the_published_one_is_not_public(monkeypatch):
    real = subprocess.run

    def changed(cmd, **kw):
        done = real(cmd, **kw)
        return subprocess.CompletedProcess(cmd, 0, b" M file", b"") if "status" in cmd else done

    assert mine.is_public(RUN1)
    monkeypatch.setattr(mine.subprocess, "run", changed)
    assert not mine.is_public(RUN1)
