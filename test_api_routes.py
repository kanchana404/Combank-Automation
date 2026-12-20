"""Offline regression checks. No real Chrome session, DB or Gmail access."""
import unittest
from unittest.mock import Mock, patch

from starlette.routing import Match

import main


class PublicRoutesTest(unittest.TestCase):
    def test_public_api_has_no_token_management(self):
        paths = main.app.openapi()["paths"]
        self.assertIn("post", paths["/scrape"])
        self.assertIn("get", paths["/auth/status"])
        self.assertNotIn("TokenRequest", main.app.openapi()["components"]["schemas"])
        for path in ("/auth/tokens", "/auth/tokens/export"):
            self.assertNotIn(path, paths)
            for method in ("GET", "POST"):
                with self.subTest(method=method, path=path):
                    scope = {"type": "http", "path": path, "method": method}
                    for route in main.app.routes:
                        self.assertEqual(route.matches(scope)[0], Match.NONE)

    @patch("main.load_tokens")
    def test_status_never_echoes_credentials_or_provider_errors(self, load):
        error = RuntimeError("sensitive-provider-details")
        credentials = Mock(expired=False, token="private-token", refresh_token="private-refresh",
                           client_secret="private-secret", scopes=main.SCOPES)
        load.return_value = credentials
        status = main.auth_status()
        self.assertTrue(status["authenticated"])
        self.assertNotIn("private-", str(status))
        credentials.expired = True
        credentials.refresh.side_effect = error
        failed = main.auth_status()
        self.assertFalse(failed["authenticated"])
        self.assertNotIn(str(error), str(failed))
        load.side_effect = error
        self.assertNotIn(str(error), str(main.auth_status()))

    @patch("main.scrape_account_data")
    def test_scrape_contract(self, scrape):
        scrape.return_value = {"success": True, "accounts": []}
        request = main.LoginRequest(username="test-user", password="test-password")
        self.assertEqual(main.scrape_endpoint(request), scrape.return_value)
        scrape.assert_called_once_with("test-user", "test-password", headless=True)


if __name__ == "__main__":
    unittest.main()
