"""モデルの呼び出し。JSONスキーマで形を固定した応答だけを受け取る。

試験では FakeModel を使い、実際のAPIを呼ぶ試験は分ける。
送ってよいのは、公開文書の断片と、架空のデータ・開発者が書いた説明だけ。実在の人の個人情報・生のログ・認証情報は
送らない（docs/design.md「送るデータ」）。
"""

from __future__ import annotations

import json
from typing import Any, Protocol

from .config import ModelConfig


class ModelError(RuntimeError):
    pass


# モデルに渡す入力の一部。文字列と、そこでキャッシュの区切りを置くか。
Segment = tuple[str, bool]


class Model(Protocol):
    name: str

    def complete(
        self,
        *,
        instructions: str,
        payload: dict[str, Any],
        schema: dict[str, Any],
        name: str,
        segments: list[Segment] | None = None,
    ) -> tuple[dict, dict[str, Any]]:
        """instructions を指示、payload を資料として渡し、schema に合うJSONと、呼び出しの記録を返す。

        segments を渡したときは、payload の代わりに、その部分を順にメッセージとして渡し、区切りの印のある部分の
        終わりにキャッシュの区切りを置く。往復のたびに後ろへ足していく入力で、前の回の入力をキャッシュから読むため。
        記録には、指定したモデル名と、APIが返したモデル名・応答のID・使ったトークン数を入れる。
        """
        ...


class OpenAIModel:
    def __init__(self, config: ModelConfig):
        from openai import OpenAI

        self.name = config.model
        self._client = OpenAI(api_key=config.api_key, base_url=config.base_url, timeout=180, max_retries=1)

    def complete(
        self,
        *,
        instructions: str,
        payload: dict[str, Any],
        schema: dict[str, Any],
        name: str,
        segments: list[Segment] | None = None,
    ) -> tuple[dict, dict[str, Any]]:
        if segments is None:
            prompt: dict[str, Any] = {
                "instructions": instructions,
                "input": json.dumps(payload, ensure_ascii=False),
            }
        else:
            prompt = {
                "input": _cached_input(instructions, segments),
                "prompt_cache_options": {"mode": "explicit"},
            }
        try:
            # 応答を少しずつ受け取る。一括で待つ要求は、途中の経路によっては応答が30秒を超えると打ち切られ、
            # HTTP 502 になる（2026-11-06、この開発環境のプロキシ経由で確認）。受け取る内容は一括の場合と同じ。
            with self._client.responses.stream(
                model=self.name,
                **prompt,
                text={"format": {"type": "json_schema", "name": name, "schema": schema, "strict": True}},
                # Responses の応答を OpenAI 側に保存させない（後から応答IDで取り出せる保存の設定）。
                # これは不正利用の監視のためのログなど、ほかの保存を止めるものではない
                # （https://developers.openai.com/api/docs/guides/your-data）。送る内容は架空のデータに限る。
                store=False,
            ) as stream:
                response = stream.get_final_response()
        except Exception as error:  # SDKの例外の種類を利用者へそのまま見せない
            raise ModelError(f"モデルの呼び出しに失敗しました: {type(error).__name__}") from error
        try:
            data = json.loads(response.output_text)
        except (json.JSONDecodeError, TypeError) as error:
            raise ModelError(
                f"モデルの応答がJSONではありません（{_why_not_json(response, error)}）"
            ) from error
        usage = getattr(response, "usage", None)
        return data, {
            "requested_model": self.name,
            "response_model": getattr(response, "model", None),
            "response_id": getattr(response, "id", None),
            "input_tokens": getattr(usage, "input_tokens", None),
            "output_tokens": getattr(usage, "output_tokens", None),
            # 入力のうち、キャッシュから読んだ分。単価が違うので、費用を出すために分けて返す。
            "cached_input_tokens": getattr(
                getattr(usage, "input_tokens_details", None), "cached_tokens", None
            ),
            # キャッシュへ書き込んだ入力。単価が入力の1.25倍（30分の場合）なので、費用を出すために分けて返す。
            "cache_write_tokens": getattr(
                getattr(usage, "input_tokens_details", None), "cache_write_tokens", None
            ),
        }


def _cached_input(instructions: str, segments: list[Segment]) -> list[dict[str, Any]]:
    """明示的なキャッシュの区切りを置いた入力。指示は開発者メッセージに置く（上位の instructions には区切りを置けない）。

    区切りの終わりまでの入力が、前の要求と同じなら、その部分をキャッシュから読む
    （https://developers.openai.com/api/docs/guides/prompt-caching）。
    """
    messages: list[dict[str, Any]] = [
        {"role": "developer", "content": [{"type": "input_text", "text": instructions}]}
    ]
    for text, breakpoint in segments:
        part: dict[str, Any] = {"type": "input_text", "text": text}
        if breakpoint:
            part["prompt_cache_breakpoint"] = {"mode": "explicit"}
        messages.append({"role": "user", "content": [part]})
    return messages


def _why_not_json(response: Any, error: Exception | None = None) -> str:
    """JSONとして読めなかった応答の手がかり。本文は含めず、状態・途中で終わった理由・断り・長さ・トークン数だけを返す。"""
    details = getattr(response, "incomplete_details", None)
    refused = any(
        getattr(part, "type", None) == "refusal"
        for item in getattr(response, "output", None) or []
        for part in getattr(item, "content", None) or []
    )
    usage = getattr(response, "usage", None)
    text = getattr(response, "output_text", None)
    items = getattr(response, "output", None) or []
    kinds = [getattr(item, "type", None) for item in items]
    texts = sum(
        1
        for item in items
        for part in getattr(item, "content", None) or []
        if getattr(part, "type", None) == "output_text"
    )
    where = (
        f"{error.msg}（{error.pos}文字目）"
        if isinstance(error, json.JSONDecodeError)
        else type(error).__name__
    )
    return (
        f"出力の項目 {kinds}、本文の部分 {texts}個、読み取りの失敗 {where}、"
        f"状態 {getattr(response, 'status', None)}、"
        f"途中で終わった理由 {getattr(details, 'reason', None)}、"
        f"断り {'あり' if refused else 'なし'}、"
        f"本文 {len(text) if isinstance(text, str) else None}文字、"
        f"入力 {getattr(usage, 'input_tokens', None)}・出力 {getattr(usage, 'output_tokens', None)}トークン"
    )


class FakeModel:
    """試験用。あらかじめ与えた応答を順に返し、受け取った指示と資料を記録する。"""

    def __init__(self, *responses: dict, name: str = "fake"):
        self.name = name
        self._responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    def complete(
        self,
        *,
        instructions: str,
        payload: dict[str, Any],
        schema: dict[str, Any],
        name: str,
        segments: list[Segment] | None = None,
    ) -> tuple[dict, dict[str, Any]]:
        self.calls.append(
            {
                "instructions": instructions,
                "payload": payload,
                "schema": schema,
                "name": name,
                "segments": segments,
            }
        )
        if not self._responses:
            raise ModelError("試験用の応答がありません")
        meta = {
            "requested_model": self.name,
            "response_model": self.name,
            "response_id": f"fake-{len(self.calls)}",
        }
        return self._responses.pop(0), meta


def strict_object(properties: dict[str, Any]) -> dict[str, Any]:
    """OpenAIの strict なJSONスキーマ用。すべて必須・追加の項目なし。"""
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }
