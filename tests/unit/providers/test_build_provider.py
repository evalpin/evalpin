"""Tests for ``build_provider``."""

import pytest

from evalpin.config import Config, FakeProviderConfig, OpenAICompatibleProviderConfig
from evalpin.messages import Message, ProviderRequest
from evalpin.providers import build_provider
from evalpin.providers.fake import FakeProvider
from evalpin.providers.openai_compat import OpenAICompatibleProvider

_DEMO_RULES = [{"match": "2+2", "reply": "4"}, {"match": "capital", "reply": "Paris"}]


def _request(text: str) -> ProviderRequest:
    return ProviderRequest(
        model="fake-1", messages=(Message("user", text),), params={}, timeout_s=30.0
    )


def test_golden_documented_config() -> None:
    config = Config.model_validate(
        {
            "version": 1,
            "providers": {
                "demo": {
                    "type": "fake",
                    "rules": [{"match": "2+2", "reply": "4"}],
                    "default_reply": "unknown",
                }
            },
            "suites": [
                {
                    "name": "qa",
                    "provider": "demo",
                    "model": "fake-1",
                    "params": {"temperature": 0},
                    "prompt": "prompts/qa.yaml",
                    "cases": "cases/qa.jsonl",
                    "graders": [{"id": "exact-answer", "type": "exact"}],
                }
            ],
        }
    )
    suite = config.suites[0]
    provider = build_provider(config.providers["demo"], environ={})
    request = ProviderRequest(
        model=suite.model,
        messages=(Message("user", "Answer briefly. 2+2?"),),
        params=suite.params,
        timeout_s=config.live.timeout_s,
    )
    assert provider.complete(request).text == "4"


def test_default_reply_default() -> None:
    provider = build_provider(FakeProviderConfig.model_validate({"type": "fake"}), environ={})
    assert provider.complete(_request("anything")).text == "fake reply"


def test_rule_order_and_default_reply_are_kept() -> None:
    config = FakeProviderConfig.model_validate(
        {"type": "fake", "rules": _DEMO_RULES, "default_reply": "unknown"}
    )
    provider = build_provider(config, environ={})
    assert provider.complete(_request("capital and 2+2")).text == "4"
    assert provider.complete(_request("the capital")).text == "Paris"
    assert provider.complete(_request("nothing")).text == "unknown"


def test_fake_result_type() -> None:
    provider = build_provider(FakeProviderConfig.model_validate({"type": "fake"}), environ={})
    assert provider.type_name == "fake"
    assert isinstance(provider, FakeProvider)


def _openai_config(base_url: str = "https://api.openai.com/v1") -> OpenAICompatibleProviderConfig:
    return OpenAICompatibleProviderConfig.model_validate(
        {"type": "openai-compatible", "base_url": base_url, "api_key_env": "MY_KEY"}
    )


def test_openai_compatible_is_built() -> None:
    provider = build_provider(_openai_config(), environ={"MY_KEY": "sk-secret-value"})
    try:
        assert isinstance(provider, OpenAICompatibleProvider)
        assert provider.type_name == "openai-compatible"
        assert "sk-secret-value" not in repr(provider)
    finally:
        provider.close()


@pytest.mark.parametrize("environ", [{}, {"MY_KEY": ""}])
def test_openai_compatible_key_missing_or_empty(environ: dict[str, str]) -> None:
    with pytest.raises(ValueError, match="api_key_env") as info:
        build_provider(_openai_config(), environ=environ)
    assert "MY_KEY" not in str(info.value)


def test_openai_compatible_host_not_allowed() -> None:
    with pytest.raises(ValueError, match="EVALPIN_ALLOWED_HOSTS") as info:
        build_provider(_openai_config("https://llm.example.com/v1"), environ={"MY_KEY": "sk-x"})
    assert "sk-x" not in str(info.value)


def test_openai_compatible_host_allowed_by_environment() -> None:
    environ = {"MY_KEY": "sk-x", "EVALPIN_ALLOWED_HOSTS": "llm.example.com"}
    provider = build_provider(_openai_config("https://llm.example.com/v1"), environ=environ)
    provider.close()
