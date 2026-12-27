"""8-K（会社の臨時の報告）の一覧（作り直し② B 部 Task 2・判断 3）。

毎日の取り込みは full-index の行（項目は無い）、会社ごとの埋め（`analysis-fill`）は submissions の一覧（項目あり）から
作り、`sec_8k_filings` に入れる。直近 `KEEP_DAYS` 日ぶんだけ残す。財務の計算の入力（`submission_meta`）には混ぜない。

⚠ 「提出が無い」と「取れていない」を取り違えない。一覧が読めなければ例外にし（0 件にしない）、そろっている最初の日は
`coverage_from` が分かるときだけ返す（取り込めない行が 8-K かもしれなければ、分からないとする）。
⚠ accn と項目は、形を確かめてから DB に入れる。
"""

import logging
import re
from collections.abc import Collection, Iterable
from dataclasses import dataclass, replace
from datetime import date, timedelta
from typing import TYPE_CHECKING

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from src.storage.models import Sec8kFiling

if TYPE_CHECKING:
    # 銘柄の詳細がこのモジュールを読む。`index` は httpx2 を読み、ブラウザの一式には httpx2 が無い
    from src.market.sec_daily.index import FullIndex

logger = logging.getLogger(__name__)

KEEP_DAYS = 400
# 様式はこの 2 つちょうど（`8-K12B` などは入れない）
_FORMS = ("8-K", "8-K/A")
# 数字は ASCII の 0-9 だけ（`\d` は全角の数字なども通すので使わない）
_ACCN_RE = re.compile(r"[0-9]{10}-[0-9]{2}-[0-9]{6}")
_ITEMS_RE = re.compile(r"[0-9., ]*")

# 項目の番号 → 画面の呼び名。表に無い番号は「項目 <番号>」
_ITEM_LABELS = {
    "1.01": "重要な契約",
    "1.02": "契約の終わり",
    "1.03": "破産",
    "1.04": "鉱山の安全",
    "1.05": "サイバー攻撃",
    "2.01": "買収や売却の完了",
    "2.02": "決算の発表",
    "2.03": "借入などの負債",
    "2.04": "借入の早い返済の求め",
    "2.05": "人員削減や撤退",
    "2.06": "減損",
    "3.01": "上場の基準",
    "3.02": "登録しない株の発行",
    "3.03": "株主の権利の変更",
    "4.01": "監査法人の変更",
    "4.02": "過去の決算の訂正",
    "5.01": "支配する株主の変更",
    "5.02": "役員の交代",
    "5.03": "定款や決算期の変更",
    "5.04": "従業員の株の売買の停止",
    "5.05": "倫理規程の変更",
    "5.07": "株主総会の結果",
    "5.08": "株主による取締役の推薦",
    "7.01": "会社の説明",
    "8.01": "その他の出来事",
}
_EXHIBITS_ITEM = "9.01"  # 添付。出さない


class Filings8kFormatError(Exception):
    """submissions の応答の `filings.recent` が読めない（提出が 0 件なのとは別）。"""


@dataclass(frozen=True)
class Filing8k:
    """8-K の提出 1 件。items は「,」区切りの番号（空の文字列は「項目なし」、None は「分からない」）。"""

    cik: int
    accn: str
    filed: date
    form: str
    items: str | None


def rows_from_index(index: FullIndex, day: date, *, ciks: Collection[int]) -> tuple[Filing8k, ...]:
    """full-index の、その日の `ciks` の会社の 8-K の行（項目は分からないので None）。

    共同提出者の行は同じ accn が CIK ごとに並ぶので、それぞれの会社の行にする。同じ（CIK, accn）は 1 行。
    accn の形が読めない行は入れず、件数だけを警告に出す（例外にしない）。
    """
    wanted = set(ciks)
    rows: dict[tuple[int, str], Filing8k] = {}
    unreadable = 0
    for filing in index.rows:
        if filing.filed != day or filing.form not in _FORMS or filing.cik not in wanted:
            continue
        if not _is_accn(filing.accn):
            unreadable += 1
            continue
        rows[(filing.cik, filing.accn)] = Filing8k(filing.cik, filing.accn, filing.filed, filing.form, None)
    if unreadable:
        logger.warning("accn の形が読めない 8-K の行を入れませんでした: %d 件", unreadable)
    return tuple(rows.values())


def _is_accn(value: object) -> bool:
    return isinstance(value, str) and _ACCN_RE.fullmatch(value) is not None


def _recent_columns(payload: object) -> tuple[list[object], list[object], list[object], list[object]]:
    """`filings.recent` の（accn・様式・提出日・項目）の列。必須の列が読めなければ `Filings8kFormatError`。"""
    filings = payload.get("filings") if isinstance(payload, dict) else None
    recent = filings.get("recent") if isinstance(filings, dict) else None
    if not isinstance(recent, dict):
        raise Filings8kFormatError("submissions の filings.recent が無い")
    accns = recent.get("accessionNumber")
    forms = recent.get("form")
    filed = recent.get("filingDate")
    if not (
        isinstance(accns, list)
        and isinstance(forms, list)
        and isinstance(filed, list)
        and len(accns) == len(forms) == len(filed)
    ):
        raise Filings8kFormatError("submissions の必須の列が欠けている、または長さが違う")
    items = recent.get("items")
    if not isinstance(items, list) or len(items) != len(accns):
        items = [None] * len(accns)
    return accns, forms, filed, items


