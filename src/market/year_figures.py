"""年度ごとの在庫と利息を、SEC から `financial_facts` に足す（設計 docs/specs/2026-12-20-analysis-rebuild-design.md の 33 章）。

「稼ぐ力と借金」の表だけが使う参考の値で、候補の条件にも合図にも使わない。毎日の処理の中で 2 段で取る。

1. frames: 1 回の取得で、1 項目・1 期間の全社の値が返る。直近の年をまとめて取る
2. companyconcept: frames は `InterestExpenseNonoperating` の値を多く落としている（2026-12-31 に測ると、2025 年度の
   10-K にある値の 8 割が無かった。ほかの項目は 97% 以上ある）。最新の年度の費用の利息がまだ無い会社だけ、1 社ずつ取る

まだ無い行だけを足す。何度流しても同じ結果になるので、どこまで取ったかの記録は持たない。2 段目は、このタグを
使わない会社（1,250 社ほど）に毎回聞き直すことになり 5 分ほどかかるので、週末の回と、frames の行がまとめて入った回
（初回と、種を入れ替えた直後）だけ流す。

- 入れるのは、年度末（通年の純利益がある期末）の値で、提出メタのある 10-K・10-Q（訂正を含む）のものだけ
- 期末の寄せ方・値の直し方は、毎日の取り込み（`sec_daily.convert`）と同じ関数を使う
- 項目は `TARGET_ITEMS`・`ANALYSIS_ITEMS` に入れない（FSDS の受入の照合の対象を変えないため）

⚠ 毎日の処理（Actions）だけで流す。PC の `data/private/market.db` に入れると、FSDS の受入の行数の照合に合わなくなる。
"""

import json
import time
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from datetime import date, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from src.market.analysis_fill import eligible_analysis_ciks
from src.market.http import FetchError
from src.market.metric_items import MetricItem
from src.market.sec_daily import SecDailyError
from src.market.sec_daily.convert import to_fact
from src.scoring.earning_power import is_finance
from src.scoring.point_in_time import ALLOWED_FORMS
from src.scoring.tag_selection import SPECS
from src.storage.facts_repo import FactInput, add_facts
from src.storage.models import FinancialFact, SecCompanyInfo, SubmissionMeta

FRAMES_URL = "https://data.sec.gov/api/xbrl/frames/us-gaap/{tag}/USD/{period}.json"
CONCEPT_URL = "https://data.sec.gov/api/xbrl/companyconcept/CIK{cik:010d}/us-gaap/{tag}.json"

# frames が落としている項目
_GAP_ITEM = MetricItem("us-gaap", "InterestExpenseNonoperating", "USD", is_instant=False)
YEAR_ITEMS: tuple[MetricItem, ...] = (
    MetricItem("us-gaap", "InventoryNet", "USD", is_instant=True),
    MetricItem("us-gaap", "InterestExpense", "USD", is_instant=False),
    _GAP_ITEM,
    MetricItem("us-gaap", "InterestAndDebtExpense", "USD", is_instant=False),
    MetricItem("us-gaap", "InterestExpenseDebt", "USD", is_instant=False),
    MetricItem("us-gaap", "InterestPaidNet", "USD", is_instant=False),
)
YEAR_TAGS: frozenset[str] = frozenset(item.tag for item in YEAR_ITEMS)

# 今年から何年前まで取るか。表は 4 年度で、いちばん新しい年度は去年か一昨年のことがある
_YEARS_BACK = 5
_NOT_FOUND = 404
# 2 段を合わせた時間の上限（秒）。SEC が遅い日に、毎日の処理の残りの時間を使い切らない
_BUDGET_SECONDS = 900.0
# frames からこれだけ入ったら、初回か種を入れ替えた直後とみなす（全部で 46,000 行ほど。10-K の多い日でも数千行）
_FRESH_ROWS = 10_000
_SATURDAY = 5


@dataclass(frozen=True)
class YearFigures:
    """`fill_year_figures` の結果。

    - frames / empty: frames で値を読めた期間の数と、SEC にまだ無い（404）期間の数
    - rows: 新しく入れた行の数（2 段の合計）
    - conflicts: 同じ鍵で値が違う行がもうあり、入れなかった数
    - dropped: 値の形が悪く、捨てた数
    - asked / found: 1 社ずつ取りに行った会社の数（流さない回は 0）と、そのうち応答があった数
    - failed: 1 社ずつの取得に失敗したか、応答の形が違った会社の数（次の回が取り直す）
    - remaining: 時間の上限で、手を付けなかった会社の数
    """

    frames: int
    empty: int
    rows: int
    conflicts: int
    dropped: int
    asked: int
    found: int
    failed: int
    remaining: int


def _periods(item: MetricItem, today: date) -> Iterator[str]:
    """取る期間の名前。残高は四半期末ごと（決算月が会社で違うため）、期間の値は年ごと。"""
    for year in range(today.year - _YEARS_BACK, today.year + 1):
        if item.is_instant:
            yield from (f"CY{year}Q{quarter}I" for quarter in range(1, 5))
        else:
            yield f"CY{year}"


def _read(body: str, item: MetricItem, *keys: str) -> list[object]:
    """応答の、`keys` をたどった先の並び。形か、応答に書かれた項目の名前が違えば `SecDailyError`。"""
    try:
        found = json.loads(body)
    except ValueError:
        raise SecDailyError("在庫と利息の応答が JSON でない") from None
    if not isinstance(found, dict) or found.get("tag") != item.tag:
        raise SecDailyError("在庫と利息の応答が、頼んだ項目のものでない")
    for key in keys:
        found = found.get(key) if isinstance(found, dict) else None
    if not isinstance(found, list):
        raise SecDailyError("在庫と利息の応答に、値の並びが無い")
    return found


