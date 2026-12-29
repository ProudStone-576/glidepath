"""One name for each way a step can fail, and what happens next.

Every failure the brain recovers from, or stops on, is classified here, so
the retry budget, the wait for a fresh frame and the planner's hint come
from one table, and the trace names the class (`failure` events).

Only a class whose failure posted nothing may retry: the client refused the
line before any input, the read before it timed out, or the app `open` started
is not in front yet. A safety denial, an
action that may have run, and anything unknown stop the task.
"""

from __future__ import annotations

from dataclasses import dataclass

STALE_TARGET = "stale_target"  # the line named a frame or element table that is gone
CONTEXT_CHANGED = "context_changed"  # the approved window or focus is no longer in front
SCREEN_MOVED = "screen_moved"  # the window under the point is not the one the planner saw
SLOW_READ = "slow_read"  # the app did not answer the element read (before any input)
NOT_INSTALLED = "not_installed"  # open found no installed app of that name
NOT_IN_FRONT = "not_in_front"  # open ran, but the app's window did not come to the front in time
NO_TEXT_FIELD = "no_text_field"  # `type #N` named a control that takes no text (read before any input)
CLIENT_REFUSED = "client_refused"  # a refusal with a hint (Background and dry-run only)
SAFETY_DENIED = "safety_denied"  # the gate or the user said no
FAILED = "failed"  # anything else: it may have run, or nobody knows
# Turn-level classes (dispatch.py: _after_rejected, _after_turn).
REJECTED_TURN = "rejected_turn"  # every line of a turn was rejected
NO_PROGRESS = "no_progress"  # turns acted without meeting a subgoal
OUTSIDE_REQUEST = "outside_request"  # a step the user did not ask for (safety/scope.py)
LABEL_AS_TEXT = "label_as_text"  # wrote "Branch Name" in the field Branch Name
RUN_TOGETHER = "run_together"  # wrote 9 after the 4 that stood there, and went on with 49
OLD_VALUE = "old_value"  # the field still has what the user changed since
OTHER_DOCUMENT = "other_document"  # another note of the same program came to the front
WRITES_OVER = "writes_over"  # one more line was asked for, and it would replace the whole note
LEFT_OUT = "left_out"  # a name of the request is in no field and no choice
WRONG_ONE = "wrong_one"  # report 47, and the user asked for report 48
NO_STEP = "no_step"  # an answer without a step that could run (brain/steps.py)
WHICH_ONE = "which_one"  # the request fits several controls equally well: the user is asked
ALREADY_DONE = "already_done"  # the same consequential step again, after the screen answered it
REPEATED_TURN = "repeated_turn"  # the planner wrote the same actions a third time
NOT_READY = "not_ready"  # a press did nothing yet: the page or app may still be loading
DONE_REFUSED = "done_refused"  # "done", and the screen does not show it
MODEL_TIMEOUT = "model_timeout"  # the model did not answer in time
MODEL_FAILED = "model_failed"  # the model's server failed
INTERRUPTED = "interrupted"  # the user took over

# What went wrong, in ten kinds. The class above says what happens next; the
# kind says whose doing it was, so a run can be judged by it
# (benchmarks/eval/report.py) and nobody blames the model for a lost network.
REASONING, PERCEPTION, STALE = "incorrect_reasoning", "incorrect_perception", "stale_control"
STATE, FOCUS, INFRASTRUCTURE = "unexpected_state", "focus_change", "infrastructure"
TIMEOUT, REFUSED, VERIFICATION, HUMAN = "model_timeout", "authorization", "verification", "human"
CAUSES = {
    STALE_TARGET: STALE,
    CONTEXT_CHANGED: FOCUS,
    SCREEN_MOVED: FOCUS,
    NOT_IN_FRONT: FOCUS,
    SLOW_READ: STATE,
    NOT_READY: STATE,
    CLIENT_REFUSED: STATE,
    NOT_INSTALLED: REASONING,
    REJECTED_TURN: REASONING,
    NO_PROGRESS: REASONING,
    REPEATED_TURN: REASONING,
    ALREADY_DONE: REASONING,
    WHICH_ONE: REFUSED,
    NO_STEP: REASONING,
    WRONG_ONE: REASONING,
    WRITES_OVER: REASONING,
    OTHER_DOCUMENT: FOCUS,
    LEFT_OUT: REASONING,
    OLD_VALUE: REASONING,
    RUN_TOGETHER: REASONING,
    LABEL_AS_TEXT: REASONING,
    NO_TEXT_FIELD: PERCEPTION,
    SAFETY_DENIED: REFUSED,
    OUTSIDE_REQUEST: REFUSED,
    DONE_REFUSED: VERIFICATION,
    MODEL_TIMEOUT: TIMEOUT,
    MODEL_FAILED: INFRASTRUCTURE,
    INTERRUPTED: HUMAN,
    FAILED: INFRASTRUCTURE,
}


