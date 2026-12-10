import pytest

from domaid_ai import corpus as corpus_module
from domaid_ai.flow import AskRequest, FlowError, PlanRequest, ask, plan
from domaid_ai.llm import FakeModel
from domaid_ai.scan import ScanRequest, priority, scan

SYSTEM = {
    "summary": "架空の診療所のタスク管理。職員がログインして患者ごとのタスクを追加する。",
    "excerpts": [{"ref": "app/auth.py", "text": "def login(): ..."}],
}


def test_priority_is_a_fixed_rule_from_relevance_and_personal_data():
    assert priority("likely", True) == "high"
    assert priority("likely", False) == "medium"
    assert priority("possible", True) == "medium"
    assert priority("unclear", False) == "low"


def test_scan_returns_hearing_questions_and_rule_based_priority(corpus):
    model = FakeModel(
        {
            "findings": [
                {
                    "requirement": "アクセスログに個人情報を含めない",
                    "citations": ["synthetic-main:p1:1"],
                    "relevance": "likely",
                    "system_refs": [],
                    "verification": {"method": "container_log", "how": "ログを読む"},
                    "unknowns": [],
                    "personal_data": True,
                }
            ],
            "not_covered": [],
            "questions": [
                {
                    "text": "職員ごとに担当患者は決まっていますか",
                    "why": "閲覧範囲の試験に使う",
                    "options": ["はい", "いいえ"],
                }
            ],
        }
    )
    request = ScanRequest.model_validate(
        {"system": SYSTEM, "answers": [{"question": "院外から使いますか", "answer": "院内だけ"}]}
    )
    result = scan(request, corpus_module.load_snapshots(corpus), corpus_module.load_catalog(corpus), model)
    finding = result["findings"][0]
    assert finding["priority"] == "high" and finding["personal_data"] is True
    # 移行の間は旧名でも同じ値を返す。
    assert finding["patient_data"] is True
    citation = finding["citations"][0]
    assert citation["source_id"] == "synthetic"
    assert (citation["domain"], citation["domain_label"]) == ("medical", "医療")
    assert (citation["group"], citation["group_label"]) == ("synthetic-group", "合成の分類")
    assert result["groups"] == [{"id": "synthetic-group", "label": "合成の分類"}]
    assert result["sources"][0]["domain"] == "medical" and result["sources"][0]["group"] == "synthetic-group"
    # モデルには、断片ごとに文書の分野を渡す。
    assert {p["domain"] for p in model.calls[0]["payload"]["passages"]} == {"医療"}
    assert result["questions"] == [
        {
            "id": "q1",
            "text": "職員ごとに担当患者は決まっていますか",
            "why": "閲覧範囲の試験に使う",
            "options": ["はい", "いいえ"],
        }
    ]
    assert model.calls[0]["payload"]["answers"] == [{"question": "院外から使いますか", "answer": "院内だけ"}]


def test_ask_answers_only_from_passages_and_returns_citations(corpus):
    snapshots, catalog = corpus_module.load_snapshots(corpus), corpus_module.load_catalog(corpus)
    model = FakeModel({"answer": "閲覧できる者を限定します。", "citations": ["synthetic-main:p1:1"]})
    result = ask(AskRequest(question="アクセスログに個人情報を含めてよいですか"), snapshots, catalog, model)
    assert (
        result["grounded"]
        and result["citations"][0]["sha256"] == corpus_module.records(corpus)["synthetic-main"].sha256
    )
    with pytest.raises(FlowError):
        ask(
            AskRequest(question="アクセスログ"),
            snapshots,
            catalog,
            FakeModel({"answer": "x", "citations": ["made-up"]}),
        )


def finding_ids(*ids):
    return [{"id": i, "requirement": f"要求{i}"} for i in ids]


