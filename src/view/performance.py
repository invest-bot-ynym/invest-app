"""成績の画面（`/performance`）の表示用データ（作り直し② C 部 Task 11）。

値は `src/market/performance_inputs.py`・`signal_review.py` が集めたものをそのまま使い、ここは文にするだけ。
値が無いところは「データ不足」と出し、0% などに読み替えない。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from fractions import Fraction
from typing import TYPE_CHECKING

from src.analysis.judgement import Check, Verdict
from src.analysis.performance import BRAKE_TOO_FEW
from src.analysis.segments import Segment
from src.domain.labels import SEGMENT_LABEL, SIGNAL_KIND_LABEL
from src.domain.types import Settings
from src.market.performance_inputs import HoldingLine, Performance, TradeLine
from src.market.signal_review import SignalReviewLine
from src.storage.candidate_passes_repo import StoredPass
from src.view import format as fmt
from src.view.nav import build_nav
from src.view.sections import NavItem

if TYPE_CHECKING:  # 端末の株価の入口は、起動を遅くしないように画面の側では読み込まない
    from src.browser.price_entry import PassReviewResult

BRAKE_BEHIND_TEXT = "! 直近の売買は VTI に負けています"
_BRAKE_NOT_BEHIND = "－ 直近の売買は VTI に負けていません"
_BRAKE_TOO_FEW = "? 売買が 3 回に満たないので、VTI とはまだ比べません"
_BRAKE_NO_DATA = "? 値が足りず、VTI と比べられません"

_MISSING = "データ不足"
_NO_VTI = "出せません（VTI の株価が無い）"
_NO_BUY_DATE = "買った日がありません"
_NO_SYMBOL = "削除した銘柄"

_DECISION_TEXT = {"keep": "確認した・持ち続ける", "sell": "売ることにした"}

_COMPOUND_NOTE = "毎回、全額を次の銘柄に入れ直したと仮定した参考値です"
# SBI の米国株の手数料は 1 回 0.495%（上限 22 ドル）。この額より下では上限に届かない
_SMALL_TRADE_NOTE = "約 4,400 ドル未満の売買では、手数料は往復 0.99% になります"
_PASS_NOTE = "取った値動きは保存しません。開き直すと、もう一度取ります"

# (項目の名前, 値の文)
Values = tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class TradeRowView:
    symbol: str
    period_text: str
    values: Values


@dataclass(frozen=True)
class HoldingRowView:
    title: str
    since_text: str
    values: Values
    yield_text: str | None


@dataclass(frozen=True)
class SignalRowView:
    title: str
    date_text: str
    decision_text: str
    move_text: str


@dataclass(frozen=True)
class PassRowView:
    title: str
    date_text: str
    result_text: str | None  # まだ取っていなければ None


@dataclass(frozen=True)
class PerformanceView:
    nav: tuple[NavItem, ...]
    as_of_text: str
    record_text: str
    brake_text: str
    average_text: str | None
    streak_text: str | None
    trades: tuple[TradeRowView, ...]  # 新しい順
    totals: Values  # 売買が無ければ空
    total_notes: tuple[str, ...]
    holdings: tuple[HoldingRowView, ...]
    yield_note: str | None
    signals_title: str
    signals: tuple[SignalRowView, ...]
    signals_empty_text: str | None
    passes: tuple[PassRowView, ...]
    passes_title: str
    passes_empty_text: str | None
    passes_note: str
    passes_open: bool  # 取った結果があるときは、開いた形で出す


def _day(value: date) -> str:
    return f"{value.year}/{value.month}/{value.day}"


def _decimal(value: Fraction) -> Decimal:
    return Decimal(value.numerator) / Decimal(value.denominator)


def _signed(value: Fraction | None, missing: str = _MISSING) -> str:
    return missing if value is None else fmt.signed_percent(_decimal(value) * 100)


def _plain_pct(milli_pct: int) -> str:
    """設定値（1/1000 %）を、末尾の 0 を落とした % の数にする（10000 → "10"、20315 → "20.315"）。"""
    return f"{(Decimal(milli_pct) / 1000).normalize():f}"


def _brake_text(check: Check) -> str:
    if check.verdict is Verdict.MET:
        return BRAKE_BEHIND_TEXT
    if check.verdict is Verdict.UNMET:
        return _BRAKE_NOT_BEHIND
    return _BRAKE_TOO_FEW if check.reason == BRAKE_TOO_FEW else _BRAKE_NO_DATA


def _record_text(performance: Performance) -> str:
    count = len(performance.trades)
    if not count:
        return "終わった乗換戦略の売買はまだありません"
    record = performance.record
    missing = sum(1 for line in performance.trades if line.ret is None)
    tail = f"・判定できない {missing}" if missing else ""
    return f"乗換戦略の売買 {count} 回。勝ち {record.wins}・負け {record.losses}{tail}"


def _average_text(performance: Performance) -> str | None:
    record = performance.record
    parts = [
        f"{label} {_signed(value)}"
        for label, value in (("勝ちの平均", record.average_win), ("負けの平均", record.average_loss))
        if value is not None
    ]
    return "・".join(parts) or None


def _trade_row(line: TradeLine) -> TradeRowView:
    trade = line.trade
    start = _NO_BUY_DATE if trade.start is None else _day(trade.start)
    return TradeRowView(
        symbol=trade.symbol,
        period_text=f"{start}〜{_day(trade.end)}",
        values=(
            ("株価だけ", _signed(line.ret)),
            ("同じ期間の VTI", _signed(line.vti, _NO_VTI)),
            ("手数料と税の後", _signed(line.net)),
        ),
    )


def _totals(performance: Performance) -> Values:
    if not performance.trades:
        return ()
    return (
        ("株価だけ", _signed(performance.compounded)),
        ("VTI", _signed(performance.compounded_vti)),
        ("手数料と税の後", _signed(performance.compounded_net)),
    )


def _total_notes(settings: Settings) -> tuple[str, ...]:
    cost = _decimal(Fraction(2 * settings.trade_cost_milli_pct, 1000))
    return (
        _COMPOUND_NOTE,
        f"手数料は往復 {cost:.2f}%、税は利益の {Decimal(settings.gain_tax_milli_pct) / 1000:.3f}% と仮定しています",
        _SMALL_TRADE_NOTE,
    )


def _holding_row(line: HoldingLine) -> HoldingRowView:
    yield_text = None
    if line.gross_yield is not None and line.net_yield is not None:
        gross = fmt.percent(_decimal(line.gross_yield) * 100)
        net = fmt.percent(_decimal(line.net_yield) * 100)
        yield_text = f"配当の利回り {gross}（税を引いた手取り {net}）"
    return HoldingRowView(
        title=f"{line.symbol}（{SEGMENT_LABEL[line.segment]}）",
        since_text=_NO_BUY_DATE if line.start is None else f"{_day(line.start)} から",
        values=(
            ("配当込み" if line.total_return else "株価だけ", _signed(line.ret)),
            ("同じ期間の VTI", _signed(line.vti, _NO_VTI)),
        ),
        yield_text=yield_text,
    )


def _signal_row(line: SignalReviewLine) -> SignalRowView:
    return SignalRowView(
        title=f"{line.symbol or _NO_SYMBOL}：{SIGNAL_KIND_LABEL[line.kind]}",
        date_text=_day(line.occurred_on),
        decision_text=_DECISION_TEXT.get(line.decision or "", "判断なし"),
        move_text=f"その後の値動き {_signed(line.move)}",
    )


def _result_text(row: StoredPass, results: Mapping[int, PassReviewResult]) -> str | None:
    result = results.get(row.id)
    if result is None or (result.ticker, result.passed_on) != (row.ticker, row.passed_on):
        return None
    if result.reason:
        return result.reason
    vti = _signed(result.vti, "出せません")
    through = "" if result.through is None else f"（{fmt.slash_day(result.through)} まで）"
    return f"見送ってから {_signed(result.move)}・同じ期間の VTI {vti}{through}"


def _pass_row(row: StoredPass, results: Mapping[int, PassReviewResult]) -> PassRowView:
    segment: Segment = row.segment
    return PassRowView(
        title=f"{row.ticker}（{SEGMENT_LABEL[segment]}）",
        date_text=f"{_day(row.passed_on)} に見送り",
        result_text=_result_text(row, results),
    )


def build_performance(
    performance: Performance,
    *,
    settings: Settings,
    signals: tuple[SignalReviewLine, ...],
    passes: tuple[StoredPass, ...],
    pass_results: Mapping[int, PassReviewResult],
) -> PerformanceView:
    as_of = performance.as_of
    holdings = tuple(_holding_row(line) for line in performance.holdings)
    pass_rows = tuple(_pass_row(row, pass_results) for row in passes)
    yield_note = None
    if any(row.yield_text for row in holdings):
        yield_note = (
            f"手取りは米国 {_plain_pct(settings.dividend_tax_us_milli_pct)}% と"
            f"国内 {_plain_pct(settings.dividend_tax_jp_milli_pct)}% の税を引いた参考値で、"
            "外国税額控除は含めません"
        )
    return PerformanceView(
        # 下のナビに成績の項目は無いので、入口のある検証記録を選んだ形にする
        nav=build_nav("/history"),
        as_of_text="株価をまだ読めていません"
        if as_of is None
        else f"端末の株価は {fmt.slash_day(as_of)} の引けまで",
        record_text=_record_text(performance),
        brake_text=_brake_text(performance.brake),
        average_text=_average_text(performance),
        streak_text=f"{performance.record.losing_streak} 回続けて負けています"
        if performance.record.losing_streak >= 2
        else None,
        trades=tuple(_trade_row(line) for line in reversed(performance.trades)),
        totals=_totals(performance),
        total_notes=_total_notes(settings),
        holdings=holdings,
        yield_note=yield_note,
        signals_title=f"出た合図の振り返り（{len(signals)} 件）",
        signals=tuple(_signal_row(line) for line in signals),
        signals_empty_text=None if signals else "まだ合図は出ていません",
        passes=pass_rows,
        passes_title=f"見送った候補の振り返り（{len(pass_rows)} 件）",
        passes_empty_text=None if pass_rows else "見送った候補はまだありません",
        passes_note=_PASS_NOTE,
        passes_open=any(row.result_text for row in pass_rows),
    )
