import hashlib
import json
from pathlib import Path

import pytest

from domaid_ai import corpus as corpus_module
from domaid_ai.retrieve import search


def test_ingest_records_the_hash_and_pages_of_the_file_actually_read(corpus):
    record = corpus_module.records(corpus)["synthetic-main"]
    data = (corpus / "synthetic.md").read_bytes()
    assert record.sha256 == hashlib.sha256(data).hexdigest()
    assert record.bytes == len(data) and record.pages == 1 and record.chunks >= 1
    assert record.origin.startswith("file:synthetic.md")
    chunks = corpus_module.load_chunks(corpus)
    assert all(c.id.startswith("synthetic-main:p1:") for c in chunks)
    assert "アクセスログ" in "".join(c.text for c in chunks)


def test_catalog_lists_only_documents_and_never_fills_versions(tmp_path):
    from pathlib import Path

    catalog = corpus_module.load_catalog(Path(__file__).resolve().parents[1] / "corpus")
    ids = [d.id for s in catalog.sources for d in s.documents]
    assert len(ids) == len(set(ids))
    # 版は取り込んだ文書を人が確認して記入する。一覧の時点では空。
    assert all(d.version is None for s in catalog.sources for d in s.documents)
    assert all(d.url or d.git for s in catalog.sources for d in s.documents)


def test_split_keeps_each_part_within_the_limit():
    parts = corpus_module.split("あ" * 3000 + "\n\n" + "い" * 10, size=1200)
    assert all(len(p) <= 1200 for p in parts)
    assert "".join(parts).replace("\n", "") == "あ" * 3000 + "い" * 10


def test_unsupported_file_types_are_rejected(corpus):
    other = corpus / "x.docx"
    other.write_bytes(b"PK\x03\x04")
    with pytest.raises(ValueError):
        corpus_module.ingest(corpus, "synthetic-main", other)


def test_search_ranks_japanese_passages_by_overlap(corpus):
    chunks = corpus_module.load_chunks(corpus)
    found = search(chunks, "アクセスログに患者の氏名が残らないか", limit=1)
    assert found and "アクセスログ" in found[0].text
    assert search(chunks, "zzzz", limit=3) == []
    assert json.loads(json.dumps([c.id for c in found]))


def test_spaces_inserted_between_japanese_characters_by_pdf_extraction_are_removed():
    assert corpus_module.normalize("医 療 ・ 介 護 関 係 事 業 者") == "医療・介護関係事業者"
    assert corpus_module.normalize("NIST SP 800-53 の 管理策") == "NIST SP 800-53 の管理策"
    assert corpus_module.split("第 7.0 版\n概 説 編") == ["第 7.0 版 概説編"]


def catalog_with(**changes) -> dict:
    catalog = {
        "schema_version": 1,
        "note": "試験用",
        "domains": {"common": "分野を問わない"},
        "groups": [{"id": "web", "label": "Web"}],
        "traits": [],
        "sources": [
            {
                "id": "s",
                "title": "架空",
                "publisher": "試験",
                "kind": "security_standard",
                "domain": "common",
                "group": "web",
                "license_note": "試験用",
            }
        ],
    }
    for key, value in changes.items():
        if key in catalog:
            catalog[key] = value
        else:
            catalog["sources"][0][key] = value
    return catalog


def test_catalog_accepts_known_domain_and_group():
    corpus_module.Catalog.model_validate(catalog_with())


@pytest.mark.parametrize(
    "changes",
    [
        {"domain": "finance"},
        {"group": "unknown"},
        {"domains": {"medical": "医療"}, "domain": "medical"},
        {"groups": [{"id": "web", "label": "Web"}, {"id": "web", "label": "重複"}]},
    ],
)
def test_catalog_rejects_unknown_domain_or_group(changes):
    with pytest.raises(ValueError):
        corpus_module.Catalog.model_validate(catalog_with(**changes))


def test_repository_catalog_is_valid_and_every_medical_source_is_marked():
    catalog = corpus_module.load_catalog(Path(__file__).resolve().parents[1] / "corpus")
    # 医療向けの文書は、分野を medical にして分ける。分野を問わない文書と混ぜない。
    medical = {s.id for s in catalog.sources if s.domain == "medical"}
    assert medical == {
        "mhlw-security",
        "provider-security",
        "ppc-medical-guidance",
        "mhlw-samd",
        "mhlw-cyber-checklist",
        "mhlw-device-cyber",
    }


TRAITS = [{"id": "health_data", "label": "健康", "signals": {"words": ["患者"]}}]


@pytest.mark.parametrize(
    "changes",
    [
        # 分野の文書に条件がない
        {"domains": {"common": "c", "medical": "医療"}, "domain": "medical", "traits": TRAITS},
        # 分野を問わない文書に条件がある
        {"traits": TRAITS, "applies_when": ["health_data"]},
        # 一覧にない特徴を条件にしている
        {
            "traits": TRAITS,
            "domains": {"common": "c", "medical": "医療"},
            "domain": "medical",
            "applies_when": ["x"],
        },
        # 特徴の id が重複している
        {"traits": TRAITS + TRAITS},
    ],
)
def test_catalog_rejects_sources_whose_conditions_do_not_separate_domains(changes):
    with pytest.raises(ValueError):
        corpus_module.Catalog.model_validate(catalog_with(**changes))


def test_a_medical_source_with_a_known_condition_is_accepted():
    corpus_module.Catalog.model_validate(
        catalog_with(
            traits=TRAITS,
            domains={"common": "c", "medical": "医療"},
            domain="medical",
            applies_when=["health_data"],
        )
    )


def test_every_medical_source_in_the_repository_has_a_condition():
    catalog = corpus_module.load_catalog(Path(__file__).resolve().parents[1] / "corpus")
    assert all(s.applies_when for s in catalog.sources if s.domain == "medical")
    assert {"health_data", "medical_device", "payment"} <= {t.id for t in catalog.traits}
