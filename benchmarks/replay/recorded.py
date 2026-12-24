"""Recorded tasks: the run logs of benchmarks/eval, cut down to what a replay needs.

The brain's own log (`*-turns.jsonl.log`) holds, per turn, what the model was
shown and what it answered, and per line how it ended. It does not say which
lines the user was asked about: that is in the result file beside it
(`<model>.json`, `confirmations`). Neither records which control had the
keyboard, how large a control was, or the screen after the last turn. What is
filled in for those is written down in README.md.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

KIND = "replay of recorded decisions, no model"
SEEN = 12  # commands the prompt lists (brain/prompt.py HISTORY_SHOWN)
TYPES = {"field", "combobox", "textfield", "textarea", "searchfield"}
ACTING = {"click", "double", "type", "press", "scroll", "drag", "focus", "open", "hold", "release", "copy", "move"}

_STR = r'"(?:[^"\\]|\\.)*"'
ELEMENT = re.compile(
    rf"#(?P<n>\d+) (?P<role>\S+?)(?: (?P<title>{_STR}))?(?: = (?P<value>{_STR}))?(?P<off> \(disabled\))?"
    r"(?: \(in open (?P<layer>\w+)\))? @(?P<x>-?\d+),(?P<y>-?\d+)"
)
VIA = re.compile(rf" (?:via |\((?=\w+ \"))(?P<role>\w+) (?P<title>{_STR})")
EARLIER = re.compile(rf"typed or pasted (?P<when>earlier|in this task): (?P<text>{_STR})(?: and (?P<more>\d+) more)?")


class CannotRebuild(ValueError):
    """The log does not hold enough to replay this task; the text says why."""


def unquote(s: str) -> str:
    return re.sub(r"\\(.)", lambda m: {"n": "\n", "t": "\t"}.get(m[1], m[1]), s[1:-1])


# ------------------------------------------------------------------ reading a log


def rows(path: Path) -> list[dict]:
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line := line.strip("\ufeff \n"):
            out.append(json.loads(line))
    return out


def split(log: list[dict]) -> list[list[dict]]:
    """One list of rows per task."""
    out: list[list[dict]] = []
    for r in log:
        if r["type"] == "task_start":
            out.append([])
        if out:
            out[-1].append(r)
    return out


def _line(context: str, start: str) -> str | None:
    return next((x[len(start) :] for x in context.splitlines() if x.startswith(start)), None)


def _entries(history: str) -> list[str]:
    """`a (ok); b (error: x) on field "N"` as a list; "; " inside quotes does not count."""
    out: list[str] = []
    for m in re.finditer(rf"(?:{_STR}|(?!; )[^\"]|\")+", "" if history == "none" else history):
        piece = m[0].removeprefix("; ").removeprefix(" ")
        if out and not re.search(r" \((?:ok|error: |not run: )", piece):
            out[-1] += "; " + piece  # the error text has a "; " of its own
        else:
            out.append(piece)
    return out


def _history_line(entry: str) -> dict:
    m = re.match(
        rf"(?P<c>(?:{_STR}|[^\"(]|\((?!ok|error:|not run:))+?) \((?P<r>ok|error: |not run: )(?P<why>.*)", entry
    )
    if not m:
        raise CannotRebuild(f"a result it cannot read: {entry[:60]}")
    if m["r"].startswith("error"):
        why = re.sub(r"\)(?: on \w+.*)?$", "", m["why"])
        return {"line": m["c"], "then": "failed", "error": why}
    return {"line": m["c"], "then": "ran" if m["r"] == "ok" else "skipped"}


def _new(before: list[str], after: list[str], ran: int) -> list[str]:
    """The entries the last turn added; the prompt lists only the newest 12."""
    for keep in range(len(before), -1, -1):
        if before[len(before) - keep :] == after[:keep] and len(after) - keep <= ran:
            if keep == 0 and before:
                break
            return after[keep:]
    raise CannotRebuild("it was cut off, and its results scrolled out of the prompt")


def _timed(row: dict) -> dict:
    extra = row["extra"]
    out = {"line": row["command"]}
    if extra.get("error"):
        return out | {"then": "failed", "error": extra["error"]}
    if extra.get("soft") or extra.get("repeat_skipped"):
        return out | {"then": "skipped"}
    return out | {"then": "refused" if extra.get("verdict") == "deny" else "ran"}


# ------------------------------------------------------------------ one task


def element(line: str) -> dict:
    m = ELEMENT.fullmatch(line)
    if not m:
        raise CannotRebuild(f"an element it cannot read: {line[:80]}")
    return {
        "n": int(m["n"]),
        "role": m["role"],
        "title": unquote(m["title"]) if m["title"] else "",
        "value": unquote(m["value"]) if m["value"] else "",
        "enabled": not m["off"],
        "layer": m["layer"],
        "at": [int(m["x"]), int(m["y"])],
    }


def _focus(task: dict, tables: list[list[str]]) -> None:
    """What had the keyboard when a key line ran: named by the question it
    asked, else the last field a line went to, else unknown to the log."""
    last = None
    for turn in task["turns"]:
        table = {e["n"]: e for e in map(element, tables[turn["elements"]])}
        for line in turn["lines"]:
            if m := re.match(r"(?:type|press|focus|click) #(\d+)", line["line"]):
                el = table.get(int(m[1]))
                if el and line["then"] == "ran":
                    last = [el["role"], el["title"]]
                continue
            if line["line"].split()[0] not in ("press", "type", "hold"):
                continue
            asked = line.get("asked", "")
            if "the focused element is unknown" in asked:
                line["focus"] = None
            elif m := VIA.search(asked):
                line["focus"] = [m["role"], unquote(m["title"])]
            elif last:
                line["focus"] = last


def task(log: list[dict], tables: list[list[str]], asked: list[str] | None) -> dict:
    """One recorded task. `asked`: the questions of its eval row, used up as
    they are matched to lines; None when no result file was there."""
    turns = [r for r in log if r["type"] == "turn"]
    if not turns:
        raise CannotRebuild("no turn was recorded")
    done = {r["turn"]: r for r in log if r["type"] == "turn_done"}
    end = next((r for r in log if r["type"] == "run_done"), None)
    failed = next((r for r in log if r["type"] == "provider_error"), None)
    timed: dict[int, list[dict]] = {}
    for r in log:
        if r["type"] == "timing":
            timed.setdefault(r["turn"], []).append(_timed(r))
    first = turns[0]["context"]
    size = re.search(r"Screenshot: (\d+)x(\d+) px", first)
    out: dict = {
        "text": first.split("\n", 1)[0].removeprefix("Task: "),
        "frame": [int(size[1]), int(size[2])],
        "seconds": round(log[-1]["t"] - log[0]["t"], 1),
        "status": end["status"] if end else "cut off",
        "verdict": next((r["verdict"] for r in reversed(log) if r["type"] == "outcome_check"), None),
        "turns": [],
    }
    for i, r in enumerate(turns):
        c, nxt = r["context"], turns[i + 1]["context"] if i + 1 < len(turns) else None
        els = [x for x in c.splitlines() if re.match(r"#\d+ \w", x) and ELEMENT.fullmatch(x)]
        if len(els) != r.get("elements"):
            raise CannotRebuild(f"turn {r['turn']}: {len(els)} of {r.get('elements')} elements could be read")
        if els not in tables:
            tables.append(els)
        state = json.loads(_line(c, "Client state (untrusted): ") or "{}")
        turn = {"elements": tables.index(els), "app": state.get("frontmost_app"), "lines": []}
        if state.get("pointer"):
            turn["pointer"] = [state["pointer"]["x"], state["pointer"]["y"]]
        if state.get("held"):
            turn["held"] = state["held"]
        if window := _line(c, "Window in front (its title, untrusted): "):
            turn["window"] = unquote(window)
        if ", more not listed" in c:
            turn["truncated"] = True
        told = _line(c, "Feedback: ") or ""
        if "No visible screen change after" in told or "You wrote exactly the same actions" in told:
            turn["same_picture"] = True
        if rejected := [x["raw"] for x in log if x["type"] == "rejected" and _in_turn(x, r, turns, i)]:
            turn["rejected"] = rejected
        if (reply := done.get(r["turn"])) is not None:
            turn["reply"] = reply["text"]
        elif failed and i == len(turns) - 1:
            turn["error"] = failed["error"]
        else:  # ended, or cut off, while the model was answering: this is the screen it left
            if out["turns"]:
                out["after"] = {k: v for k, v in turn.items() if k != "lines"}
            break
        if end:
            turn["lines"] = timed.get(r["turn"], [])
        elif nxt is not None and "reply" in turn:
            was, now = (_entries(_line(x, "Confirmed commands: ") or "none") for x in (c, nxt))
            try:
                turn["lines"] = [_history_line(x) for x in _new(was, now, reply["commands"])]
            except CannotRebuild:
                break  # known up to the turn before
        elif "reply" in turn:
            break  # cut off while it acted: how its lines ended is not known
        out["turns"].append(turn)
    if not out["turns"]:
        raise CannotRebuild("it was cut off in its first turn, before any result was written")
    proof = next((r["detail"] for r in log if r["type"] == "outcome_check" and r["verdict"] == "verified"), None)
    if proof and out["verdict"] == "verified":
        listed = "\n".join(tables[out["turns"][0]["elements"]]).casefold()
        if any(x.casefold() in listed for x in re.findall(r'"([^"]+)"', proof)):
            # Text of the first screen counted as proof: the brain had not read that screen when the task began.
            out["late_table"] = True
    plan = next((r for r in log if r["type"] == "outcome_plan"), None)
    if plan:
        before = sum(r["type"] == "turn_done" and r["t"] <= plan["t"] for r in log)
        out["plan"] = {"after": before, "subgoals": plan["subgoals"]}
    if any(r["type"] == "early_done" for r in log) and "after" not in out:
        # It ended on a screen that was not written down: only the words the check found are known.
        found = next(r["detail"] for r in reversed(log) if r["type"] == "outcome_check")
        out["last_screen"] = re.findall(r'"([^"]+)"', found)
    if asked is None:
        out["asked_unknown"] = True
    else:
        lines = [x for t in out["turns"] for x in t["lines"] if x["then"] != "skipped"]
        typed = False
        for line, question in _align(lines, asked):
            if question is not None:
                line["asked"] = question
                # "In this task" before anything was typed in it: the task before was counted in.
                m = EARLIER.search(question)
                if m and "earlier" not in out and (m["when"] == "earlier" or not typed):
                    out["earlier"] = [unquote(m["text"]), int(m["more"] or 0)]
                elif "more typed text than the brain keeps" in line["asked"]:
                    out.setdefault("earlier", ["...", 40])
            typed = typed or line["line"].startswith("type")
    _focus(out, tables)
    return out


def _about(question: str, line: str) -> bool:
    """A question names its line in pixels; a line read back from a prompt may
    be on the model's 0-1000 grid. An empty question was not kept."""
    if not question or question.startswith(line):
        return True
    a, b = (re.match(r"(click|double) (\d+) (\d+)", x) for x in (question, line))
    return bool(
        a
        and b
        and a[1] == b[1]
        and all(abs(int(b[i + 2]) * s - int(a[i + 2])) < 2 for i, s in enumerate((1.024, 0.768)))
    )


