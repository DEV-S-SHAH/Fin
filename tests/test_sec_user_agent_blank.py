"""A blank ``SEC_USER_AGENT`` (``SEC_USER_AGENT=`` in .env) must fall back to the default, not send no User-Agent."""

import os
import unittest
from unittest import mock

from sandbox_engine import sec_http


class TestBlankUserAgent(unittest.TestCase):
    def test_blank_value_uses_the_default(self):
        for blank in ("", "   "):
            with mock.patch.dict(os.environ, {"SEC_USER_AGENT": blank}):
                self.assertEqual(sec_http.sec_headers()["User-Agent"], sec_http.DEFAULT_SEC_USER_AGENT)

    def test_a_set_value_is_used(self):
        with mock.patch.dict(os.environ, {"SEC_USER_AGENT": "Acme Research ops@acme.io"}):
            self.assertEqual(sec_http.sec_headers()["User-Agent"], "Acme Research ops@acme.io")


if __name__ == "__main__":
    unittest.main()


class TestTier1BlankUserAgent(unittest.TestCase):
    def test_blank_value_uses_the_default(self):
        from sandbox_engine import tier1_fetch

        with mock.patch.dict(os.environ, {"SEC_USER_AGENT": ""}):
            self.assertEqual(tier1_fetch.SECRuntimeFetcher().user_agent, tier1_fetch.DEFAULT_SEC_USER_AGENT)
