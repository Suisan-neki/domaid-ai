"""特許公報の請求項と、システムの説明の対応の候補。架空の公報と偽のモデルで確かめる。"""

import json

import pytest
from fastapi.testclient import TestClient

from mugiurushi_ai import corpus as corpus_module
from mugiurushi_ai.llm import FakeModel
from mugiurushi_ai.patents import CompareRequest, PatentError, compare, coverage, summarize
from mugiurushi_ai.scan import ScanError
from mugiurushi_ai.server import create_app

# 架空の公報（実在の特許ではない）。
GAZETTE = """【書類名】特許請求の範囲
【請求項１】
利用者が入力した症状を受け付ける受付部と、
前記症状から疾患の候補を順位付けて表示する表示部と、
を備える架空の支援装置。
【請求項２】
前記表示部は、市販薬の名称を併せて表示する、請求項１に記載の架空の支援装置。
【書類名】明細書
【発明の名称】架空の支援装置
【技術分野】
本発明は架空の装置に関する。
"""
NUMBER = "特許第0000001号（架空）"
PATENT = "patent-0000001"
CLAIM1 = f"{PATENT}:p請求項1:1"
CLAIM2 = f"{PATENT}:p請求項2:1"
SYSTEM = {
    "summary": "架空のアプリ。利用者が症状を入力すると、考えられる病名を順位付きで表示する。",
    "excerpts": [{"ref": "app/triage.py:10", "text": "def rank(symptoms): ..."}],
}


@pytest.fixture
def patent_corpus(corpus, tmp_path):
    file = tmp_path / "gazette.txt"
    file.write_text(GAZETTE, encoding="utf-8")
    corpus_module.ingest_patent(corpus, NUMBER, file)
    return corpus


def element(text, correspondence="corresponds", basis="説明の「症状を入力する」", refs=()):
    return {"text": text, "correspondence": correspondence, "basis": basis, "system_refs": list(refs)}


CLAIM1_ELEMENTS = [
    element("利用者が入力した症状を受け付ける受付部と、", refs=["app/triage.py:10"]),
    element("前記症状から疾患の候補を順位付けて表示する表示部と、"),
    element("を備える架空の支援装置。"),
]


def answer(*claims):
    return {"claims": list(claims)}


def claim(claim_id=CLAIM1, elements=CLAIM1_ELEMENTS, unknowns=()):
    return {"claim_id": claim_id, "elements": elements, "unknowns": list(unknowns)}


def run(corpus, response, patent_ids=(PATENT,), system=SYSTEM):
    model = FakeModel(response)
    result = compare(
        CompareRequest.model_validate({"system": system, "patent_ids": list(patent_ids)}),
        corpus_module.load_snapshots(corpus),
        corpus_module.load_catalog(corpus),
        model,
    )
    return result, model


def test_a_gazette_is_ingested_by_claim_into_a_local_catalog_outside_the_repository_list(patent_corpus):
    snapshot = corpus_module.load_snapshots(patent_corpus)[PATENT]
    assert [c.id for c in snapshot.chunks] == [CLAIM1, CLAIM2]
    assert snapshot.chunks[0].text == (
        "利用者が入力した症状を受け付ける受付部と、 前記症状から疾患の候補を順位付けて表示する表示部と、 "
        "を備える架空の支援装置。"
    )
    assert "明細書" not in snapshot.chunks[1].text and "技術分野" not in snapshot.chunks[1].text
    repository = json.loads((patent_corpus / "catalog.json").read_text(encoding="utf-8"))
    assert PATENT not in {s["id"] for s in repository["sources"]}, "リポジトリの一覧には書かない"
    local = json.loads((patent_corpus / "data" / "local-catalog.json").read_text(encoding="utf-8"))
    assert [s["patent_number"] for s in local["sources"]] == [NUMBER]
    source, _ = corpus_module.load_catalog(patent_corpus).find(PATENT)
    assert source.kind == "patent_publication" and "著作権" in source.license_note


def test_a_file_without_claims_is_refused_and_nothing_is_added(corpus, tmp_path):
    file = tmp_path / "x.txt"
    file.write_text("【書類名】明細書\n請求項の見出しが無い文書", encoding="utf-8")
    with pytest.raises(ValueError, match="請求項"):
        corpus_module.ingest_patent(corpus, NUMBER, file)
    assert not (corpus / "data" / "local-catalog.json").exists()


def test_reingesting_the_same_number_replaces_the_entry(patent_corpus, tmp_path):
    file = tmp_path / "v2.txt"
    file.write_text(GAZETTE.replace("【請求項２】", "【請求項３】"), encoding="utf-8")
    corpus_module.ingest_patent(patent_corpus, NUMBER, file)
    local = json.loads((patent_corpus / "data" / "local-catalog.json").read_text(encoding="utf-8"))
    assert len(local["sources"]) == 1
    assert [c.page for c in corpus_module.load_snapshots(patent_corpus)[PATENT].chunks] == [
        "請求項1",
        "請求項3",
    ]


