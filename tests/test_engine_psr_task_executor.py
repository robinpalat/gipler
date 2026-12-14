"""Deterministic tests for the dedicated PSR task executor."""
from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor

from gipler_engine.contracts.errors import OperationCancelled
from gipler_engine.infrastructure.runtime.psr_task_executor import (
    PsrTaskExecutor,
    PsrTaskState,
)


class Cancellation:
    def __init__(self) -> None:
        self._event = threading.Event()

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    def cancel(self) -> None:
        self._event.set()

    def raise_if_cancelled(self) -> None:
        if self.cancelled:
            raise OperationCancelled("cancelled by test")


def _release_and_close(executor, *events) -> None:
    for event in events:
        event.set()
    executor.close(timeout=2.0)


def test_task_runs_in_a_different_thread() -> None:
    executor = PsrTaskExecutor()
    sender_thread = threading.get_ident()
    task_threads: list[int] = []
    started = threading.Event()

    def task():
        task_threads.append(threading.get_ident())
        started.set()
        return "ok"

    admission = executor.submit(task)
    try:
        assert admission.accepted is True
        assert admission.task is not None
        assert started.wait(timeout=2.0)
        assert admission.task.wait(timeout=2.0)
        assert admission.task.state is PsrTaskState.COMPLETED
        assert admission.task.result == "ok"
        assert admission.task.error is None
        assert task_threads and task_threads[0] != sender_thread
    finally:
        executor.close(timeout=2.0)


def test_one_running_task_and_one_queued_task_execute_serially() -> None:
    executor = PsrTaskExecutor()
    first_started = threading.Event()
    second_started = threading.Event()
    release_first = threading.Event()
    release_second = threading.Event()
    active = 0
    max_active = 0
    state_lock = threading.Lock()

    def task(name: str, started: threading.Event, release: threading.Event):
        def run():
            nonlocal active, max_active
            with state_lock:
                active += 1
                max_active = max(max_active, active)
            started.set()
            release.wait(timeout=3.0)
            with state_lock:
                active -= 1
            return name
        return run

    first = executor.submit(task(
        "first", first_started, release_first
    ))
    try:
        assert first.accepted is True
        assert first.task is not None
        assert first_started.wait(timeout=2.0)

        second = executor.submit(task(
            "second", second_started, release_second
        ))
        assert second.accepted is True
        assert second.task is not None
        assert second_started.is_set() is False

        release_first.set()
        assert second_started.wait(timeout=2.0)
        assert first.task.wait(timeout=2.0)
        assert first.task.result == "first"
        assert max_active == 1

        release_second.set()
        assert second.task.wait(timeout=2.0)
        assert second.task.result == "second"
        assert max_active == 1
    finally:
        _release_and_close(executor, release_first, release_second)


def test_third_task_is_rejected_and_never_runs() -> None:
    executor = PsrTaskExecutor()
    first_started = threading.Event()
    release_first = threading.Event()
    release_second = threading.Event()
    third_ran = threading.Event()

    def first():
        first_started.set()
        release_first.wait(timeout=3.0)

    def second():
        release_second.wait(timeout=3.0)

    def third():
        third_ran.set()

    first_admission = executor.submit(first)
    try:
        assert first_admission.accepted is True
        assert first_started.wait(timeout=2.0)
        second_admission = executor.submit(second)
        assert second_admission.accepted is True
        third_admission = executor.submit(third)
        assert third_admission.accepted is False
        assert third_admission.task is None
        assert third_admission.reason == "capacity"

        release_first.set()
        release_second.set()
        assert first_admission.task is not None
        assert second_admission.task is not None
        assert first_admission.task.wait(timeout=2.0)
        assert second_admission.task.wait(timeout=2.0)
        assert third_ran.is_set() is False
    finally:
        _release_and_close(executor, release_first, release_second)


def test_task_exception_does_not_stop_worker_and_next_task_runs() -> None:
    executor = PsrTaskExecutor()
    first = executor.submit(lambda: (_ for _ in ()).throw(
        RuntimeError("boom")
    ))
    try:
        assert first.accepted is True
        assert first.task is not None
        assert first.task.wait(timeout=2.0)
        assert first.task.state is PsrTaskState.FAILED
        assert isinstance(first.task.error, RuntimeError)
        assert first.task.result is None

        second = executor.submit(lambda: "after-failure")
        assert second.accepted is True
        assert second.task is not None
        assert second.task.wait(timeout=2.0)
        assert second.task.state is PsrTaskState.COMPLETED
        assert second.task.result == "after-failure"
    finally:
        executor.close(timeout=2.0)


