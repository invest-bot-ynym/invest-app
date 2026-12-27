"""companyfacts を、FSDS と同じ行の規則で財務の行・株式数へ直す（P3 Task 5・判断 7）。

DB を触らない。毎日の取り込みの行は、FSDS の取り込み（PC。人の承認つき）と同じ鍵
（cik・分類・タグ・単位・期末・qtrs・accn）で入り、四半期ごとの突き合わせで照らされる。そのため:

- 対象は `TARGET_ITEMS` のうち **us-gaap** のタグと単位（FSDS は us-gaap 以外を入れない。`FsdsFact`・
  `RowDropReason.NOT_US_GAAP`。本番の写しの `financial_facts` も全行 us-gaap）。dei の株式数は財務の行にせず、
  `shares` として別に返す
- 値は FSDS と同じ `normalize_value`（val と scale）
- 期末は「いちばん近い月末」にそろえる（52／53 週の決算を FSDS の `ddate` と同じ月末に寄せる）
- `qtrs` は期間の日数を 91.25 で割って四捨五入（残高は 0。0〜4 の外はその行を捨てる）。`start` は入れない

分析の材料（`ANALYSIS_ITEMS`。別の表 `analysis_facts` へ入れる）は、同じ値の規則で `analysis_facts_for_filing`・
`analysis_facts_for_company` が直す（下の「分析の材料」の節）。

検査に落ちる提出は、行を 1 つも入れずに検疫にする（`problems`）。FSDS は人の承認が検査の後ろにあるが、
毎日の取り込みには無いため、FSDS が「1 行を捨てる」だけの異常のうち、値が壊れている疑いのあるものは提出ごと止める。
"""

import calendar
import math
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, timedelta

from src.market.analysis_items import ANALYSIS_ITEMS, filed_from
from src.market.fsds.value_norm import ValueDropReason, normalize_value
from src.market.metric_items import TARGET_ITEMS, MetricItem
from src.market.shares_outstanding import SharesRow, parse_companyfacts_shares
from src.scoring.point_in_time import ALLOWED_FORMS
from src.storage.facts_repo import AnalysisFactInput, FactInput

# FSDS が入れる分類（`FsdsFact.taxonomy`）。dei は入れない
_ITEMS: tuple[MetricItem, ...] = tuple(item for item in TARGET_ITEMS if item.taxonomy == "us-gaap")

_MIN_END = date(1990, 1, 1)
_MIN_QTRS, _MAX_QTRS = 0, 4
_INT64_MAX = 2**63 - 1
_INT64_MIN = -(2**63)  # FSDS の value_norm と同じ範囲（最小値も通す）
# 値が小数の桁数の上限を超える・空は、FSDS と同じく 1 行だけ捨てる（提出は検疫にしない）。
# それ以外の値の異常（数でない・NaN・桁あふれ）は、値が壊れている疑いがあるので検疫にする
_DROPPED_VALUE_REASONS = frozenset({ValueDropReason.EMPTY, ValueDropReason.EXPONENT_TOO_SMALL})


@dataclass(frozen=True)
class Converted:
    """1 つの提出の変換結果。

    - facts: 財務の行（`start` は無し）
    - shares: 会社の発行済株式数の行（companyfacts の `EntityCommonStockSharesOutstanding` の全部。
      提出ごとの表紙の値で、`shares_outstanding_facts` と同じ形）
    - drops: 捨てた行の数（理由ごと。`bad_end`・`bad_start`・`bad_qtrs`・`empty`・`exponent_too_small`・`duplicate`）
    - problems: 検疫に回す理由（1 つでもあれば、この提出は何も入れない）
    """

    facts: tuple[FactInput, ...]
    shares: tuple[SharesRow, ...]
    drops: Counter[str]
    problems: tuple[str, ...]


def month_end_nearest(day: date) -> date:
    """いちばん近い月末。前の月末と後ろの月末が同じ遠さなら、後ろ（その月の末日）を採る。

    0001-01-01〜15 は前の月末が日付の範囲の外なので、`date.min` を返す（例外を漏らさない）。
    """
    last_day = calendar.monthrange(day.year, day.month)[1]
    if last_day - day.day <= day.day:
        return day.replace(day=last_day)
    first = day.replace(day=1)
    if first == date.min:
        return date.min
    return first - timedelta(days=1)


def _one_year_after(day: date) -> date:
    """1 年後（2/29 は 2/28）。9999 年は `date.max` で頭打ち。"""
    if day.year >= date.max.year:
        return date.max
    try:
        return day.replace(year=day.year + 1)
    except ValueError:  # 2/29
        return day.replace(year=day.year + 1, day=28)