def test_plan_groups_findings_and_rejects_unknown_or_duplicated_ones():
    good = {
        "tests": [
            {
                "name": "別の職員での操作",
                "kind": "browser",
                "finding_ids": ["f1", "f2"],
                "steps": ["職員2でログインする"],
                "pass": ["表示されない"],
                "observation": "browser_text",
            },
        ],
        "not_planned": [{"finding_id": "f3", "reason": "本番の構成による"}],
    }
    result = plan(
        PlanRequest.model_validate({"system": SYSTEM, "findings": finding_ids("f1", "f2", "f3")}),
        FakeModel(good),
    )
    assert (
        result["tests"][0]["finding_ids"] == ["f1", "f2"] and result["not_planned"][0]["finding_id"] == "f3"
    )
    assert result["status"] == "draft"
    for bad in [
        {**good["tests"][0], "finding_ids": ["f9"]},
        {**good["tests"][0], "observation": "code_inspection"},
        {**good["tests"][0], "steps": []},
    ]:
        with pytest.raises(FlowError):
            plan(
                PlanRequest.model_validate({"system": SYSTEM, "findings": finding_ids("f1", "f2")}),
                FakeModel({"tests": [bad], "not_planned": []}),
            )
    with pytest.raises(FlowError):
        plan(
            PlanRequest.model_validate({"system": SYSTEM, "findings": finding_ids("f1", "f2")}),
            FakeModel(
                {
                    "tests": [good["tests"][0], {**good["tests"][0], "name": "別", "finding_ids": ["f2"]}],
                    "not_planned": [],
                }
            ),
        )


def test_a_concern_candidate_reaches_the_model_with_its_source_and_guideline_ones_stay_as_before():
    model = FakeModel(
        {
            "tests": [
                {
                    "name": "番号がログに出ないこと",
                    "kind": "browser",
                    "finding_ids": ["f1", "c-1"],
                    "steps": ["架空の番号で登録する"],
                    "pass": ["ログに番号が出ない"],
                    "observation": "container_log",
                }
            ],
            "not_planned": [],
        }
    )
    findings = [
        {"id": "f1", "requirement": "要求f1"},
        {"id": "c-1", "requirement": "次のことが起きていないこと：番号がログに出る", "source": "concern"},
    ]
    result = plan(PlanRequest.model_validate({"system": SYSTEM, "findings": findings}), model)
    assert result["tests"][0]["finding_ids"] == ["f1", "c-1"]
    sent = model.calls[0]["payload"]["findings"]
    assert sent[0] == {"id": "f1", "requirement": "要求f1", "how": ""}, "ガイドラインの候補の形は変えない"
    assert sent[1]["source"] == "concern"
    assert "懸念が起きていないことを確かめる試験" in model.calls[0]["instructions"]
    with pytest.raises(ValueError):
        PlanRequest.model_validate({"system": SYSTEM, "findings": [{**findings[1], "source": "other"}]})


def test_concern_evidence_reaches_the_model_only_when_given():
    answer = {
        "tests": [
            {
                "name": "番号がログに出ないこと",
                "kind": "browser",
                "finding_ids": ["c-1"],
                "steps": ["架空の番号で登録する"],
                "pass": ["ログに番号が出ない"],
                "observation": "container_log",
            }
        ],
        "not_planned": [],
    }
    concern = {
        "id": "c-1",
        "requirement": "次のことが起きていないこと：番号がログに出る",
        "source": "concern",
    }
    evidence = [{"ref": "app/patient.py:2-2", "text": "1: def save(p):\n2:     log(p.national_id)"}]
    # 照合をしていない場合は、読んだファイルの抜粋がなく、根拠の行の抜粋だけがある。
    model = FakeModel(answer)
    plan(
        PlanRequest.model_validate(
            {"system": {**SYSTEM, "excerpts": []}, "findings": [concern], "evidence": evidence}
        ),
        model,
    )
    assert model.calls[0]["payload"]["evidence"] == evidence
    assert "payload.evidence" in model.calls[0]["instructions"]
    assert "@コミット" in model.calls[0]["instructions"], "前のコミットの行を示す参照の意味を伝える"
    # 根拠の行がないときは、これまでと同じ形で渡す。
    model = FakeModel(answer)
    plan(PlanRequest.model_validate({"system": SYSTEM, "findings": [concern]}), model)
    assert "evidence" not in model.calls[0]["payload"]


RUN = {"runtime": "python3", "entrypoints": ["monshin.py"]}