class _Converter:
    """SEC の点を、入れてよい財務の行に直す（年度末の値で、提出メタのある提出のものだけ）。"""

    def __init__(self, session: Session, today: date) -> None:
        # 画面が採用する様式だけ。ほかの様式（20-F・S-4 など）の行を入れると、値があるのに画面に出ない会社ができる
        self._filings = {
            (cik, accn)
            for cik, accn in session.execute(
                select(SubmissionMeta.cik, SubmissionMeta.accn).where(SubmissionMeta.form.in_(ALLOWED_FORMS))
            )
        }
        self.year_ends = {
            (cik, end)
            for cik, end, accn in session.execute(
                select(FinancialFact.cik, FinancialFact.end, FinancialFact.accn).where(
                    FinancialFact.taxonomy == "us-gaap",
                    FinancialFact.tag == "NetIncomeLoss",
                    FinancialFact.qtrs == 4,
                )
            )
            if (cik, accn) in self._filings
        }
        self._today = today
        self._drops: Counter[str] = Counter()
        self._problems: list[str] = []

    @property
    def dropped(self) -> int:
        return sum(self._drops.values()) + len(self._problems)

    def facts(self, points: Iterable[object], item: MetricItem, *, cik: int | None = None) -> Iterator[FactInput]:
        """`cik` は、点が CIK を持たない応答（companyconcept）のときに渡す。"""
        qtrs = 0 if item.is_instant else 4
        for point in points:
            if not isinstance(point, dict):
                self._drops["shape"] += 1
                continue
            owner, accn = point.get("cik") if cik is None else cik, point.get("accn")
            if not isinstance(owner, int) or not isinstance(accn, str) or (owner, accn) not in self._filings:
                continue
            converted = to_fact(
                point, item, cik=owner, accn=accn, limit=self._today, drops=self._drops, problems=self._problems,
                drop_out_of_range=True,
            )  # fmt: skip
            if converted is None:
                continue
            fact, _ = converted
            if fact.qtrs == qtrs and (owner, fact.end) in self.year_ends:
                yield fact


def _without_interest(session: Session, year_ends: set[tuple[int, date]]) -> list[int]:
    """最新の年度の費用の利息が、どのタグでも無い会社（適格で ETF でない。表に利息を出さない金融は除く）。"""
    newest: dict[int, date] = {}
    for cik, end in year_ends:
        newest[cik] = max(end, newest.get(cik, end))
    have = {
        (cik, end)
        for cik, end in session.execute(
            select(FinancialFact.cik, FinancialFact.end).where(
                FinancialFact.taxonomy == "us-gaap",
                FinancialFact.tag.in_(SPECS["interest_expense"].tag_priority),
                FinancialFact.qtrs == 4,
            )
        )
    }
    sic = {cik: code for cik, code in session.execute(select(SecCompanyInfo.cik, SecCompanyInfo.sic))}
    return [
        cik
        for cik in eligible_analysis_ciks(session)
        if cik in newest and (cik, newest[cik]) not in have and not is_finance(sic.get(cik))
    ]


def fill_year_figures(
    session: Session,
    *,
    fetch: Callable[[str], str],
    now: datetime,
    clock: Callable[[], float] = time.monotonic,
) -> YearFigures:
    """直近の年の在庫と利息を取り、まだ無い行を足す（段ごとに commit する）。

    frames の段の、取得の失敗は `FetchError`、応答の形の違いと時間の上限は `SecDailyError`（何も入れない）。
    1 社ずつの段の失敗は数えて次の会社へ進み、時間の上限では、それまでに取れた分を入れて返す。
    """
    started = clock()
    today = now.date()
    converter = _Converter(session, today)
    facts: list[FactInput] = []
    frames = empty = 0
    for item in YEAR_ITEMS:
        for period in _periods(item, today):
            if clock() - started >= _BUDGET_SECONDS:
                raise SecDailyError("frames の取得が時間の上限を過ぎた")
            try:
                points = _read(fetch(FRAMES_URL.format(tag=item.tag, period=period)), item, "data")
            except FetchError as exc:
                if exc.status != _NOT_FOUND:
                    raise
                empty += 1  # まだ始まっていない期間か、誰も報告していない期間
                continue
            frames += 1
            facts += converter.facts(points, item)
    if not frames:
        raise SecDailyError("frames を 1 つも読めなかった")
    first = add_facts(session, tuple(facts), now=now)

    facts = []
    asked = found = failed = 0
    # 土曜の回は、遅れると UTC の日曜になる
    asks = now.weekday() >= _SATURDAY or first.new_count >= _FRESH_ROWS
    targets = _without_interest(session, converter.year_ends) if asks else []
    for cik in targets:
        if clock() - started >= _BUDGET_SECONDS:
            break
        asked += 1
        try:
            body = fetch(CONCEPT_URL.format(cik=cik, tag=_GAP_ITEM.tag))
            points = _read(body, _GAP_ITEM, "units", _GAP_ITEM.unit)
        except FetchError as exc:
            failed += exc.status != _NOT_FOUND  # 404 は、その会社がこのタグを使っていない
            continue
        except SecDailyError:
            failed += 1
            continue
        found += 1
        facts += converter.facts(points, _GAP_ITEM, cik=cik)
    second = add_facts(session, tuple(facts), now=now)
    return YearFigures(
        frames=frames,
        empty=empty,
        rows=first.new_count + second.new_count,
        conflicts=len(first.conflicts) + len(second.conflicts),
        dropped=converter.dropped,
        asked=asked,
        found=found,
        failed=failed,
        remaining=len(targets) - asked,
    )
