"""PostgreSQL の保存先の試験。DOMAID_AI_TEST_DATABASE_URL を設定したときだけ動かす（CI では設定する）。

試験のたびに public スキーマを作り直すので、消えてよい試験用のデータベースを指定する。
"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from test_collect import DOC, GOOD, TOKEN, Fetch

from domaid_ai import corpus as corpus_module
from domaid_ai.collect import ApproveRequest, approve
from domaid_ai.corpus import Source
from domaid_ai.server import create_app
from domaid_ai.store import FileStore, PostgresStore, open_store, store_of

URL = os.environ.get("DOMAID_AI_TEST_DATABASE_URL")
needs_postgres = pytest.mark.skipif(not URL, reason="DOMAID_AI_TEST_DATABASE_URL が未設定")


@pytest.fixture
def database():
    import psycopg

    with psycopg.connect(URL, autocommit=True) as conn:
        conn.execute("DROP SCHEMA public CASCADE")
        conn.execute("CREATE SCHEMA public")
    return URL


@pytest.fixture
def stock(allowed):
    """ファイルに取り込んだ断片は使わず、一覧（ストック）だけを持つディレクトリ。"""
    for snapshot in (allowed / "data").glob("*/snapshot.json"):
        snapshot.unlink()
    return allowed


def request(**changes):
    values = dict(
        url=GOOD,
        title="架空の決済セキュリティ手引き",
        publisher="架空の省",
        traits=["payment"],
        approved_by="試験者",
    )
    return ApproveRequest(**{**values, **changes})


def test_without_a_database_url_the_files_are_used(tmp_path):
    assert isinstance(open_store(tmp_path, None), FileStore)
    assert isinstance(store_of(tmp_path), FileStore)


@needs_postgres
def test_migrations_apply_once_even_when_two_servers_start(database, stock):
    first = PostgresStore(database, stock)
    second = PostgresStore(database, stock)
    assert first.migrate() == [] and second.migrate() == []


@needs_postgres
def test_ingested_chunks_are_kept_in_the_database_and_replaced_as_a_whole(database, stock, tmp_path):
    store = PostgresStore(database, stock)
    document = tmp_path / "doc.md"
    document.write_text("# 合成の安全管理ガイド\n\n一つめの段落。\n", encoding="utf-8")
    first = corpus_module.ingest(store, "synthetic-main", document)
    # 別のサーバー（別の接続）からも同じものが読める。ディスクには何も書かない。
    seen = PostgresStore(database, stock).snapshots()
    assert seen["synthetic-main"].record == first
    assert [c.text for c in seen["synthetic-main"].chunks] == ["# 合成の安全管理ガイド\n一つめの段落。"]
    assert not list((stock / "data").glob("*/snapshot.json"))

    document.write_text("# 合成の安全管理ガイド\n\n" + "\n\n".join(["段落。" * 300] * 3), encoding="utf-8")
    second = corpus_module.ingest(store, "synthetic-main", document)
    snapshot = store.snapshots()["synthetic-main"]
    assert snapshot.record == second and second.sha256 != first.sha256
    assert len(snapshot.chunks) == second.chunks > 1


@needs_postgres
def test_approved_sources_go_to_the_database_and_the_stock_file_is_not_changed(database, stock):
    before = (stock / "catalog.json").read_text(encoding="utf-8")
    store = PostgresStore(database, stock)
    added = approve(request(), store, Fetch())
    assert added["status"] == "added"
    assert (stock / "catalog.json").read_text(encoding="utf-8") == before

    other_server = PostgresStore(database, stock)
    catalog = other_server.catalog()
    source = next(s for s in catalog.sources if s.id == added["source_id"])
    assert source.origin == "collected" and source.applies_when == ["payment"]
    assert added["document_id"] in other_server.snapshots()
    assert approve(request(), other_server, Fetch())["status"] == "already_listed"
    assert len(other_server.catalog().sources) == len(catalog.sources)

    trait = approve(
        request(
            url="https://www.example.go.jp/docs/kids.md",
            traits=[],
            new_trait={"id": "minors", "label": "子ども"},
        ),
        store,
        Fetch({"https://www.example.go.jp/docs/kids.md": DOC.encode()}),
    )
    assert trait["status"] == "added"
    assert any(t.id == "minors" for t in other_server.catalog().traits)


@needs_postgres
def test_the_same_url_approved_at_once_by_two_servers_is_added_once(database, stock):
    stores = [PostgresStore(database, stock) for _ in range(4)]
    template = stores[0].catalog()
    results: list[Source | None] = []
    barrier = threading.Barrier(len(stores))

    def add(store, n):
        source = Source(
            id=f"collected-race-{n}",
            title="架空",
            publisher="架空",
            kind="collected",
            domain="collected",
            group="collected",
            applies_when=["payment"],
            license_note="試験",
            documents=[],
            origin="collected",
            collected={"url": GOOD},
        )
        barrier.wait()
        results.append(store.add_collected(source, None))

    threads = [threading.Thread(target=add, args=(s, n)) for n, s in enumerate(stores)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sum(r is None for r in results) == 1
    added = [s for s in stores[0].catalog().sources if s.collected and s.collected.get("url") == GOOD]
    assert len(added) == 1 and len(template.sources) + 1 == len(stores[0].catalog().sources)


@needs_postgres
def test_the_server_reads_and_writes_through_the_database(database, stock):
    client = TestClient(
        create_app(token=TOKEN, corpus=PostgresStore(database, stock), model=None, fetch=Fetch())
    )
    headers = {"X-Domaid-AI-Token": TOKEN}
    assert client.get("/v1/health", headers=headers).json()["storage"] == "postgres"
    response = client.post(
        "/v1/sources/collected", headers=headers, json=json.loads(request().model_dump_json())
    )
    assert response.status_code == 200 and response.json()["status"] == "added"
    listed = client.get("/v1/sources", headers=headers).json()["sources"]
    assert any(s["origin"] == "collected" and s["documents"][0]["ingested"] for s in listed)


def test_a_file_store_is_used_for_a_directory(allowed):
    assert store_of(Path(allowed)).catalog() == corpus_module.load_catalog(allowed)
