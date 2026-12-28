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


# What the step planner is shown (brain/steps.py `describe`): no places, and no number for a text or a barred control.
SCREEN = "\n\nOn the screen now ("
BARRED = " (not what the user asked for)"
STATE = {"on": "on", "off": "off", "chosen": "selected", "not chosen": ""}
FRAME, ACROSS, TOP, APART = (1024, 768), 4, 84, 24  # where its controls are put: in the order they were listed


class CannotRebuild(ValueError):
    """The log does not hold enough to replay this task; the text says why."""


def unquote(s: str) -> str:
    return re.sub(r"\\(.)", lambda m: {"n": "\n", "t": "\t"}.get(m[1], m[1]), s[1:-1])


def quoted(s: str) -> str:
    s = s.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n").replace("\t", "\\t")
    return f'"{s}"'


# ------------------------------------------------------------------ what a step planner saw


def by_steps(context: str) -> bool:
    return context.startswith("The user's request: ")


def request(context: str) -> str:
    """The task as the user gave it, from either planner's prompt."""
    if not by_steps(context):
        return context.split("\n", 1)[0].removeprefix("Task: ")
    said = context.split("\n\nDone so far:", 1)[0].removeprefix("The user's request: ")
    said = said.replace("\nWhere the two differ, the change counts.", "")
    said = said.replace("\nMeanwhile the user changed it: ", "; then, while that was being done: ")
    return said.replace("\nAsked what they meant, the user said: ", "; then, asked what they meant: ")


def listing(prompt: str) -> tuple[str, list[str]]:
    """The window's title and the lines of the screen it was shown."""
    title, _, rest = prompt.rpartition(SCREEN)[2].partition("):\n")
    return title, [] if rest == "(nothing to read)" else rest.splitlines()


def same_listing(then: list[str], now: list[str]) -> str | None:
    """None when both show the same controls. Which of them the request rules
    out is the brain's own judgement, and may differ."""
    for a, b in zip(then, now):
        a, b = (re.sub(r"^\[\d+\] ", "", x) for x in (a, b))
        if BARRED in a + b:
            a, b = sorted((a.removesuffix(BARRED), b.removesuffix(BARRED)), key=len)
            if b.startswith(a):
                continue
        if a != b:
            return f"{a[:80]} / {b[:80]}"
    return None if len(then) == len(now) else f"{len(then)} and {len(now)} of them"


def _placed(shown: list[str]) -> list[str]:
    """The listing as elements with a place each, in the same order. A control
    without a number gets one that no answer can have meant."""
    out = []
    for i, line in enumerate(shown):
        x, y = FRAME[0] * (2 * (i % ACROSS) + 1) // (2 * ACROSS), TOP + APART * (i // ACROSS)
        if line.startswith('"'):
            out.append(f"#{700 + i} text {quoted(line[1:-1])} @{x},{y}")
            continue
        m = re.fullmatch(r"(?:\[(\d+)\] )?(\S+)(?: (.*))?", line.removesuffix(BARRED))
        if not m:
            raise CannotRebuild(f"a control it cannot read: {line[:80]}")
        name, value = m[3] or "", ""
        off = name.endswith(" (cannot be used now)")
        name = name.removesuffix(" (cannot be used now)")
        if m[2].endswith(":"):  # one without a name
            m, name = re.fullmatch(r"(?:\[(\d+)\] )?(\S+)(:.*)", line), f": {name}"
        if ": " in name:
            name, value = (x.strip() for x in name.rsplit(": ", 1))
            if m[2] in TYPES - {"combobox"}:
                value = "" if value == "empty" else value[1:-1]
            elif m[2] in ("radio", "checkbox", "switch"):
                value = STATE.get(value, value)
        text = (
            f"#{m[1] or 700 + i} {m[2]}"
            + (f" {quoted(name)}" if name else "")
            + (f" = {quoted(value)}" if value else "")
        )
        out.append(text + (" (disabled)" if off else "") + f" @{x},{y}")
    return out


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


