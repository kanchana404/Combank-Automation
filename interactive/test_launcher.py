"""Exercise viewer state transitions with no SSH or browser access."""
from contextlib import redirect_stderr, redirect_stdout
import io
import json
from unittest import TestCase
from unittest.mock import patch
import unittest

import open_chrome


class ViewerTest(TestCase):
    def run_read(self, replies):
        out, err = io.StringIO(), io.StringIO()
        with patch.object(open_chrome, "call", side_effect=replies) as request, \
                patch.object(open_chrome.time,"sleep"), redirect_stdout(out), redirect_stderr(err):
            open_chrome.collect(None, open_chrome.time.monotonic()+200)
        return request, out.getvalue(), err.getvalue()

    def test_no_signin_actions(self):
        result = {"source":"combank_digital","success":True,"accounts":[{},{}]}
        requests, out, err = self.run_read([
            {"state":"login_required"}, {"state":"verification_required"},
            {"state":"ready"}, result])
        self.assertEqual(json.loads(out), result)
        self.assertIn("verification_required",err)
        self.assertEqual([c.args[1:] for c in requests.call_args_list],
            [("GET","extension")]*3+[("GET","transactions")])

    def test_no_fallback(self):
        with self.assertRaises(RuntimeError):
            self.run_read([{"state":"ready"},{"success":True,"source":"finance_tracker"}])

    def test_closed_stops(self):
        with self.assertRaises(RuntimeError):
            self.run_read([{"error":"browser_closed"}])


if __name__ == "__main__":
    unittest.main()
