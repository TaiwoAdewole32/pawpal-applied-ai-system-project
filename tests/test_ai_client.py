"""Tests for the Gemini client configuration and the shared AI base helpers."""

import os
import unittest
from unittest.mock import patch

from pawpal.ai.base import (
    AIConfigError,
    FakeAIClient,
    _redact_secret,
)
from pawpal.ai.gemini import DEFAULT_MODEL_NAME, GeminiAIClient


class TestFakeAIClient(unittest.TestCase):
    def test_returns_canned_response(self):
        response = {"status": "ok"}
        client = FakeAIClient(response)

        result = client.generate_json("system prompt", {"task_id": "t-1"})

        self.assertEqual(result, response)

    def test_records_calls(self):
        client = FakeAIClient({"status": "ok"})

        client.generate_json("system prompt", {"task_id": "t-1"})

        self.assertEqual(client.calls, [("system prompt", {"task_id": "t-1"})])


class TestGeminiAIClientConfig(unittest.TestCase):
    def test_missing_api_key_raises_ai_config_error(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(AIConfigError):
                GeminiAIClient()

    def test_explicit_api_key_constructs_without_error(self):
        with patch.dict(os.environ, {}, clear=True):
            with patch("google.genai.Client") as mock_client:
                client = GeminiAIClient(api_key="fake-key-123")

        self.assertEqual(client.model_name, DEFAULT_MODEL_NAME)
        mock_client.assert_called_once_with(api_key="fake-key-123")

    def test_env_api_key_constructs_without_error(self):
        with patch.dict(os.environ, {"GEMINI_API_KEY": "fake-key-456"}, clear=True):
            with patch("google.genai.Client"):
                GeminiAIClient()  # must not raise


class TestSecretRedaction(unittest.TestCase):
    def test_redacts_secret_from_message(self):
        message = "request failed, header Authorization: Bearer fake-key-123"

        redacted = _redact_secret(message, "fake-key-123")

        self.assertNotIn("fake-key-123", redacted)
        self.assertIn("[REDACTED]", redacted)

    def test_generate_json_error_does_not_leak_key(self):
        with patch.dict(os.environ, {}, clear=True):
            with patch("google.genai.Client") as mock_client_cls:
                mock_client = mock_client_cls.return_value
                mock_client.models.generate_content.side_effect = RuntimeError(
                    "auth header leaked: fake-key-789"
                )
                client = GeminiAIClient(api_key="fake-key-789")

                with self.assertRaises(AIConfigError) as ctx:
                    client.generate_json("system prompt", {"task_id": "t-1"})

        self.assertNotIn("fake-key-789", str(ctx.exception))


class TestImportSafety(unittest.TestCase):
    def test_import_does_not_require_api_key_or_provider_sdk_setup(self):
        """Importing any AI module must not need keys: SDKs load lazily in __init__.

        Runs in a fresh interpreter with provider keys removed, so the check
        cannot be satisfied by modules other tests already imported.
        """
        import subprocess
        import sys

        env = {k: v for k, v in os.environ.items()
               if k not in {"GEMINI_API_KEY", "ANTHROPIC_API_KEY", "PAWPAL_AI_PROVIDER"}}
        code = (
            "import pawpal.ai.base, pawpal.ai.gemini, pawpal.ai.anthropic_client, "
            "pawpal.ai.factory, pawpal.sentinel"
        )
        result = subprocess.run(
            [sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=60
        )
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
