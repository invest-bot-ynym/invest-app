"""主役（ゲージと、最初の画面の文字）の表示用の値。

形は `docs/design/2026-12-23-p4-gauge.md` の 2-3・3 節と `docs/design/2026-12-25-p4-app.md` の 2・3 節。
ゲージの状態と数は `src/domain/gauge.py` が決め、ここは語・大きく出すもの・文に直すだけ。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from src.analysis.segments import Segment
from src.analysis.signals import SELL_KINDS, SignalKind
from src.domain.entry import holding_pct_from_entry
from src.domain.gauge import Cell, Gauge, GaugeKind, GaugeState, holding_gauge
from src.domain.labels import SIGNAL_KIND_LABEL
from src.domain.overall_status import OverallState, overall_state
from src.domain.signal_board import (
    Action,
    ActionRank,
    SignalBoard,
    Undecided,
    WaitReason,
    actions_for,
    is_sell_line_open,
    undecided_for,
)
from src.domain.types import Holding, PortfolioSnapshot, Settings
from src.view import format as fmt
from src.view.sections import LinkView
from src.view.signal_text import action_text, undecided_text

RACK_GAUGES = 4  # ホームに並べるゲージの数。残りは「持っている銘柄」の行に出る
MAX_CELL_NAMES = 3  # 区画がこれより多いときは、名前を付けない（重なって読めない）
LARGE_SENTENCE = 16  # この字数を超える文は、小さいほうの大きさにする
LARGE_NUMBER = 5  # この字数を超える数字は、小さいほうの大きさにする

_SYMBOL = {
    GaugeState.SELL: "!",
    GaugeState.REVIEW: "!",
    GaugeState.PENDING: "?",
    GaugeState.UNKNOWN: "?",
    GaugeState.NONE: "－",
}
# 判定の語。何を判定できないかは、文と「ほかに」の行で言う
_WORD = {
    OverallState.SELL: "売りの合図",
    OverallState.REVIEW: "見直しの合図",
    OverallState.SELL_PENDING: "判定待ち",
    OverallState.PENDING: "判定待ち",
    OverallState.NO_DATA: "判定待ち",
    OverallState.SELL_UNKNOWN: "判定できない",
    OverallState.UNKNOWN: "判定できない",
    OverallState.CONFIRMED: "確認済みの合図あり",
    OverallState.NONE: "合図なし",
}
_SHORT_WORD = {OverallState.CONFIRMED: "確認済み"}  # 一覧の行に入る長さ
_CELL_SYMBOL = {Cell.CLEAR: "－", Cell.HIT: "!", Cell.WAIT: "?", Cell.OFF: "－"}
_ALERTS = (GaugeState.SELL, GaugeState.REVIEW)
_OPEN = (GaugeState.PENDING, GaugeState.UNKNOWN)
_RULE_HEAD = "決まりでは、"  # この後のまとまりを、途中で折り返さない


@dataclass(frozen=True)
class PinView:
    """ゲージに付ける注釈。位置は場面（web/scene/）が決める。"""

    kind: str  # line（左の端）・base（右の端）・now（今の値段）・cell・tag
    text: str
    value: str | None = None
    symbol: str | None = None
    is_alert: bool = False
    is_quiet: bool = False
    cell: int | None = None
    at: int | None = None  # now だけ: 左の端から右の端までの、どこか（0〜100）


@dataclass(frozen=True)
class GaugeView:
    """`<li data-kind …>` の値。`lit` は余裕のゲージだけ（計算できないときは空の文字列）。"""

    kind: str
    state: str
    ticker: str
    lit: str | None = None
    cells: str | None = None
    over: bool = False
    pins: tuple[PinView, ...] = ()


@dataclass(frozen=True)
class HeroLine:
    """文 1 つ。`keep` は途中で折り返さない後ろのまとまり。"""

    text: str
    keep: str | None = None
    kind: str = ""  # act（次にすること）・sub（理由・補足）・空


@dataclass(frozen=True)
class HeroView:
    view: str  # rack・close・rows
    title: str  # 読み上げの見出し（h1）
    gauges: tuple[GaugeView, ...]
    symbol: str  # 状態の記号。状態ではない語（「答え 1/3 社」など）では空
    word: str
    is_alert: bool = False
    is_over: bool = False
    number: str | None = None
    number_label: str | None = None
    sentence: str | None = None  # 数字が無いとき、同じ場所に大きく出す文
    lines: tuple[HeroLine, ...] = ()
    date_text: str | None = None
    rests: tuple[str, ...] = ()  # 状態に選ばれなかった合図・未判定（「ほかに …」）と、高値を更新した銘柄
    link: LinkView | None = None  # 白い主のボタン
    link_ticker: str | None = None  # 「SMPS の詳細」の記号（数字の書体で出す）
    play_key: str | None = None  # 初めて開いたときに演出を流す名前。流さないなら None
    is_part: bool = False  # 画面の 6 割で止める（よく触る操作を、開いた直後に見せる画面）

    @property
    def is_long_number(self) -> bool:
        return self.number is not None and len(self.number) > LARGE_NUMBER

    @property
    def is_long_sentence(self) -> bool:
        return self.sentence is not None and len(self.sentence) > LARGE_SENTENCE


def state_mark(holding: Holding, gauge: Gauge) -> tuple[str, str]:
    """一覧の行の、状態の記号と語。"""
    state = overall_state(holding)
    return _SYMBOL[gauge.state], _SHORT_WORD.get(state, _WORD[state])


# --- ゲージ -----------------------------------------------------------------


def _attributes(gauge: Gauge) -> tuple[str | None, str | None]:
    if gauge.kind is GaugeKind.RULES:
        return None, ",".join(gauge.cells)
    return "" if gauge.lit is None else str(gauge.lit), None


def gauge_view(ticker: str, gauge: Gauge, *, pins: tuple[PinView, ...] = ()) -> GaugeView:
    lit, cells = _attributes(gauge)
    return GaugeView(gauge.kind, gauge.state, ticker, lit, cells, gauge.over, pins)


def blind_gauge(ticker: str = "") -> GaugeView:
    """何も言えないときの、曇ったゲージ 1 本。"""
    return GaugeView(GaugeKind.MARGIN, GaugeState.PENDING, ticker, lit="")


MAX_TICKER_NAMES = 5  # 銘柄の記号（5 字まで）だけなら、5 区画まで隣と重ならない


def _most_names(names: Sequence[str]) -> int:
    short = all(name.isascii() and len(name) <= LARGE_NUMBER for name in names)
    return MAX_TICKER_NAMES if short else MAX_CELL_NAMES


MAX_CELLS = 10  # 区画の数の上限。数える物がこれより多いときは、先頭の 10 を区画にし、数は文で言う


def count_gauge(cells: Sequence[Cell], *, names: Sequence[str] = (), tag: str | None = None) -> GaugeView:
    """区画 1 つ＝数えられる物 1 つのゲージ（合図のほかの画面。`docs/design/2026-12-25-p4-app.md` の 2 節）。

    光る（clear）＝そろった・済んだ・新しい、消えた（off）＝まだ・古い、曇る（wait）＝分からない。
    ひび（hit）は合図だけの形なので、受け取らない。`names` は 3 区画まで（助詞を入れない短い名詞）。
    `tag` は、何本か並べるときに、ゲージの左上に付ける名前。
    """
    shown = tuple(cells[:MAX_CELLS]) or (Cell.OFF,)
    if Cell.HIT in shown:
        raise ValueError("ひびは、持っている銘柄の合図だけに使う")
    pins: tuple[PinView, ...] = ()
    if tag is not None:
        pins = (PinView("tag", tag),)
    elif names and len(shown) <= _most_names(names):
        pins = tuple(
            PinView("cell", name, is_quiet=True, cell=index)
            for index, name in zip(range(len(shown)), names, strict=False)
        )
    blind = all(cell is Cell.WAIT for cell in shown)
    state = GaugeState.UNKNOWN if blind else GaugeState.NONE
    return GaugeView(GaugeKind.RULES, state, tag or "", cells=",".join(shown), pins=pins)


def _tag_pin(ticker: str, gauge: Gauge) -> PinView:
    symbol = "▲" if gauge.over else _SYMBOL[gauge.state]
    return PinView("tag", ticker, symbol=symbol, is_alert=gauge.state in _ALERTS)


def _edge_pins(gauge: Gauge) -> tuple[PinView, ...]:
    """ゲージをものさしとして読むための 3 つ: 左の端・右の端・今の値段。

    今日が高値の日は、終値と右の端が同じ値になるので、終値を付けない。
    """
    if gauge.line is None or gauge.base is None:
        return ()
    line, base = gauge.line, gauge.base
    pins = [
        PinView("line", line.name, fmt.money(line.value), is_alert=gauge.state is GaugeState.SELL),
        PinView("base", base.name, fmt.money(base.value)),
    ]
    if gauge.close is not None and gauge.at is not None and gauge.close != base.value:
        pins.append(PinView("now", "終値", fmt.money(gauge.close), at=gauge.at))
    return tuple(pins)


def cell_pins(gauge: Gauge) -> tuple[PinView, ...]:
    """区画の名前。名前の無い区画（ETF）と、4 つ以上の区画には付けない。"""
    if not gauge.cell_names or len(gauge.cells) > MAX_CELL_NAMES:
        return ()
    return tuple(
        PinView(
            "cell",
            name,
            symbol=_CELL_SYMBOL[cell],
            is_alert=cell is Cell.HIT,
            is_quiet=cell is not Cell.HIT,
            cell=index,
        )
        for index, (cell, name) in enumerate(zip(gauge.cells, gauge.cell_names, strict=True))
    )


# --- 文 ---------------------------------------------------------------------


def _line(text: str, kind: str = "") -> HeroLine:
    if text.startswith(_RULE_HEAD):
        return HeroLine(_RULE_HEAD, text.removeprefix(_RULE_HEAD), kind)
    return HeroLine(text, kind=kind)


def _action_lines(action: Action) -> tuple[HeroLine, ...]:
    text = action_text(action)
    # 記号は、ホームでは大きく、詳細では見出しに出ているので、文では繰り返さない
    what = text.what.removeprefix(f"{action.ticker}：")
    lines = [_line(what), _line(text.next_step, "act"), _line(text.reason, "sub")]
    if text.note is not None:
        lines.append(_line(text.note, "sub"))
    return tuple(lines)


def _close_of(day: date | None, today: date) -> str | None:
    return None if day is None else f"{fmt.day_label(day, today=today)}の終値"


def _judged_text(day: date | None, today: date) -> str | None:
    close = _close_of(day, today)
    return None if close is None else f"{close}で判定"


def _trade_date(holding: Holding) -> date | None:
    return None if holding.signals is None else holding.signals.trade_date


_WAITING_NOTE = {
    WaitReason.FETCHING: "株価待ち",  # 取得の途中とは限らない（API キーが無い・取れなかったときも同じ）
    WaitReason.BEFORE_ENTRY: "買った日を待っています",
    WaitReason.JUMP: "次の取引日を待っています",
}


def _open_text(item: Undecided) -> str:
    """「急落（取得中）」の形。"""
    names = (
        SIGNAL_KIND_LABEL[item.kinds[0]] if len(item.kinds) == 1 else f"{len(item.kinds)} 種類の合図"
    )
    note = None if item.signal.reason is None else _WAITING_NOTE.get(item.signal.reason)
    return f"{names}（{note or '判定できません'}）"


# --- ホーム -----------------------------------------------------------------

# 並べる順。手前（先頭）がいちばん上の行動の銘柄
_RACK_ORDER = {
    GaugeState.SELL: 0,
    GaugeState.REVIEW: 1,
    GaugeState.PENDING: 2,
    GaugeState.UNKNOWN: 2,
    GaugeState.NONE: 4,
}
_OVER_ORDER = 3
_SEGMENTS = tuple(Segment)


def rack(
    holdings: Sequence[Holding], settings: Settings, actions: Sequence[Action]
) -> tuple[tuple[Holding, Gauge], ...]:
    """売り → 見直し → 判定待ち・判定できない → あふれた → 合図なし。同じ中は、行動の順・枠の順・記号の順。

    判定待ちの中では、売りの合図が分からない銘柄を先に置く（主役の文がその銘柄のことを言うため）。
    """
    first: dict[str, int] = {}
    for index, action in enumerate(actions):
        first.setdefault(action.ticker, index)

    def key(item: tuple[Holding, Gauge]) -> tuple[bool, int, int, bool, int, str]:
        holding, gauge = item
        at = first.get(holding.ticker, len(actions))
        order = _OVER_ORDER if gauge.over else _RACK_ORDER[gauge.state]
        later = not (gauge.state in _OPEN and is_sell_line_open(holding))
        # いちばん上の行動の銘柄は、状態の順に関わらず手前（「売る」と決めた見直しの合図は、持ち続ける売りより上）
        top = at == 0 and bool(actions)
        return not top, order, at, later, _SEGMENTS.index(holding.segment), holding.ticker

    return tuple(sorted(((h, holding_gauge(h, settings)) for h in holdings), key=key))


def _undecided_rest(undecided: Sequence[Undecided]) -> tuple[str, ...]:
    """どの銘柄のどの合図かは、すぐ下の「判定待ち」の節で言う。"""
    if not undecided:
        return ()
    return (f"ほかに ? 判定待ち {len({item.ticker for item in undecided})} 銘柄",)


def _edit_link(holding: Holding) -> LinkView | None:
    if holding.instrument_id is None:
        return None
    return LinkView("入力する", f"/holdings/{holding.ticker}/input")


def home_hero(snapshot: PortfolioSnapshot, board: SignalBoard) -> HeroView:
    """持っている銘柄があり、値を読めたときのホーム。"""
    today = snapshot.today or board.expected_day
    placed = rack(snapshot.holdings, snapshot.settings, board.actions)
    gauges = tuple(
        gauge_view(h.ticker, g, pins=(_tag_pin(h.ticker, g),)) for h, g in placed[:RACK_GAUGES]
    )
    front, gauge = placed[0]

    if board.actions:
        action = board.actions[0]
        sell = action.event.kind in SELL_KINDS
        word = _WORD[OverallState.SELL if sell else OverallState.REVIEW]
        return HeroView(
            view="rack",
            title=f"今日すること　{word}",
            gauges=gauges,
            symbol="!",
            word=word,
            is_alert=True,
            number=action.ticker,
            number_label=front.name,  # 合図の名前は、すぐ下の文が言う
            lines=_action_lines(action),
            date_text=_judged_text(_trade_date(front), today),
            rests=_undecided_rest(board.undecided),
            link=LinkView(f"{action.ticker} の詳細", f"/holdings/{action.ticker}"),
            link_ticker=action.ticker,
        )

    if not board.sell_lines_complete:
        unknown = gauge.state is GaugeState.UNKNOWN
        word = _WORD[OverallState.SELL_UNKNOWN if unknown else OverallState.SELL_PENDING]
        own = next(
            (
                item
                for item in board.undecided
                if item.ticker == front.ticker and not SELL_KINDS.isdisjoint(item.kinds)
            ),
            None,
        )
        reason = None if own is None else undecided_text(own, trade_date=_trade_date(front))
        why = "" if reason is None else reason.text
        if board.sell_lines_open == 1:
            sentence = f"{front.ticker} の売りの合図をまだ判定できていません"
            why = why.removeprefix(f"{front.ticker}：")
        else:
            sentence = f"売りの合図は{board.sell_lines_open}銘柄でまだ判定できていません"
        return HeroView(
            view="rack",
            title=f"今日すること　{word}",
            gauges=gauges,
            symbol="?",
            word=word,
            sentence=sentence,
            lines=(_line(why),) if why else (),
            rests=_undecided_rest([item for item in board.undecided if item is not own]),
            link=_edit_link(front) if reason is not None and reason.needs_edit else None,
        )

    if board.not_current:
        judged = f"見直しの合図は{board.not_current}銘柄でまだ判定できていません"
    else:
        judged = f"{_close_of(board.expected_day, today)}で判定しました"
    over = tuple(_over_text(h) for h, g in placed if g.over)
    return HeroView(
        view="rack",
        title="今日すること　合図なし",
        gauges=gauges,
        symbol="－",
        word=_WORD[OverallState.NONE],
        sentence="今日することはありません",
        lines=(_line(judged),),
        rests=(*over, *_undecided_rest(board.undecided)),
    )


def _over_text(holding: Holding) -> str:
    pct = holding_pct_from_entry(holding)
    gain = "" if pct is None else f"（買値比 {fmt.signed_percent(pct)}）"
    return f"▲ {holding.ticker} が高値を更新{gain}"


def empty_hero(screen: str = "ホーム") -> HeroView:
    return HeroView(
        view="rack",
        title=f"{screen}　まだ銘柄がありません",
        gauges=(blind_gauge(),),
        symbol="",
        word="はじめに",
        sentence="まだ銘柄がありません",
        lines=(HeroLine("保有銘柄を登録すると、合図を判定します"),),
        link=LinkView("銘柄を登録する", "/settings/instruments/new/holding"),
    )


def error_hero(screen: str = "ホーム") -> HeroView:
    return HeroView(
        view="rack",
        title=f"{screen}　データを読めませんでした",
        gauges=(blind_gauge(),),
        symbol="?",
        word="データなし",
        sentence="データを読めませんでした",
        lines=(HeroLine("読めなかったものは、この下に出しています"),),
    )


def loading_hero(screen: str = "ホーム") -> HeroView:
    """数字も「いつの値か」も言わない。"""
    return HeroView(
        view="rack",
        title=f"{screen}　読み込んでいます",
        gauges=(blind_gauge(),),
        symbol="",
        word="読み込み中",
        sentence="読み込んでいます",
    )


# --- 銘柄の詳細 ---------------------------------------------------------------


def _number_of(holding: Holding, action: Action | None) -> tuple[str | None, str | None]:
    """大きく出す数字とその名前。急落は高値から、減配は今期の配当、ほかは買値からの %。"""
    signals = holding.signals
    evidence = {} if action is None else action.event.evidence
    kind = None if action is None else action.event.kind
    if kind is SignalKind.DIVIDEND_CUT and "dps" in evidence:
        return fmt.unit_price(Decimal(evidence["dps"])), "1 株の配当"
    if kind is SignalKind.DRAWDOWN and signals is not None and signals.close and signals.high:
        return fmt.signed_percent((signals.close / signals.high - 1) * 100), "高値比"
    pct = holding_pct_from_entry(holding)
    return (None, None) if pct is None else (fmt.signed_percent(pct), "買値比")


def _others(
    actions: Sequence[Action], undecided: Sequence[Undecided]
) -> tuple[str, ...]:
    """最初の画面の文に出していない合図と、未判定のもの。"""
    kinds = dict.fromkeys(action.event.kind for action in actions)
    parts = [f"! {SIGNAL_KIND_LABEL[kind]}" for kind in kinds]
    parts += [f"? {_open_text(item)}" for item in undecided]
    return () if not parts else (f"ほかに {'・'.join(parts)}",)


def _play_key(ticker: str, actions: Sequence[Action], over_since: date | None) -> str | None:
    """初めて開いたときだけ流す演出の名前。いちばん上の合図に判断を入れてあれば流さない。"""
    if actions:
        event = actions[0].event
        if actions[0].rank not in (ActionRank.SELL, ActionRank.REVIEW):
            return None
        return f"{ticker}:{event.kind}:{event.occurred_on.isoformat()}:{event.stage}"
    return None if over_since is None else f"{ticker}:over:{over_since.isoformat()}"


def detail_hero(
    holding: Holding, settings: Settings, *, today: date, over_since: date | None = None
) -> HeroView:
    """`over_since` は、あふれ始めた日（`gauge.over_since`）。"""
    gauge = holding_gauge(holding, settings)
    word = _WORD[overall_state(holding)]
    actions = actions_for(holding) if gauge.state in _ALERTS else ()
    undecided = undecided_for(holding)
    trade_date = _trade_date(holding)
    close = _close_of(trade_date, today)
    number: str | None = None
    label: str | None = None
    link: LinkView | None = None

    if actions:
        number, label = _number_of(holding, actions[0])
        lines = _action_lines(actions[0])
    elif gauge.state in _OPEN:
        lines, needs_edit = _open_lines(holding, undecided[:1], close=close)
        link = _edit_link(holding) if needs_edit else None
        undecided = undecided[1:]
    else:
        number, label = _number_of(holding, None)
        lines = _quiet_lines(holding, gauge, settings, close=close)
    # 数字が無いときは、1 つ目の文を同じ場所に大きく出し、下では繰り返さない
    sentence = lines[0].text if number is None else None

    return HeroView(
        view="close",
        title=f"{holding.ticker} {holding.name}　{word}",
        gauges=(gauge_view(holding.ticker, gauge, pins=_edge_pins(gauge) or cell_pins(gauge)),),
        symbol=_SYMBOL[gauge.state],
        word=word,
        is_alert=gauge.state in _ALERTS,
        is_over=gauge.over,
        number=number,
        number_label=label,
        sentence=sentence,
        lines=lines if sentence is None else lines[1:],
        date_text=_judged_text(trade_date, today) if actions or gauge.over else None,
        rests=_others(actions[1:], undecided),
        link=link,
        play_key=_play_key(holding.ticker, actions, over_since if gauge.over else None),
    )


def _open_lines(
    holding: Holding, undecided: Sequence[Undecided], *, close: str | None
) -> tuple[tuple[HeroLine, ...], bool]:
    """まだ判定できていない銘柄の文と、入力すれば判定できるか。"""
    kept = () if close is None else (HeroLine(f"値は{close}のままです"),)
    if not undecided:
        return (HeroLine("まだ判定していません"), *kept), False
    found = undecided_text(undecided[0], trade_date=None)
    # 見出しの行に記号があるので、「SMPS：」は省く
    lines = [HeroLine(found.text.removeprefix(f"{holding.ticker}："))]
    if found.note is not None:
        lines.append(HeroLine(found.note))
    return (*lines, *kept), found.needs_edit


def _quiet_lines(
    holding: Holding, gauge: Gauge, settings: Settings, *, close: str | None
) -> tuple[HeroLine, ...]:
    """合図の無い銘柄の 2 つの文。"""
    signals = holding.signals
    judged = "株価はまだ取っていません" if close is None else f"{close}で判定しました"
    if signals is not None and not signals.states:
        return (
            HeroLine("ETF に当てる合図の決まりはありません"),
            HeroLine(judged if close is None else f"値は{close}です"),
        )
    if gauge.over:
        surge = settings.rotation_surge_pct
        if SignalKind.DRAWDOWN in (() if signals is None else signals.states):
            surge = settings.multibagger_surge_pct
        first = HeroLine(f"{surge}% 以上の上がりで、高値を更新しました")
        if gauge.line is None:
            return (first,)
        return first, HeroLine(f"{gauge.line.name}は {fmt.money(gauge.line.value)} です")
    if overall_state(holding) is OverallState.CONFIRMED:
        return HeroLine("確認して、持ち続けると決めた合図があります"), HeroLine(judged)
    return HeroLine("合図はありません"), HeroLine(judged)
