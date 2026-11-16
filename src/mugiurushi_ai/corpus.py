"""照合に使う文書の一覧（catalog.json）と、取り込んだ断片。

取り込みは公開元（またはローカルのファイル）から行い、取得日・SHA-256・ページを記録する。
版の名称は取り込んだ文書を人が確認して記入し、ここでは推測しない。

法令は e-Gov 法令API から条ごとに取り込む。特許公報は、人が入手したファイルを運営者が取り込み、
請求項ごとの断片にする。特許公報の一覧（local-catalog.json）は取り込んだ本文と同じく corpus/data/ に置き、
リポジトリには入れない。
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import subprocess
import tempfile
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path

import httpx
from pydantic import BaseModel, Field

CHUNK_CHARS = 1200
SNAPSHOT = "snapshot.json"
MAX_DOCUMENT_BYTES = 64 * 1024 * 1024


class GitLocation(BaseModel):
    repository: str
    ref: str
    path: str


class EgovLocation(BaseModel):
    """e-Gov 法令API の法令ID（例: 医師法は 323AC0000000201）。"""

    law_id: str = Field(pattern=r"^[0-9A-Za-z]{10,40}$")


class Document(BaseModel):
    id: str
    listed_title: str
    url: str | None = None
    git: GitLocation | None = None
    egov: EgovLocation | None = None
    checked_on: str
    version: str | None = None
    fetch_note: str | None = None


class Source(BaseModel):
    id: str
    title: str
    publisher: str
    kind: str
    page_url: str | None = None
    license_note: str
    documents: list[Document] = Field(default_factory=list)
    # この出典を根拠にする注意の観点（alerts.TOPICS のID）。人が文書の内容を確認して記入する。
    alert_topics: list[str] = Field(default_factory=list)
    # 特許公報（kind が patent_publication）の公報番号。人が入力した値で、ここでは検証しない。
    patent_number: str | None = None


class Catalog(BaseModel):
    schema_version: int
    note: str
    sources: list[Source]

    def find(self, document_id: str) -> tuple[Source, Document]:
        for source in self.sources:
            for document in source.documents:
                if document.id == document_id:
                    return source, document
        raise KeyError(f"一覧にない文書です: {document_id}")


LOCAL_CATALOG = "local-catalog.json"
PATENT_KIND = "patent_publication"


def load_catalog(corpus: Path) -> Catalog:
    """リポジトリの一覧に、運営者が取り込んだ特許公報の一覧（corpus/data/local-catalog.json）を足す。"""
    catalog = Catalog.model_validate_json((corpus / "catalog.json").read_text(encoding="utf-8"))
    local = corpus / "data" / LOCAL_CATALOG
    if local.exists():
        extra = [Source.model_validate(s) for s in json.loads(local.read_text(encoding="utf-8"))["sources"]]
        known = {s.id for s in catalog.sources}
        if any(s.id in known for s in extra):
            raise ValueError(f"{local} に、リポジトリの一覧と同じIDの出典があります")
        catalog = catalog.model_copy(update={"sources": [*catalog.sources, *extra]})
    return catalog


@dataclass(frozen=True)
class Chunk:
    """文書の一部。id は `文書ID:p{ページ}:{連番}`。page は PDF のページ番号（1始まり）か、Markdownのファイル名。"""

    id: str
    source_id: str
    document_id: str
    page: str
    text: str


@dataclass(frozen=True)
class IngestRecord:
    document_id: str
    source_id: str
    origin: str
    sha256: str
    bytes: int
    fetched_at: str
    pages: int
    chunks: int
    first_lines: str


# 和文（かな・漢字・全角記号）。PDFの文字抽出では、和文の文字の間に空白が入ることがある。
_CJK = "\u3000-\u30ff\u3400-\u9fff\uf900-\ufaff\uff00-\uffef"
_CJK_GAP = re.compile(f"(?<=[{_CJK}])[ \t\u3000]+(?=[{_CJK}])")


def normalize(text: str) -> str:
    """和文の文字どうしの間の空白（改行以外）を詰める。英数字の語の間の空白は残す。"""
    return _CJK_GAP.sub("", text)


def split(text: str, size: int = CHUNK_CHARS) -> list[str]:
    """空白をまとめ、段落の切れ目を優先して size 文字以内に分ける。"""
    text = normalize(text)
    paragraphs = [re.sub(r"[ \t　]+", " ", p).strip() for p in re.split(r"\n\s*\n", text)]
    parts: list[str] = []
    current = ""
    for paragraph in filter(None, paragraphs):
        paragraph = re.sub(r"\s*\n\s*", " ", paragraph)
        while len(paragraph) > size:
            if current:
                parts.append(current)
                current = ""
            parts.append(paragraph[:size])
            paragraph = paragraph[size:]
        if len(current) + len(paragraph) + 1 > size and current:
            parts.append(current)
            current = ""
        current = f"{current}\n{paragraph}" if current else paragraph
    if current:
        parts.append(current)
    return parts


def pdf_pages(data: bytes) -> list[str]:
    from pypdf import PdfReader

    return [page.extract_text() or "" for page in PdfReader(io.BytesIO(data)).pages]


def fetch_url(url: str) -> bytes:
    # 環境のプロキシと証明書の設定に従う。リダイレクトは公開元の同じ文書への移動に限らないため追わない。
    with httpx.Client(timeout=120, follow_redirects=False, trust_env=True) as client:
        response = client.get(url)
    if response.status_code != 200:
        raise OSError(f"{url} を取得できません（HTTP {response.status_code}）")
    if len(response.content) > MAX_DOCUMENT_BYTES:
        raise OSError(f"{url} が上限（{MAX_DOCUMENT_BYTES}バイト）を超えます")
    return response.content


def git_markdown(location: GitLocation) -> list[tuple[str, str]]:
    """指定したタグまたはコミット（40桁の16進）の、指定ディレクトリの Markdown を（ファイル名、本文）で返す。"""
    with tempfile.TemporaryDirectory() as directory:
        run = lambda *args: subprocess.run(args, check=True, capture_output=True, timeout=600)  # noqa: E731
        if re.fullmatch(r"[0-9a-f]{40}", location.ref):
            # タグのない取得元は、コミットを指定して固定する。
            run("git", "init", "-q", directory)
            run("git", "-C", directory, "remote", "add", "origin", location.repository)
            run("git", "-C", directory, "sparse-checkout", "set", location.path)
            run(
                "git",
                "-C",
                directory,
                "fetch",
                "-q",
                "--depth",
                "1",
                "--filter=blob:none",
                "origin",
                location.ref,
            )
            run("git", "-C", directory, "checkout", "-q", "FETCH_HEAD")
        else:
            run(
                "git",
                "clone",
                "-q",
                "--depth",
                "1",
                "--branch",
                location.ref,
                "--filter=blob:none",
                "--sparse",
                location.repository,
                directory,
            )
            run("git", "-C", directory, "sparse-checkout", "set", location.path)
        root = Path(directory) / location.path
        return [(p.name, p.read_text(encoding="utf-8")) for p in sorted(root.glob("*.md"))]


def ingest(corpus: Path, document_id: str, file: Path | None = None) -> IngestRecord:
    """文書を取り込み、`corpus/data/<文書ID>/` に記録と断片を保存する。"""
    catalog = load_catalog(corpus)
    source, document = catalog.find(document_id)
    pages: list[tuple[str, str]]
    if file is not None:
        data = file.read_bytes()
        where = document.url or document.git or (document.egov and f"e-Gov {document.egov.law_id}")
        origin = f"file:{file.name}（運営者が取得したファイル。取得元: {where or '記録していない'}）"
        pages = _pages_of(file.name, data)
    elif document.url:
        data = fetch_url(document.url)
        origin = document.url
        pages = _pages_of(document.url, data)
    elif document.git:
        files = git_markdown(document.git)
        data = json.dumps(files, ensure_ascii=False).encode()
        origin = f"{document.git.repository}@{document.git.ref}:{document.git.path}"
        pages = files
    elif document.egov:
        url = f"{EGOV_LAW_DATA}/{document.egov.law_id}"
        data = fetch_url(url)
        revision, pages = egov_articles(data)
        origin = f"{url}（e-Gov の改正の版のID: {revision}）"
    else:
        raise ValueError(f"取得先のない文書です: {document_id}")
    if source.kind == PATENT_KIND:
        # 請求項は分けずに一つの断片にする（構成要件を請求項の本文と照らすため）。
        pages = patent_claims(pages)
        chunks = [
            Chunk(f"{document.id}:p{page}:1", source.id, document.id, page, text) for page, text in pages
        ]
    else:
        chunks = [
            Chunk(f"{document.id}:p{page}:{n}", source.id, document.id, page, text)
            for page, page_text in pages
            for n, text in enumerate(split(page_text), start=1)
        ]
    first = next((t for _, t in pages if t.strip()), "")
    record = IngestRecord(
        document_id=document.id,
        source_id=source.id,
        origin=origin,
        sha256=hashlib.sha256(data).hexdigest(),
        bytes=len(data),
        fetched_at=datetime.now(UTC).isoformat(timespec="seconds"),
        pages=len(pages),
        chunks=len(chunks),
        first_lines=" ".join(first.split())[:300],
    )
    # 取得記録と断片を一つのファイルにまとめ、一時ファイルから置き換える。読む側は、取得記録と断片が
    # 別の版になった状態を見ない。ここまでで失敗した場合は、以前の有効な版がそのまま残る。
    out = corpus / "data" / document.id
    out.mkdir(parents=True, exist_ok=True)
    # 一時ファイルは取り込みごとに別の名前にする（同じプロセスで並行して取り込んでも混ざらない）。
    with tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", dir=out, prefix=f".{SNAPSHOT}.", suffix=".tmp", delete=False
    ) as f:
        temporary = Path(f.name)
    try:
        temporary.write_text(
            json.dumps({"record": asdict(record), "chunks": [asdict(c) for c in chunks]}, ensure_ascii=False),
            encoding="utf-8",
        )
        os.replace(temporary, out / SNAPSHOT)
    finally:
        temporary.unlink(missing_ok=True)
    return record


EGOV_LAW_DATA = "https://laws.e-gov.go.jp/api/2/law_data"


def egov_articles(data: bytes) -> tuple[str, list[tuple[str, str]]]:
    """e-Gov 法令API（v2 の law_data）の応答から、本則の条を（条の見出し、本文）で返す。附則は含めない。

    返す一つ目の値は、応答の revision_info.law_revision_id（e-Gov が付けた改正の版のID）。
    """
    try:
        body = json.loads(data)
        revision = body["revision_info"]["law_revision_id"]
        root = body["law_full_text"]
    except (ValueError, KeyError, TypeError) as error:
        raise ValueError("e-Gov 法令API の応答の形ではありません") from error

    def find(node, tag):
        if isinstance(node, dict):
            if node.get("tag") == tag:
                yield node
                return
            for child in node.get("children", []):
                yield from find(child, tag)

    def text(node) -> str:
        if isinstance(node, str):
            return node
        # ルビ（Rt。傍点の「ヽ」など）は読みの補助で、条文の文字ではないため除く。
        if node.get("tag") == "Rt":
            return ""
        return "".join(text(c) for c in node.get("children", []))

    articles = []
    for main in find(root, "MainProvision"):
        for article in find(main, "Article"):
            parts = [c for c in article.get("children", []) if isinstance(c, dict)]
            title = next((text(c) for c in parts if c.get("tag") == "ArticleTitle"), "").strip()
            lines = [text(c).strip() for c in parts if c.get("tag") != "ArticleTitle"]
            if title:
                articles.append((title, "\n".join([title, *filter(None, lines)])))
    if not articles:
        raise ValueError("e-Gov 法令API の応答に、本則の条がありません")
    return revision, articles


_CLAIM = re.compile(r"【請求項\s*([0-9０-９]+)\s*】")
# 特許請求の範囲の後に続く項目。最後の請求項はここで終える。
_AFTER_CLAIMS = re.compile(
    r"【(?:書類名|発明の詳細な説明|発明の名称|技術分野|背景技術|図面の簡単な説明|要約)】"
)


def patent_claims(pages: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """公報の本文から請求項を（「請求項N」、本文）で返す。請求項が無ければ失敗する。

    「【請求項N】」の見出しで分ける。PDFの頁の上下にある公報番号などの文字は、請求項の本文に混ざることがある。
    """
    whole = normalize("\n".join(t for _, t in pages))
    marks = list(_CLAIM.finditer(whole))
    claims = []
    for i, mark in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(whole)
        body = whole[mark.end() : end]
        stop = _AFTER_CLAIMS.search(body)
        if stop:
            body = body[: stop.start()]
        body = re.sub(r"\s+", " ", body).strip()
        number = int(mark.group(1).translate(str.maketrans("０１２３４５６７８９", "0123456789")))
        if body:
            claims.append((f"請求項{number}", body))
    if not claims:
        raise ValueError("公報の本文に「【請求項N】」の見出しが見つかりません")
    if len({page for page, _ in claims}) != len(claims):
        raise ValueError("同じ番号の請求項が複数あります（別の公報が混ざっていないか確認してください）")
    return claims


def patent_document_id(number: str) -> str:
    """公報番号から文書IDを作る（英数字以外を除く）。"""
    slug = re.sub(r"[^0-9A-Za-z]", "", number.translate(str.maketrans("０１２３４５６７８９", "0123456789")))
    if not slug:
        raise ValueError(f"公報番号から文書IDを作れません: {number}")
    return f"patent-{slug.lower()}"


def ingest_patent(corpus: Path, number: str, file: Path) -> IngestRecord:
    """人が入手した特許公報のファイルを取り込む。公報番号は人が入力した値で、本文と照らしては確かめない。

    請求項を読み取れることを確かめてから、運営者の一覧（corpus/data/local-catalog.json）に公報を加える。
    """
    patent_claims(_pages_of(file.name, file.read_bytes()))
    document_id = patent_document_id(number)
    source_id = document_id
    local = corpus / "data" / LOCAL_CATALOG
    local.parent.mkdir(parents=True, exist_ok=True)
    sources = json.loads(local.read_text(encoding="utf-8"))["sources"] if local.exists() else []
    entry = Source(
        id=source_id,
        title=f"特許公報 {number}",
        publisher="特許庁（人が入手した公報のファイル）",
        kind=PATENT_KIND,
        license_note=(
            "公報の特許請求の範囲・明細書などは、通常、出願人等が著作権を持つ。本文はリポジトリに入れず、再配布しない。"
        ),
        patent_number=number,
        documents=[
            Document(
                id=document_id,
                listed_title=f"{number}（運営者が取り込んだファイル。題名と公報の種別は人が確認する）",
                checked_on=datetime.now(UTC).date().isoformat(),
            )
        ],
    )
    sources = [s for s in sources if s["id"] != source_id] + [entry.model_dump()]
    if source_id in {
        s.id for s in Catalog.model_validate_json((corpus / "catalog.json").read_text("utf-8")).sources
    }:
        raise ValueError(f"リポジトリの一覧と同じIDです: {source_id}")
    _write_atomic(local, json.dumps({"sources": sources}, ensure_ascii=False, indent=2))
    return ingest(corpus, document_id, file)


def _write_atomic(path: Path, content: str) -> None:
    with tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", dir=path.parent, prefix=f".{path.name}.", suffix=".tmp", delete=False
    ) as f:
        temporary = Path(f.name)
    try:
        temporary.write_text(content, encoding="utf-8")
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _pages_of(name: str, data: bytes) -> list[tuple[str, str]]:
    if data[:5] == b"%PDF-":
        return [(str(i), text) for i, text in enumerate(pdf_pages(data), start=1)]
    if name.endswith((".md", ".txt")):
        return [("1", data.decode("utf-8"))]
    raise ValueError(f"PDF・Markdown・テキスト以外は取り込めません: {name}")


@dataclass(frozen=True)
class Snapshot:
    """一つの文書の、ある時点の取得記録と断片。必ず同じファイルから一緒に読む。"""

    record: IngestRecord
    chunks: tuple[Chunk, ...]


def load_snapshots(corpus: Path) -> dict[str, Snapshot]:
    """取り込み済みの文書を、文書ごとに一度の読み込みで取得記録と断片を一緒に読む。"""
    found = {}
    for path in sorted((corpus / "data").glob(f"*/{SNAPSHOT}")):
        data = json.loads(path.read_text(encoding="utf-8"))
        record = IngestRecord(**data["record"])
        chunks = tuple(Chunk(**c) for c in data["chunks"])
        if len(chunks) != record.chunks or any(c.document_id != record.document_id for c in chunks):
            raise ValueError(f"取り込みの記録と断片が一致しません: {path}")
        found[record.document_id] = Snapshot(record, chunks)
    return found


def records(corpus: Path) -> dict[str, IngestRecord]:
    return {k: s.record for k, s in load_snapshots(corpus).items()}


def chunks_of(snapshots: dict[str, Snapshot], source_ids: list[str] | None = None) -> list[Chunk]:
    return [
        c for s in snapshots.values() for c in s.chunks if source_ids is None or c.source_id in source_ids
    ]


def load_chunks(corpus: Path, source_ids: list[str] | None = None) -> list[Chunk]:
    return chunks_of(load_snapshots(corpus), source_ids)
