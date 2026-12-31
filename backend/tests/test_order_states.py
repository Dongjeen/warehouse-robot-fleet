import pytest

from app.orders import states as s


def test_happy_path_is_allowed():
    path = [s.RECEIVED, s.ASSIGNED, s.PICKING, s.DELIVERING, s.COMPLETED]
    for a, b in zip(path, path[1:]):
        s.check_transition(a, b)


@pytest.mark.parametrize("a,b", [
    (s.COMPLETED, s.ASSIGNED),  # a late message can't reopen a finished order
    (s.CANCELLED, s.REQUEUED),
    (s.RECEIVED, s.COMPLETED),
    (s.DELIVERING, s.REQUEUED),  # item is on the robot: no silent hand-over
    (s.FAILED, s.RECEIVED),
])
def test_forbidden_transitions(a, b):
    with pytest.raises(s.TransitionError):
        s.check_transition(a, b)


def test_after_task_failure():
    assert s.after_task_failure(s.ASSIGNED, attempts=1, max_attempts=3) == s.REQUEUED
    assert s.after_task_failure(s.PICKING, attempts=3, max_attempts=3) == s.FAILED
    assert s.after_task_failure(s.DELIVERING, attempts=1, max_attempts=3) == s.FAILED
