import pytest

from domaid_ai.cli import main
from domaid_ai.config import ConfigError, ModelConfig, reject_old_names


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
