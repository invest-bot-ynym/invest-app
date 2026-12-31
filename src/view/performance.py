"""成績の画面（`/performance`）の表示用データ（作り直し② C 部 Task 11。形は docs/design/2026-12-25-p4-parts.md の 3-7）。

値は `src/market/performance_inputs.py`・`signal_review.py` が集めたものをそのまま使い、ここは文と区画にするだけ。
値が無いところは「データ不足」と出し、0% などに読み替えない。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from fractions import Fraction
from typing import TYPE_CHECKING

from src.analysis.followup import Summary
from src.analysis.judgement import Check, Verdict
from src.analysis.performance import BRAKE_TOO_FEW
from src.analysis.segments import Segment
from src.domain.clock import today_jst
from src.domain.gauge import Cell
from src.domain.labels import SEGMENT_LABEL, SIGNAL_KIND_LABEL
from src.domain.types import Settings
from src.market.performance_inputs import HoldingLine, Performance, TradeLine
from src.market.signal_review import SignalReviewLine
from src.storage.candidate_passes_repo import StoredPass
from src.view import format as fmt
from src.view.followup import FollowupView, build_followup
from src.view.hero import MAX_CELLS, HeroLine, HeroView, count_gauge
from src.view.nav import FrameView, Tab
from src.view.scale import PairRowView, bars

if TYPE_CHECKING:  # 端末の株価の入口は、起動を遅くしないように画面の側では読み込まない
    from src.browser.price_entry import PassReviewResult

BRAKE_BEHIND_TEXT = "! 直近の売買は VTI に負けています"
_BRAKE_NOT_BEHIND = "－ 直近の売買は VTI に負けていません"
_BRAKE_TOO_FEW = "? 売買が 3 回に満たないので、VTI とはまだ比べません"
_BRAKE_NO_DATA = "? 値が足りず、VTI と比べられません"

NO_TRADES = "終わった rotation の売買はまだありません"
RECORD_LINE = "売買ごとの結果と、VTI との比較"

_MISSING = "データ不足"
_NO_VTI = "VTI の株価が無いので、比べられません"
_NO_BUY_DATE = "買った日がありません"
_NO_SYMBOL = "削除した銘柄"

_DECISION_TEXT = {"keep": "確認した・持ち続ける", "sell": "売ることにした"}

_COMPOUND_NOTE = "毎回、全額を次の銘柄に入れ直したと仮定した参考値です。"
# SBI の米国株の手数料は 1 回 0.495%（上限 22 ドル）。この額より下では上限に届かない
_SMALL_TRADE_NOTE = "約 4,400 ドル未満の売買では、手数料は往復 0.99% になります。"
_PASS_NOTE = "取った値動きは保存しません。開き直すと、もう一度取ります"


@dataclass(frozen=True)
class TradeRowView:
    symbol: str
    period_text: str
    pair: tuple[PairRowView, ...]  # 自分（手数料と税の後）・VTI
    price_text: str  # 株価だけの値
    vti_note: str  # VTI の値が無いときの 1 行（あれば空でない）


@dataclass(frozen=True)
class HoldingRowView:
    symbol: str
    segment_text: str
    since_text: str
    pair: tuple[PairRowView, ...]  # 自分・VTI
    vti_note: str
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
    steps_text: str | None  # 5・20 営業日後。まだ来ていなければ None


@dataclass(frozen=True)
class PerformanceView:
    frame: FrameView
    hero: HeroView
    record_text: str | None  # 売買が無ければ None（主役が言う）
    average_text: str | None
    streak_text: str | None
    trades: tuple[TradeRowView, ...]  # 新しい順
    totals: tuple[PairRowView, ...]  # 売買が 2 回になるまでは空
    total_price_text: str
    total_vti_note: str
    total_notes: str
    holdings: tuple[HoldingRowView, ...]
    yield_note: str | None
    followup: FollowupView
    signals_title: str
    signals: tuple[SignalRowView, ...]
    signals_empty_text: str | None
    passes: tuple[PassRowView, ...]
    passes_title: str
    passes_empty_text: str | None
    passes_note: str
    passes_open: bool  # 取った結果があるときは、開いた形で出す


def _day(value: date, today: date) -> str:
    year = "" if value.year == today.year else f"{value.year}年"
    return f"{year}{fmt.month_day(value)}"


def _decimal(value: Fraction) -> Decimal:
    return Decimal(value.numerator) / Decimal(value.denominator)


def _signed(value: Fraction | None, missing: str = _MISSING) -> str:
    return missing if value is None else fmt.signed_percent(_decimal(value) * 100)


def _plain_pct(milli_pct: int) -> str:
    """設定値（1/1000 %）を、末尾の 0 を落とした % の数にする（10000 → "10"、20315 → "20.315"）。"""
    return f"{(Decimal(milli_pct) / 1000).normalize():f}"


def _pair(own: Fraction | None, vti: Fraction | None) -> tuple[PairRowView, ...]:
    return bars((("自分", own, _signed(own), True), ("VTI", vti, _signed(vti), False)))


def _brake_text(check: Check) -> str:
    if check.verdict is Verdict.MET:
        return BRAKE_BEHIND_TEXT
    if check.verdict is Verdict.UNMET:
        return _BRAKE_NOT_BEHIND
    return _BRAKE_TOO_FEW if check.reason == BRAKE_TOO_FEW else _BRAKE_NO_DATA


def _vti_cell(line: TradeLine) -> Cell:
    """VTI に勝った売買は光り、勝てなかった売買は消える。値が無ければ曇る。"""
    if line.ret is None or line.vti is None:
        return Cell.WAIT
    return Cell.CLEAR if line.ret > line.vti else Cell.OFF


def _vti_cells(performance: Performance) -> list[Cell]:
    """新しい `MAX_CELLS` 回を、古い順に。"""
    return [_vti_cell(line) for line in performance.trades[-MAX_CELLS:]]


def _vti_score(performance: Performance) -> tuple[int, int]:
    """（勝った回数, 比べられた回数）。区画に出ない古い売買も数える。"""
    cells = [_vti_cell(line) for line in performance.trades]
    return cells.count(Cell.CLEAR), len(cells) - cells.count(Cell.WAIT)


def record_line(performance: Performance) -> str:
    """記録の画面の「成績」の板の 2 行目。数が出せなければ、行き先の説明。"""
    won, judged = _vti_score(performance)
    if not judged:
        return RECORD_LINE
    return f"rotation の売買 {len(performance.trades)} 回・VTI に勝ち {won}"


def _hero(performance: Performance, today: date) -> HeroView:
    as_of = performance.as_of
    date_text = (
        "株価をまだ読めていません" if as_of is None else f"株価は {fmt.day_label(as_of, today=today)}の終値まで"
    )
    cells = _vti_cells(performance)
    names = [line.trade.symbol for line in performance.trades[-MAX_CELLS:]]
    word = "VTI との勝ち負け"
    if not cells:
        return HeroView(
            view="close",
            title=f"成績　{NO_TRADES}",
            gauges=(count_gauge([Cell.OFF]),),
            symbol="",
            word=word,
            sentence=NO_TRADES,
            date_text=date_text,
            is_part=True,
        )
    won, judged = _vti_score(performance)  # 比べられない売買は、分母に入れない
    if not judged:
        return HeroView(
            view="close",
            title=f"成績　{word}",
            gauges=(count_gauge(cells, names=names),),
            symbol="?",
            word=word,
            sentence="まだ VTI と比べられません",
            lines=(HeroLine("比べる株価がそろっていません", kind="sub"),),
            date_text=date_text,
            is_part=True,
        )
    number = f"{won}/{judged}"
    return HeroView(
        view="close",
        title=f"成績　{word} {number}",
        gauges=(count_gauge(cells, names=names),),
        symbol="",
        word=word,
        number=number,
        number_label="勝ち",
        lines=(HeroLine(_brake_text(performance.brake)),),
        date_text=date_text,
        is_part=True,
    )


def _record_text(performance: Performance) -> str | None:
    count = len(performance.trades)
    if not count:
        return None
    record = performance.record
    missing = sum(1 for line in performance.trades if line.ret is None)
    tail = f"・判定できない {missing}" if missing else ""
    return f"rotation の売買 {count} 回。利益 {record.wins}・損 {record.losses}{tail}"


def _average_text(performance: Performance) -> str | None:
    record = performance.record
    parts = [
        f"{label} {_signed(value)}"
        for label, value in (("利益の平均", record.average_win), ("損の平均", record.average_loss))
        if value is not None
    ]
    return "・".join(parts) or None


def _trade_row(line: TradeLine, today: date) -> TradeRowView:
    trade = line.trade
    start = _NO_BUY_DATE if trade.start is None else _day(trade.start, today)
    return TradeRowView(
        symbol=trade.symbol,
        period_text=f"{start}〜{_day(trade.end, today)}",
        pair=_pair(line.net, line.vti),
        price_text=f"株価だけなら {_signed(line.ret)}",
        vti_note=_NO_VTI if line.vti is None else "",
    )


def _total_notes(settings: Settings) -> str:
    cost = _decimal(Fraction(2 * settings.trade_cost_milli_pct, 1000))
    return "".join((
        _COMPOUND_NOTE,
        f"手数料は往復 {cost:.2f}%、税は利益の {Decimal(settings.gain_tax_milli_pct) / 1000:.3f}% と仮定しています。",
        _SMALL_TRADE_NOTE,
    ))


def _holding_row(line: HoldingLine, today: date) -> HoldingRowView:
    yield_text = None
    if line.gross_yield is not None and line.net_yield is not None:
        gross = fmt.percent(_decimal(line.gross_yield) * 100)
        net = fmt.percent(_decimal(line.net_yield) * 100)
        yield_text = f"配当の利回り {gross}（税を引いた手取り {net}）"
    since = _NO_BUY_DATE if line.start is None else f"{_day(line.start, today)}から"
    kind = "配当込み" if line.total_return else "株価だけ"
    return HoldingRowView(
        symbol=line.symbol,
        segment_text=SEGMENT_LABEL[line.segment],
        since_text=f"{since}・{kind}",
        pair=_pair(line.ret, line.vti),
        vti_note=_NO_VTI if line.vti is None else "",
        yield_text=yield_text,
    )


def _signal_row(line: SignalReviewLine, today: date) -> SignalRowView:
    return SignalRowView(
        title=f"{line.symbol or _NO_SYMBOL}：{SIGNAL_KIND_LABEL[line.kind]}",
        date_text=_day(line.occurred_on, today),
        decision_text=_DECISION_TEXT.get(line.decision or "", "判断なし"),
        move_text=f"その後の値動き {_signed(line.move)}",
    )


def _steps_text(result: PassReviewResult) -> str | None:
    texts = [
        f"{step.days} 営業日後 {_signed(step.move)}（VTI {_signed(step.vti, '出せません')}）"
        for step in result.steps
    ]
    return "・".join(texts) or None


def _result_text(result: PassReviewResult) -> str:
    if result.reason:
        return result.reason
    vti = _signed(result.vti, "出せません")
    through = "" if result.through is None else f"（{fmt.slash_day(result.through)} まで）"
    return f"見送ってから {_signed(result.move)}・同じ期間の VTI {vti}{through}"


def _pass_row(row: StoredPass, results: Mapping[int, PassReviewResult], today: date) -> PassRowView:
    segment: Segment = row.segment
    result = results.get(row.id)
    if result is not None and (result.ticker, result.passed_on) != (row.ticker, row.passed_on):
        result = None  # 取り消した見送りと同じ番号の、別の行
    return PassRowView(
        title=f"{row.ticker}（{SEGMENT_LABEL[segment]}）",
        date_text=f"{_day(row.passed_on, today)}に見送り",
        result_text=None if result is None else _result_text(result),
        steps_text=None if result is None else _steps_text(result),
    )


def build_performance(
    performance: Performance,
    *,
    settings: Settings,
    signals: tuple[SignalReviewLine, ...],
    passes: tuple[StoredPass, ...],
    pass_results: Mapping[int, PassReviewResult],
    followup: Summary | None = None,
    today: date | None = None,
) -> PerformanceView:
    today = today or today_jst()
    holdings = tuple(_holding_row(line, today) for line in performance.holdings)
    pass_rows = tuple(_pass_row(row, pass_results, today) for row in passes)
    yield_note = None
    if any(row.yield_text for row in holdings):
        yield_note = (
            f"手取りは米国 {_plain_pct(settings.dividend_tax_us_milli_pct)}% と"
            f"国内 {_plain_pct(settings.dividend_tax_jp_milli_pct)}% の税を引いた参考値で、"
            "外国税額控除は含めません"
        )
    return PerformanceView(
        # 下のメニューに成績の項目は無いので、入口のある記録を選んだ形にする
        frame=FrameView(Tab.RECORDS, "成績", back_href="/history", has_hero=True),
        hero=_hero(performance, today),
        record_text=_record_text(performance),
        average_text=_average_text(performance),
        streak_text=f"{performance.record.losing_streak} 回続けて損を出しています"
        if performance.record.losing_streak >= 2
        else None,
        trades=tuple(_trade_row(line, today) for line in reversed(performance.trades)),
        # 1 回だけなら、上の行と同じ数なので出さない
        totals=_pair(performance.compounded_net, performance.compounded_vti)
        if len(performance.trades) > 1
        else (),
        total_price_text=f"株価だけなら {_signed(performance.compounded)}",
        total_vti_note=_NO_VTI if performance.compounded_vti is None else "",
        total_notes=_total_notes(settings),
        holdings=holdings,
        yield_note=yield_note,
        followup=build_followup(followup, today=today),
        signals_title=f"出た合図の振り返り（{len(signals)} 件）",
        signals=tuple(_signal_row(line, today) for line in signals),
        signals_empty_text=None if signals else "まだ合図は出ていません",
        passes=pass_rows,
        passes_title=f"見送った候補の振り返り（{len(pass_rows)} 件）",
        passes_empty_text=None if pass_rows else "見送った候補はまだありません",
        passes_note=_PASS_NOTE,
        passes_open=any(row.result_text for row in pass_rows),
    )
