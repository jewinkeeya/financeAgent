from __future__ import annotations

from keeya_api.application.agent_config import load_agent_provider_config


def test_agent_provider_config_reads_existing_variable_names() -> None:
    config = load_agent_provider_config(
        {
            "KEEYA_AGENT_PROVIDER": "anthropic_messages",
            "KEEYA_AGENT_MODEL": "claude-sonnet-4-5",
            "KEEYA_AGENT_MODEL_FAMILY": "claude",
            "KEEYA_AGENT_API_KEY": "main-agent-token",
            "KEEYA_AGENT_BASE_URL": "https://api.anthropic.com",
        }
    )

    assert config.provider_name == "anthropic_messages"
    assert config.model == "claude-sonnet-4-5"
    assert config.model_family == "claude"
    assert config.api_key == "main-agent-token"
    assert config.base_url == "https://api.anthropic.com"
    assert config.provider_available is True


def test_agent_provider_config_treats_blank_api_key_as_unavailable() -> None:
    config = load_agent_provider_config(
        {
            "KEEYA_AGENT_PROVIDER": "anthropic_messages",
            "KEEYA_AGENT_MODEL": "claude-sonnet-4-5",
            "KEEYA_AGENT_MODEL_FAMILY": "claude",
            "KEEYA_AGENT_API_KEY": "   ",
            "KEEYA_AGENT_BASE_URL": "https://api.anthropic.com",
        }
    )

    assert config.api_key is None
    assert config.provider_available is False


def test_agent_provider_config_treats_placeholder_api_key_as_unavailable() -> None:
    config = load_agent_provider_config(
        {
            "KEEYA_AGENT_PROVIDER": "anthropic_messages",
            "KEEYA_AGENT_MODEL": "claude-sonnet-4-5",
            "KEEYA_AGENT_MODEL_FAMILY": "claude",
            "KEEYA_AGENT_API_KEY": "真实 Claude / Anthropic API Key",
            "KEEYA_AGENT_BASE_URL": "https://api.anthropic.com",
        }
    )

    assert config.api_key is None
    assert config.provider_available is False


def test_agent_provider_config_does_not_fallback_to_anthropic_api_key() -> None:
    config = load_agent_provider_config(
        {
            "KEEYA_AGENT_PROVIDER": "anthropic_messages",
            "KEEYA_AGENT_MODEL": "claude-sonnet-4-5",
            "KEEYA_AGENT_MODEL_FAMILY": "claude",
            "ANTHROPIC_API_KEY": "personal-claude-code-token",
            "KEEYA_AGENT_BASE_URL": "https://api.anthropic.com",
        }
    )

    assert config.api_key is None
    assert config.provider_available is False


def test_agent_provider_config_does_not_read_legacy_copilot_chat_identity() -> None:
    config = load_agent_provider_config(
        {
            "KEEYA_COPILOT_CHAT_PROVIDER": "anthropic_messages",
            "KEEYA_COPILOT_CHAT_MODEL": "claude-old",
            "KEEYA_COPILOT_CHAT_API_KEY": "old-copilot-key",
            "KEEYA_COPILOT_CHAT_BASE_URL": "https://api.old-copilot.test",
        }
    )

    assert config.provider_name == "anthropic_messages"
    assert config.model != "claude-old"
    assert config.api_key is None
    assert config.base_url != "https://api.old-copilot.test"
    assert config.provider_available is False