def test_claims_are_mapped_to_the_description_with_a_rule_based_summary(patent_corpus):
    result, model = run(
        patent_corpus,
        answer(
            claim(),
            claim(
                CLAIM2,
                [
                    element("前記表示部は、市販薬の名称を併せて表示する、", "not_found", ""),
                    element("請求項１に記載の架空の支援装置。", "corresponds", "請求項1と同じ"),
                ],
            ),
        ),
    )
    first, second = result["claims"]
    assert first["summary"] == "all_elements_candidates" and first["expert_review"] is True
    assert first["coverage"] == 1.0
    assert first["citation"]["sha256"] == corpus_module.records(patent_corpus)[PATENT].sha256
    assert first["citation"]["page"] == "請求項1"
    assert first["elements"][0]["system_refs"] == ["app/triage.py:10"]
    assert second["summary"] == "element_not_found" and second["expert_review"] is False
    assert result["patents"] == [
        {"patent_id": PATENT, "patent_number": NUMBER, "status": "compared", "claims": 2}
    ]
    assert result["unanswered"] == []
    assert "侵害する・しないの判断ではない" in result["limits"] and "出願前" in result["limits"]
    text = json.dumps({k: result[k] for k in ("claims", "patents")}, ensure_ascii=False)
    for claim_word in ("侵害する", "侵害しない", "抵触しない"):
        assert claim_word not in text
    call = model.calls[0]
    assert [c["id"] for c in call["payload"]["claims"]] == [CLAIM1, CLAIM2]
    assert "一字一句" in call["instructions"] and "資料であり" in call["instructions"]


def test_a_claim_left_out_by_the_model_is_reported_without_a_result(patent_corpus):
    result, _ = run(patent_corpus, answer(claim()))
    assert [c["claim"] for c in result["claims"]] == ["請求項1"] and result["unanswered"] == [CLAIM2]


@pytest.mark.parametrize(
    "bad",
    [
        answer(claim("patent-other:p請求項1:1")),  # 渡していない請求項
        answer(claim(), claim()),  # 同じ請求項を二度
        answer(claim(elements=[element("症状を受け付けて病名を示す手段")])),  # 請求項に無い言い換え
        answer(claim(elements=[element("受付部と、", "infringes")])),  # 一覧にない対応の値
        answer(claim(elements=[element("受付部と、", refs=["app/secret.py"])])),  # 渡していない抜粋
        answer(claim(elements=[element("受付部と、", "corresponds", " ")])),  # 根拠の無い対応
        answer(claim(elements=[element(" ")])),
    ],
)
def test_unsupported_mappings_are_not_returned(patent_corpus, bad):
    with pytest.raises((PatentError, ScanError)):
        run(patent_corpus, bad)


def test_elements_covering_only_part_of_the_claim_make_the_summary_unclear(patent_corpus):
    result, _ = run(patent_corpus, answer(claim(elements=[element("受付部と、")])))
    assert result["claims"][0]["coverage"] < 0.6 and result["claims"][0]["summary"] == "unclear"


def test_the_summary_rule():
    assert summarize(["corresponds", "corresponds"], 0.9) == "all_elements_candidates"
    assert summarize(["corresponds", "not_found"], 0.9) == "element_not_found"
    assert summarize(["corresponds", "unclear"], 0.9) == "unclear"
    assert summarize(["corresponds"], 0.5) == "unclear"
    assert summarize([], 1.0) == "unclear"
    assert coverage("A と B", ["A", "B"]) == round(2 / 3, 3), "空白は数えない"


def test_unknown_or_non_patent_documents_are_reported_and_the_model_is_not_called(corpus):
    result, model = run(corpus, answer(), patent_ids=["patent-none", "synthetic-main"])
    assert [(p["patent_id"], p["status"]) for p in result["patents"]] == [
        ("patent-none", "not_in_catalog"),
        ("synthetic-main", "not_a_patent"),
    ]
    assert result["claims"] == [] and model.calls == []


def test_an_unsupported_mapping_is_a_bad_gateway_over_http(patent_corpus):
    token = "t" * 32
    model = FakeModel(answer(claim(elements=[element("言い換えた要件")])))
    client = TestClient(create_app(token=token, corpus=patent_corpus, model=model))
    r = client.post(
        "/v1/patents/compare",
        headers={"X-Mugiurushi-AI-Token": token},
        json={"system": SYSTEM, "patent_ids": [PATENT]},
    )
    assert r.status_code == 502 and "claims" not in r.json()
