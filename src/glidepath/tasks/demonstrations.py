"""A person's own steps, shown once, as a routine.

The client watches only while the user asked it to, turns each click into the
control's role and name on the device, and sends those (`routine.demonstrated`,
protocol/README.md). It never sends keys, field values, or anything a rule
kept out. This module does not trust it: every step goes through the same
`Step.read` as a saved plan, and what a step may not say becomes a "plan"
step, where a replay hands over to the planner.

A demonstration is data. It says what to press, never that it may be pressed:
each replayed step still goes through the safety gate and asks like any other.
"""

from __future__ import annotations

from typing import Any

from .conditions import private_name, select
from .routines import MAX_STEPS, Recording, Routine, Step

NO_STEPS = "Nothing you did there can be saved: no named button, menu or field was used."
ONLY_AI = (
    "Your first step is one that only the AI can do from the screen, so there is nothing to replay. "
    "Password fields, dialogs and controls without a name are never recorded."
)
PRIVATE_REQUEST = "This request reads like it holds something private, so it is not saved."
TOO_MANY = f"That was more than {MAX_STEPS} steps. Show a shorter part."


def review(data: dict, target: str) -> dict:
    """The answer to `routine.demonstrated`: a `routine` to offer, or the
    `reason` in words why nothing can be saved."""
    request, rows = data["request"], data["steps"]
    if not isinstance(request, str) or not isinstance(rows, list):
        raise ValueError("invalid demonstration")
    if len(rows) > MAX_STEPS:
        return {"reason": TOO_MANY}
    shown = Recording(request, target, _steps(rows, request))
    if not shown.steps:
        return {"reason": NO_STEPS}
    if shown.steps[0].action == "plan":
        return {"reason": ONLY_AI}
    routine = shown.candidate("done")
    if routine is None:
        return {"reason": PRIVATE_REQUEST}
    after = data.get("after") or {}
    seen = {k: _rows(after.get(k)) if shown.replayable() else [] for k in ("appeared", "gone")}
    conditions = select(shown.later(), _rows(data.get("before")), seen["appeared"], seen["gone"], shown.typed)
    # Read back as a saved plan is: what is offered is what will load.
    plan = Routine(routine.request, routine.target, routine.steps, conditions).payload()
    return {"routine": Routine.read(plan).payload()}


def _steps(rows: list, request: str) -> list[Step]:
    steps: list[Step] = []
    for row in rows:
        try:
            step = Step.read(row, request)
        except ValueError:
            step = Step("plan")
        last = steps[-1] if steps else None
        if step.action == "submit" and not (
            last and last.action == "type" and (last.role, last.label) == (step.role, step.label)
        ):
            step = Step("plan")  # Return anywhere else is not a step
        if step.role and private_name(step.label):
            step = Step("plan")  # the client keeps these out; so does the brain
        if step.action == "plan" and last and last.action == "plan":
            continue
        steps.append(step)
    return steps


def _rows(rows: Any) -> list[tuple[Any, Any]]:
    if rows is None:
        return []
    if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
        raise ValueError("invalid demonstration facts")
    return [(r.get("role"), r.get("title")) for r in rows]