def _cli_test(trial, kind="cli"):
    return {
        "tests": [
            {
                "name": "権限のない職員で回答を開く",
                "kind": kind,
                "finding_ids": ["f1"],
                "steps": ["受付の職員として回答を表示する"],
                "pass": ["回答の内容が表示されない"],
                "observation": "readback_output",
                "trial": trial,
                "trial_note": "",
            }
        ],
        "not_planned": [],
    }


GOOD_TRIAL = {
    "entrypoint": "monshin.py",
    "args": ["--dir", ".", "answer", "P001", "{{test_value}}"],
    "storage": "answers.tsv",
    "readback": {"entrypoint": "monshin.py", "args": ["--dir", ".", "--user", "reception", "show", "P001"]},
    "checks": [
        {"id": "c1", "scope": "回答の保存", "method": "exit_code", "expect": "zero", "text": "無視される"},
        {
            "id": "c2",
            "scope": "権限のない職員に出ない",
            "method": "readback_output",
            "expect": "not_contains",
            "text": "{{test_value}}",
        },
    ],
    "links": [{"finding_id": "f1", "check_ids": ["c2"]}],
}


def test_a_plan_with_a_run_target_asks_for_and_returns_a_checked_trial():
    model = FakeModel(_cli_test(GOOD_TRIAL))
    result = plan(
        PlanRequest.model_validate({"system": SYSTEM, "findings": finding_ids("f1"), "run": RUN}), model
    )
    trial = result["tests"][0]["trial"]
    assert trial["entrypoint"] == "monshin.py" and trial["checks"][0]["text"] is None
    assert trial["links"] == [{"finding_id": "f1", "check_ids": ["c2"]}]
    assert "trial_note" not in result["tests"][0]
    assert model.calls[0]["payload"]["run"] == RUN
    assert "trial" in model.calls[0]["schema"]["properties"]["tests"]["items"]["properties"]


def test_a_note_on_a_usable_trial_is_returned_with_the_trial_and_the_rules_are_in_the_instructions():
    answer = _cli_test(GOOD_TRIAL)
    answer["tests"][0]["trial_note"] = "この試験では確かめない範囲：医師による表示"
    model = FakeModel(answer)
    result = plan(
        PlanRequest.model_validate({"system": SYSTEM, "findings": finding_ids("f1"), "run": RUN}), model
    )
    assert result["tests"][0]["trial"]["entrypoint"] == "monshin.py"
    assert result["tests"][0]["trial_note"] == "この試験では確かめない範囲：医師による表示"
    instructions = model.calls[0]["instructions"]
    # domaidの実行と対応づけの規則を、案を作る側に伝える（伝えないと、設定を作れない案や、要求と関係の薄い条件だけの対応になる）。
    for rule in (
        "操作1回",
        "読み出し1回",
        "payload.answers",
        "method が同じもの",
        "exit_code の条件は対応づけられません",
    ):
        assert rule in instructions, rule


def test_a_plan_without_a_run_target_keeps_the_old_shape():
    model = FakeModel(_cli_test(None))
    result = plan(PlanRequest.model_validate({"system": SYSTEM, "findings": finding_ids("f1")}), model)
    assert "trial" not in result["tests"][0] and "run" not in model.calls[0]["payload"]
    assert "trial" not in model.calls[0]["schema"]["properties"]["tests"]["items"]["properties"]


@pytest.mark.parametrize(
    "change",
    [
        {"entrypoint": "other.py"},
        {"storage": "../outside.tsv"},
        {"storage": "/tmp/x"},
        {"checks": [GOOD_TRIAL["checks"][0]]},
        {"checks": [{**GOOD_TRIAL["checks"][1], "method": "browser_text"}]},
        {"checks": [{**GOOD_TRIAL["checks"][1], "text": ""}]},
        {"readback": None},
        {"links": [{"finding_id": "f9", "check_ids": ["c2"]}]},
        {"links": [{"finding_id": "f1", "check_ids": ["c9"]}]},
        {"links": []},
        {"args": ["x"] * 41},
    ],
)
def test_an_unusable_trial_is_dropped_with_a_reason_and_the_plan_is_kept(change):
    result = plan(
        PlanRequest.model_validate({"system": SYSTEM, "findings": finding_ids("f1"), "run": RUN}),
        FakeModel(_cli_test({**GOOD_TRIAL, **change})),
    )
    assert result["tests"][0]["trial"] is None and result["tests"][0]["trial_note"]


