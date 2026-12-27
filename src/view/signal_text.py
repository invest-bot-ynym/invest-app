"""合図と「まだ判定できていないもの」の文（作り直し② B 部 Task 10）。

画面の文は「決まりでは〜」「〜を確かめます」の形にし、1 文を 40 字以内にする。
数は、合図が出たときの記録（settings・evidence）から書く。今の設定値は使わない。
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from fractions import Fraction

from src.analysis.signals import SELL_KINDS, SignalKind
from src.analysis.thesis_checks import ThesisType
from src.domain.labels import SIGNAL_KIND_LABEL
from src.domain.signal_board import (
    Action,
    ActionRank,
    OpenEvent,
    SignalBoard,
    Undecided,
    WaitReason,
)
from src.domain.types import Settings
from src.view import format as fmt
from src.view.badge import Status, StatusBadge

MAX_SENTENCE = 40

# 足りない入力の名前（`signal_run` が入れる missing）のうち、編集の画面で入れられるもの
_EDITABLE_INPUTS = ("買った日", "買値")

_JUMP_NOTE = "急ぐときは、SBI で今の値段を確かめます"


@dataclass(frozen=True)
class ActionText:
    what: str
    next_step: str
    reason: str
    note: str | None = None


@dataclass(frozen=True)
class UndecidedText:
    text: str
    needs_edit: bool = False  # 編集の画面への行き先を添える
    note: str | None = None


def _number(source: Mapping[str, object], key: str) -> str | None:
    """記録の中の整数。古い版の記録で無いときは None（数を省いた文にする）。"""
    value = source.get(key)
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    if isinstance(value, str) and value.isdigit():
        return value
    return None


def basis_name(rebased: bool) -> str:
    """損切りの線の起点の呼び名。枠を付け替えた保有は、買値ではなく付け替えた日の終値から数える。"""
    return "付け替えた日の値" if rebased else "買値"


def _growth_reason(evidence: Mapping[str, object]) -> str:
    """育ち方の悪化の理由。どちらの決まりに当たったかを、記録した値から書き分ける。"""

    def number(key: str) -> Fraction | None:
        try:
            return Fraction(str(evidence[key]))
        except (KeyError, ValueError, ZeroDivisionError):
            return None

    gap, share, limit = number("gap"), number("share_change"), number("share_pct")
    assets = gap is not None and gap > 0
    shares = share is not None and limit is not None and share > limit / 100
    if assets and shares:
        return "資産の伸びが利益の伸びを上回り、株式数も増えました"
    if shares:
        return "株式数が、決めた割合より増えました"
    if assets:
        return "資産の伸びが、利益の伸びを上回りました"
    return "資産か株式数の伸びが、決めた線を越えました"


def _thesis_reason(
    evidence: Mapping[str, object], sentences: Mapping[str, str], fallback: str
) -> str:
    """当たった条件の文。2 つ以上は並べると長くなるので、最初の 1 つと残りの数にする。"""
    hits = [key for key in str(evidence.get("hits", "")).split(",") if key in sentences]
    if not hits:
        return fallback
    rest = f"（ほか {len(hits) - 1} つ）" if len(hits) > 1 else ""
    return f"{sentences[hits[0]]}{rest}"


def _broken_reason(evidence: Mapping[str, object]) -> str:
    quarters = _number(evidence, "break_negative_quarters")
    points = _number(evidence, "break_margin_drop_pt")
    percent = _number(evidence, "break_share_increase_pct")
    sentences = {
        "revenue": "売上の伸びがマイナスです"
        if quarters is None
        else f"売上の伸びが {quarters} 四半期続けてマイナスです",
        "margin": "粗利益率が、置いた時から下がりました"
        if points is None
        else f"粗利益率が、置いた時から {points} ポイント以上下がりました",
        "shares": "株式数が 1 年で増えました"
        if percent is None
        else f"株式数が 1 年で {percent}% を超えて増えました",
    }
    return _thesis_reason(evidence, sentences, "仮説の崩れた条件に当たりました")


def _stalled_reason(evidence: Mapping[str, object]) -> str:
    points = _number(evidence, "confirm_margin_drop_pt")
    sentences = {
        "revenue": "売上の伸びが、置いた時の半分を下回りました",
        "margin": "粗利益率が、置いた時から下がりました"
        if points is None
        else f"粗利益率が、置いた時から {points} ポイント以上下がりました",
    }
    return _thesis_reason(evidence, sentences, "確かめる数字を満たしていません")


def _event_texts(ticker: str, event: OpenEvent, rebased: bool) -> ActionText:
    """種別ごとの「何が起きたか・次にすること・理由」。"""
    t = ticker
    kind = event.kind
    sell_next = "決まりでは、次の取引日に SBI で売ります"
    if kind is SignalKind.STOP:
        pct = _number(event.settings, "rotation_stop_pct")
        line = "損切りの線" if pct is None else f"{basis_name(rebased)}から −{pct}% の線"
        return ActionText(f"{t}：損切りの線を割りました", sell_next, f"終値が{line}以下です")
    if kind is SignalKind.TRAIL:
        pct = _number(event.settings, "rotation_trail_pct")
        line = "利益を守る線" if pct is None else f"高値から −{pct}% の線"
        return ActionText(f"{t}：利益を守る線を割りました", sell_next, f"終値が{line}以下です")
    if kind is SignalKind.TIMEOUT:
        days = _number(event.evidence, "held_days")
        since = "付け替えて" if rebased else "持ち始めて"
        what = f"{since}時間がたちました" if days is None else f"{since} {days} 取引日たちました"
        return ActionText(
            f"{t}：{what}", "持ち続けるかを見直します", "決めた日数の間、売りの線に当たっていません"
        )
    if kind is SignalKind.DRAWDOWN:
        pct = _number(event.settings, "multibagger_drawdown_pct")
        what = "高値から大きく下げました" if pct is None else f"高値から {pct}% 以上下げました"
        return ActionText(
            f"{t}：{what}",
            "理由を確かめ、持ち続けるかを決めます",
            "大きく育つ銘柄でもよく起きる下げ幅です",
        )
    if kind is SignalKind.GROWTH_WORSE:
        return ActionText(
            f"{t}：育ち方が悪くなっています",
            "決算の数字を確かめます",
            _growth_reason(event.evidence),
        )
    if kind is SignalKind.VTI_LAG:
        years = _number(event.settings, "multibagger_vti_lag_years")
        what = "VTI に続けて負けています" if years is None else f"VTI に {years} 年続けて負けています"
        return ActionText(
            f"{t}：{what}",
            "持ち続ける理由を見直します",
            f"{'付け替えて' if rebased else '買って'}からの成績が、同じ期間の VTI より下です",
        )
    if kind is SignalKind.DIVIDEND_CUT:
        return ActionText(
            f"{t}：配当が減りました",
            "減った理由を確かめます",
            "1 株の配当が、前の年の同じ時期より少ないです",
        )
    if kind is SignalKind.THESIS_BROKEN:
        return ActionText(
            f"{t}：仮説の崩れた条件に当たりました",
            "決算の数字と仮説を見直します",
            _broken_reason(event.evidence),
        )
    return ActionText(
        f"{t}：仮説の数字が進んでいません", "仮説を見直します", _stalled_reason(event.evidence)
    )


def rule_text(kind: SignalKind, settings: Settings, *, rebased: bool = False) -> str:
    """詳細の根拠に出す、今の設定値の決まり。仮説の 2 種別は設定ではなく、型の値（仮）で書く。"""
    match kind:
        case SignalKind.STOP:
            pct = settings.rotation_stop_pct
            return f"終値が、{basis_name(rebased)}から −{pct}% の線以下になったら"
        case SignalKind.TRAIL:
            return f"終値が、高値から −{settings.rotation_trail_pct}% の線以下になったら"
        case SignalKind.TIMEOUT:
            since = "付け替えて" if rebased else "持ち始めて"
            return f"{since} {settings.rotation_timeout_days} 取引日たったら"
        case SignalKind.DRAWDOWN:
            return f"終値が、高値から {settings.multibagger_drawdown_pct}% 以上下がったら"
        case SignalKind.GROWTH_WORSE:
            pct = settings.multibagger_share_increase_pct
            return f"資産の伸びが利益の伸びを上回るか、株式数が {pct}% を超えて増えたら"
        case SignalKind.VTI_LAG:
            years = settings.multibagger_vti_lag_years
            since = "付け替えて" if rebased else "買って"
            return f"{since}からの成績が VTI を下回る回が {years} 年続いたら"
        case SignalKind.DIVIDEND_CUT:
            return "1 株の配当が、前の年の同じ時期を下回ったら"
        case SignalKind.THESIS_BROKEN:
            values = ThesisType()
            return (
                f"売上の伸びが {values.break_negative_quarters} 四半期続けてマイナスか、"
                f"粗利益率が {values.break_margin_drop_pt} ポイント以上下がるか、"
                f"株式数が 1 年で {values.break_share_increase_pct}% を超えて増えたら"
            )
        case SignalKind.THESIS_STALLED:
            points = ThesisType().confirm_margin_drop_pt
            return (
                "4 つ目の決算からは、売上の伸びが置いた時の半分を下回るか、"
                f"粗利益率が {points} ポイント以上下がったら"
            )


# 合図ありから合図なしに変わったときの文
_RECOVERED_TEXT = {
    SignalKind.STOP: "線の上に戻りました",
    SignalKind.TRAIL: "線の上に戻りました",
    SignalKind.TIMEOUT: "日数の合図がなくなりました",
    SignalKind.DRAWDOWN: "下げ幅が決まりの中に戻りました",
    SignalKind.GROWTH_WORSE: "育ち方の合図がなくなりました",
    SignalKind.VTI_LAG: "VTI との比べの合図がなくなりました",
    SignalKind.DIVIDEND_CUT: "減配の合図がなくなりました",
    SignalKind.THESIS_BROKEN: "崩れた条件の合図がなくなりました",
    SignalKind.THESIS_STALLED: "停滞の合図がなくなりました",
}


def recovered_text(kind: SignalKind) -> str:
    return f"{SIGNAL_KIND_LABEL[kind]}：{_RECOVERED_TEXT.get(kind, '合図がなくなりました')}"


def action_text(action: Action) -> ActionText:
    event = action.event
    base = _event_texts(action.ticker, event, action.rebased)
    if action.rank is ActionRank.SELL_DECIDED:
        decided = "" if event.decided_on is None else f"（{fmt.slash_day(event.decided_on)}）"
        return ActionText(
            f"{action.ticker}：売ることにしました{decided}",
            "SBI で売ったら、記録してください",
            base.reason,
        )
    what, next_step, note = base.what, base.next_step, None
    if event.kind in SELL_KINDS:
        if action.late:
            what = (
                f"{action.ticker}：{fmt.slash_day(event.occurred_on)} の引けで線を割っていました"
            )
        if action.rank is ActionRank.SELL_KEPT:
            next_step = "確認済み・まだ線の下です"
        elif action.recovered:
            note = "今は線の上です"
        elif action.late:
            note = "今も線の下です"
    return ActionText(what, next_step, base.reason, note)


def action_badge(action: Action) -> StatusBadge:
    if action.rank in (ActionRank.SELL_DECIDED, ActionRank.SELL_KEPT):
        return StatusBadge(Status.UNCHANGED, "確認済み")
    return StatusBadge(Status.CAUTION, "合図")


def headline(board: SignalBoard) -> StatusBadge:
    """行動が無いときの文。行動があるときに添える文は `sell_lines_note`。"""
    note = sell_lines_note(board)
    if note is not None:
        return note
    if board.not_current > 0:
        return StatusBadge(
            Status.MISSING, f"見直しの合図は{board.not_current}銘柄でまだ判定できていません"
        )
    day = fmt.month_day(board.expected_day)
    return StatusBadge(Status.UNCHANGED, f"今日することはありません（{day}の引けで判定）")


def sell_lines_note(board: SignalBoard) -> StatusBadge | None:
    if board.sell_lines_complete:
        return None
    return StatusBadge(
        Status.MISSING, f"売りの合図は{board.sell_lines_open}銘柄でまだ判定できていません"
    )


def _input_text(item: Undecided) -> UndecidedText:
    t, missing = item.ticker, item.signal.missing
    if missing in _EDITABLE_INPUTS:
        return UndecidedText(f"{t}：{missing}を入れてください", needs_edit=True)
    names = "・".join(SIGNAL_KIND_LABEL[kind] for kind in item.kinds)
    text = f"{t}：{names}を判定できません（{missing}）"
    if len(text) > MAX_SENTENCE and len(item.kinds) > 1:
        text = f"{t}：{len(item.kinds)}種類の合図を判定できません（{missing}）"
    return UndecidedText(text)


def undecided_text(item: Undecided, *, trade_date: date | None) -> UndecidedText:
    """`trade_date` は、その銘柄の最新の判定の行の取引日。"""
    t, signal = item.ticker, item.signal
    day = "" if signal.day is None else f"{fmt.slash_day(signal.day)} "
    match signal.reason:
        case WaitReason.FETCHING:
            previous = "" if trade_date is None else f"（前の判定は {fmt.slash_day(trade_date)}）"
            # 取得の途中・キーが無い・失敗のどれかは、画面の端の株価の状態が示す（ここでは分からない）
            return UndecidedText(f"{t}：株価をまだ取れていません{previous}")
        case WaitReason.BEFORE_ENTRY:
            return UndecidedText(f"{t}：買った日の株価を待っています")
        case WaitReason.MISSING_BAR:
            return UndecidedText(f"{t}：{day}の株価がありません")
        case WaitReason.JUMP:
            return UndecidedText(
                f"{t}：{day}に株価が大きく動きました。次の取引日の値で確かめます",
                note=_JUMP_NOTE,
            )
        case WaitReason.NOT_COVERED:
            return UndecidedText(f"{t}：株価の対象外です")
    return _input_text(item)
