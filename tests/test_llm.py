"""モデルの呼び出しの記録。費用を出せるよう、トークン数を入力・キャッシュ・出力に分けて返す。"""

from types import SimpleNamespace

import pytest

from mugiurushi_ai.llm import ModelError, OpenAIModel


class _Stream:
    def __init__(self, response):
        self._response = response

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def get_final_response(self):
        return self._response


def _model(usage, **response_fields):
    model = OpenAIModel.__new__(OpenAIModel)
    model.name = "synthetic-model"
    fields = {"output_text": '{"ok": true}', "model": "synthetic-model-1", "id": "resp_1", "usage": usage}
    response = SimpleNamespace(**(fields | response_fields))
    model._client = SimpleNamespace(responses=SimpleNamespace(stream=lambda **_: _Stream(response)))
    return model


def test_usage_separates_cached_input_tokens():
    usage = SimpleNamespace(
        input_tokens=1200, output_tokens=80, input_tokens_details=SimpleNamespace(cached_tokens=1000)
    )
    data, call = _model(usage).complete(instructions="指示", payload={}, schema={}, name="t")
    assert data == {"ok": True}
    assert call == {
        "requested_model": "synthetic-model",
        "response_model": "synthetic-model-1",
        "response_id": "resp_1",
        "input_tokens": 1200,
        "output_tokens": 80,
        "cached_input_tokens": 1000,
    }


def test_missing_usage_is_reported_as_unknown():
    _, call = _model(None).complete(instructions="指示", payload={}, schema={}, name="t")
    assert call["input_tokens"] is None and call["cached_input_tokens"] is None


def test_a_response_that_is_not_json_says_why_without_the_text():
    usage = SimpleNamespace(input_tokens=50000, output_tokens=12000, input_tokens_details=None)
    model = _model(
        usage,
        output_text='{"done": false, "requests": [{"kind": "rea',
        status="incomplete",
        incomplete_details=SimpleNamespace(reason="max_output_tokens"),
        output=[SimpleNamespace(content=[SimpleNamespace(type="output_text")])],
    )
    with pytest.raises(ModelError) as raised:
        model.complete(instructions="指示", payload={}, schema={}, name="t")
    message = str(raised.value)
    assert "状態 incomplete" in message and "max_output_tokens" in message
    assert "断り なし" in message and "入力 50000・出力 12000" in message
    assert "requests" not in message, "応答の本文を含めない"