def _as_date(value: object) -> date | None:
    """`YYYY-MM-DD` の文字列だけを日付にする（`2026-W50-1` や `20261207` のような別の書式は読まない）。"""
    if not isinstance(value, str) or len(value) != 10 or value[4] != "-" or value[7] != "-":
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _qtrs(start: date | None, end: date) -> int:
    """期間の日数を 91.25 で割って四捨五入（0.5 は切り上げ）。残高（開始が無い）は 0。"""
    if start is None:
        return 0
    return ((end - start).days * 8 + 365) // 730


def parse_shares(companyfacts: object) -> tuple[SharesRow, ...]:
    """会社の発行済株式数の行（`EntityCommonStockSharesOutstanding` の全部）。読めなければ `ValueError`。

    `parse_companyfacts_shares`（PC の `shares` と同じ読み方）に、DB へ入れる前の型と範囲の検査を足す。
    """
    try:
        rows = parse_companyfacts_shares(companyfacts)
    except ValueError as exc:
        raise ValueError(f"株式数の行を読めない（{type(exc).__name__}）") from exc
    for row in rows:
        if (
            not isinstance(row.accn, str)
            or not row.accn
            or not isinstance(row.form, str)
            or not _INT64_MIN <= row.val <= _INT64_MAX
        ):
            raise ValueError("株式数の行の型か値が不正")
    return rows


def facts_for_filing(
    companyfacts: object, *, cik: int, accn: str, filed: date
) -> Converted:
    """companyfacts のうち `accn` の提出の値だけを、財務の行と株式数へ直す。`filed` は提出日。"""
    problems: list[str] = []
    drops: Counter[str] = Counter()
    if not isinstance(companyfacts, dict):
        return Converted((), (), drops, ("companyfacts の形が辞書でない",))
    facts = companyfacts.get("facts")
    if not isinstance(facts, dict):
        return Converted((), (), drops, ("companyfacts の facts の形が辞書でない",))

    limit = _one_year_after(filed)
    rows: dict[tuple[str, str, str, date, int], FactInput] = {}
    for item in _ITEMS:
        points = _points_of(facts, item, problems)
        for point in points:
            _convert_point(point, item, cik=cik, accn=accn, limit=limit, rows=rows, drops=drops, problems=problems)

    shares: tuple[SharesRow, ...] = ()
    try:
        shares = parse_shares(companyfacts)
    except ValueError as exc:
        problems.append(str(exc))
    return Converted(
        facts=tuple(rows.values()),
        shares=shares,
        drops=drops,
        problems=tuple(dict.fromkeys(problems)),  # 同じ理由は 1 つにする（順は保つ）
    )


def _points_of(facts: dict[object, object], item: MetricItem, problems: list[str]) -> list[object]:
    """facts の中の、そのタグ・単位の点の並び。無ければ空。形が違えば問題に入れて空。"""
    taxonomy = facts.get(item.taxonomy)
    if taxonomy is None:
        return []
    if not isinstance(taxonomy, dict):
        problems.append(f"facts の {item.taxonomy} の形が辞書でない")
        return []
    entry = taxonomy.get(item.tag)
    if entry is None:
        return []
    if not isinstance(entry, dict):
        problems.append(f"{item.tag} の形が辞書でない")
        return []
    units = entry.get("units")
    if units is None:
        return []
    if not isinstance(units, dict):
        problems.append(f"{item.tag} の units の形が辞書でない")
        return []
    points = units.get(item.unit)
    if points is None:
        return []
    if not isinstance(points, list):
        problems.append(f"{item.tag} の {item.unit} の形が並びでない")
        return []
    return points


def _convert_point(
    point: object,
    item: MetricItem,
    *,
    cik: int,
    accn: str,
    limit: date,
    rows: dict[tuple[str, str, str, date, int], FactInput],
    drops: Counter[str],
    problems: list[str],
) -> None:
    if not isinstance(point, dict):
        problems.append(f"{item.tag} の点の形が辞書でない")
        return
    if point.get("accn") != accn:
        return
    converted = _to_fact(point, item, cik=cik, accn=accn, limit=limit, drops=drops, problems=problems)
    if converted is None:
        return
    fact, label = converted
    key = (item.taxonomy, item.tag, item.unit, fact.end, fact.qtrs)
    kept = rows.get(key)
    if kept is None:
        rows[key] = fact
    elif (kept.val, kept.scale) == (fact.val, fact.scale):
        drops["duplicate"] += 1
    else:
        problems.append(f"同じ鍵で値が違う 2 件: {label}")


