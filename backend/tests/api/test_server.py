import re
import unittest

from fastapi.testclient import TestClient

from backend.main import app


class ServerTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)

    def test_frontend_and_assets(self):
        page = self.client.get("/")
        self.assertEqual(page.status_code, 200)
        self.assertIn('src="app.js"', page.text)
        scripts = re.findall(r'<script[^>]+src="([^"]+)"', page.text)
        self.assertGreater(len(scripts), 5)
        for name in scripts + ["styles.css"]:
            self.assertEqual(self.client.get("/" + name).status_code, 200, name)
        styles = self.client.get("/styles.css").text
        imports = re.findall(r'@import url\("([^"]+)"\)', styles)
        self.assertGreater(len(imports), 1)
        for name in imports:
            self.assertEqual(self.client.get("/" + name).status_code, 200, name)
        logo = self.client.get("/assets/images/samil-pwc-logo.png")
        self.assertEqual(logo.status_code, 200)
        self.assertTrue(logo.content.startswith(b"\x89PNG\r\n\x1a\n"))

    def test_api_is_not_mistaken_for_frontend(self):
        for method in ["GET", "POST"]:
            response = self.client.request(method, "/api/v1/not-implemented")
            self.assertEqual(response.status_code, 501)
            self.assertEqual(response.json()["error"]["code"], "NOT_IMPLEMENTED")

    def test_health_and_nonpublic_files(self):
        self.assertEqual(self.client.get("/health").json()["status"], "ok")
        for path in ["/main.py", "/README.md", "/data.js", "/.venv/pyvenv.cfg", "/assets/../main.py"]:
            self.assertEqual(self.client.get(path).status_code, 404)


if __name__ == "__main__":
    unittest.main()
