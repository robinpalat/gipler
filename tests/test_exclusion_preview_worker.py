"""Worker asíncrono de previsualización (AUD-001 1B.3B)."""
from __future__ import annotations

import os
import shutil
import tempfile
import time
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QThread
from PySide6.QtWidgets import QApplication

from gipler.exclusion_preview import (
    ExclusionPreviewRequest,
    PreviewValidity,
    build_exclusion_preview,
)
from gipler.gui.workers.exclusion_preview_worker import ExclusionPreviewWorker
from gipler.profile import (
    capture_profile_configuration_hashes,
    create_profile,
    load_profile,
)

app = QApplication.instance() or QApplication([])


def _wait_until(predicate, timeout=8.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    app.processEvents()
    return predicate()


class ExclusionPreviewWorkerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = os.path.join(self.tmp.name, "profiles")
        self.work = os.path.join(self.tmp.name, "work")
        os.makedirs(self.work)

    def _request(self, name="Worker"):
        profile = create_profile(name, self.work, root=self.root)
        profile = load_profile(profile.id, self.root)
        return ExclusionPreviewRequest(
            profile=profile,
            expected_hashes=capture_profile_configuration_hashes(
                profile.id, self.root
            ),
            root=self.root,
        )

    def _run(self, worker):
        thread = QThread()
        results = []
        errors = []
        cancellations = []
        progress = []
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.finished.connect(results.append)
        worker.failed.connect(lambda code, message: errors.append((code, message)))
        worker.cancelled.connect(cancellations.append)
        worker.progress.connect(lambda value, text: progress.append((value, text)))
        worker.finished.connect(thread.quit)
        worker.failed.connect(thread.quit)
        worker.cancelled.connect(thread.quit)
        thread.start()
        done = _wait_until(
            lambda: bool(results or errors or cancellations)
        )
        thread.quit()
        thread.wait(5000)
        self.assertFalse(thread.isRunning())
        return results, errors, cancellations, progress, done

    def test_worker_emits_structured_result_and_progress(self):
        request = self._request()
        worker = ExclusionPreviewWorker(request)
        results, errors, cancellations, progress, done = self._run(worker)

        self.assertTrue(done)
        self.assertEqual(errors, [])
        self.assertEqual(cancellations, [])
        self.assertEqual(len(results), 1)
        result = results[0]
        self.assertIn(
            result.validity,
            (PreviewValidity.VALID, PreviewValidity.EMPTY),
        )
        self.assertEqual(result.profile_id, request.profile.id)
        self.assertEqual(progress[-1][0], 100)
        worker.release()
        self.assertIsNone(worker.request)

    def test_worker_emits_explicit_error(self):
        request = self._request()
        shutil.rmtree(self.work)
        worker = ExclusionPreviewWorker(request)
        results, errors, cancellations, _progress, done = self._run(worker)

        self.assertTrue(done)
        self.assertEqual(results, [])
        self.assertEqual(cancellations, [])
        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0][0], "workspace_missing")

    def test_worker_cancellation_and_close_are_safe(self):
        request = self._request()
        worker = ExclusionPreviewWorker(request)
        worker.cancel()
        results, errors, cancellations, _progress, done = self._run(worker)

        self.assertTrue(done)
        self.assertEqual(results, [])
        self.assertEqual(errors, [])
        self.assertEqual(len(cancellations), 1)
        self.assertEqual(
            cancellations[0].validity, PreviewValidity.CANCELLED
        )
        self.assertFalse(cancellations[0].confirmable)

        second = ExclusionPreviewWorker(self._request("Cierre"))
        second.close()
        results, errors, cancellations, _progress, done = self._run(second)
        self.assertTrue(done)
        self.assertEqual(results, [])
        self.assertEqual(errors, [])
        self.assertEqual(len(cancellations), 1)
        self.assertEqual(load_profile(request.profile.id, self.root).exclusion_semantics, 1)

    def test_no_result_is_shared_between_workers(self):
        first = self._request("Primero")
        second = self._request("Segundo")
        one = build_exclusion_preview(first)
        two = build_exclusion_preview(second)
        self.assertNotEqual(one.request_id, two.request_id)
        self.assertNotEqual(one.profile_id, two.profile_id)
        self.assertEqual(one.paths, two.paths)


if __name__ == "__main__":
    unittest.main()
