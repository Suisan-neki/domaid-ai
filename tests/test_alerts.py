"""注意の候補（システムの機能が法令上の論点に当たりうる場合）。架空の文書と偽のモデルで確かめる。"""

import json
from pathlib import Path

import pytest
from conftest import LAW, add_source
from fastapi.testclient import TestClient

from mugiurushi_ai import alerts
from mugiurushi_ai import corpus as corpus_module
from mugiurushi_ai.llm import FakeModel
from mugiurushi_ai.scan import ScanError, ScanRequest, scan
from mugiurushi_ai.server import create_app

# 架空のアプリの説明。実在のサービス・患者の情報は含まない。
SYSTEM = {
    "summary": "架空のアプリ。利用者が症状を入力すると、考えられる病名を表示する。アクセスログが残る。",
    "excerpts": [{"ref": "app/triage.py:10", "text": "def suggest_disease(symptoms): ..."}],
}
LAW_PASSAGE = "synthetic-law-main:p1:1"
GENERAL_PASSAGE = "synthetic-main:p1:1"


def alert(**over):
    item = {
        "topic": "medical_practice",
        "concern": "症状から病名を表示する機能は、医師でない者による診断に当たりうる。確認が要る。",
        "basis": "説明の「考えられる病名を表示する」",
        "citations": [LAW_PASSAGE],
        "system_refs": ["app/triage.py:10"],
        "unknowns": ["表示が一般的な情報の提供にとどまるか"],
    }
    item.update(over)
    return item


def run(corpus, *alerts_, system=SYSTEM, **request):
    model = FakeModel({"findings": [], "not_covered": [], "questions": [], "alerts": list(alerts_)})
    result = scan(
        ScanRequest.model_validate({"system": system, **request}),
        corpus_module.load_snapshots(corpus),
        corpus_module.load_catalog(corpus),
        model,
    )
    return result, model


def topic(result, topic_id):
    return next(t for t in result["alert_screen"]["topics"] if t["topic"] == topic_id)


def test_an_alert_is_returned_as_a_candidate_with_the_source_filled_from_the_ingest_record(law_corpus):
    result, model = run(law_corpus, alert())
    [found] = result["alerts"]
    assert found["status"] == "alert_candidate"
    assert found["topic"] == "medical_practice" and "医行為" in found["topic_label"]
    record = corpus_module.records(law_corpus)["synthetic-law-main"]
    citation = found["citations"][0]
    assert citation["sha256"] == record.sha256 and citation["page"] == "1" and citation["version"] is None
    assert "診断を行ってはならない" in citation["excerpt"]
    assert found["system_refs"] == ["app/triage.py:10"]
    assert "人が" in found["confirm"]
    screened = topic(result, "medical_practice")
    assert screened["status"] == "screened" and screened["alerts"] == 1 and screened["passages_used"] == 1
    assert screened["sources"] == [
        {
            "source_id": "synthetic-law",
            "title": "合成の文書 synthetic-law",
            "state": "used",
            "passages_used": 1,
        }
    ]
    # モデルには、観点と、その観点の断片のIDを渡す。違反・適法の断定をしないよう指示している。
    call = model.calls[0]
    assert call["payload"]["alert_topics"] == [
        {
            "id": "medical_practice",
            "label": alerts.TOPICS["medical_practice"].label,
            "look_for": alerts.TOPICS["medical_practice"].look_for,
            "passage_ids": [LAW_PASSAGE],
        }
    ]
    assert "違反している" in call["instructions"] and "とは書きません" in call["instructions"]
    assert {"id": LAW_PASSAGE, "document_id": "synthetic-law-main", "page": "1"}.items() <= next(
        p.items() for p in result["passages"] if p["id"] == LAW_PASSAGE
    )
    assert next(p for p in result["passages"] if p["id"] == LAW_PASSAGE)["alert_topics"] == [
        "medical_practice"
    ]


def test_topic_passages_are_passed_even_when_the_description_shares_no_words_with_them(law_corpus):
    """説明に医療の語が無くても、観点の断片は渡す。注意が無いことを、該当しないこととして返さない。"""
    result, model = run(law_corpus, system={"summary": "zzzz"})
    assert [p["id"] for p in model.calls[0]["payload"]["passages"]] == [LAW_PASSAGE]
    assert result["alerts"] == [] and result["findings"] == []
    assert topic(result, "medical_practice")["status"] == "screened"
    assert "注意の候補が無いことは、該当しないことを示さない" in result["alert_screen"]["limits"]
    text = json.dumps(result, ensure_ascii=False)
    for claim in ("抵触しない", "問題ない", "違反していない", "適法"):
        assert claim not in text
    # 説明との重なりで選んだ断片は無いので、照合の出典としては「重なる断片が無かった」のまま。
    statuses = {s["source_id"]: s for s in result["sources"]}
    assert statuses["synthetic"]["status"] == "not_selected"
    assert statuses["synthetic-law"]["status"] == "used"


