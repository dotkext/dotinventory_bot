import unittest

from dotinventory.trilium import TriliumClient, TriliumConfig
from dotinventory.trilium.client import TriliumError


class FakeResponse:
    def __init__(self, status_code=200, payload=None, content=b"", text=""):
        self.status_code = status_code
        self._payload = payload
        self.content = content
        self.text = text or (content.decode("utf-8") if content else "")

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


class FakeSession:
    def __init__(self, routes=None):
        self.headers = {}
        self.calls = []
        self.routes = routes or {}

    def request(self, method, url, **kwargs):
        path = url.split("/etapi", 1)[1]
        self.calls.append({"method": method, "path": path, "kwargs": kwargs})
        handler = self.routes.get((method, path))
        if handler is None:
            return FakeResponse(404, {"message": "not found"})
        return handler(kwargs) if callable(handler) else handler


def _config(**overrides) -> TriliumConfig:
    values = {"url": "http://trilium:8080", "token": "secret-token"}
    values.update(overrides)
    return TriliumConfig(**values)


class ClientTests(unittest.TestCase):
    def test_sends_the_token_in_the_authorization_header(self):
        session = FakeSession({("GET", "/app-info"): FakeResponse(payload={"appVersion": "0.9"})})
        client = TriliumClient(_config(), session=session)
        self.assertEqual(client.app_info(), {"appVersion": "0.9"})
        self.assertEqual(session.headers["Authorization"], "secret-token")

    def test_search_scopes_to_ancestor(self):
        session = FakeSession(
            {("GET", "/notes"): FakeResponse(payload={"results": [{"noteId": "abc"}]})}
        )
        client = TriliumClient(_config(), session=session)
        results = client.search("Workshop", ancestor_note_id="root", limit=5)
        self.assertEqual(results, [{"noteId": "abc"}])
        params = session.calls[0]["kwargs"]["params"]
        self.assertEqual(params["ancestorNoteId"], "root")
        self.assertEqual(params["ancestorDepth"], "eq1")
        self.assertEqual(params["search"], "Workshop")
        self.assertEqual(params["limit"], 5)

    def test_create_note_posts_the_tree_position(self):
        session = FakeSession(
            {("POST", "/create-note"): FakeResponse(201, {"note": {"noteId": "newid"}})}
        )
        client = TriliumClient(_config(), session=session)
        note = client.create_note("parent", "Drill", content="<p>x</p>")
        self.assertEqual(note["noteId"], "newid")
        body = session.calls[0]["kwargs"]["json"]
        self.assertEqual(body["parentNoteId"], "parent")
        self.assertEqual(body["title"], "Drill")
        self.assertEqual(body["type"], "text")

    def test_binary_attachment_uses_the_content_endpoint(self):
        session = FakeSession(
            {
                ("POST", "/attachments"): FakeResponse(201, {"attachmentId": "att1"}),
                ("PUT", "/attachments/att1/content"): FakeResponse(204),
            }
        )
        client = TriliumClient(_config(), session=session)
        attachment = client.create_attachment("note1", "photo.png", "image/png", role="image")
        client.upload_attachment(attachment["attachmentId"], b"\x89PNG binary")

        create = session.calls[0]["kwargs"]["json"]
        self.assertEqual(create["ownerId"], "note1")
        self.assertEqual(create["role"], "image")
        self.assertNotIn("content", create)

        upload = session.calls[1]
        self.assertEqual(upload["method"], "PUT")
        self.assertEqual(upload["path"], "/attachments/att1/content")
        self.assertEqual(upload["kwargs"]["data"], b"\x89PNG binary")
        self.assertEqual(upload["kwargs"]["headers"]["Content-Type"], "application/octet-stream")

    def test_note_content_is_sent_as_plain_text(self):
        session = FakeSession({("PUT", "/notes/n1/content"): FakeResponse(204)})
        client = TriliumClient(_config(), session=session)
        client.set_note_content("n1", "<p>hi</p>")

        call = session.calls[0]
        self.assertEqual(call["kwargs"]["headers"]["Content-Type"], "text/plain")
        self.assertEqual(call["kwargs"]["data"], b"<p>hi</p>")

    def test_401_names_the_token(self):
        session = FakeSession({("GET", "/app-info"): FakeResponse(401, {"message": "wrong"})})
        client = TriliumClient(_config(), session=session)
        with self.assertRaises(TriliumError) as caught:
            client.app_info()
        self.assertIn("TRILIUM_TOKEN", str(caught.exception))

    def test_unreachable_host_is_user_safe(self):
        class Broken(FakeSession):
            def request(self, *args, **kwargs):
                import requests

                raise requests.ConnectionError("connection refused")

        client = TriliumClient(_config(), session=Broken())
        with self.assertRaises(TriliumError) as caught:
            client.app_info()
        self.assertIn("Could not reach Trilium", str(caught.exception))


class ConfigTests(unittest.TestCase):
    def test_reads_environment(self):
        config = TriliumConfig.from_env(
            {
                "TRILIUM_URL": "http://notes:8080/",
                "TRILIUM_TOKEN": "tok",
                "TRILIUM_INVENTORY_PATH": "A/B/C",
            }
        )
        self.assertTrue(config.configured)
        self.assertEqual(config.base_url, "http://notes:8080")
        self.assertEqual(config.path_segments, ("A", "B", "C"))

    def test_bare_host_is_normalized(self):
        config = TriliumConfig(url="trilium-trilium-1/", token=" tok\n")
        self.assertEqual(config.base_url, "http://trilium-trilium-1")
        self.assertEqual(config.token, "tok")

    def test_note_url_uses_the_public_url(self):
        config = TriliumConfig(
            url="http://trilium:8080", token="t", public_url="notes.example.com/"
        )
        self.assertEqual(config.note_url("abc"), "http://notes.example.com/#root/abc")
        self.assertEqual(
            TriliumConfig(url="http://trilium:8080", token="t").note_url("abc"),
            "http://trilium:8080/#root/abc",
        )

    def test_not_configured_without_a_token(self):
        self.assertFalse(TriliumConfig.from_env({"TRILIUM_URL": "http://x"}).configured)


if __name__ == "__main__":
    unittest.main()