def test_results_remain_associated_with_their_task_ids() -> None:
    executor = PsrTaskExecutor()
    first_started = threading.Event()
    release_first = threading.Event()

    def first_task():
        first_started.set()
        release_first.wait(timeout=2.0)
        return "first-result"

    first = executor.submit(first_task)
    try:
        assert first.accepted is True
        assert first.task is not None
        assert first_started.wait(timeout=2.0)
        second = executor.submit(lambda: "second-result")
        assert second.accepted is True
        assert second.task is not None
        assert first.task.task_id != second.task.task_id
        release_first.set()
        assert first.task.wait(timeout=2.0)
        assert second.task.wait(timeout=2.0)
        assert first.task.result == "first-result"
        assert second.task.result == "second-result"
    finally:
        _release_and_close(executor, release_first)


def test_close_rejects_new_submissions() -> None:
    executor = PsrTaskExecutor()
    started = threading.Event()
    release = threading.Event()

    def task():
        started.set()
        release.wait(timeout=3.0)

    admission = executor.submit(task)
    try:
        assert admission.accepted is True
        assert started.wait(timeout=2.0)
        report = executor.close(timeout=0.01)
        assert report.clean is False
        assert admission.task is not None
        assert admission.task.task_id in report.pending_tasks

        rejected = executor.submit(lambda: "late")
        assert rejected.accepted is False
        assert rejected.reason == "closed"

        release.set()
        assert admission.task.wait(timeout=2.0)
        report = executor.close(timeout=2.0)
        assert report.clean is True
        assert report.pending_tasks == ()
    finally:
        _release_and_close(executor, release)


def test_close_waits_for_active_task_to_finish() -> None:
    executor = PsrTaskExecutor()
    started = threading.Event()
    release = threading.Event()
    close_started = threading.Event()
    reports = []

    def task():
        started.set()
        release.wait(timeout=3.0)
        return "finished"

    admission = executor.submit(task)

    def closer():
        close_started.set()
        reports.append(executor.close(timeout=2.0))

    close_thread = threading.Thread(target=closer)
    try:
        assert admission.accepted is True
        assert admission.task is not None
        assert started.wait(timeout=2.0)
        close_thread.start()
        assert close_started.wait(timeout=2.0)
        release.set()
        close_thread.join(timeout=3.0)
        assert not close_thread.is_alive()
        assert reports and reports[0].clean is True
        assert admission.task.state is PsrTaskState.COMPLETED
        assert admission.task.result == "finished"
    finally:
        _release_and_close(executor, release)
        close_thread.join(timeout=3.0)


def test_timeout_keeps_worker_alive_and_later_close_completes() -> None:
    executor = PsrTaskExecutor()
    started = threading.Event()
    release = threading.Event()

    def task():
        started.set()
        release.wait(timeout=3.0)
        return "done"

    admission = executor.submit(task)
    try:
        assert admission.accepted is True
        assert admission.task is not None
        assert started.wait(timeout=2.0)
        first_report = executor.close(timeout=0.01)
        assert first_report.clean is False
        assert admission.task.task_id in first_report.pending_tasks

        release.set()
        assert admission.task.wait(timeout=2.0)
        assert admission.task.state is PsrTaskState.COMPLETED
        assert admission.task.result == "done"

        second_report = executor.close(timeout=2.0)
        assert second_report.clean is True
        assert second_report.pending_tasks == ()
    finally:
        _release_and_close(executor, release)


def test_concurrent_submit_and_close_do_not_deadlock() -> None:
    executor = PsrTaskExecutor()
    barrier = threading.Barrier(4)
    results: list[object] = []
    lock = threading.Lock()

    def submitter():
        barrier.wait(timeout=3.0)
        admission = executor.submit(lambda: "ok")
        with lock:
            results.append(admission)

    def closer():
        barrier.wait(timeout=3.0)
        report = executor.close(timeout=2.0)
        with lock:
            results.append(report)

    threads = [threading.Thread(target=submitter) for _ in range(3)]
    closer_thread = threading.Thread(target=closer)
    try:
        for thread in threads:
            thread.start()
        closer_thread.start()
        for thread in threads:
            thread.join(timeout=3.0)
            assert not thread.is_alive()
        closer_thread.join(timeout=3.0)
        assert not closer_thread.is_alive()
        assert len(results) == 4
        assert executor.submit(lambda: "late").accepted is False
    finally:
        executor.close(timeout=2.0)


