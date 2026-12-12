"""運営者が起動時に与える設定。HTTPからは変更しない。"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

# プロキシが認証ヘッダーを付ける環境で使う、秘密でない固定文字列。実際のキーではない。
PROXY_PLACEHOLDER = "proxy-injected-placeholder"


class ConfigError(ValueError):
    pass


OLD_PREFIX = "MUGIURUSHI_AI_"
NEW_PREFIX = "DOMAID_AI_"


def reject_old_names(env: dict[str, str] | None = None) -> None:
    """改名（2026-12、mugiurushi-ai から domaid-ai）の前の環境変数が残っていれば止める。

    旧名は読み替えない。黙って無視すると、モデルや共有トークンが未設定のまま起動してしまうため。
    """
    env = dict(os.environ) if env is None else env
    old = sorted(k for k in env if k.startswith(OLD_PREFIX))
    if old:
        renamed = "、".join(f"{k} は {NEW_PREFIX}{k[len(OLD_PREFIX) :]}" for k in old)
        raise ConfigError(f"環境変数の名前が変わりました：{renamed} に設定し直してください")


PROVIDERS = ("openai", "anthropic")

# DOMAID_AI_PROVIDER=anthropic で DOMAID_AI_MODEL を省いたときのモデル。
# 照合は引用をサーバーが検証し、外れた引用を含む応答は返さないので、モデルの読み違いは失敗と再実行の費用になる。
# そのため現行の Opus（Claude Opus 5.5、入力 $4・出力 $20／100万トークン、2026-12 時点）を既定にする。
ANTHROPIC_DEFAULT_MODEL = "claude-opus-5-5"
# Claude Opus 5.5 の既定の effort は medium。照合とコードをたどる往復は読み違いの費用が大きいので high にする。
ANTHROPIC_DEFAULT_EFFORT = "high"
EFFORTS = ("low", "medium", "high", "xhigh", "max")

_DEFAULT_BASE_URL = {"openai": "https://api.openai.com/v1", "anthropic": "https://api.anthropic.com"}
_KEY_NAME = {"openai": "OPENAI_API_KEY", "anthropic": "ANTHROPIC_API_KEY"}


@dataclass(frozen=True)
class ModelConfig:
    model: str
    base_url: str
    api_key: str
    provider: str = "openai"
    # Anthropic だけで使う。OpenAI では None。
    effort: str | None = None

    @staticmethod
    def from_env(env: dict[str, str] | None = None) -> ModelConfig | None:
        """モデルの設定。未設定なら None。

        `DOMAID_AI_PROVIDER` で提供元（`openai` か `anthropic`）を選ぶ。省いたときは、これまでどおり OpenAI で、
        `DOMAID_AI_MODEL` が無ければ未設定とする（OpenAI のモデル名は推測で補わない）。`anthropic` を選んだときは、
        `DOMAID_AI_MODEL` を省くと ANTHROPIC_DEFAULT_MODEL を使う。

        認証は提供元ごとのキー（`OPENAI_API_KEY` か `ANTHROPIC_API_KEY`）、またはプロキシが認証を付ける場合の
        `DOMAID_AI_AUTH=proxy`。キーは環境変数からだけ読み、ほかの提供元のキーでは代用しない。
        """
        env = dict(os.environ) if env is None else env
        provider = env.get("DOMAID_AI_PROVIDER", "").strip().lower()
        model = env.get("DOMAID_AI_MODEL", "").strip()
        if provider and provider not in PROVIDERS:
            raise ConfigError(
                f"DOMAID_AI_PROVIDER は {' か '.join(PROVIDERS)} を指定してください（{provider!r}）"
            )
        if not provider:
            if not model:
                return None
            if model.startswith("claude-"):
                # 提供元を黙って切り替えない。OpenAI へ Claude のモデル名を送って失敗するより先に止める。
                raise ConfigError(
                    "Claude のモデルを使うときは DOMAID_AI_PROVIDER=anthropic を指定してください"
                )
            provider = "openai"
        if provider == "anthropic":
            model = model or ANTHROPIC_DEFAULT_MODEL
            effort = env.get("DOMAID_AI_EFFORT", "").strip().lower() or ANTHROPIC_DEFAULT_EFFORT
            if effort not in EFFORTS:
                raise ConfigError(f"DOMAID_AI_EFFORT は {'・'.join(EFFORTS)} のどれかを指定してください")
        else:
            effort = None
            if env.get("DOMAID_AI_EFFORT", "").strip():
                raise ConfigError("DOMAID_AI_EFFORT は DOMAID_AI_PROVIDER=anthropic のときだけ使えます")
        base_url = env.get("DOMAID_AI_BASE_URL", _DEFAULT_BASE_URL[provider]).rstrip("/")
        key_name = _KEY_NAME[provider]
        key = env.get(key_name, "")
        if not key:
            if env.get("DOMAID_AI_AUTH") != "proxy":
                raise ConfigError(
                    f"{key_name} を設定するか、プロキシが認証を付ける場合は DOMAID_AI_AUTH=proxy を指定してください"
                )
            key = PROXY_PLACEHOLDER
        return ModelConfig(model=model, base_url=base_url, api_key=key, provider=provider, effort=effort)


def corpus_dir(env: dict[str, str] | None = None) -> Path:
    env = dict(os.environ) if env is None else env
    return Path(env.get("DOMAID_AI_CORPUS", Path(__file__).resolve().parents[2] / "corpus"))


def database_url(env: dict[str, str] | None = None) -> str | None:
    """PostgreSQL の接続先（例 postgresql://user@host/db）。未設定なら、一覧のディレクトリのファイルに保存する。"""
    env = dict(os.environ) if env is None else env
    return env.get("DOMAID_AI_DATABASE_URL") or None
