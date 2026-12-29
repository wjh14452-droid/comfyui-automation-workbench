from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from fastapi.testclient import TestClient

from backend.asgi import create_app
from backend.data_home import initialize_home
from backend.engine import Engine
from backend.provider import FixtureProvider


class WebReleaseEntryTests(unittest.TestCase):
    def setUp(self):
        workspace = self.enterContext(TemporaryDirectory())
        home = Path(workspace) / "data"
        initialize_home(home)
        self.web = Path(workspace) / "web"
        self.web.mkdir()
        engine = Engine(home, provider=FixtureProvider(), seed=False)
        self.client = TestClient(create_app(engine, self.web, 59025), base_url="http://127.0.0.1:59025")
        self.addCleanup(self.client.close)

    def test_draft_download_and_backend_template_are_identical(self):
        from production_draft_format import template_text
        path = '/api/workbench/production-draft-template/'
        for language in ('zh', 'en'):
            with self.subTest(language=language):
                body = template_text(language).replace('\n', '\r\n').encode('utf-8-sig')
                response = self.client.get(path + language)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.content, body)
                self.assertTrue(response.headers['content-disposition'].startswith("attachment; filename*=UTF-8''"))
                self.assertEqual(response.headers['cache-control'], 'no-store')
                head = self.client.head(path + language)
                self.assertEqual((head.status_code, head.content), (200, b''))
                self.assertEqual(head.headers['content-length'], str(len(body)))
        self.assertEqual(self.client.get(path + 'unsupported').status_code, 404)

    def test_home_uses_the_published_frontend_when_the_compatibility_copy_is_old(self):
        (self.web / "index.html").write_text("Old compatibility entry", "utf-8")
        (self.web / "flow").mkdir()
        (self.web / "flow" / "index.html").write_text("Published entry", "utf-8")
        for route in ("/", "/index.html", "/flow/index.html"):
            with self.subTest(route=route):
                response = self.client.get(route)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.text, "Published entry")
                self.assertEqual(response.headers["Cache-Control"], "no-store")

    def test_standalone_entry_remains_available_without_a_compiled_frontend(self):
        (self.web / "index.html").write_text("Standalone entry", "utf-8")
        response = self.client.get("/")
        self.assertEqual(response.text, "Standalone entry")
        self.assertEqual(response.headers["Cache-Control"], "no-store")