def _to_date(text: object) -> date | None:
    if not isinstance(text, str):
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def rows_from_submissions(payload: object, *, cik: int, since: date) -> tuple[Filing8k, ...]:
    """submissions の応答（読んだ後の辞書）から、提出日が `since` 以上の 8-K の行を作る。

    accn か提出日が読めない行は、その行だけ捨てる。一覧そのものが読めなければ `Filings8kFormatError`。
    項目は、ASCII の数字・`.`・`,`・半角の空白のほかがあれば None（分からない）。
    """
    rows: list[Filing8k] = []
    for accn, form, filed_text, items in zip(*_recent_columns(payload), strict=True):
        filed = _to_date(filed_text)
        if not _is_accn(accn) or filed is None or filed < since:
            continue
        if not isinstance(form, str) or form.strip() not in _FORMS:
            continue
        rows.append(Filing8k(cik, str(accn), filed, form.strip(), _read_items(items)))
    return tuple(rows)


def _read_items(value: object) -> str | None:
    if not isinstance(value, str) or _ITEMS_RE.fullmatch(value) is None:
        return None
    return value.strip()


def _may_hide_8k(accn: object, form: object, filed: date | None, *, since: date) -> bool:
    """取り込めないのに、`since` 以降の 8-K かもしれない行か。"""
    if filed is not None and filed < since:
        return False
    if not isinstance(form, str):
        return True
    return form.strip() in _FORMS and (filed is None or not _is_accn(accn))


def coverage_from(payload: object, *, since: date) -> date | None:
    """その応答で、8-K がそろっていると言える最初の日（分からなければ None）。

    `since` 以降の 8-K かもしれない行が 1 つでも取り込めなければ None（様式が文字列でない行も含む）。
    古いページ（`filings.files`）が無ければ `since`。あれば、`filings.recent` のいちばん古い提出日の翌日
    （その日の分は途中で切れているかもしれない）と `since` の新しいほう。`files` がリストとして読めないときは、
    古いページがあるものとして扱う。
    """
    try:
        accns, forms, filed_texts, _ = _recent_columns(payload)
    except Filings8kFormatError:
        return None
    filed = [_to_date(text) for text in filed_texts]
    if any(_may_hide_8k(*row, since=since) for row in zip(accns, forms, filed, strict=True)):
        return None
    # `_recent_columns` が通ったので、payload と filings は辞書
    assert isinstance(payload, dict)
    if payload["filings"].get("files") == []:
        return since
    oldest = min((day for day in filed if day is not None), default=None)
    if oldest is None or oldest == date.max:
        return None
    return max(since, oldest + timedelta(days=1))


def _unique(rows: Iterable[Filing8k]) -> dict[tuple[int, str], Filing8k]:
    """（CIK, accn）ごとに 1 行にする（項目は、分かっているほうを残す）。"""
    unique: dict[tuple[int, str], Filing8k] = {}
    for row in rows:
        key = (row.cik, row.accn)
        kept = unique.get(key)
        if kept is None:
            unique[key] = row
        elif kept.items is None:
            unique[key] = replace(kept, items=row.items)
    return unique


def store_8k(session: Session, rows: Iterable[Filing8k], *, today: date) -> int:
    """8-K の行を入れて、新しく入れた行の数を返す。commit はしない（flush まで）。

    同じ（CIK, accn）があれば、項目が空（NULL）のときだけ埋める（提出日と様式は変えない）。
    `today` の `KEEP_DAYS` 日前より古い行は入れず、表の全部の会社から消す。
    """
    cutoff = today - timedelta(days=KEEP_DAYS)
    session.execute(delete(Sec8kFiling).where(Sec8kFiling.filed < cutoff))
    fresh = _unique(row for row in rows if row.filed >= cutoff)
    if not fresh:
        return 0
    ciks = {cik for cik, _ in fresh}
    existing = {
        (row.cik, row.accn): row
        for row in session.scalars(select(Sec8kFiling).where(Sec8kFiling.cik.in_(ciks)))
    }
    added = 0
    for key, row in fresh.items():
        stored = existing.get(key)
        if stored is None:
            session.add(
                Sec8kFiling(cik=row.cik, accn=row.accn, filed=row.filed, form=row.form, items=row.items)
            )
            added += 1
        elif stored.items is None and row.items is not None:
            stored.items = row.items
    session.flush()
    return added


def item_labels(items: str | None) -> tuple[str, ...]:
    """項目の番号の並び（「,」区切り）を、画面の呼び名にする。順は元のまま。添付（9.01）と重なりは出さない。"""
    numbers = dict.fromkeys(part.strip() for part in (items or "").split(","))
    return tuple(
        _ITEM_LABELS.get(number, f"項目 {number}")
        for number in numbers
        if number and number != _EXHIBITS_ITEM
    )
