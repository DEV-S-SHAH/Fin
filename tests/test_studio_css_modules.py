"""The Studio stylesheet is split into modules; these tests keep it that way.

Each Studio-family page links only the CSS modules it uses, in the one cascade
order named by ``server.STUDIO_CSS_MODULES`` (see ui/fingraph/studio/css/README.md).
What can go wrong, and is pinned here:

* a page links a module the server will not serve (allow-list drift), so the
  page silently renders unstyled;
* a page links modules out of order, so a later layer stops overriding an
  earlier one (``theme.css`` must come after the feature files);
* a page drops a core module every page needs;
* someone brings the monolith back, or adds an ``@import`` chain.
"""

import http.client
import re
import threading
import unittest

from ui.fingraph import server as ui_server

UI = ui_server._HERE
PAGES = {
    "studio": UI / "studio" / "index.html",
    "company": UI / "studio" / "company.html",
    "answer": UI / "answer" / "index.html",
    "graph": UI / "graph" / "index.html",
    "compare": UI / "compare" / "index.html",
    "provenance": UI / "provenance" / "index.html",
}
CORE = ("tokens", "base", "components", "shell", "theme")
LINK = re.compile(r'<link\s+rel="stylesheet"\s+href="/static/css/([\w-]+)\.css"\s*/?>')


def modules_linked_by(page: str) -> list[str]:
    return LINK.findall(PAGES[page].read_text(encoding="utf-8"))


class _StubGraph:
    def stats(self):
        return {"nodes": 0, "edges": 0}

    def has_company(self, ticker: str) -> bool:
        return False

    def execute(self, cypher: str, params: dict | None = None) -> list:
        return []


class ModuleFilesTests(unittest.TestCase):
    def test_every_module_exists_and_is_allow_listed(self):
        for name in ui_server.STUDIO_CSS_MODULES:
            with self.subTest(module=name):
                self.assertTrue((ui_server._STATIC / "css" / f"{name}.css").is_file())
                self.assertEqual(ui_server._ASSETS.get(f"css/{name}.css"), "text/css; charset=utf-8")

    def test_no_module_file_is_left_unregistered(self):
        on_disk = {p.stem for p in (ui_server._STATIC / "css").glob("*.css")}
        self.assertEqual(on_disk, set(ui_server.STUDIO_CSS_MODULES))

    def test_the_monolith_is_gone(self):
        self.assertFalse((ui_server._STATIC / "styles.css").exists())
        self.assertNotIn("styles.css", ui_server._ASSETS)

    def test_modules_are_well_formed_and_import_free(self):
        for name in ui_server.STUDIO_CSS_MODULES:
            with self.subTest(module=name):
                text = (ui_server._STATIC / "css" / f"{name}.css").read_text(encoding="utf-8")
                code = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
                self.assertEqual(code.count("{"), code.count("}"), "unbalanced braces")
                self.assertNotRegex(code, r"@import\b", "link modules from the page instead")

    def test_keyframes_live_only_in_base(self):
        for name in ui_server.STUDIO_CSS_MODULES:
            if name == "base":
                continue
            with self.subTest(module=name):
                text = (ui_server._STATIC / "css" / f"{name}.css").read_text(encoding="utf-8")
                self.assertNotIn("@keyframes", text)


class PageLinkTests(unittest.TestCase):
    def test_no_page_links_the_old_stylesheet(self):
        for page, path in PAGES.items():
            with self.subTest(page=page):
                self.assertNotIn("/static/styles.css", path.read_text(encoding="utf-8"))

    def test_every_page_links_the_core_modules(self):
        for page in PAGES:
            with self.subTest(page=page):
                linked = modules_linked_by(page)
                for name in CORE:
                    self.assertIn(name, linked)

    def test_every_page_keeps_the_cascade_order(self):
        order = {name: i for i, name in enumerate(ui_server.STUDIO_CSS_MODULES)}
        for page in PAGES:
            with self.subTest(page=page):
                linked = modules_linked_by(page)
                self.assertTrue(set(linked) <= set(order), f"unknown module in {linked}")
                self.assertEqual(linked, sorted(linked, key=order.__getitem__))
                self.assertEqual(len(linked), len(set(linked)), "a module is linked twice")
                self.assertEqual(linked[-1], "theme", "theme.css must load last")

    def test_feature_modules_go_where_their_markup_is(self):
        self.assertIn("history", modules_linked_by("studio"))
        self.assertIn("graph", modules_linked_by("graph"))
        self.assertIn("company", modules_linked_by("company"))
        self.assertIn("chat", modules_linked_by("answer"))
        # and stay off the pages that never render them
        self.assertNotIn("history", modules_linked_by("graph"))
        self.assertNotIn("chat", modules_linked_by("graph"))
        self.assertNotIn("graph", modules_linked_by("company"))

    def test_every_module_is_used_by_some_page(self):
        used = {name for page in PAGES for name in modules_linked_by(page)}
        self.assertEqual(used, set(ui_server.STUDIO_CSS_MODULES))


class ServedOverHttpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        handler = type("H", (ui_server._NextHandler,), {"kg": _StubGraph()})
        cls.server = ui_server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        cls.server.daemon_threads = True
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def _get(self, target: str) -> tuple[int, str, bytes]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)
        try:
            conn.putrequest("GET", target, skip_host=False, skip_accept_encoding=True)
            conn.endheaders()
            resp = conn.getresponse()
            return resp.status, resp.getheader("Content-Type", ""), resp.read()
        finally:
            conn.close()

    def test_every_linked_module_is_served_as_css(self):
        for name in ui_server.STUDIO_CSS_MODULES:
            with self.subTest(module=name):
                status, ctype, body = self._get(f"/static/css/{name}.css")
                self.assertEqual(status, 200)
                self.assertTrue(ctype.startswith("text/css"))
                self.assertTrue(body)

    def test_the_css_directory_is_contained(self):
        for target in ("/static/css/../server.py", "/static/css/../../server.py", "/static/css/", "/static/css/README.md"):
            with self.subTest(target=target):
                status, _, _ = self._get(target)
                self.assertEqual(status, 404)


if __name__ == "__main__":
    unittest.main()


class TestStudioScriptsAreServed(unittest.TestCase):
    """A studio module that imports a script the server will not serve takes
    the whole module graph down: the page loads and nothing on it works."""

    def test_every_relative_import_is_in_the_asset_allow_list(self):
        studio = UI / "studio"
        imported = set()
        for js in studio.glob("*.js"):
            imported.update(re.findall(r'from\s+"\./([\w-]+\.js)"', js.read_text(encoding="utf-8")))
        self.assertTrue(imported)
        missing = sorted(name for name in imported if name not in ui_server._ASSETS)
        self.assertEqual(missing, [], f"served by no route: {missing}")
