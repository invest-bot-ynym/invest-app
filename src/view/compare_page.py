"""今の乗換の銘柄と候補の比べの画面 `/holdings/{ticker}/compare/{other}`（作り直し③ 設計 12-2）。

DB もテンプレートも触らない純粋関数。両方の銘柄にある材料だけを並べ、どちらが良いかは書かない。
形は `docs/design/2026-12-25-p4-parts.md` の 3-5。
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from fractions import Fraction

from src.ai.compare_prompt import (
    COMPARE_PERIODS,
    CompareSide,
    CompareSource,
    shared_facts,
)
from src.ai.prompt import DATA_MISSING, Fact, shown_value
from src.analysis.segments import Segment
from src.domain.gauge import Cell
from src.domain.labels import SEGMENT_CONDITIONS, compare_title
from src.view import format as fmt
from src.view.ai_readings import AiReadingsView
from src.view.hero import HeroLine, HeroView, count_gauge
from src.view.nav import ASK_PATH, FrameView, Tab
from src.view.scale import PairRowView, bars
from src.view.screening import SHORT_CONDITION_LABEL

NOT_SIGNAL_TEXT = "乗り換えの合図ではありません"
NO_FACTS_TEXT = "? 両方にそろう材料がありません"

# 画面に出す材料の名前（助詞を入れない短い名詞）。AI に渡す文の名前は変えない
_NAMES: dict[str, str] = {
    "distance_from_high": "高値比",
    "excess_return": "対 S&P 500",
    "above_average": "50 日平均比",
    "month_return": "1 か月上昇率",
    "week_return": "1 週間上昇率",
    "month_peak": "半年内の最大 1 か月上昇",
    "week_peak": "半年内の最大 1 週間上昇",
    "rise_from_low": "1 年の安値比",
    "revenue_growth": "売上成長率",
    "gross_profit_growth": "粗利益成長率",
    "gross_profit_to_assets": "粗利益／総資産",
    "gross_margin": "粗利益率",
    "margin_move": "粗利益率変化",
    "share_change": "株式数増減",
    "asset_profit_gap": "資産−利益 成長差",
    "fy_revenue": "売上高",
    "fy_margin": "営業利益率",
    "fy_eps": "1 株利益",
    "fy_fcf": "フリーキャッシュフロー",
    "quarter_revenue": "四半期売上",
    "quarter_operating_income": "四半期営業利益",
    "quarter_net_income": "四半期純利益",
    "memo_1": "資料メモ",
    "memo_2": "資料メモ 2",
}
_CONDITION = "condition:"
# 条件の状態の語 → (記号, 区画)
_STATES: dict[str, tuple[str, Cell]] = {
    "そろった": ("✓", Cell.CLEAR),
    "そろわない": ("×", Cell.OFF),
    "上がりすぎ": ("!", Cell.OFF),
}
# 長さで比べられる値の形（符号・数・単位）。億ドルなどの額は、単位がそろわないので文のまま
_NUMBER = re.compile(r"^([+−]?)(\d[\d,]*(?:\.\d+)?) ?(%|ポイント|倍)$")


_ISO_DAY = re.compile(r"(\d{4}-\d{2}-\d{2}) ?")
_FILED = re.compile(r"（(\d{4}-\d{2}-\d{2}) 提出）")


@dataclass(frozen=True)
class CompareMarkView:
    """数字で比べられない材料の 1 銘柄分。"""

    ticker: str
    on: bool
    mark: str
    word: str


@dataclass(frozen=True)
class CompareTextView:
    ticker: str
    value: str


@dataclass(frozen=True)
class CompareRowView:
    """両方にある材料 1 つ。`pair`・`marks`・`texts` のどれか 1 つを出す。"""

    name: str
    pair: tuple[PairRowView, ...] = ()
    marks: tuple[CompareMarkView, ...] = ()
    texts: tuple[CompareTextView, ...] = ()
    note: str | None = None  # 値の日


@dataclass(frozen=True)
class CompareLinkView:
    href: str
    label: str
    line: str


@dataclass(frozen=True)
class ComparePageView:
    """`ticker` は今の銘柄（「AI 解説」の節が使う）。"""

    ticker: str
    title: str
    frame: FrameView
    hero: HeroView
    links: tuple[CompareLinkView, ...]
    rows: tuple[CompareRowView, ...]
    missing_text: str | None  # 両方とも値の無い材料の名前をまとめた 1 文
    empty_text: str
    notes: tuple[str, ...]
    ai_readings: AiReadingsView


def _name(fact: Fact) -> str:
    if fact.key.startswith(_CONDITION):
        key = fact.key.removeprefix(_CONDITION)
        return SHORT_CONDITION_LABEL.get(key, key)
    return _NAMES.get(fact.key, fact.name.split("（", 1)[0])


def _number(text: str) -> tuple[Fraction, str] | None:
    found = _NUMBER.match(text)
    if found is None:
        return None
    sign, digits, unit = found.groups()
    value = Fraction(digits.replace(",", ""))
    return (-value if sign == fmt.MINUS else value), unit


def _day(value: str | None, today: date) -> str | None:
    if value is None:
        return None
    try:
        return fmt.day_label(date.fromisoformat(value), today=today)
    except ValueError:
        return value


def _note(a: Fact, b: Fact, tickers: tuple[str, str], today: date) -> str | None:
    days = (_day(a.as_of, today), _day(b.as_of, today))
    if days[0] == days[1]:
        return None if days[0] is None else f"{days[0]}の値"
    return "・".join(
        f"{ticker} {day}の値" for ticker, day in zip(tickers, days, strict=True) if day is not None
    )


def _mark(ticker: str, word: str) -> CompareMarkView:
    """条件の状態。分からないときの理由の文は、画面では短い語にする。"""
    found = _STATES.get(word)
    if found is None:
        return CompareMarkView(ticker, False, "?", "判定できない")
    return CompareMarkView(ticker, found[1] is Cell.CLEAR, found[0], word)


def _shown(fact: Fact) -> str:
    value = shown_value(fact, COMPARE_PERIODS)
    return DATA_MISSING if value.startswith(DATA_MISSING) else value


def _is_missing(fact: Fact) -> bool:
    return not fact.periods and fact.value.startswith(DATA_MISSING)


def _note_text(text: str, tickers: tuple[str, str], today: date) -> str:
    """断り書き。A・B は記号に、日付は画面の書き方にする。"""
    for side, ticker in zip("AB", tickers, strict=True):
        if text.startswith(f"{side} の"):
            text = f"{ticker} の{text.removeprefix(f'{side} の')}"
    text = _FILED.sub(r"・\1 提出", text)
    return _ISO_DAY.sub(lambda found: _day(found.group(1), today) or "", text)


def _row(a: Fact, b: Fact, tickers: tuple[str, str], today: date) -> CompareRowView:
    name, note = _name(a), _note(a, b, tickers, today)
    values = (_shown(a), _shown(b))
    if a.key.startswith(_CONDITION):
        marks = tuple(_mark(ticker, value) for ticker, value in zip(tickers, values, strict=True))
        return CompareRowView(name, marks=marks, note=note)
    numbers = (_number(values[0]), _number(values[1]))
    if numbers[0] is not None and numbers[1] is not None and numbers[0][1] == numbers[1][1]:
        pair = bars(
            [
                (tickers[0], numbers[0][0], values[0], True),
                (tickers[1], numbers[1][0], values[1], False),
            ]
        )
        return CompareRowView(name, pair=pair, note=note)
    texts = tuple(CompareTextView(t, v) for t, v in zip(tickers, values, strict=True))
    return CompareRowView(name, texts=texts, note=note)


def _cells(side: CompareSide) -> Sequence[Cell]:
    """rotation の条件の区画（株価の確かめの鍵は数えない）。"""
    values = {fact.key: fact.value for fact in side.facts}
    return tuple(
        _STATES.get(values.get(f"{_CONDITION}{key}", ""), ("?", Cell.WAIT))[1]
        for key in SEGMENT_CONDITIONS[Segment.ROTATION]
        if key != "price"
    )


def build_compare_page(source: CompareSource, ai_readings: AiReadingsView) -> ComparePageView:
    a, b = source.a, source.b
    tickers = (a.ticker, b.ticker)
    title = compare_title(*tickers)
    day = source.basis_date
    shared = shared_facts(source)
    missing = [
        _name(item.a) for item in shared if _is_missing(item.a) and _is_missing(item.b)
    ]
    return ComparePageView(
        ticker=a.ticker,
        title=title,
        # 記号が 2 つなので、見出しの行には付けない（主役の文に入っている）
        frame=FrameView(
            Tab.PICKS,
            "比較",
            back_href=f"/holdings/{b.ticker}",
            ask_href=ai_readings.prompt_href or ASK_PATH,
            has_hero=True,
        ),
        hero=HeroView(
            view="rack",
            title=f"{title}　材料の比較",
            gauges=tuple(count_gauge(_cells(side), tag=side.ticker) for side in (a, b)),
            symbol="",
            word="材料の比較",
            sentence=title,
            lines=(HeroLine(NOT_SIGNAL_TEXT),),
            is_part=True,
        ),
        links=tuple(
            CompareLinkView(f"/holdings/{side.ticker}", f"{side.ticker} の画面", side.name)
            for side in (a, b)
        ),
        rows=tuple(
            _row(item.a, item.b, tickers, day)
            for item in shared
            if not (_is_missing(item.a) and _is_missing(item.b))
        ),
        missing_text=f"? {DATA_MISSING}：{'・'.join(missing)}" if missing else None,
        empty_text=NO_FACTS_TEXT,
        notes=tuple(_note_text(text, tickers, day) for text in source.notes),
        ai_readings=ai_readings,
    )
