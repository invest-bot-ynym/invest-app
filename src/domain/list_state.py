"""保有・候補画面の状態。仕様 3章。

ホームの screen_state.py とは別ファイルにする。表が違うものを1つの関数へ
押し込むと、片方の変更でもう片方が壊れる。ホーム側は 5状態 × 欠損フラグ、
こちら側は 4状態 × 節ごとの空で、共有できる分岐がない。
"""

from enum import StrEnum

from src.domain.types import PortfolioSnapshot


class ListState(StrEnum):
    """画面全体の基本状態。1つだけ選ぶ。

    ホームの5種から zero を落としてある。zero は「今日の要確認が0件」を
    伝える状態で、要確認はホームの担当なので、この画面に該当する概念が無い。
    """

    LOADING = "loading"
    ERROR = "error"
    EMPTY = "empty"
    NORMAL = "normal"


class SectionFill(StrEnum):
    """節の中身。「0件」と「読めなかった」を混同しないために分ける。"""

    ROWS = "rows"
    EMPTY = "empty"
    UNREADABLE = "unreadable"


def resolve_list_state(snapshot: PortfolioSnapshot) -> ListState:
    """基本状態を1つ決める。上から順に見て、最初に当てはまったものを採る。"""
    if snapshot.is_loading:
        return ListState.LOADING

    if not snapshot.base_data_readable:
        return ListState.ERROR

    # empty は「両方とも正常に読めたうえで両方0件」のときだけ。
    # candidates_readable を見ないと、候補が読めないだけの人に
    # 「まだ何も登録していません」と出てしまう
    if snapshot.candidates_readable and not snapshot.holdings and not snapshot.candidates:
        return ListState.EMPTY

    return ListState.NORMAL


def holdings_fill(snapshot: PortfolioSnapshot) -> SectionFill:
    """保有節の中身。保有が読めないなら画面全体が error なので、ここでは扱わない。"""
    return SectionFill.ROWS if snapshot.holdings else SectionFill.EMPTY


def candidates_fill(snapshot: PortfolioSnapshot) -> SectionFill:
    """候補節の中身。読めていないなら、中身があってもそちらを信じない。"""
    if not snapshot.candidates_readable:
        return SectionFill.UNREADABLE
    return SectionFill.ROWS if snapshot.candidates else SectionFill.EMPTY
