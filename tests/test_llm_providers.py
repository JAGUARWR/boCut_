"""Тесты провайдеров ИИ (qwen/gemini/custom), маскировки ключей и стратегий загрузки Whisper.

Запуск из корня проекта:
    .venv\\Scripts\\python.exe -m pytest tests/test_llm_providers.py -v
"""
from __future__ import annotations

import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import ai, transcriber  # noqa: E402
from studio.server import config_bridge  # noqa: E402

_LLM_ENV_KEYS = (
    "LLM_PROVIDER", "LLM_API_KEY", "LLM_BASE_URL", "LLM_MODEL",
    "GEMINI_API_KEY", "GEMINI_MODEL",
    "DASHSCOPE_API_KEY", "DASHSCOPE_BASE_URL", "DASHSCOPE_MODEL",
    "BAILIAN_TOKEN_PLAN_API_KEY",
)


class TestLlmProviders(unittest.TestCase):
    def setUp(self):
        self._orig_config_path = ai.CONFIG_PATH
        self._tmp = tempfile.TemporaryDirectory()
        ai.CONFIG_PATH = Path(self._tmp.name) / "cfg.json"
        self._env_backup = {k: os.environ.pop(k, None) for k in _LLM_ENV_KEYS}

    def tearDown(self):
        ai.CONFIG_PATH = self._orig_config_path
        for k, v in self._env_backup.items():
            if v is not None:
                os.environ[k] = v
            else:
                os.environ.pop(k, None)
        self._tmp.cleanup()

    def test_gemini_provider_endpoint_and_default_model(self):
        os.environ["LLM_PROVIDER"] = "gemini"
        os.environ["GEMINI_API_KEY"] = "AIza-test-key"
        cfg = ai.load_config()
        self.assertEqual(cfg["provider"], "gemini")
        self.assertEqual(cfg["base_url"], ai.GEMINI_BASE_URL)
        self.assertEqual(cfg["model"], ai.DEFAULT_GEMINI_MODEL)
        self.assertEqual(cfg["api_key"], "AIza-test-key")

    def test_custom_provider_arbitrary_model_and_url_stripped(self):
        os.environ["LLM_PROVIDER"] = "custom"
        os.environ["LLM_API_KEY"] = "sk-gateway"
        os.environ["LLM_BASE_URL"] = "https://gw.example/v1/chat/completions"
        os.environ["LLM_MODEL"] = "deepseek/deepseek-chat-v3"
        cfg = ai.load_config()
        self.assertEqual(cfg["provider"], "custom")
        self.assertEqual(cfg["base_url"], "https://gw.example/v1")
        self.assertEqual(cfg["model"], "deepseek/deepseek-chat-v3")
        self.assertEqual(cfg["api_key"], "sk-gateway")

    def test_qwen_backward_compat_dashscope_key(self):
        os.environ["DASHSCOPE_API_KEY"] = "sk-dash-test"
        cfg = ai.load_config()
        self.assertEqual(cfg["provider"], "qwen")
        self.assertEqual(cfg["api_key"], "sk-dash-test")
        self.assertEqual(cfg["base_url"], ai.DEFAULT_DASHSCOPE_URL)

    def test_apply_test_overrides_switches_provider(self):
        cfg = ai.apply_test_overrides(
            {"provider": "qwen", "api_key": "k", "base_url": ai.DEFAULT_DASHSCOPE_URL, "model": "m"},
            {"provider": "gemini", "api_key": "AIza-x"},
        )
        self.assertEqual(cfg["provider"], "gemini")
        self.assertEqual(cfg["base_url"], ai.GEMINI_BASE_URL)
        self.assertEqual(cfg["model"], "m")

    def test_test_connection_without_key(self):
        res = ai.test_connection({"provider": "qwen", "api_key": "", "base_url": "x", "model": "m"})
        self.assertFalse(res["ok"])
        self.assertIn("ключ", res["error"].lower())

    def test_test_connection_with_mocked_client(self):
        fake_resp = types.SimpleNamespace(
            choices=[types.SimpleNamespace(message=types.SimpleNamespace(content="pong"))]
        )
        fake_client = types.SimpleNamespace(
            chat=types.SimpleNamespace(
                completions=types.SimpleNamespace(create=lambda **kw: fake_resp)
            )
        )
        with mock.patch.object(ai, "_make_openai_client", return_value=fake_client):
            res = ai.test_connection({"provider": "custom", "api_key": "k", "base_url": "https://gw/v1", "model": "any-model"})
        self.assertTrue(res["ok"])
        self.assertEqual(res["model"], "any-model")
        self.assertEqual(res["reply"], "pong")