def model_failure(exc: BaseException) -> str:
    """The class of an error the model's stream raised."""
    late = isinstance(exc, TimeoutError) or "timeout" in type(exc).__name__.casefold()
    return MODEL_TIMEOUT if late else MODEL_FAILED


@dataclass(frozen=True)
class Policy:
    retry: bool  # another turn is safe: nothing was posted
    group: str = ""  # failures in a row are counted per group
    budget: int = 0  # retries in a row within the group before the task stops
    fresh_frame: bool = False  # the next turn plans on a newer frame


# Client refusals share one budget of two in a row, as before this table.
REFUSALS = "refusal"
POLICIES = {
    STALE_TARGET: Policy(retry=True, group=STALE_TARGET, budget=3, fresh_frame=True),
    CONTEXT_CHANGED: Policy(retry=True, group=REFUSALS, budget=2, fresh_frame=True),
    SCREEN_MOVED: Policy(retry=True, group=REFUSALS, budget=2, fresh_frame=True),
    SLOW_READ: Policy(retry=True, group=REFUSALS, budget=2),
    NOT_INSTALLED: Policy(retry=True, group=REFUSALS, budget=2),
    NOT_IN_FRONT: Policy(retry=True, group=REFUSALS, budget=2, fresh_frame=True),
    NO_TEXT_FIELD: Policy(retry=True, group=REFUSALS, budget=2),
    CLIENT_REFUSED: Policy(retry=True, group=REFUSALS, budget=2),
    SAFETY_DENIED: Policy(retry=False),
    FAILED: Policy(retry=False),
}

SLOW_READ_ERROR = "uia_timeout: the app did not answer a read"
NOT_INSTALLED_SUFFIX = " is not installed"
# The client looks at the control first (clients/windows/src/uia.rs plan_act):
# a tab or a read-only field takes no text, and nothing was typed.
NO_TEXT_ERRORS = frozenset({"bad_command: element takes no text", "bad_command: the field is read-only"})
# Refusals the planner may work around in Background and dry-run, where the
# real pointer and keyboard are not in play.
HINTED = frozenset(
    {
        "no_target_app",
        "open_not_found",
        "off_target_app",
        "element_disabled",
        "off_target_element",
        "background_focus",
    }
)


def code(error) -> str:
    """The error's code: the text before its first colon."""
    return error.split(":")[0].strip() if isinstance(error, str) else ""


def classify(error, verdict: str | None, mode: str) -> str:
    """The class of a step that failed (`error` from the client or executor)
    or was denied (`verdict` "deny")."""
    if not error:
        return SAFETY_DENIED if verdict == "deny" else FAILED
    if not isinstance(error, str):
        return FAILED
    if error == STALE_TARGET:
        return STALE_TARGET
    if error.startswith(CONTEXT_CHANGED):
        return CONTEXT_CHANGED
    if code(error) == "off_target_window":
        return SCREEN_MOVED
    if error.startswith(SLOW_READ_ERROR):
        return SLOW_READ
    if error.endswith(NOT_INSTALLED_SUFFIX):
        return NOT_INSTALLED
    if code(error) == NOT_IN_FRONT:
        return NOT_IN_FRONT
    if error in NO_TEXT_ERRORS:
        return NO_TEXT_FIELD
    if mode in ("background", "dry-run") and code(error) in HINTED:
        return CLIENT_REFUSED
    return FAILED


def nothing_ran(error) -> bool:
    """The step was refused before any input was posted."""
    return classify(error, None, "") in (
        STALE_TARGET,
        CONTEXT_CHANGED,
        SCREEN_MOVED,
        SLOW_READ,
        NOT_INSTALLED,
        NO_TEXT_FIELD,
    )


class Budget:
    """Failures in a row per group. A step that acts clears every count."""

    def __init__(self) -> None:
        self.in_a_row: dict[str, int] = {}

    def spend(self, failure: str) -> tuple[bool, int, int]:
        """(retry?, attempt, budget) for one more failure of this class."""
        p = POLICIES[failure]
        if not p.retry:
            return False, 0, 0
        n = self.in_a_row.get(p.group, 0) + 1
        self.in_a_row[p.group] = n
        return n <= p.budget, n, p.budget

    def clear(self) -> None:
        self.in_a_row.clear()
