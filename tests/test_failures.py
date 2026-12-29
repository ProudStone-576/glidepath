import pytest

from glidepath import failures as f
from glidepath.server.dispatch import RECOVERY_HINTS, recoverable


@pytest.mark.parametrize(
    "error, verdict, mode, cls",
    [
        ("stale_target", None, "drive", f.STALE_TARGET),
        ("context_changed: another window is in front", None, "drive", f.CONTEXT_CHANGED),
        ("off_target_window: 0x1f", None, "drive", f.SCREEN_MOVED),
        ("uia_timeout: the app did not answer a read within 1500 ms", None, "drive", f.SLOW_READ),
        ('"Relay" is not installed', None, "drive", f.NOT_INSTALLED),
        ("not_in_front: it was started, but its window is not in front", None, "drive", f.NOT_IN_FRONT),
        ("bad_command: element takes no text", None, "drive", f.NO_TEXT_FIELD),
        ("bad_command: the field is read-only", None, "background", f.NO_TEXT_FIELD),
        ("bad_command: element has no press action", None, "drive", f.FAILED),
        ("element_disabled: Save", None, "background", f.CLIENT_REFUSED),
        ("element_disabled: Save", None, "drive", f.FAILED),  # never in Drive: fail closed
        ("uia_timeout: the app did not answer the action within 3000 ms", None, "drive", f.FAILED),  # may have run
        ("no acknowledgement", None, "drive", f.FAILED),
        (None, "deny", "drive", f.SAFETY_DENIED),
        (None, None, "drive", f.FAILED),
    ],
)
def test_each_failure_has_one_class(error, verdict, mode, cls):
    assert f.classify(error, verdict, mode) == cls


def test_only_classes_that_posted_nothing_retry():
    assert {c for c, p in f.POLICIES.items() if not p.retry} == {f.SAFETY_DENIED, f.FAILED}


def test_the_hinted_refusals_are_the_ones_with_a_hint():
    assert f.HINTED == set(RECOVERY_HINTS)
    assert all(recoverable(code, "background") == hint for code, hint in RECOVERY_HINTS.items())


def test_refusals_share_one_budget_of_two_in_a_row():
    b = f.Budget()
    assert b.spend(f.CONTEXT_CHANGED) == (True, 1, 2)
    assert b.spend(f.NOT_INSTALLED) == (True, 2, 2)
    assert b.spend(f.SCREEN_MOVED) == (False, 3, 2)  # a third refusal of any kind stops
    b.clear()  # a step that acted
    assert b.spend(f.SCREEN_MOVED)[0]


def test_a_stale_target_retries_three_times_then_stops():
    """Before failures.py a stale target waited for a new frame without limit."""
    b = f.Budget()
    assert [b.spend(f.STALE_TARGET)[0] for _ in range(4)] == [True, True, True, False]
    assert b.spend(f.CONTEXT_CHANGED) == (True, 1, 2), "its own group"


def test_a_denial_or_unknown_failure_never_retries():
    b = f.Budget()
    assert b.spend(f.SAFETY_DENIED) == (False, 0, 0)
    assert b.spend(f.FAILED) == (False, 0, 0)