def _ran_in(reply: str, timed: list[dict]) -> list[dict]:
    """The results of one step turn, taken off the front of those with its
    number: a turn that only scrolls shares it with the next. A question the
    brain put itself is no line of the answer."""
    written, out = [x for x in reply.splitlines() if x], []
    while timed and (timed[0]["line"] in written or timed[0]["line"].startswith("say ")):
        row = timed.pop(0)
        if row["line"] in written:
            written.remove(row["line"])
            out.append(row)
    return out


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
    stepwise = by_steps(first)
    if stepwise and not end:
        raise CannotRebuild("it was cut off: a step planner's prompt does not say how its lines ended")
    handed = next((r["t"] for r in log if r["type"] == "escalated"), None)
    if stepwise:  # it scrolls in the middle of the frame; without a scroll the size changes nothing
        middle = next((m for r in done.values() if (m := re.match(r"scroll (\d+) (\d+) ", r["text"]))), None)
        size = [0, 2 * int(middle[1]), 2 * int(middle[2])] if middle else [0, *FRAME]
    out: dict = {
        "text": request(first),
        "frame": [int(size[1]), int(size[2])],
        "seconds": round(log[-1]["t"] - log[0]["t"], 1),
        "status": end["status"] if end else "cut off",
        "verdict": next((r["verdict"] for r in reversed(log) if r["type"] == "outcome_check"), None),
        "turns": [],
    }
    for i, r in enumerate(turns):
        c, nxt = r["context"], turns[i + 1]["context"] if i + 1 < len(turns) else None
        if stepwise:
            title, shown = listing(c)
            els = _placed(shown)
        else:
            els = [x for x in c.splitlines() if re.match(r"#\d+ \w", x) and ELEMENT.fullmatch(x)]
        if not stepwise and len(els) != r.get("elements"):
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
        if stepwise:
            told = c.split(SCREEN, 1)[0]
            turn |= {"listing": shown, "window": "" if title == "no title" else title}
            turn["app"] = "msedge" if title.endswith("Microsoft Edge") else title.rsplit(" - ", 1)[-1].lower() or None
            if (step := next((x for x in log if x["type"] == "step" and _in_turn(x, r, turns, i)), None)) is not None:
                if len(step["answer"]) >= 2000 and step["lines"]:
                    raise CannotRebuild(f"turn {r['turn']}: the answer was longer than the log keeps")
                turn["answer"] = step["answer"]
                turn["by"] = "stronger" if handed is not None and handed <= r["t"] else "own"
        if "No visible screen change after" in told or "exactly the same actions" in told:
            turn["same_picture"] = True
        if rejected := [x["raw"] for x in log if x["type"] == "rejected" and _in_turn(x, r, turns, i)]:
            turn["rejected"] = rejected
        reply = done.get(r["turn"])
        if stepwise:
            reply = next((x for x in log if x["type"] == "turn_done" and _in_turn(x, r, turns, i)), None)
        if reply is not None:
            turn["reply"] = reply["text"]
        elif failed and i == len(turns) - 1:
            turn["error"] = failed["error"]
        else:  # ended, or cut off, while the model was answering: this is the screen it left
            if out["turns"]:
                out["after"] = {k: v for k, v in turn.items() if k != "lines"}
            break
        if end:
            turn["lines"] = timed.get(r["turn"], [])
            if stepwise:
                turn["lines"] = _ran_in(turn.get("reply", ""), turn["lines"])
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
    titles = [next((request(r["context"]) for r in t if r["type"] == "turn"), "") for t in all_tasks]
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
        how = re.search(r"--(steps?)\b", model)
        out.append(
            {
                "kind": KIND,
                "name": f"{model}/{i}",
                **({"planner": how[1] if how else "steps"} if by_steps(context) else {}),
                **({"stronger": True} if by_steps(context) and "----" in model else {}),
                **(
                    {"direct": True}
                    if any(r["type"] == "local_direct" for t in all_tasks[i : i + together] for r in t)
                    else {}
                ),
                "recorded_from": model,
                "recorded_at": str(_result(log).get("commit", "unknown"))[:7],
                "grid": "0-1000 grid" in context,
                "tables": tables,
                "tasks": group,
            }
        )
    return out, lost
