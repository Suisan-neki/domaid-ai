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
    model.sent = []

    def stream(**kwargs):
        model.sent.append(kwargs)
        return _Stream(response)

    model._client = SimpleNamespace(responses=SimpleNamespace(stream=stream))
    return model


def test_usage_separates_cached_input_tokens():
    usage = SimpleNamespace(
        input_tokens=1200,
        output_tokens=80,
        input_tokens_details=SimpleNamespace(cached_tokens=1000, cache_write_tokens=150),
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
        "cache_write_tokens": 150,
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
    assert "本文の部分 1個" in message and "読み取りの失敗 Unterminated string" in message
    assert "requests" not in message, "応答の本文を含めない"


def test_without_segments_the_payload_is_sent_as_before():
    model = _model(None)
    model.complete(instructions="指示", payload={"a": 1}, schema={}, name="t")
    sent = model.sent[0]
    assert sent["instructions"] == "指示" and sent["input"] == '{"a": 1}'
    assert "prompt_cache_options" not in sent


def test_segments_are_sent_as_messages_with_explicit_cache_breakpoints():
    model = _model(None)
    model.complete(
        instructions="指示", payload={}, schema={}, name="t", segments=[("前", True), ("後", False)]
    )
    sent = model.sent[0]
    # 上位の instructions には区切りを置けないので、指示は開発者メッセージに置く。
    assert "instructions" not in sent
    assert sent["prompt_cache_options"] == {"mode": "explicit"}
    assert sent["input"] == [
        {"role": "developer", "content": [{"type": "input_text", "text": "指示"}]},
        {
            "role": "user",
            "content": [
                {"type": "input_text", "text": "前", "prompt_cache_breakpoint": {"mode": "explicit"}}
            ],
        },
        {"role": "user", "content": [{"type": "input_text", "text": "後"}]},
    ]
