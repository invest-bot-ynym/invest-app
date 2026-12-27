"""検証記録の型と状態判定（作り直し③ 設計 8-3）。1 件は、回答が 1 件以上ある本文 1 つ。"""

from dataclasses import dataclass
from datetime import date, datetime

from src.domain.list_state import ListState


@dataclass(frozen=True)
class AnswerDigest:
    """1 社の回答。`old_evaluation` は前の形の回答だけが持つ見立ての 1 語（記号つき）。"""

    ai_label: str
    gist: str | None  # 要点（前の形では 30 秒要約）。None は読み取れなかった
    raw_text: str
    old_evaluation: str | None = None


@dataclass(frozen=True)
class AnalysisRecord:
    """過去の本文 1 つと回答。

    `counter_symbol` は、2 銘柄の比べの本文だけが持つ相手の銘柄。
    `headline` は 3 社の見比べの 1 行、`changes` は前回からの変化。どちらも前の形の本文では空
    （前の形は読めるだけにし、比べない）。
    """

    ticker: str
    name: str
    analyzed_on: date
    kind: str
    basis_date: date
    answers: tuple[AnswerDigest, ...] = ()  # 貼られた社だけ
    is_old_form: bool = False
    headline: str | None = None
    changes: tuple[str, ...] = ()
    counter_symbol: str | None = None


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
