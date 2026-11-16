"""システムの機能が法令上の論点に当たりうる場合の、注意の候補。

照合の候補（該当しうる要求）とは別に、決まった観点ごとに、その観点の根拠にする出典の断片をモデルに渡し、
当たりうる機能がシステムの説明にあれば、注意の候補として返す。

- 観点の断片は、システムの説明と語が重ならなくても渡す。観点の語で検索するため、説明に医療の語が
  無いシステムでも、確かめる対象から外れない。
- どの出典がどの観点の根拠になるかは、文書の一覧（catalog.json の alert_topics）で人が決める。
- 観点ごとに、確かめたかどうかをサーバーが返す。注意の候補が無いことは、該当しないことを示さない。
- 返すのは「当たりうる」という候補と出典だけで、違反・適法の判断ではない。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .corpus import Catalog, Chunk, Snapshot, Source
from .retrieve import search, select

PASSAGES_PER_TOPIC = 6
MAX_ALERTS = 12

LIMITS = (
    "注意の候補であり、法令に違反している・していないの判断ではない。注意の候補が無いことは、"
    "該当しないことを示さない。確かめたのは、渡した断片と、受け取ったシステムの説明の範囲に限る。"
    "法令の解釈と、該当するかどうかは、人（法務の担当者・弁護士・所管の行政機関など）が確認する。"
)
CONFIRM = (
    "該当するかどうかと対応は、人が出典の文書を読んで確認する。AIの注意は、確認が要る箇所の候補を示すだけ。"
)

SCREENED = "screened"
NOT_SCREENED = "not_screened"


@dataclass(frozen=True)
class Topic:
    """注意の観点。look_for はモデルに渡す説明、terms は観点の断片を探す語。

    terms は、観点の出典の文書で使われている語から選ぶ（検索のための語で、要求や判断の根拠ではない）。
    """

    id: str
    label: str
    look_for: str
    terms: str


TOPICS: dict[str, Topic] = {
    t.id: t
    for t in (
        Topic(
            id="medical_practice",
            label="診断・処方などの医学的判断（医行為・医業）",
            look_for=(
                "医師でない者またはプログラムが、利用者・患者の個別の状態に基づいて、疾患名やり患の可能性を示す、"
                "診断や治療方針を伝える、医薬品の使用を指示する、処方する、といった医学的判断を行う機能や表示。"
                "医師が使う機能では、診断・治療の判断を医師ではなくプログラムが行う形になっていないか。"
            ),
            # 「オンライン診療の適切な実施に関する指針」の用語の定義と、AIと医師法第17条の通知で使われている語。
            terms=(
                "医行為 医業 医師でなければ 医師法 診断 診察 処方 治療方針 疾患名 り患可能性 医学的判断 医学的助言 "
                "受診勧奨 遠隔健康医療相談 医師以外 診療 判断の主体 支援"
            ),
        ),
        Topic(
            id="medical_device",
            label="プログラムの医療機器への該当",
            look_for=(
                "疾病の診断・治療・予防に使うことを目的とする機能や、そのように受け取れる表示・説明。"
                "検査値や画像などから疾病の可能性やリスクを示す、治療の方法を提案する、といった機能。"
            ),
            # 「プログラムの医療機器該当性に関するガイドライン」で使われている語。
            terms=(
                "医療機器プログラム 医療機器 該当性 使用目的 疾病の診断 治療 予防 診断支援 治療支援 "
                "疾病リスク 表示 広告 生命及び健康に影響 規制対象とはならない"
            ),
        ),
    )
}


@dataclass(frozen=True)
class Screen:
    """一つの観点について、この照合で渡す断片と、確かめられるかどうか。"""

    topic: Topic
    status: str
    reason: str
    passages: tuple[Chunk, ...]
    sources: tuple[dict[str, Any], ...]


def screen(
    catalog: Catalog,
    snapshots: dict[str, Snapshot],
    source_ids: list[str] | None,
    query: str,
) -> list[Screen]:
    """観点ごとに、根拠にする出典の断片を選ぶ。

    出典の指定（source_ids）があれば、その中の出典だけを使う。断片と取得記録は `snapshots`（一度に読んだ
    取り込みの状態）から取る。
    """
    screens = []
    for topic in TOPICS.values():
        declared = [s for s in catalog.sources if topic.id in s.alert_topics]
        pool: list[Chunk] = []
        sources = []
        for source in declared:
            selected = source_ids is None or source.id in source_ids
            chunks = [
                c for d in source.documents if d.id in snapshots for c in snapshots[d.id].chunks if selected
            ]
            pool += chunks
            sources.append((source, selected, bool(_ingested(source, snapshots))))
        # 観点の語を加えて探す。システムの説明に医療の語が無くても、観点の断片が選ばれる。
        # 目次の断片は見出しの語だけが並び、根拠にできる記載が無いので除く。
        pool = [c for c in pool if not is_contents(c.text)]
        matched = search(pool, query + "\n" + topic.terms, len(pool))
        passages = tuple(select(matched, PASSAGES_PER_TOPIC))
        used = {c.source_id for c in passages}
        described = tuple(
            {
                "source_id": source.id,
                "title": source.title,
                "state": _source_state(source.id in used, selected, ingested),
                "passages_used": sum(1 for c in passages if c.source_id == source.id),
            }
            for source, selected, ingested in sources
        )
        if passages:
            status, reason = SCREENED, "この観点の出典の断片をモデルに渡した"
            missing = [s["title"] for s in described if s["state"] != "used"]
            if missing:
                reason += f"（渡していない出典：{'、'.join(missing)}）"
        elif not declared:
            status, reason = NOT_SCREENED, "文書の一覧に、この観点の根拠にする出典がない"
        elif not any(selected for _, selected, _ in sources):
            status, reason = NOT_SCREENED, "出典の指定（source_ids）に、この観点の出典が入っていない"
        elif not any(selected and ingested for _, selected, ingested in sources):
            status, reason = NOT_SCREENED, "この観点の出典が取り込まれていない"
        else:
            status, reason = NOT_SCREENED, "この観点の出典に、検索の語と重なる断片が無かった"
        screens.append(Screen(topic, status, reason, passages, described))
    return screens


def is_contents(text: str) -> bool:
    """目次の断片か。見出しとページ番号を結ぶ点線（「....」「……」）が文字の3割以上を占める断片を目次とみなす。"""
    dots = sum(text.count(mark) for mark in (".", "…", "‥", "・・"))
    return len(text) > 0 and dots / len(text) >= 0.3


def _ingested(source: Source, snapshots: dict[str, Snapshot]) -> list[str]:
    return [d.id for d in source.documents if d.id in snapshots]


def _source_state(used: bool, selected: bool, ingested: bool) -> str:
    if used:
        return "used"
    if not selected:
        return "not_selected"
    return "no_passage" if ingested else "not_ingested"


def payload(screens: list[Screen]) -> list[dict[str, Any]]:
    """モデルに渡す観点。断片を渡せた観点だけ。"""
    return [
        {
            "id": s.topic.id,
            "label": s.topic.label,
            "look_for": s.topic.look_for,
            "passage_ids": [c.id for c in s.passages],
        }
        for s in screens
        if s.status == SCREENED
    ]


def report(screens: list[Screen], alerts: list[dict[str, Any]]) -> dict[str, Any]:
    """観点ごとに、確かめたかどうかを返す。モデルの応答には任せない。"""
    return {
        "limits": LIMITS,
        "topics": [
            {
                "topic": s.topic.id,
                "topic_label": s.topic.label,
                "status": s.status,
                "status_label": s.reason,
                "passages_used": len(s.passages),
                "alerts": sum(1 for a in alerts if a["topic"] == s.topic.id),
                "sources": list(s.sources),
            }
            for s in screens
        ],
    }