def _to_fact(
    point: dict[object, object],
    item: MetricItem,
    *,
    cik: int,
    accn: str,
    limit: date,
    drops: Counter[str],
    problems: list[str],
    drop_out_of_range: bool = False,
) -> tuple[FactInput, str] | None:
    """点 1 つを財務の行（と、問題の文に使う印）へ直す。捨てる・問題にするときは理由を書いて None。

    accn の一致の確認と、同じ鍵の畳み込みは呼び出し側が行う（財務の行と分析の材料で共通の値の規則）。
    `drop_out_of_range` が真（分析の材料）のとき、期末が範囲の外の値は `bad_end`、開始が終了より後の値は `bad_start` で
    落とし、問題にしない（提出者の打ち間違い。1 つの値で会社の全部の行を止めない）。財務の行（既定）は今までどおり
    問題にする。
    """
    end_raw = _as_date(point.get("end"))
    if end_raw is None:
        drops["bad_end"] += 1
        return None
    label = f"{item.tag}（期末 {end_raw}）"
    start_raw: date | None = None
    if point.get("start") is not None:
        start_raw = _as_date(point["start"])
        if start_raw is None:
            drops["bad_start"] += 1
            return None
        if start_raw > end_raw:
            if drop_out_of_range:
                drops["bad_start"] += 1
            else:
                problems.append(f"期間の開始が終了より後: {label}")
            return None

    raw = point.get("val")
    if isinstance(raw, bool) or not isinstance(raw, int | float):
        problems.append(f"値が数でない: {label}")
        return None
    if isinstance(raw, float) and not math.isfinite(raw):
        problems.append(f"値が NaN か無限大: {label}")
        return None
    if isinstance(raw, int) and not _INT64_MIN <= raw <= _INT64_MAX:
        # 文字列にする前に止める（4300 桁を超える整数の `str()` は `ValueError`）
        problems.append(f"値が int64 の外: {label}")
        return None
    normalized = normalize_value(str(raw))
    if isinstance(normalized, ValueDropReason):
        if normalized in _DROPPED_VALUE_REASONS:
            drops[normalized.value] += 1
        else:
            problems.append(f"値を数として読めない・桁あふれ（{normalized.value}）: {label}")
        return None
    val, scale = normalized

    # 範囲の検査はそろえる前の日付でも先に行う（0001-01 のそろえは `date.min` の外へ出るため）。
    # 下限だけ前に出す: そろえる前が下限より前なら、そろえた後も必ず下限より前。上限は、そろえると
    # 上限の中に入る日付（そろえる前が少し後ろ）が今も通るので、そろえた後の期末で検査する
    if end_raw < _MIN_END:
        if drop_out_of_range:
            drops["bad_end"] += 1
        else:
            problems.append(f"期末が範囲（1990-01-01〜提出日の 1 年後）の外: {label}")
        return None
    end = month_end_nearest(end_raw)
    if end < _MIN_END or end > limit:
        if drop_out_of_range:
            drops["bad_end"] += 1
        else:
            problems.append(f"そろえた期末が範囲（1990-01-01〜提出日の 1 年後）の外: {label}")
        return None
    qtrs = _qtrs(start_raw, end_raw)
    if not _MIN_QTRS <= qtrs <= _MAX_QTRS:
        drops["bad_qtrs"] += 1
        return None

    fact = FactInput(
        cik=cik, taxonomy=item.taxonomy, tag=item.tag, unit=item.unit, end=end, qtrs=qtrs,
        val=val, accn=accn, start=None, scale=scale,
    )  # fmt: skip
    return fact, label