def test_queued_task_cancellation_never_runs_and_frees_capacity() -> None:
    executor = PsrTaskExecutor()
    first_started = threading.Event()
    release_first = threading.Event()
    second_ran = threading.Event()
    third_ran = threading.Event()

    def first():
        first_started.set()
        release_first.wait(timeout=3.0)

    def second():
        second_ran.set()

    def third():
        third_ran.set()
        return "third"

    first_admission = executor.submit(first)
    try:
        assert first_admission.accepted is True
        assert first_started.wait(timeout=2.0)
        second_admission = executor.submit(second)
        assert second_admission.accepted is True
        assert second_admission.task is not None

        cancelled = executor.cancel(second_admission.task)
        assert cancelled.accepted is True
        assert cancelled.queued is True
        assert cancelled.state is PsrTaskState.CANCELLED
        assert second_admission.task.state is PsrTaskState.CANCELLED
        assert second_admission.task.wait(timeout=1.0)

        third_admission = executor.submit(third)
        assert third_admission.accepted is True
        assert third_admission.task is not None
        release_first.set()
        assert first_admission.task is not None
        assert first_admission.task.wait(timeout=2.0)
        assert third_admission.task.wait(timeout=2.0)
        assert third_admission.task.result == "third"
        assert second_ran.is_set() is False
        assert third_ran.is_set() is True
    finally:
        release_first.set()
        executor.close(timeout=2.0)


def test_active_task_cooperative_cancellation_becomes_cancelled() -> None:
    executor = PsrTaskExecutor()
    started = threading.Event()
    release = threading.Event()
    cancellation = Cancellation()

    def task():
        started.set()
        release.wait(timeout=3.0)
        cancellation.raise_if_cancelled()
        return "should not complete"

    admission = executor.submit(task, cancellation)
    try:
        assert admission.accepted is True
        assert admission.task is not None
        assert started.wait(timeout=2.0)
        cancelled = executor.cancel(admission.task)
        assert cancelled.accepted is True
        assert cancelled.queued is False
        assert cancelled.state is PsrTaskState.CANCELLING
        assert admission.task.state is PsrTaskState.CANCELLING

        release.set()
        assert admission.task.wait(timeout=2.0)
        assert admission.task.state is PsrTaskState.CANCELLED
        assert isinstance(admission.task.error, OperationCancelled)
    finally:
        release.set()
        executor.close(timeout=2.0)


def test_active_task_that_ignores_cancellation_completes() -> None:
    executor = PsrTaskExecutor()
    started = threading.Event()
    release = threading.Event()
    cancellation = Cancellation()

    def task():
        started.set()
        release.wait(timeout=3.0)
        return "committed"

    admission = executor.submit(task, cancellation)
    try:
        assert admission.accepted is True
        assert admission.task is not None
        assert started.wait(timeout=2.0)
        executor.cancel(admission.task)
        release.set()
        assert admission.task.wait(timeout=2.0)
        assert admission.task.state is PsrTaskState.COMPLETED
        assert admission.task.result == "committed"
    finally:
        release.set()
        executor.close(timeout=2.0)


def test_repeated_cancel_of_active_task_is_not_accepted_twice() -> None:
    executor = PsrTaskExecutor()
    started = threading.Event()
    release = threading.Event()
    cancellation = Cancellation()

    def task():
        started.set()
        release.wait(timeout=3.0)
        cancellation.raise_if_cancelled()

    admission = executor.submit(task, cancellation)
    try:
        assert admission.task is not None
        assert started.wait(timeout=2.0)
        first = executor.cancel(admission.task)
        second = executor.cancel(admission.task)
        assert first.accepted is True
        assert second.accepted is False
        assert second.state is PsrTaskState.CANCELLING
    finally:
        release.set()
        executor.close(timeout=2.0)