class TestLlmKeyMasking(unittest.TestCase):
    def test_gemini_and_llm_keys_masked_in_settings(self):
        with tempfile.TemporaryDirectory() as tmp:
            env_path = Path(tmp) / ".env"
            env_path.write_text(
                "GEMINI_API_KEY=AIza-super-secret-123456\n"
                "LLM_API_KEY=sk-gateway-secret-987654\n",
                encoding="utf-8",
            )
            with mock.patch.dict(os.environ, {
                "GEMINI_API_KEY": "AIza-super-secret-123456",
                "LLM_API_KEY": "sk-gateway-secret-987654",
            }):
                masked = config_bridge.get_masked_settings(env_path)
            self.assertTrue(masked["GEMINI_API_KEY_SET"])
            self.assertTrue(masked["LLM_API_KEY_SET"])
            self.assertNotIn("super-secret", masked["GEMINI_API_KEY"])
            self.assertNotIn("gateway-secret", masked["LLM_API_KEY"])
            self.assertIn("••••", masked["GEMINI_API_KEY"])
            self.assertIn("••••", masked["LLM_API_KEY"])


class TestWhisperStrategies(unittest.TestCase):
    def test_strategy_order_with_proxy(self):
        strategies = transcriber._whisper_download_strategies("http://127.0.0.1:7890")
        self.assertEqual(
            [(ep, px) for _, ep, px in strategies],
            [
                (transcriber.HF_PRIMARY_ENDPOINT, "http://127.0.0.1:7890"),
                (transcriber.HF_PRIMARY_ENDPOINT, None),
                (transcriber.HF_MIRROR_ENDPOINT, None),
                (transcriber.HF_MIRROR_ENDPOINT, "http://127.0.0.1:7890"),
            ],
        )

    def test_strategy_order_without_proxy(self):
        strategies = transcriber._whisper_download_strategies(None)
        self.assertEqual(
            [ep for _, ep, _ in strategies],
            [transcriber.HF_PRIMARY_ENDPOINT, transcriber.HF_MIRROR_ENDPOINT],
        )

    def test_loader_tries_proxy_then_direct_then_mirror(self):
        from core import paths

        with tempfile.TemporaryDirectory() as tmp:
            cache_dir = Path(tmp) / "models_cache"
            snap = cache_dir / "models--Systran--faster-whisper-small" / "snapshots" / "rev_ok"
            attempts: list[tuple[str | None, str | None]] = []

            def fake_download(repo_id, **kw):
                ep = kw.get("endpoint")
                proxy = os.environ.get("HTTPS_PROXY")
                attempts.append((ep, proxy))
                if ep == transcriber.HF_MIRROR_ENDPOINT and proxy is None:
                    snap.mkdir(parents=True, exist_ok=True)
                    (snap / "config.json").write_text("{}", encoding="utf-8")
                    (snap / "tokenizer.json").write_text("{}", encoding="utf-8")
                    (snap / "model.bin").write_bytes(b"\0" * (transcriber._MIN_MODEL_BIN_BYTES + 1))
                    return str(snap)
                raise TimeoutError("SSL handshake timed out")

            fake_const = types.SimpleNamespace(
                ENDPOINT="https://huggingface.co", HF_HUB_DOWNLOAD_TIMEOUT=10, HF_HUB_ETAG_TIMEOUT=10
            )
            fake_hf = types.SimpleNamespace(snapshot_download=fake_download, constants=fake_const)

            with (
                mock.patch.object(paths, "MODELS_CACHE_DIR", cache_dir),
                mock.patch.object(transcriber.network, "resolve_active_proxy", return_value="http://127.0.0.1:7890"),
                mock.patch.dict(os.environ, {}, clear=False),
                mock.patch.dict(sys.modules, {"huggingface_hub": fake_hf, "huggingface_hub.constants": fake_const}),
            ):
                os.environ.pop("HF_ENDPOINT", None)
                mdl = transcriber._load_whisper_model(lambda p, **kw: "OK", "small", "cpu", "int8", 4, lambda _m: None)
                os.environ.pop("HF_ENDPOINT", None)

            self.assertEqual(mdl, "OK")
            self.assertEqual(attempts[0], (transcriber.HF_PRIMARY_ENDPOINT, "http://127.0.0.1:7890"))
            self.assertEqual(attempts[1], (transcriber.HF_PRIMARY_ENDPOINT, None))
            self.assertEqual(attempts[2], (transcriber.HF_MIRROR_ENDPOINT, None))

    def test_incomplete_cache_rejected_by_integrity(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            (d / "config.json").write_text("{}", encoding="utf-8")
            (d / "tokenizer.json").write_text("{}", encoding="utf-8")
            (d / "model.bin").write_bytes(b"small")
            self.assertFalse(transcriber._is_valid_model_dir(d))


if __name__ == "__main__":
    unittest.main(verbosity=2)
