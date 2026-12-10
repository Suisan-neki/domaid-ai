import pytest

from domaid_ai.cli import main
from domaid_ai.config import PROXY_PLACEHOLDER, ConfigError, ModelConfig, reject_old_names


def test_old_environment_names_stop_with_the_new_names():
    env = {"MUGIURUSHI_AI_MODEL": "m", "MUGIURUSHI_AI_TOKEN": "t"}
    with pytest.raises(ConfigError) as error:
        reject_old_names(env)
    message = str(error.value)
    assert "MUGIURUSHI_AI_MODEL は DOMAID_AI_MODEL" in message
    assert "MUGIURUSHI_AI_TOKEN は DOMAID_AI_TOKEN" in message


def test_new_environment_names_are_read():
    env = {"DOMAID_AI_MODEL": "m", "DOMAID_AI_AUTH": "proxy"}
    reject_old_names(env)
    config = ModelConfig.from_env(env)
    assert config is not None and config.model == "m"


def test_the_command_stops_before_doing_anything_when_an_old_name_is_set(monkeypatch, capsys):
    monkeypatch.setenv("MUGIURUSHI_AI_DIR", "/somewhere")
    assert main(["sources"]) == 2
    assert "DOMAID_AI_DIR" in capsys.readouterr().err


def test_without_a_provider_the_openai_settings_work_as_before():
    config = ModelConfig.from_env({"DOMAID_AI_MODEL": "m", "OPENAI_API_KEY": "k"})
    assert config == ModelConfig(model="m", base_url="https://api.openai.com/v1", api_key="k")
    assert ModelConfig.from_env({}) is None, "OpenAI のモデル名は推測で補わない"


def test_anthropic_defaults_to_the_current_opus_at_high_effort():
    config = ModelConfig.from_env({"DOMAID_AI_PROVIDER": "anthropic", "ANTHROPIC_API_KEY": "k"})
    assert config is not None
    assert (config.provider, config.model, config.effort) == ("anthropic", "claude-opus-5-5", "high")
    assert config.base_url == "https://api.anthropic.com" and config.api_key == "k"


def test_anthropic_model_and_effort_can_be_changed():
    config = ModelConfig.from_env(
        {
            "DOMAID_AI_PROVIDER": "Anthropic",
            "DOMAID_AI_MODEL": "claude-sonnet-5-5",
            "DOMAID_AI_EFFORT": "medium",
            "DOMAID_AI_AUTH": "proxy",
        }
    )
    assert config is not None
    assert (config.model, config.effort, config.api_key) == ("claude-sonnet-5-5", "medium", PROXY_PLACEHOLDER)


def test_anthropic_needs_its_own_key():
    with pytest.raises(ConfigError) as error:
        ModelConfig.from_env({"DOMAID_AI_PROVIDER": "anthropic", "OPENAI_API_KEY": "k"})
    assert "ANTHROPIC_API_KEY" in str(error.value)


@pytest.mark.parametrize(
    ("env", "said"),
    [
        ({"DOMAID_AI_MODEL": "claude-opus-5-5", "OPENAI_API_KEY": "k"}, "DOMAID_AI_PROVIDER=anthropic"),
        ({"DOMAID_AI_PROVIDER": "gemini"}, "DOMAID_AI_PROVIDER"),
        (
            {"DOMAID_AI_PROVIDER": "anthropic", "DOMAID_AI_EFFORT": "huge", "ANTHROPIC_API_KEY": "k"},
            "DOMAID_AI_EFFORT",
        ),
        ({"DOMAID_AI_MODEL": "m", "DOMAID_AI_EFFORT": "high", "OPENAI_API_KEY": "k"}, "DOMAID_AI_EFFORT"),
    ],
)
def test_settings_that_cannot_work_stop_at_start(env, said):
    with pytest.raises(ConfigError) as error:
        ModelConfig.from_env(env)
    assert said in str(error.value)
