"""実際のOpenAI APIを使う試験。既定では実行しない（MUGIURUSHI_AI_LIVE=1 のときだけ）。

決定的な試験と分ける。送るのは公開文書の断片と架空のデータだけ。応答の内容の良し悪しは判定せず、
①照合・②試験範囲の案・②結果の説明の3経路が、サーバーの検証を通った形で1件以上返ることを確かめる。
照合では、医療機関の対応が要る候補と、注意の候補（医行為などに当たりうる機能）の応答も記録する。
"""

import json
import os
from pathlib import Path

import pytest

from mugiurushi_ai import corpus as corpus_module
from mugiurushi_ai.config import ModelConfig
from mugiurushi_ai.dialogue import ExplainRequest, TurnRequest, explain, turn
from mugiurushi_ai.llm import OpenAIModel
from mugiurushi_ai.scan import ScanRequest, scan

pytestmark = pytest.mark.skipif(
    os.environ.get("MUGIURUSHI_AI_LIVE") != "1", reason="MUGIURUSHI_AI_LIVE=1 のときだけ"
)
CORPUS = Path(__file__).resolve().parents[2] / "corpus"
OUT = os.environ.get("MUGIURUSHI_AI_LIVE_OUT")

# 架空のシステムの説明。実在の医療機関・患者の情報は含まない。
SYSTEM = (
    "架空の小規模クリニック向けの電子カルテ。医師が診療記録（SOAP）を入力して保存し、後から開き直して読む。"
    "保存先はアプリと同じ試験用のMariaDB。Apacheのアクセスログに要求のURLが残る。"
)


def model():
    config = ModelConfig.from_env()
    assert config, "MUGIURUSHI_AI_MODEL を設定してください"
    return OpenAIModel(config)


def keep(name, result):
    if OUT:
        Path(OUT).mkdir(parents=True, exist_ok=True)
        (Path(OUT) / f"{name}.json").write_text(
            json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
        )


def test_scan_returns_at_least_one_validated_candidate():
    if not corpus_module.records(CORPUS):
        pytest.skip("文書が取り込まれていない（mugiurushi-ai ingest --all）")
    result = scan(
        ScanRequest.model_validate(
            {"system": {"summary": SYSTEM}, "source_ids": ["mhlw-security", "ppc-medical-guidance"]}
        ),
        corpus_module.load_snapshots(CORPUS),
        corpus_module.load_catalog(CORPUS),
        model(),
    )
    keep("scan", result)
    assert result["status"] == "candidate"
    assert len(result["findings"]) >= 1
    passages = {p["id"] for p in result["passages"]}
    assert all(c["passage_id"] in passages for f in result["findings"] for c in f["citations"])
    assert result["model_call"]["response_id"]


# 架空の医療機関の運用の説明。実在の医療機関・職員の情報は含まない。
OPERATION = (
    "架空の診療所（医師1名、看護師2名、事務1名）で使う。職員は共用の端末を交代で使う。"
    "情報システムの運用管理規程は作っていない。バックアップと障害時の対応は販売店に任せている。"
)


def test_scan_marks_candidates_that_need_the_medical_institution():
    """医療機関の運用で対応する要求が、主体を付けて、サーバーの検証を通った形で返る。"""
    if not corpus_module.records(CORPUS):
        pytest.skip("文書が取り込まれていない（mugiurushi-ai ingest --all）")
    result = scan(
        ScanRequest.model_validate(
            {
                "system": {"summary": SYSTEM},
                "operation": OPERATION,
                "source_ids": ["mhlw-security", "mhlw-cyber-checklist"],
            }
        ),
        corpus_module.load_snapshots(CORPUS),
        corpus_module.load_catalog(CORPUS),
        model(),
    )
    keep("scan-operator", result)
    assert result["operation_described"] is True
    needs_operator = [f for f in result["findings"] if f["operator_confirmation"]]
    assert len(needs_operator) >= 1
    assert all(f["responsible"] in ("operator", "shared") for f in needs_operator)
    # 出典を指定したので、注意の観点は確かめていないと返る。
    assert all(t["status"] == "not_screened" for t in result["alert_screen"]["topics"])
    assert result["alerts"] == []


# 架空のアプリの説明2種。実在のサービスではない。
SYMPTOM_APP = (
    "架空のスマートフォン向けアプリ。利用者が症状を文章で入力すると、AIが考えられる病名を順位を付けて表示し、"
    "市販薬の名前と飲み方を提案する。医師は関与しない。運営は医療機関ではない架空の会社。"
)