def test_a_topic_without_a_source_in_the_catalog_is_reported_as_not_screened(law_corpus):
    result, model = run(law_corpus)
    device = topic(result, "medical_device")
    assert device["status"] == "not_screened" and "一覧に" in device["status_label"]
    assert device["sources"] == [] and device["passages_used"] == 0
    assert [t["id"] for t in model.calls[0]["payload"]["alert_topics"]] == ["medical_practice"]


def test_a_topic_whose_source_is_not_ingested_is_reported_as_not_screened(corpus):
    add_source(corpus, "synthetic-law", None, alert_topics=["medical_practice"])
    result, model = run(corpus)
    practice = topic(result, "medical_practice")
    assert practice["status"] == "not_screened" and "取り込まれていない" in practice["status_label"]
    assert practice["sources"][0]["state"] == "not_ingested"
    assert model.calls[0]["payload"]["alert_topics"] == []
    with pytest.raises(ScanError, match="断片を渡していない観点"):
        run(corpus, alert(citations=[GENERAL_PASSAGE]))


def test_a_topic_whose_source_is_outside_the_requested_sources_is_reported_as_not_screened(law_corpus):
    result, model = run(law_corpus, source_ids=["synthetic"])
    practice = topic(result, "medical_practice")
    assert practice["status"] == "not_screened" and "source_ids" in practice["status_label"]
    assert practice["sources"][0]["state"] == "not_selected"
    assert [p["id"] for p in model.calls[0]["payload"]["passages"]] == [GENERAL_PASSAGE]
    with pytest.raises(ScanError, match="断片を渡していない観点"):
        run(law_corpus, alert(citations=[GENERAL_PASSAGE]), source_ids=["synthetic"])


@pytest.mark.parametrize(
    "bad",
    [
        {"topic": "medical_advertising"},  # 一覧にない観点
        {"topic": None},
        {"topic": "medical_device"},  # 断片を渡していない観点
        {"citations": []},  # 引用なし
        {"citations": ["synthetic-law-main:p9:9"]},  # 渡していない断片
        {"citations": [GENERAL_PASSAGE]},  # 渡した断片だが、この観点の出典ではない
        {"system_refs": ["app/secret.py:1"]},  # 渡していない抜粋
        {"concern": " "},
        {"basis": ""},
    ],
)
def test_alerts_without_support_from_the_topic_sources_are_not_returned(law_corpus, bad):
    with pytest.raises(ScanError):
        run(law_corpus, alert(**bad))


def test_an_alert_may_also_cite_other_passages_as_long_as_one_is_from_the_topic_source(law_corpus):
    result, _ = run(law_corpus, alert(citations=[GENERAL_PASSAGE, LAW_PASSAGE, LAW_PASSAGE]))
    assert [c["passage_id"] for c in result["alerts"][0]["citations"]] == [GENERAL_PASSAGE, LAW_PASSAGE]


def test_too_many_alerts_are_refused(law_corpus):
    with pytest.raises(ScanError):
        run(law_corpus, *[alert() for _ in range(alerts.MAX_ALERTS + 1)])


def test_contents_pages_are_not_used_as_topic_passages(corpus):
    contents = "診断 ........................ 1\n医行為 ........................ 2\n受診勧奨 ........................ 3"
    add_source(
        corpus,
        "synthetic-law",
        contents + "\n\n" + "x" * 1200 + "\n\n" + LAW,
        alert_topics=["medical_practice"],
    )
    chunks = corpus_module.load_snapshots(corpus)["synthetic-law-main"].chunks
    assert alerts.is_contents(chunks[0].text) and not alerts.is_contents(chunks[-1].text)
    result, model = run(corpus)
    passed = model.calls[0]["payload"]["alert_topics"][0]["passage_ids"]
    assert chunks[0].id not in passed and chunks[-1].id in passed


def test_topic_passages_do_not_take_slots_from_the_passages_chosen_for_the_description(law_corpus):
    result, model = run(law_corpus, max_passages=1)
    assert [p["id"] for p in model.calls[0]["payload"]["passages"]] == [GENERAL_PASSAGE, LAW_PASSAGE]


def test_the_catalog_names_only_known_topics_and_every_topic_has_a_source():
    catalog = corpus_module.load_catalog(Path(__file__).resolve().parents[1] / "corpus")
    named = {t for s in catalog.sources for t in s.alert_topics}
    assert named == set(alerts.TOPICS)


def test_an_unsupported_alert_is_a_bad_gateway_not_a_result(law_corpus):
    token = "t" * 32
    model = FakeModel(
        {"findings": [], "not_covered": [], "questions": [], "alerts": [alert(citations=[GENERAL_PASSAGE])]}
    )
    client = TestClient(create_app(token=token, corpus=law_corpus, model=model))
    r = client.post("/v1/scan", headers={"X-Mugiurushi-AI-Token": token}, json={"system": SYSTEM})
    assert r.status_code == 502 and "alerts" not in r.json()
