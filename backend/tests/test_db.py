import os
import ssl
import unittest

os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-2")

from pg8000.native import DatabaseError, InterfaceError  # noqa: E402

import db  # noqa: E402


def database_error(code):
    return DatabaseError({"S": "FATAL", "C": code, "M": "message"})


class RetryTest(unittest.TestCase):
    def test_classifies_errors_of_a_data_group_move(self):
        self.assertTrue(db.is_retryable(InterfaceError("network error")))
        self.assertTrue(db.is_retryable(database_error("57P01")))
        self.assertTrue(db.is_retryable(database_error("08006")))
        self.assertTrue(db.is_retryable(ssl.SSLCertVerificationError("hostname mismatch")))
        self.assertFalse(db.is_retryable(database_error("23505")))

    def test_repeats_work_until_the_database_answers(self):
        attempts = iter([InterfaceError("network error"), database_error("57P01"), "ok"])

        def work():
            outcome = next(attempts)
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

        self.assertEqual(db.run_with_retry(work, budget_seconds=1, pause_seconds=0.01), "ok")

    def test_raises_other_errors_at_once(self):
        calls = []

        def work():
            calls.append(1)
            raise database_error("23505")

        with self.assertRaises(DatabaseError):
            db.run_with_retry(work, budget_seconds=1, pause_seconds=0.01)
        self.assertEqual(len(calls), 1)

    def test_gives_up_after_the_budget(self):
        def work():
            raise InterfaceError("network error")

        with self.assertRaises(InterfaceError):
            db.run_with_retry(work, budget_seconds=0.05, pause_seconds=0.01)


if __name__ == "__main__":
    unittest.main()