def test_a_trial_on_a_non_cli_test_is_not_used():
    result = plan(
        PlanRequest.model_validate({"system": SYSTEM, "findings": finding_ids("f1"), "run": RUN}),
        FakeModel(_cli_test(GOOD_TRIAL, kind="browser")),
    )
    assert result["tests"][0]["trial"] is None


def test_a_run_target_rejects_unknown_runtimes_and_fields():
    for run in [
        {"runtime": "node", "entrypoints": ["a.js"]},
        {**RUN, "extra": 1},
        {"runtime": "python3", "entrypoints": []},
    ]:
        with pytest.raises(ValueError):
            PlanRequest.model_validate({"system": SYSTEM, "findings": finding_ids("f1"), "run": run})


COMMON_TEXT = "# 合成のWeb基準（試験用）\n\nログイン画面は、患者や利用者の認証に失敗した回数を記録し、続けて失敗した利用者を一時的に止める。\n"
NO_FINDINGS = {"findings": [], "not_covered": [], "questions": []}


@pytest.fixture
def corpus_with_common(corpus, tmp_path):
    import json

    catalog = json.loads((corpus / "catalog.json").read_text(encoding="utf-8"))
    catalog["sources"].append(
        {
            "id": "synthetic-web",
            "title": "合成のWeb基準",
            "publisher": "試験",
            "kind": "security_standard",
            "domain": "common",
            "group": "synthetic-group",
            "license_note": "試験用の架空の文書",
            "documents": [
                {"id": "synthetic-web-main", "listed_title": "合成のWeb基準", "checked_on": "2026-12-10"}
            ],
        }
    )
    (corpus / "catalog.json").write_text(json.dumps(catalog, ensure_ascii=False), encoding="utf-8")
    source = tmp_path / "web.md"
    source.write_text(COMMON_TEXT, encoding="utf-8")
    corpus_module.ingest(corpus, "synthetic-web-main", source)
    return corpus


def run_scan(corpus, body):
    model = FakeModel(NO_FINDINGS)
    request = ScanRequest.model_validate({"system": SYSTEM, **body})
    result = scan(request, corpus_module.load_snapshots(corpus), corpus_module.load_catalog(corpus), model)
    passed = {p["id"].split(":")[0] for p in model.calls[0]["payload"]["passages"]} if model.calls else set()
    return result, passed


def test_traits_keep_domain_documents_out_unless_their_condition_matches(corpus_with_common):
    # 説明は「患者」を含み、語の重なりだけなら医療の文書も選ばれる。
    _, passed = run_scan(corpus_with_common, {})
    assert passed == {"synthetic-main", "synthetic-web-main"}

    result, passed = run_scan(corpus_with_common, {"traits": []})
    assert passed == {"synthetic-web-main"}
    assert result["traits"] == []
    status = {s["source_id"]: s for s in result["sources"]}
    assert status["synthetic"]["status"] == "not_applicable"
    assert "診療や健康に関する情報を扱う" in status["synthetic"]["status_label"]
    assert status["synthetic"]["applies_when"] == ["health_data"]
    assert status["synthetic-web"]["status"] == "used"

    result, passed = run_scan(corpus_with_common, {"traits": ["health_data"]})
    assert passed == {"synthetic-main", "synthetic-web-main"}
    assert {s["status"] for s in result["sources"]} == {"used"}

    # 条件に当てはまらない特徴だけでは、医療の文書は候補にならない。
    _, passed = run_scan(corpus_with_common, {"traits": ["payment"]})
    assert passed == {"synthetic-web-main"}


def test_source_ids_and_traits_cannot_be_given_together():
    with pytest.raises(ValueError):
        ScanRequest.model_validate({"system": SYSTEM, "source_ids": ["synthetic"], "traits": []})
