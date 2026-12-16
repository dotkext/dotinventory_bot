import base64
import json
import unittest

import requests

from dotinventory.ai import AiClient, AiConfig, AiError, ItemSuggestion


class FakeResponse:
    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self._payload = payload

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def post(self, url, **kwargs):
        self.calls.append({"url": url, "kwargs": kwargs})
        if not self.responses:
            raise AssertionError("unexpected request")
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def completion(payload: dict, *, raw: str | None = None) -> FakeResponse:
    content = raw if raw is not None else json.dumps(payload)
    return FakeResponse(200, {"choices": [{"message": {"content": content}}]})


def client_with(*responses, **config) -> tuple[AiClient, FakeSession]:
    values = {
        "base_url": "https://api.deepseek.com",
        "api_key": "sk-test",
        "model": "deepseek-chat",
    }
    values.update(config)
    session = FakeSession(responses)
    return AiClient(AiConfig(**values), session=session), session


class AiClientTests(unittest.TestCase):
    def test_sends_an_openai_compatible_request(self):
        client, session = client_with(
            completion(
                {
                    "title": "Cordless drill",
                    "brand": "Bosch",
                    "category": "Power tools",
                    "quantity": 2,
                    "is_restock_required": True,
                    "notes": "18 V",
                }
            )
        )

        photo = b"\xff\xd8jpeg-bytes"
        suggestion = client.suggest_item(photo, "image/jpeg")

        self.assertEqual(
            suggestion,
            ItemSuggestion(
                title="Cordless drill",
                brand="Bosch",
                category="Power tools",
                quantity=2,
                is_restock_required=True,
                notes="18 V",
            ),
        )
        call = session.calls[0]
        self.assertEqual(call["url"], "https://api.deepseek.com/chat/completions")
        self.assertEqual(call["kwargs"]["headers"]["Authorization"], "Bearer sk-test")
        body = call["kwargs"]["json"]
        self.assertEqual(body["model"], "deepseek-chat")
        self.assertEqual(body["response_format"], {"type": "json_object"})
        content = body["messages"][1]["content"]
        self.assertEqual(content[0]["type"], "text")
        self.assertEqual(content[1]["type"], "image_url")
        encoded = base64.b64encode(photo).decode("ascii")
        self.assertEqual(
            content[1]["image_url"]["url"], f"data:image/jpeg;base64,{encoded}"
        )

    def test_retries_without_json_mode_after_a_400(self):
        client, session = client_with(
            FakeResponse(400, {"error": {"message": "response_format is not supported"}}),
            completion({"title": "Drill"}),
        )

        suggestion = client.suggest_item(b"img")

        self.assertEqual(suggestion.title, "Drill")
        self.assertIn("response_format", session.calls[0]["kwargs"]["json"])
        self.assertNotIn("response_format", session.calls[1]["kwargs"]["json"])

    def test_loose_values_are_normalised(self):
        client, _ = client_with(
            completion({"title": " Drill ", "quantity": "3", "is_restock_required": "yes"})
        )

        suggestion = client.suggest_item(b"img")

        self.assertEqual(suggestion.title, "Drill")
        self.assertEqual(suggestion.quantity, 3)
        self.assertTrue(suggestion.is_restock_required)

    def test_missing_quantity_stays_unset(self):
        client, _ = client_with(completion({"title": "Drill"}))

        self.assertIsNone(client.suggest_item(b"img").quantity)

    def test_fenced_json_is_accepted(self):
        client, _ = client_with(completion({}, raw='```json\n{"title": "Drill"}\n```'))

        self.assertEqual(client.suggest_item(b"img").title, "Drill")

    def test_401_names_the_key(self):
        client, _ = client_with(FakeResponse(401, {"error": {"message": "bad key"}}))

        with self.assertRaises(AiError) as caught:
            client.suggest_item(b"img")
        self.assertIn("AI_API_KEY", str(caught.exception))

    def test_unreadable_answer(self):
        client, _ = client_with(completion({}, raw="sorry, I cannot help with that"))

        with self.assertRaises(AiError):
            client.suggest_item(b"img")

    def test_unreachable_service(self):
        client, _ = client_with(requests.ConnectionError("refused"))

        with self.assertRaises(AiError) as caught:
            client.suggest_item(b"img")
        self.assertIn("Could not reach the AI service", str(caught.exception))

    def test_empty_image_is_refused_locally(self):
        client, session = client_with()

        with self.assertRaises(AiError):
            client.suggest_item(b"")
        self.assertEqual(session.calls, [])


class AiConfigTests(unittest.TestCase):
    def test_reads_the_environment(self):
        config = AiConfig.from_env(
            {
                "AI_BASE_URL": "https://api.deepseek.com/",
                "AI_API_KEY": " sk-1 ",
                "AI_MODEL": "deepseek-chat",
            }
        )
        self.assertEqual(config.base_url, "https://api.deepseek.com")
        self.assertEqual(config.api_key, "sk-1")
        self.assertEqual(config.model, "deepseek-chat")
        self.assertTrue(config.configured)

    def test_disabled_without_a_key(self):
        config = AiConfig.from_env({})
        self.assertFalse(config.configured)
        self.assertEqual(config.base_url, "https://api.openai.com/v1")


if __name__ == "__main__":
    unittest.main()