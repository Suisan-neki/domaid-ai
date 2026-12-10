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


@dataclass(frozen=True)
class ModelConfig:
    model: str
    base_url: str
    api_key: str

    @staticmethod
    def from_env(env: dict[str, str] | None = None) -> ModelConfig | None:
        """`DOMAID_AI_MODEL` が無ければ未設定（None）。モデル名を推測で補わない。

        認証は `OPENAI_API_KEY`、またはプロキシが認証を付ける場合の `DOMAID_AI_AUTH=proxy`。
        """
        env = dict(os.environ) if env is None else env
        model = env.get("DOMAID_AI_MODEL", "").strip()
        if not model:
            return None
        base_url = env.get("DOMAID_AI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
        key = env.get("OPENAI_API_KEY", "")
        if not key:
            if env.get("DOMAID_AI_AUTH") != "proxy":
                raise ConfigError(
                    "OPENAI_API_KEY を設定するか、プロキシが認証を付ける場合は DOMAID_AI_AUTH=proxy を指定してください"
                )
            key = PROXY_PLACEHOLDER
        return ModelConfig(model=model, base_url=base_url, api_key=key)


def corpus_dir(env: dict[str, str] | None = None) -> Path:
    env = dict(os.environ) if env is None else env
    return Path(env.get("DOMAID_AI_CORPUS", Path(__file__).resolve().parents[2] / "corpus"))
