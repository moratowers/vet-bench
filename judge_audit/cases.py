"""One audit case: one answer, one expectation, one right mark.

A case with status "draft" is never scored. It counts only once a person has approved its
expected mark. A case that must FAIL should have one on the same expectation that must PASS, or a judge
that fails everything would look right; `mine.py approve` warns when it is missing.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, model_validator

ROOT = Path(__file__).resolve().parent.parent
CASES = Path(__file__).resolve().parent / "cases.jsonl"
"""The public cases. Private ones live in a file outside the repository."""


class Case(BaseModel, extra="forbid"):
    id: str
    task_id: str
    expectation: str
    answer: str
    expected: Literal["PASS", "FAIL"] | None = None
    """None on a mined draft: the miner does not guess the right mark."""
    status: Literal["draft", "approved"] = "draft"
    approved_by: str | None = None
    approved_on: str | None = None
    use: Literal["audit", "tuning"] = "audit"
    """"tuning": the case has shaped a rubric or a prompt, so it scores no claim."""
    public: bool = False
    """False unless the answer is already published in this repository."""
    source: str
    note: str = ""

    @model_validator(mode="after")
    def approval_is_complete(self) -> Case:
        if self.status == "approved" and not (self.expected and self.approved_by and self.approved_on):
            raise ValueError(f"{self.id}: an approved case needs an expected mark, a name and a date")
        return self


def load_cases(path: Path) -> list[Case]:
    cases = [Case.model_validate_json(line) for line in path.read_text().splitlines() if line.strip()]
    ids = [c.id for c in cases]
    if len(ids) != len(set(ids)):
        raise ValueError(f"{path}: duplicate case ids")
    return cases


def save_cases(path: Path, cases: list[Case]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(c.model_dump()) + "\n" for c in cases))


def scorable(cases: list[Case]) -> list[Case]:
    return [c for c in cases if c.status == "approved" and c.use == "audit"]


def without_a_twin(cases: list[Case]) -> list[str]:
    """Ids of the FAIL cases with no PASS case on the same expectation among `cases`."""
    passes = {(c.task_id, c.expectation) for c in cases if c.expected == "PASS"}
    return [c.id for c in cases if c.expected == "FAIL" and (c.task_id, c.expectation) not in passes]
