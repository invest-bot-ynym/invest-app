"""検証記録の型と状態判定。仕様 docs/specs/2026-07-31-history-screen-design.md、
docs/specs/2026-09-25-4b-answers-design.md B6（社ごとの見立てと変化）。

Phase 1 はダミーデータの表示だけ。分析の実行は Phase 4、保存は Phase 2。
ここでは過去の分析結果を値として持つ。
"""

from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum

from src.domain.list_state import ListState


class AnalysisKind(StrEnum):
    """分析の種類。7種（HANDOFF 10章の分析種類例）。"""

    REGULAR = "regular"
    EARNINGS = "earnings"
    EARNINGS_COMPARE = "earnings_compare"
    DIVIDEND_SAFETY = "dividend_safety"
    COUNTER_VIEW = "counter_view"
    THESIS_CHECK = "thesis_check"
    STOCK_COMPARE = "stock_compare"


class AnalysisEvaluation(StrEnum):
    """その分析での現在の評価。5値（仕様 3-2）。"""

    GOOD = "good"
    STEADY = "steady"
    CAUTION = "caution"
    WORSENED = "worsened"
    UNKNOWN = "unknown"


class ChangeKind(StrEnum):
    """前回からの変化の種類（`src/ai/compare.py` の `change_between` の戻り値。
    domain は ai に依存させないためここに置き、ai 側が import する（設計 B6）。"""

    FIRST = "first"
    NO_DATA = "no_data"
    SAME = "same"
    IMPROVED = "improved"
    WORSENED = "worsened"
    MIXED = "mixed"


@dataclass(frozen=True)
class AnswerDigest:
    """1社の回答の要点（設計 B6）。3社を1つの評価に畳まない（1-2）。"""

    ai_label: str
    evaluation: AnalysisEvaluation | None
    summary: str | None


@dataclass(frozen=True)
class AnalysisRecord:
    """過去の分析1件（回答が1件以上あるプロンプト1件に対応。設計 B6）。"""

    ticker: str
    name: str
    analyzed_on: date
    kind: AnalysisKind
    basis_date: date
    # AI_SERVICES の順・貼られた社だけ（設計 B6）
    answers: tuple[AnswerDigest, ...] = ()
    # 前回からの変化。`change_between` の結果（種類と確定文言）をそのまま持つ（設計 B6 の表）
    change_kind: ChangeKind = ChangeKind.FIRST
    change_text: str = "－ 初回"


@dataclass(frozen=True)
class HistorySnapshot:
    """検証記録画面の1状態ぶんのデータ。"""

    records: tuple[AnalysisRecord, ...] = ()
    updated_at: datetime | None = None
    is_sample: bool = True
    is_loading: bool = False
    readable: bool = True
    error_unavailable_items: tuple[str, ...] = ()


def resolve_history_state(snapshot: HistorySnapshot) -> ListState:
    """基本状態を1つ決める。上から順に見て、最初に当てはまったものを採る。"""
    if snapshot.is_loading:
        return ListState.LOADING

    if not snapshot.readable:
        return ListState.ERROR

    if not snapshot.records:
        return ListState.EMPTY

    return ListState.NORMAL