# ---------------------------------------------------------------------------
# 分析の材料（作り直し② A 部 判断 2・3・6）
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class AnalysisConverted:
    """分析の材料の変換結果。

    - rows: `analysis_facts` に入れる行（値の規則は財務の行と同じ。`filed` と `form` は companyfacts のその値の分）
    - problems: 1 つでもあれば、この変換の行は何も入れない理由（呼び出し側が入れずに、会社の状態を `failed` にする）
    - drops: 捨てた値の数（理由ごと。財務の行と同じ理由に加えて `no_start`・`conflict`）

    期末が範囲（1990-01-01〜提出日の 1 年後）の外の値と、開始が終了より後の値は、財務の行と違い問題にせず落とす
    （`bad_end`・`bad_start`。提出者の打ち間違い）。
    facts が空のリスト・空の辞書の会社（XBRL の事実を持たない）は、問題ではなく行が 0 の変換にする。
    提出日が `filed_from(tag)` より前の値・様式が `ALLOWED_FORMS` の外の値・`filed` か `form` が読めない値は、
    黙って落とす（入れる範囲の外。問題にしない）。
    期間のタグ（残高でないもの）の `start` の無い値は落とす（`no_start`）。10-K が期末の後の宣言を宣言の日付だけで
    報告する値で、期間の材料には使えず、期末を月末にそろえると同じ月の別の日付の値と鍵が重なるため。
    それでも同じ鍵に違う値が 2 つ以上あれば、その鍵の値は全部落とす（`conflict`。鍵ごとに 1 と数える。
    どちらとも決められないので 1 つを選ばず、問題にもしない。ほかの鍵の行は入れる）。
    """

    rows: tuple[AnalysisFactInput, ...]
    problems: tuple[str, ...]
    drops: Counter[str] = field(default_factory=Counter)


def analysis_facts_for_filing(companyfacts: object, *, cik: int, accn: str) -> AnalysisConverted:
    """companyfacts のうち `accn` の提出の値だけを、分析の材料の行へ直す（前年同期など、その提出が報告した値の全部）。"""
    return _analysis_convert(companyfacts, cik=cik, accn=accn)


def analysis_facts_for_company(companyfacts: object, *, cik: int) -> AnalysisConverted:
    """その会社の、入れる範囲の全部の提出の分析の材料の行。同じ鍵（accn を含む）で値が違う 2 件は、その鍵を落とす。"""
    return _analysis_convert(companyfacts, cik=cik, accn=None)


def _analysis_convert(companyfacts: object, *, cik: int, accn: str | None) -> AnalysisConverted:
    """`accn` があればその提出だけ、None なら会社の全部。"""
    problems: list[str] = []
    drops: Counter[str] = Counter()
    if not isinstance(companyfacts, dict):
        return AnalysisConverted((), ("companyfacts の形が辞書でない",))
    if companyfacts == {}:
        # XBRL の事実を持たない会社は、応答全体が空の `{}` で来ることもある（2026-12-20 の本物の埋めで 7 社）。行が 0 の変換
        return AnalysisConverted((), ())
    facts = companyfacts.get("facts")
    if facts == [] or facts == {}:
        return AnalysisConverted((), ())  # XBRL の事実を持たない会社は facts が空のリストで来る。行が 0 の変換
    if not isinstance(facts, dict):
        return AnalysisConverted((), ("companyfacts の facts の形が辞書でない",))

    rows: dict[tuple[str, str, str, date, int, str], AnalysisFactInput] = {}
    conflicted: set[tuple[str, str, str, date, int, str]] = set()  # 値が割れて落とした鍵（後から来る値も入れない）
    for item in ANALYSIS_ITEMS:
        floor = filed_from(item.tag)
        for point in _points_of(facts, item, problems):
            if not isinstance(point, dict):
                problems.append(f"{item.tag} の点の形が辞書でない")
                continue
            point_accn = point.get("accn")
            if not isinstance(point_accn, str) or not point_accn:
                continue
            if accn is not None and point_accn != accn:
                continue
            filed = _as_date(point.get("filed"))
            form = point.get("form")
            if filed is None or not isinstance(form, str) or form not in ALLOWED_FORMS or filed < floor:
                continue
            if not item.is_instant and point.get("start") is None:
                drops["no_start"] += 1
                continue
            converted = _to_fact(
                point, item, cik=cik, accn=point_accn, limit=_one_year_after(filed),
                drops=drops, problems=problems, drop_out_of_range=True,
            )  # fmt: skip
            if converted is None:
                continue
            fact, _ = converted
            key = (fact.taxonomy, fact.tag, fact.unit, fact.end, fact.qtrs, point_accn)
            if key in conflicted:
                continue
            kept = rows.get(key)
            if kept is None:
                rows[key] = AnalysisFactInput(
                    cik=cik, taxonomy=fact.taxonomy, tag=fact.tag, unit=fact.unit, end=fact.end,
                    qtrs=fact.qtrs, val=fact.val, accn=point_accn, start=None, scale=fact.scale,
                    filed=filed, form=form,
                )  # fmt: skip
            elif (kept.val, kept.scale) != (fact.val, fact.scale):
                del rows[key]
                conflicted.add(key)
                drops["conflict"] += 1
    return AnalysisConverted(
        rows=tuple(rows.values()),
        problems=tuple(dict.fromkeys(problems)),  # 同じ理由は 1 つにする（順は保つ）
        drops=drops,
    )