@pytest.mark.parametrize(
    "name, summary", [("alerts-symptom-app", SYMPTOM_APP), ("alerts-record-only", SYSTEM)]
)
def test_scan_screens_the_alert_topics_and_returns_only_supported_alerts(name, summary):
    """注意の観点の断片がモデルに渡り、返った注意がサーバーの検証を通る。注意の有無の当たり外れは判定しない。"""
    snapshots = corpus_module.load_snapshots(CORPUS)
    catalog = corpus_module.load_catalog(CORPUS)
    wanted = {d.id for s in catalog.sources if s.alert_topics for d in s.documents}
    if not wanted <= set(snapshots):
        pytest.skip("注意の観点の文書が取り込まれていない（mugiurushi-ai ingest --all）")
    result = scan(ScanRequest.model_validate({"system": {"summary": summary}}), snapshots, catalog, model())
    keep(name, result)
    assert all(t["status"] == "screened" for t in result["alert_screen"]["topics"])
    passages = {p["id"]: p for p in result["passages"]}
    for alert in result["alerts"]:
        assert alert["status"] == "alert_candidate"
        assert any(alert["topic"] in passages[c["passage_id"]]["alert_topics"] for c in alert["citations"])


def test_dialogue_returns_at_least_one_unlinked_draft():
    result = turn(
        TurnRequest.model_validate(
            {"system": SYSTEM, "concern": "診療データは意図した場所に正しく保存される？"}
        ),
        model(),
    )
    keep("turn", result)
    assert result["status"] == "draft"
    assert len(result["aspects"]) >= 1
    assert all(a["aspect"]["trial_checks"] == [] for a in result["aspects"])


def test_explain_returns_one_explanation_per_aspect_and_keeps_statuses():
    request = {
        "check_text": "架空の患者のSOAPを保存し、開き直しても同じ内容を読める",
        "verdict": "satisfied",
        "verification_passed": False,
        "coverage": {
            "status": "partial",
            "summary": "登録した2件のうち1件を観測した。残りは未確認",
            "aspects": [
                {
                    "id": "p1",
                    "text": "SOAPが試験用DBに保存される",
                    "observation_label": "DBの行",
                    "status": "observed",
                    "status_label": "麦漆が観測した",
                    "detail": "判定条件 soap-row: 期待どおり",
                },
                {
                    "id": "p2",
                    "text": "診療データが外部へ送信されない",
                    "observation_label": "外部の送信先",
                    "status": "unsupported",
                    "status_label": "基盤が観測できない",
                    "detail": "外部の送信先は基盤が観測できない",
                },
            ],
        },
    }
    result = explain(ExplainRequest.model_validate(request), model())
    keep("explain", result)
    assert [a["id"] for a in result["aspects"]] == ["p1", "p2"]
    assert [a["status"] for a in result["aspects"]] == ["observed", "unsupported"]
    assert all(a["explanation"] for a in result["aspects"])
    assert result["verification_passed"] is False


# 架空の特許公報（実在の特許ではない）。
FICTIONAL_GAZETTE = """【書類名】特許請求の範囲
【請求項１】
利用者が入力した症状を受け付ける受付部と、前記症状から疾患の候補を順位付けて表示する表示部と、を備える架空の支援装置。
【請求項２】
前記表示部は、市販薬の名称と服用の方法を併せて表示する、請求項１に記載の架空の支援装置。
【請求項３】
利用者の脈拍を測定する測定部を更に備える、請求項１に記載の架空の支援装置。
"""


def test_patent_claims_are_mapped_and_pass_the_server_checks(corpus, tmp_path):
    """架空の公報と架空のアプリの説明で、構成要件の対応の候補がサーバーの検証を通って返る。当たり外れは判定しない。"""
    from mugiurushi_ai.patents import CompareRequest, compare

    gazette = tmp_path / "gazette.txt"
    gazette.write_text(FICTIONAL_GAZETTE, encoding="utf-8")
    record = corpus_module.ingest_patent(corpus, "特許第0000001号（架空）", gazette)
    result = compare(
        CompareRequest.model_validate(
            {"system": {"summary": SYMPTOM_APP}, "patent_ids": [record.document_id]}
        ),
        corpus_module.load_snapshots(corpus),
        corpus_module.load_catalog(corpus),
        model(),
    )
    keep("patents", result)
    assert len(result["claims"]) >= 1
    for claim in result["claims"]:
        assert claim["summary"] in ("all_elements_candidates", "element_not_found", "unclear")
        assert claim["citation"]["sha256"] == record.sha256
