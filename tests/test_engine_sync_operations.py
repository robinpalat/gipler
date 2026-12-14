"""Tests for the synchronous operation admission registry."""
from __future__ import annotations

import threading

import pytest

from gipler_engine.application.sync_operations import (
    SynchronousOperationHandle,
    SynchronousOperationRegistry,
)
from gipler_engine.contracts.errors import Unavailable


def test_admission_end_and_active_count() -> None:
    registry = SynchronousOperationRegistry()
    handle = registry.begin_operation("mutation")
    assert registry.active_count() == 1
    assert registry.active_ids() == (handle.operation_id,)
    registry.end_operation(handle)
    assert registry.active_count() == 0
    assert registry.wait_for_idle(0).idle is True


def test_close_admissions_rejects_new_but_allows_existing_to_finish() -> None:
    registry = SynchronousOperationRegistry()
    handle = registry.begin_operation("mutation")
    registry.close_admissions()
    with pytest.raises(Unavailable):
        registry.begin_operation("late")
    registry.end_operation(handle)
    assert registry.wait_for_idle(0).idle is True


def test_wait_reports_pending_and_can_wait_again() -> None:
    registry = SynchronousOperationRegistry()
    handle = registry.begin_operation("mutation")
    wait = registry.wait_for_idle(0.01)
    assert wait.idle is False
    assert wait.pending_ids == (handle.operation_id,)
    registry.end_operation(handle)
    assert registry.wait_for_idle(0).idle is True


def test_end_is_exactly_once_and_rejects_foreign_handles() -> None:
    first = SynchronousOperationRegistry()
    second = SynchronousOperationRegistry()
    handle = first.begin_operation("mutation")
    first.end_operation(handle)
    with pytest.raises(RuntimeError):
        first.end_operation(handle)

    foreign = second.begin_operation("mutation")
    with pytest.raises(RuntimeError):
        first.end_operation(foreign)
    second.end_operation(foreign)

    unknown = SynchronousOperationHandle(first, "unknown")
    with pytest.raises(RuntimeError):
        first.end_operation(unknown)


def test_concurrent_begin_and_close_has_only_valid_outcomes() -> None:
    registry = SynchronousOperationRegistry()
    barrier = threading.Barrier(2)
    outcomes: list[tuple[str, object]] = []

    def begin() -> None:
        barrier.wait(timeout=3.0)
        try:
            outcomes.append(("began", registry.begin_operation("race")))
        except Unavailable as exc:
            outcomes.append(("closed", exc))

    def close() -> None:
        barrier.wait(timeout=3.0)
        registry.close_admissions()
        outcomes.append(("close", None))

    begin_thread = threading.Thread(target=begin)
    close_thread = threading.Thread(target=close)
    begin_thread.start()
    close_thread.start()
    begin_thread.join(timeout=3.0)
    close_thread.join(timeout=3.0)
    assert not begin_thread.is_alive()
    assert not close_thread.is_alive()
    assert ("close", None) in outcomes
    begins = [value for kind, value in outcomes if kind == "began"]
    if begins:
        handle = begins[0]
        assert registry.active_count() == 1
        registry.end_operation(handle)
    assert registry.wait_for_idle(0).idle is True
