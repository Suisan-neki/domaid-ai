"""架空の文書を取り込んだ一時的なコーパス。実在のガイドラインの本文は使わない。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from mugiurushi_ai import corpus as corpus_module

SYNTHETIC = """# 合成の安全管理ガイド（試験用。実在の文書ではない）

診療録を保存するシステムは、保存した記録を利用者ごとに区別し、ほかの患者の記録と混ざらないようにする。

アクセスログには、患者の氏名や生年月日などの個人情報を含めないか、含める場合は閲覧できる者を限定する。

外部のサービスへ診療情報を送信する場合は、送信先と送信する項目を文書で定める。
"""


@pytest.fixture
def corpus(tmp_path: Path) -> Path:
    catalog = {
        "schema_version": 1,
        "note": "試験用",
        "sources": [
            {
                "id": "synthetic",
                "title": "合成の安全管理ガイド",
                "publisher": "試験",
                "kind": "domestic_guideline",
                "page_url": None,
                "license_note": "試験用の架空の文書",
                "documents": [
                    {
                        "id": "synthetic-main",
                        "listed_title": "合成の安全管理ガイド（試験用）",
                        "url": None,
                        "checked_on": "2026-11-05",
                        "version": None,
                    }
                ],
            }
        ],
    }
    (tmp_path / "catalog.json").write_text(json.dumps(catalog, ensure_ascii=False), encoding="utf-8")
    source = tmp_path / "synthetic.md"
    source.write_text(SYNTHETIC, encoding="utf-8")
    corpus_module.ingest(tmp_path, "synthetic-main", source)
    return tmp_path


LAW = """# 合成の診療範囲の手引き（試験用。実在の文書ではない）

医師でない者は、利用者の個別の状態に基づいて疾患名を示す診断を行ってはならない。

一般的な情報の提供と一般的な受診勧奨は、診断に当たらない。
"""


def add_source(corpus: Path, source_id: str, text: str | None, **fields) -> None:
    """試験用の一覧に架空の出典を足す。text があれば取り込む（None なら未取り込みのまま）。"""
    path = corpus / "catalog.json"
    catalog = json.loads(path.read_text(encoding="utf-8"))
    catalog["sources"].append(
        {
            "id": source_id,
            "title": f"合成の文書 {source_id}",
            "publisher": "試験",
            "kind": "domestic_guideline",
            "page_url": None,
            "license_note": "試験用の架空の文書",
            "documents": [
                {
                    "id": f"{source_id}-main",
                    "listed_title": f"合成の文書 {source_id}（試験用）",
                    "url": None,
                    "checked_on": "2026-11-10",
                    "version": None,
                }
            ],
            **fields,
        }
    )
    path.write_text(json.dumps(catalog, ensure_ascii=False), encoding="utf-8")
    if text is not None:
        file = corpus / f"{source_id}.md"
        file.write_text(text, encoding="utf-8")
        corpus_module.ingest(corpus, f"{source_id}-main", file)


@pytest.fixture
def law_corpus(corpus: Path) -> Path:
    """安全管理の架空の文書に加えて、医行為の観点（medical_practice）の根拠にする架空の文書を取り込んだコーパス。"""
    add_source(corpus, "synthetic-law", LAW, alert_topics=["medical_practice"])
    return corpus
