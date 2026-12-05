"""Phase 1B.3: error identity, user message and technical detail boundary."""

from __future__ import annotations

import os
import tempfile
import unittest

from gipler.gui.error_presentation import (
    error_code,
    error_detail,
    error_message,
    error_presentation,
)
from gipler.profile import ProfileError, load_profile, make_profile
from gipler_engine.contracts.errors import (
    OperationCancelled,
    ValidationError,
)


class ErrorPresentationTests(unittest.TestCase):
    def test_code_is_stable_when_message_changes(self):
        first = ValidationError("first wording")
        second = ValidationError("second wording")
        self.assertEqual(error_code(first), "VALIDATION_ERROR")
        self.assertEqual(error_code(first), error_code(second))
        self.assertEqual(error_message(first), error_message(second))
        self.assertNotEqual(error_detail(first), error_detail(second))

    def test_unknown_technical_error_uses_safe_category(self):
        error = RuntimeError("worker boom")
        self.assertEqual(error_code(error), "UNEXPECTED_ERROR")
        self.assertNotEqual(error_code(error), "RuntimeError")
        self.assertIn("inesperado", error_message(error).casefold())
        self.assertIn("RuntimeError: worker boom", error_detail(error))

    def test_io_error_uses_stable_technical_category(self):
        error = OSError("permission denied")
        self.assertEqual(error_code(error), "TECHNICAL_IO_ERROR")
        self.assertIn("acceso", error_message(error).casefold())
        self.assertIn("OSError: permission denied", error_detail(error))

    def test_cancellation_is_presented_as_cancellation(self):
        error = OperationCancelled("cancelled before commit")
        self.assertEqual(error_code(error), "OPERATION_CANCELLED")
        self.assertIn("cancelada", error_message(error).casefold())
        self.assertNotIn("fallo", error_message(error).casefold())

    def test_unknown_error_message_is_safe_and_detail_is_preserved(self):
        message, detail = error_presentation(RuntimeError("boom"))
        self.assertEqual(message, error_message(RuntimeError("boom")))
        self.assertIn("inesperado", message.casefold())
        self.assertIn("boom", detail)

    def test_profile_error_has_generic_default_and_boundary_codes(self):
        direct = ProfileError("direct validation")
        self.assertEqual(error_code(direct), "PROFILE_ERROR")
        self.assertIn("configuración", error_message(direct).casefold())

        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ProfileError) as raised:
                load_profile("missing-profile", root=tmp)
            self.assertEqual(error_code(raised.exception), "PROFILE_LOAD_ERROR")
            self.assertIn("cargar", error_message(raised.exception).casefold())
            self.assertIn("missing-profile", error_detail(raised.exception))

            with self.assertRaises(ProfileError) as invalid:
                make_profile("name", os.path.join(tmp, "does-not-exist"))
            self.assertEqual(
                error_code(invalid.exception), "PROFILE_VALIDATION_ERROR"
            )


if __name__ == "__main__":
    unittest.main()