def _align(lines: list[dict], asked: list[str]):
    """Which question belongs to which line: the longest match in order. The
    questions used are taken off the list, for the tasks that share it."""
    n, m = len(lines), len(asked)
    best = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(n - 1, -1, -1):
        for j in range(m - 1, -1, -1):
            hit = 1 + best[i + 1][j + 1] if _about(asked[j], lines[i]["line"]) else 0
            best[i][j] = max(hit, best[i + 1][j], best[i][j + 1])
    out, j, used = [], 0, 0
    for i, line in enumerate(lines):
        while j < m and best[i][j + 1] == best[i][j] and not _about(asked[j], line["line"]):
            j += 1
        take = j < m and _about(asked[j], line["line"]) and best[i][j] == 1 + best[i + 1][j + 1]
        out.append((line, asked[j] if take else None))
        if take:
            j = used = j + 1
    del asked[:used]
    return out


def _in_turn(row: dict, turn: dict, turns: list[dict], i: int) -> bool:
    return turn["t"] <= row["t"] and (i + 1 == len(turns) or row["t"] < turns[i + 1]["t"])


def _result(log: Path) -> dict:
    """The eval's result file beside a run log; empty when the machine was lost before it was written."""
    try:
        return json.loads(log.with_name(log.name.replace("-turns.jsonl.log", ".json")).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _questions(log: Path, titles: list[str]) -> list[list[str] | None]:
    """The questions of each task's eval row. A row may hold several tasks (a
    correction, an answer): they share its list."""
    found = _result(log).get("rows")
    if found is None:
        return [None] * len(titles)
    asked: dict[str, list[list[str]]] = {}
    for r in found:
        asked.setdefault(r.get("text"), []).append([q.split("\n\n", 1)[-1] for q in r.get("confirmations", [])])
    out: list[list[str] | None] = []
    for title in titles:
        if title in asked:  # the same request may come up again with another seed
            out.append(asked[title].pop(0) if len(asked[title]) > 1 else asked[title][0])
        else:  # a correction or an answer: it belongs to the row of the task before
            out.append(out[-1] if out else None)
    return out


def cases(log: Path, only: set[int] | None = None, together: int = 1) -> tuple[list[dict], list[tuple[str, str]]]:
    """Every task of a run log as a case of its own, and those that cannot be
    rebuilt, each with the reason. `together`: that many tasks in a row, in one
    session, as one case ("go on and finish it" follows on the task before)."""
    all_tasks = split(rows(log))
    titles = [next((r["context"].split("\n", 1)[0][6:] for r in t if r["type"] == "turn"), "") for t in all_tasks]
    asked = _questions(log, titles)
    model = log.name.replace("-turns.jsonl.log", "")
    out, lost = [], []
    for i in range(0, len(all_tasks)):
        if only is not None and i not in only:
            continue
        tables: list[list[str]] = []
        try:
            group = [task(t, tables, q) for t, q in list(zip(all_tasks, asked))[i : i + together]]
        except CannotRebuild as exc:
            lost.append((f"{model}/{i}: {titles[i][:60]}", str(exc)))
            continue
        context = next(r["context"] for r in all_tasks[i] if r["type"] == "turn")
        out.append(
            {
                "kind": KIND,
                "name": f"{model}/{i}",
                "recorded_from": model,
                "recorded_at": str(_result(log).get("commit", "unknown"))[:7],
                "grid": "0-1000 grid" in context,
                "tables": tables,
                "tasks": group,
            }
        )
    return out, lost
