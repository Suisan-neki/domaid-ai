"""リポジトリの特徴の推定（決定的な手がかりによる段）。

依存関係の定義・ファイルのパス・システムの説明を、一覧（catalog.json）の特徴ごとの手がかりと照らし、
当たった特徴と、当たった場所を返す。外部の呼び出しはなく、同じ入力なら同じ結果になる。
結果は候補で、人が確かめた特徴だけを照合（/v1/scan の traits）に渡す。
"""

from __future__ import annotations

import json
import re
import tomllib
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from .corpus import Catalog, Signals

MAX_EVIDENCE = 10
LIMITS = (
    "依存の名前・パス・説明の語が、一覧の手がかりに当たったかだけで推定した候補である。"
    "手がかりに当たらない特徴は見落とし、偶然当たった特徴は誤って挙げる。人が確かめた特徴だけを照合に使う。"
)


class Manifest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1, max_length=300)
    text: str = Field(max_length=200_000)


class ProfileRequest(BaseModel):
    """推定の材料。domaid が照合の準備で読むものと同じ範囲に限る。"""

    model_config = ConfigDict(extra="forbid")

    summary: str = Field(default="", max_length=8000)
    paths: list[str] = Field(default_factory=list, max_length=20_000)
    manifests: list[Manifest] = Field(default_factory=list, max_length=20)


class ManifestError(ValueError):
    pass


_REQUIREMENT_NAME = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)")


def _requirement_name(spec: str) -> str | None:
    match = _REQUIREMENT_NAME.match(spec)
    return match.group(1) if match else None


def _table_keys(table: Any) -> list[str]:
    return list(table) if isinstance(table, dict) else []


def dependency_names(manifest: Manifest) -> list[str]:
    """依存関係の定義から依存の名前を取り出す。扱えない形式・壊れた定義は ManifestError。"""
    name = manifest.path.rsplit("/", 1)[-1]
    try:
        if name == "package.json":
            data = json.loads(manifest.text)
            if not isinstance(data, dict):
                raise ManifestError("package.json の最上位がオブジェクトではありません")
            keys = ("dependencies", "devDependencies", "peerDependencies", "optionalDependencies")
            return [n for k in keys for n in _table_keys(data.get(k))]
        if name == "pyproject.toml":
            data = tomllib.loads(manifest.text)
            project = data.get("project") or {}
            specs = list(project.get("dependencies") or [])
            for group in (project.get("optional-dependencies") or {}).values():
                specs += list(group or [])
            for group in (data.get("dependency-groups") or {}).values():
                specs += [s for s in group or [] if isinstance(s, str)]
            names = [n for s in specs if isinstance(s, str) and (n := _requirement_name(s))]
            poetry = (data.get("tool") or {}).get("poetry") or {}
            return names + _table_keys(poetry.get("dependencies"))
        if name == "Cargo.toml":
            data = tomllib.loads(manifest.text)
            tables = [data, *((data.get("target") or {}).values())]
            keys = ("dependencies", "dev-dependencies", "build-dependencies")
            return [n for t in tables if isinstance(t, dict) for k in keys for n in _table_keys(t.get(k))]
        if re.fullmatch(r"requirements.*\.txt", name):
            lines = (line.split("#", 1)[0] for line in manifest.text.splitlines())
            return [
                n for line in lines if not line.strip().startswith("-") and (n := _requirement_name(line))
            ]
        if name == "go.mod":
            names = []
            block = False
            for line in manifest.text.splitlines():
                line = line.split("//", 1)[0].strip()
                if line.startswith("require ("):
                    block = True
                elif block and line == ")":
                    block = False
                elif block and line:
                    names.append(line.split()[0])
                elif line.startswith("require "):
                    names.append(line.split()[1])
            return names
    except (json.JSONDecodeError, tomllib.TOMLDecodeError, IndexError) as error:
        raise ManifestError(f"読み取れません: {error}") from error
    raise ManifestError(
        "扱えない形式です（package.json・pyproject.toml・Cargo.toml・requirements*.txt・go.mod）"
    )


def _matcher(signal: str):
    """英数字を含む語は、語の先頭が一致するかで当てる。和文の語は、文字列として含むかで当てる。"""
    lowered = signal.lower()
    if re.search(r"[a-z0-9]", lowered):
        pattern = re.compile(r"(?<![a-z0-9])" + re.escape(lowered))
        return lambda text: pattern.search(text.lower()) is not None
    return lambda text: lowered in text


def _matches(signals: Signals, kind: str, items: list[tuple[str, str]]) -> list[dict[str, str]]:
    """items は（参照、照らす文字列）。当たった手がかりごとに、最初に当たった参照を1件返す。"""
    found = []
    for signal in getattr(signals, kind):
        hit = _matcher(signal)
        for ref, text in items:
            if hit(text):
                found.append({"kind": kind, "signal": signal, "ref": ref, "matched": text[:200]})
                break
    return found


def profile(request: ProfileRequest, catalog: Catalog) -> dict[str, Any]:
    packages: list[tuple[str, str]] = []
    skipped = []
    for manifest in request.manifests:
        try:
            packages += [(manifest.path, n) for n in dependency_names(manifest)]
        except ManifestError as error:
            # 読めない定義があっても、ほかの材料で推定を続ける。読めなかったことは応答で示す。
            skipped.append({"path": manifest.path, "reason": str(error)})
    paths = [(p, p) for p in request.paths]
    summary = [("summary", request.summary)] if request.summary.strip() else []

    traits = []
    for trait in catalog.traits:
        evidence = (
            _matches(trait.signals, "packages", packages)
            + _matches(trait.signals, "paths", paths)
            + _matches(trait.signals, "words", summary)
        )
        if evidence:
            traits.append({"id": trait.id, "label": trait.label, "evidence": evidence[:MAX_EVIDENCE]})

    found = {t["id"] for t in traits}
    covered = {t for s in catalog.sources for t in s.applies_when}
    return {
        "status": "candidate",
        "method": "rules",
        "limits": LIMITS,
        "traits": traits,
        # 推定した特徴で照合の候補に入る出典と、入らない出典。人が特徴を直したら、照合の応答の sources で確かめる。
        "sources": {
            "applicable": [s.id for s in catalog.sources if catalog.applicable(s, found)],
            "not_applicable": [
                {"source_id": s.id, "applies_when": s.applies_when}
                for s in catalog.sources
                if not catalog.applicable(s, found)
            ],
        },
        # 推定したが、条件にその特徴を持つ文書が一覧にない特徴。分野を問わない文書だけで照合する。
        "uncovered_traits": [{"id": t["id"], "label": t["label"]} for t in traits if t["id"] not in covered],
        "manifests_skipped": skipped,
        "known_traits": [{"id": t.id, "label": t.label} for t in catalog.traits],
    }


__all__ = ["ProfileRequest", "profile"]
