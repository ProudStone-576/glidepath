"""Proof of done: what a finished task's result rests on, for the app to show.

  build(result, brain) -> dict
    verdict    "verified"     the screen showed it: an outcome check matched
                              the planned text, or a decider that looks at
                              the screen judged it done
               "unchecked"    done, with nothing that could check it (a local
                              command, or no check planned and no judge)
               "unconfirmed"  the model said done; the screen did not show it
               "answered"     it told the user something and changed nothing,
                              so the screen had nothing to show
               "not_done"     the run ended without done (stopped, stuck,
                              out of turns or time, an error)
    checks     each planned subgoal: its goal, the text that shows it, and
               whether a screen read saw it
    evidence   the last outcome check's detail, when there was one
    after      only when "unconfirmed": up to two short lines that came on
               the screen after the last press ("Filed 7968"), for the user
               to judge. The program does not take them for a proof
    turns, steps
    local      true for an instant command (src/glidepath/instant.py): it
               ran from the user's words with no model call

Besides `after` it holds only goals and the short texts the plan named, and
check details built from them: never text the agent typed. It goes to the
app on this computer, not to a model or a log.
"""

from __future__ import annotations

TEXT_CHARS = 120  # per goal, shown text or evidence
MAX_CHECKS = 6
MAX_AFTER = 2


def _clip(text: str) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= TEXT_CHARS else text[: TEXT_CHARS - 1] + "…"


def verdict(result, brain) -> str:
    status = getattr(result, "status", "")
    if status == "unverified":
        return "answered" if getattr(result, "answered", False) is True else "unconfirmed"
    if status not in ("done", "asked"):
        return "not_done"
    last = getattr(brain, "last_check", None)
    if last is not None and last[0] == "verified":
        return "verified"
    p = getattr(result, "verified_p", None)
    blind = getattr(getattr(brain, "decider", None), "name", "") == "local"
    threshold = getattr(getattr(brain, "cfg", None), "done_threshold", 0.5)
    if p is not None and not blind and p >= threshold:
        return "verified"
    return "unchecked"


def instant(steps: int) -> dict:
    """An instant command that ran every line: nothing on screen was checked."""
    return {"verdict": "unchecked", "checks": [], "turns": 0, "steps": int(steps), "local": True}


def build(result, brain) -> dict:
    v = verdict(result, brain)
    checks = []
    o = getattr(brain, "outcomes", None)
    for g in (o.subgoals if o is not None else [])[:MAX_CHECKS]:
        shows = [c.text for c in g.checks]
        if not shows:
            continue
        checks.append(
            {
                "goal": _clip(g.goal),
                "shows": [_clip(s) for s in shows],
                "seen": g.met_turn is not None or v == "verified",
            }
        )
    out = {
        "verdict": v,
        "checks": checks,
        "turns": int(getattr(result, "turns", 0) or 0),
        "steps": int(getattr(result, "commands", 0) or 0),
    }
    last = getattr(brain, "last_check", None)
    if last is not None and last[1]:
        out["evidence"] = _clip(last[1])
    came_after = getattr(brain, "came_after", None)
    if v == "unconfirmed" and came_after is not None and (after := came_after()):
        out["after"] = [_clip(t) for t in after]
    return out
