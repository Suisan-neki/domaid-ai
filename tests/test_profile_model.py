"""モデルによる特徴の推定（/v1/profile の use_model）。偽のモデルと架空の資料だけを使う。"""

from domaid_ai import corpus as corpus_module
from domaid_ai.llm import FakeModel, ModelError
from domaid_ai.profile import Excerpt, Manifest, ProfileRequest, material, profile

REQUEST = ProfileRequest(
    summary="小学校の連絡帳アプリ。\n保護者が欠席の連絡を送る。",
    paths=["src/payments/stripe.ts", "README.md"],
    manifests=[Manifest(path="package.json", text='{\n  "dependencies": {"stripe": "1"}\n}')],
    excerpts=[Excerpt(ref="src/students.ts", text="type Student = {\n  name: string\n  grade: number\n}")],
    use_model=True,
)


def answer(**overrides):
    base = {
        "traits": [
            {
                "id": "payment",
                "evidence": [{"ref": "package.json", "start": 2, "end": 2, "why": "決済の依存"}],
            }
        ],
        "other_features": [
            {
                "label": "子どもの情報を扱う",
                "why": "児童の氏名と学年",
                "evidence": [{"ref": "src/students.ts", "start": 1, "end": 3, "why": "児童の型"}],
            }
        ],
        "questions": [{"text": "保護者以外も使うか", "why": "利用者の範囲", "options": ["はい", "いいえ"]}],
    }
    return {**base, **overrides}


def test_without_use_model_nothing_is_sent_to_the_model(corpus):
    model = FakeModel()
    result = profile(
        REQUEST.model_copy(update={"use_model": False}), corpus_module.load_catalog(corpus), model
    )
    assert model.calls == [] and result["method"] == "rules"
    assert result["model"] == {"status": "not_requested"}


def test_a_trait_found_by_both_is_high_and_evidence_lines_are_copied_from_the_material(corpus):
    model = FakeModel(answer())
    result = profile(REQUEST, corpus_module.load_catalog(corpus), model)
    assert result["method"] == "rules+model" and result["model"]["status"] == "used"
    [trait] = result["traits"]
    assert (
        trait["id"] == "payment" and trait["found_by"] == ["rules", "model"] and trait["confidence"] == "high"
    )
    assert trait["model_evidence"][0]["lines"] == ['  "dependencies": {"stripe": "1"}']
    [feature] = result["other_features"]
    assert (
        feature["label"] == "子どもの情報を扱う" and feature["evidence"][0]["lines"][0] == "type Student = {"
    )
    assert result["questions"][0]["options"] == ["はい", "いいえ"]
    # 決済の文書は一覧にないので、集める対象として示す。
    assert result["uncovered_traits"] == [{"id": "payment", "label": "決済の情報を扱う"}]
    sent = model.calls[0]["payload"]
    assert {m["ref"] for m in sent["material"]} == {"summary", "paths", "package.json", "src/students.ts"}
    assert sent["rules"][0]["id"] == "payment"


def test_a_model_only_trait_is_low_and_selects_its_sources(corpus):
    model = FakeModel(
        answer(
            traits=[
                {
                    "id": "health_data",
                    "evidence": [{"ref": "summary", "start": 2, "end": 2, "why": "欠席の理由"}],
                }
            ]
        )
    )
    result = profile(REQUEST, corpus_module.load_catalog(corpus), model)
    by_id = {t["id"]: t for t in result["traits"]}
    assert by_id["health_data"]["found_by"] == ["model"] and by_id["health_data"]["confidence"] == "low"
    assert by_id["payment"]["found_by"] == ["rules"]
    assert "synthetic" in result["sources"]["applicable"]


def test_traits_and_features_whose_evidence_is_not_in_the_material_are_dropped(corpus):
    bad = [
        {"ref": "src/other.ts", "start": 1, "end": 1, "why": "渡していない資料"},
        {"ref": "package.json", "start": 2, "end": 9, "why": "範囲の外"},
    ]
    model = FakeModel(
        answer(
            traits=[{"id": "health_data", "evidence": bad}],
            other_features=[{"label": "子ども", "why": "", "evidence": bad}],
        )
    )
    result = profile(REQUEST, corpus_module.load_catalog(corpus), model)
    assert [t["id"] for t in result["traits"]] == ["payment"]
    assert result["other_features"] == []
    assert {d["kind"] for d in result["model"]["dropped"]} == {"trait", "feature"}


class Failing:
    name = "failing"

    def complete(self, **_):
        raise ModelError("モデルの呼び出しに失敗しました: APITimeoutError")


def test_when_the_model_fails_or_is_missing_the_rules_result_is_returned(corpus):
    catalog = corpus_module.load_catalog(corpus)
    failed = profile(REQUEST, catalog, Failing())
    assert failed["method"] == "rules" and failed["model"]["status"] == "failed"
    assert [t["id"] for t in failed["traits"]] == ["payment"]
    missing = profile(REQUEST, catalog, None)
    assert missing["model"]["status"] == "not_configured"


def test_material_with_the_same_ref_twice_keeps_only_the_first():
    request = ProfileRequest(excerpts=[Excerpt(ref="a", text="1"), Excerpt(ref="a", text="2")])
    lines, truncated = material(request)
    assert lines == {"a": ["1"]} and truncated == ["a"]
