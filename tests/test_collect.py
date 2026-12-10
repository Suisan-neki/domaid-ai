"""文書の収集（候補→サーバーの確かめ→人の了承）。偽のモデルと、取得の代わりの関数と、架空の文書だけを使う。"""

import json

import pytest
from fastapi.testclient import TestClient

from domaid_ai import corpus as corpus_module
from domaid_ai.collect import (
    ApproveRequest,
    CollectError,
    ProposeRequest,
    approve,
    propose,
    title_found,
)
from domaid_ai.llm import FakeModel
from domaid_ai.server import create_app

TOKEN = "t" * 32
GOOD = "https://www.example.go.jp/docs/card.md"
DOC = "# 架空の決済セキュリティ手引き（試験用）\n\nカード番号は保存しない。\n\n決済の画面は TLS で送る。\n"


@pytest.fixture
def allowed(corpus):
    path = corpus / "catalog.json"
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw["collect"] = {"allowed_hosts": ["go.jp"], "note": "試験"}
    path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    return corpus


class Fetch:
    def __init__(self, pages=None):
        self.pages = pages or {GOOD: DOC.encode()}
        self.urls = []

    def __call__(self, url):
        self.urls.append(url)
        if url not in self.pages:
            raise OSError(f"{url} を取得できません（HTTP 404）")
        return self.pages[url]


def candidate(url=GOOD, title="架空の決済セキュリティ手引き", target="payment"):
    return {
        "target": target,
        "title": title,
        "publisher": "架空の省",
        "url": url,
        "page_url": "",
        "why": "決済",
    }


def test_the_model_searches_only_allowed_hosts_and_the_server_checks_each_candidate(allowed):
    model = FakeModel(
        {
            "candidates": [
                candidate(),
                candidate(url="https://evil.example.com/x.md"),
                candidate(url="https://www.example.go.jp/missing.md"),
                candidate(url="https://www.example.go.jp/docs/card.md?x", title="まったく別の題名です"),
                candidate(target="unknown-target"),
            ],
            "not_found": [],
        }
    )
    fetch = Fetch({GOOD: DOC.encode(), f"{GOOD}?x": DOC.encode()})
    result = propose(
        ProposeRequest(summary="架空の通販", traits=["payment"]),
        corpus_module.load_catalog(allowed),
        model,
        fetch,
    )
    assert model.calls[0]["web_search"].allowed_domains == ("go.jp",)
    assert model.calls[0]["payload"]["targets"] == [{"id": "payment", "label": "決済の情報を扱う"}]
    statuses = [(c["url"], c["check"]["status"]) for c in result["candidates"]]
    assert statuses == [
        (GOOD, "verified"),
        ("https://evil.example.com/x.md", "rejected"),
        ("https://www.example.go.jp/missing.md", "rejected"),
        (f"{GOOD}?x", "rejected"),
    ]
    # 許可の一覧にないホストは取得しない。
    assert "https://evil.example.com/x.md" not in fetch.urls
    assert result["candidates"][0]["check"]["sha256"]


def test_traits_that_already_have_documents_are_not_searched(allowed):
    model = FakeModel()
    result = propose(
        ProposeRequest(traits=["health_data"]), corpus_module.load_catalog(allowed), model, Fetch()
    )
    assert model.calls == [] and result["candidates"] == []
    assert result["skipped"][0]["reason"] == "already_covered"


def test_unknown_traits_and_empty_requests_are_refused(allowed):
    catalog = corpus_module.load_catalog(allowed)
    with pytest.raises(CollectError):
        propose(ProposeRequest(traits=["nope"]), catalog, FakeModel(), Fetch())
    with pytest.raises(CollectError):
        propose(ProposeRequest(), catalog, FakeModel(), Fetch())


def test_approving_adds_a_collected_source_once_and_ingests_the_checked_text(allowed):
    request = ApproveRequest(
        url=GOOD,
        title="架空の決済セキュリティ手引き",
        publisher="架空の省",
        traits=["payment"],
        approved_by="試験者",
    )
    fetch = Fetch()
    added = approve(request, allowed, fetch)
    assert added["status"] == "added"
    catalog = corpus_module.load_catalog(allowed)
    source = next(s for s in catalog.sources if s.id == added["source_id"])
    assert source.origin == "collected" and source.applies_when == ["payment"]
    assert source.collected["approved_by"] == "試験者"
    assert catalog.domains["collected"] and any(g.id == "collected" for g in catalog.groups)
    assert added["document_id"] in corpus_module.records(allowed)
    again = approve(request, allowed, fetch)
    assert again["status"] == "already_listed" and again["source_id"] == added["source_id"]
    assert len(corpus_module.load_catalog(allowed).sources) == len(catalog.sources)


def test_approving_can_add_a_new_trait_for_a_feature_outside_the_catalog(allowed):
    request = ApproveRequest(
        url=GOOD,
        title="架空の決済セキュリティ手引き",
        publisher="架空の省",
        new_trait={"id": "minors", "label": "子どもの情報を扱う"},
        approved_by="試験者",
    )
    added = approve(request, allowed, Fetch())
    catalog = corpus_module.load_catalog(allowed)
    assert any(t.id == "minors" for t in catalog.traits)
    source = next(s for s in catalog.sources if s.id == added["source_id"])
    assert source.applies_when == ["minors"]


@pytest.mark.parametrize(
    ("url", "title"),
    [
        ("https://evil.example.com/card.md", "架空の決済セキュリティ手引き"),
        ("http://www.example.go.jp/docs/card.md", "架空の決済セキュリティ手引き"),
        (GOOD, "まったく別の題名です"),
    ],
)
def test_approving_rechecks_the_host_and_the_title(allowed, url, title):
    before = (allowed / "catalog.json").read_text(encoding="utf-8")
    request = ApproveRequest(url=url, title=title, publisher="p", traits=["payment"], approved_by="試験者")
    with pytest.raises(CollectError):
        approve(request, allowed, Fetch({url: DOC.encode()}))
    assert (allowed / "catalog.json").read_text(encoding="utf-8") == before


def test_title_matching_ignores_spacing_width_and_brackets():
    assert title_found(
        "ＥＣサイト構築・運用セキュリティガイドライン（第2版）",
        "EC サイト構築 運用セキュリティ\nガイドライン",
    )
    assert not title_found("別の文書", "EC サイト構築")


def test_http_routes(allowed):
    model = FakeModel({"candidates": [candidate()], "not_found": []})
    c = TestClient(create_app(token=TOKEN, corpus=allowed, model=model, fetch=Fetch()))
    h = {"X-Domaid-AI-Token": TOKEN}
    r = c.post("/v1/sources/propose", headers=h, json={"traits": ["payment"]})
    assert r.status_code == 200 and r.json()["candidates"][0]["check"]["status"] == "verified"
    assert c.post("/v1/sources/propose", headers=h, json={"traits": ["nope"]}).status_code == 422
    body = {
        "url": GOOD,
        "title": "架空の決済セキュリティ手引き",
        "publisher": "架空の省",
        "traits": ["payment"],
        "approved_by": "試験者",
    }
    r = c.post("/v1/sources/collected", headers=h, json=body)
    assert r.status_code == 200 and r.json()["status"] == "added"
    sources = c.get("/v1/sources", headers=h).json()["sources"]
    assert any(s["origin"] == "collected" for s in sources)
    no_model = TestClient(create_app(token=TOKEN, corpus=allowed, model=None, fetch=Fetch()))
    assert no_model.post("/v1/sources/propose", headers=h, json={"traits": ["payment"]}).status_code == 503
