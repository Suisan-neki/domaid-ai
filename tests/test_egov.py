"""e-Gov 法令API の応答から条を取り込む。架空の法令のJSONで確かめる（実際のAPIは呼ばない）。"""

import json

import pytest
from conftest import add_source

from mugiurushi_ai import corpus as corpus_module
from mugiurushi_ai.alerts import screen


def node(tag, *children, **attr):
    return {"tag": tag, "attr": attr, "children": list(children)}


def law(*articles, suppl=()):
    """架空の法令（e-Gov 法令API v2 の law_data の形）。"""
    return {
        "law_info": {"law_id": "999AC0000000001"},
        "revision_info": {"law_revision_id": "999AC0000000001_20260101_000000000000000"},
        "law_full_text": node(
            "Law",
            node("LawNum", "架空の法律"),
            node(
                "LawBody",
                node("LawTitle", "架空の診療法"),
                node("TOC", node("TOCLabel", "目次"), node("ArticleRange", "（第一条―第三条）")),
                node("MainProvision", node("Chapter", node("ChapterTitle", "第一章 総則"), *articles)),
                *[node("SupplProvision", a) for a in suppl],
            ),
        ),
    }


def article(title, *sentences, caption=None):
    parts = [node("ArticleCaption", caption)] if caption else []
    return node(
        "Article",
        node("ArticleTitle", title),
        *parts,
        node("Paragraph", node("ParagraphSentence", *[node("Sentence", s) for s in sentences])),
    )


RUBY = node("Ruby", "せ", node("Rt", "ヽ"))
SAMPLE = law(
    article("第一条", "この法律は、架空の診療の範囲を定める。", caption="（目的）"),
    article(
        "第二条", node("Sentence", "医師でない者は、診断をしてはならない。処方", RUBY, "んを交付しない。")
    ),
    suppl=[article("第一条", "この法律は、公布の日から施行する。")],
)


def test_articles_of_the_main_provision_are_returned_one_per_article_without_ruby():
    revision, articles = corpus_module.egov_articles(json.dumps(SAMPLE, ensure_ascii=False).encode())
    assert revision == "999AC0000000001_20260101_000000000000000"
    assert [title for title, _ in articles] == ["第一条", "第二条"], "附則と目次は含めない"
    assert articles[0][1] == "第一条\n（目的）\nこの法律は、架空の診療の範囲を定める。"
    assert "処方せんを交付しない" in articles[1][1] and "ヽ" not in articles[1][1]


@pytest.mark.parametrize(
    "body",
    [
        b"<html>not json</html>",
        json.dumps({"law_full_text": {}}).encode(),  # 版のIDが無い
        json.dumps({**SAMPLE, "law_full_text": node("Law", node("LawBody"))}).encode(),  # 条が無い
    ],
)
def test_responses_without_articles_are_refused(body):
    with pytest.raises(ValueError):
        corpus_module.egov_articles(body)


def egov_corpus(corpus, monkeypatch, body):
    add_source(corpus, "fake-law", None, kind="law", alert_topics=["medical_practice"])
    path = corpus / "catalog.json"
    catalog = json.loads(path.read_text(encoding="utf-8"))
    catalog["sources"][-1]["documents"][0]["egov"] = {"law_id": "999AC0000000001"}
    path.write_text(json.dumps(catalog, ensure_ascii=False), encoding="utf-8")
    fetched = []

    def fetch(url):
        fetched.append(url)
        return body

    monkeypatch.setattr(corpus_module, "fetch_url", fetch)
    return fetched


def test_a_law_is_ingested_by_article_with_its_revision_id_and_hash(corpus, monkeypatch):
    body = json.dumps(SAMPLE, ensure_ascii=False).encode()
    fetched = egov_corpus(corpus, monkeypatch, body)
    record = corpus_module.ingest(corpus, "fake-law-main")
    assert fetched == ["https://laws.e-gov.go.jp/api/2/law_data/999AC0000000001"]
    assert "999AC0000000001_20260101_000000000000000" in record.origin
    import hashlib

    assert record.sha256 == hashlib.sha256(body).hexdigest()
    chunks = corpus_module.load_snapshots(corpus)["fake-law-main"].chunks
    assert [c.id for c in chunks] == ["fake-law-main:p第一条:1", "fake-law-main:p第二条:1"]
    assert [c.page for c in chunks] == ["第一条", "第二条"]


def test_a_failed_law_ingest_keeps_the_previous_version(corpus, monkeypatch):
    egov_corpus(corpus, monkeypatch, json.dumps(SAMPLE, ensure_ascii=False).encode())
    before = corpus_module.ingest(corpus, "fake-law-main").sha256
    monkeypatch.setattr(corpus_module, "fetch_url", lambda url: b"{}")
    with pytest.raises(ValueError):
        corpus_module.ingest(corpus, "fake-law-main")
    assert corpus_module.load_snapshots(corpus)["fake-law-main"].record.sha256 == before


def test_law_articles_are_passed_for_the_alert_topic_even_without_medical_words(corpus, monkeypatch):
    egov_corpus(corpus, monkeypatch, json.dumps(SAMPLE, ensure_ascii=False).encode())
    corpus_module.ingest(corpus, "fake-law-main")
    [practice] = [
        s
        for s in screen(
            corpus_module.load_catalog(corpus), corpus_module.load_snapshots(corpus), None, "zzzz"
        )
        if s.topic.id == "medical_practice"
    ]
    assert "fake-law-main:p第二条:1" in [c.id for c in practice.passages]
