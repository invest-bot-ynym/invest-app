"""提出メタデータの読み書き。naive UTC への変換はここだけ（facts_repo と同じ規約）。

同じ (cik, accn) は2度入れない。何度走らせても結果が同じになる。

書き込みは出所ごとに別の関数へ分ける（analysis-framework-review 8章 裁定#2。
計画 2026-09-23-b5 の G4・G5）:
- FSDS: `put_fsds_submission_metas`（FSDS が正なので既存行を上書きする）と
  `delete_stale_fsds_metas`（今回の FSDS に無い FSDS 由来の行を消す）
- submissions API: `merge_api_submission_metas`（FSDS 由来の共通列には触らない）
- `add_submission_metas` はテストの下ごしらえ用（本番コードからは呼ばない）
"""

from collections.abc import Collection
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any, Final, cast

from sqlalchemy import select, text
from sqlalchemy.engine import CursorResult
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from src.scoring.periods import FyeSource
from src.storage.models import SubmissionMeta

# `metadata_source` / `items_source` に入る値（DB の CHECK と同じ。models.py）
SOURCE_FSDS: Final = "fsds"
SOURCE_API: Final = "submissions_api"


@dataclass(frozen=True)
class ParsedFiling:
    """取り込み層から受け取る提出1件。acceptance_datetime は naive UTC。"""

    accn: str
    form: str
    filing_date: date | None
    acceptance_datetime: datetime
    report_date: date | None
    is_amendment: bool
    # --- B-2 で足した提出由来の3列（FSDS の `sub.txt` 由来）--------------------
    # ⚠ 既定は None。現行の submissions API 経路では埋まらない（設計 3-4節）
    #
    # 決算期末（MMDD）。⚠ 月だけへ落とさない（`DD` を捨てる判断は
    # `src/scoring/periods.py` の `grid_month()` が持つ）
    fye: str | None = None
    # ⚠ 提出の会計年度・会計期であって、行自身の年度・期ではない（設計 6-1節）
    filing_fy: int | None = None
    filing_fp: str | None = None
    # --- B-5 で足した列（submissions API の `filings.recent.items`）-------------
    # ⚠ "" は「API が見て、項目が無かった」、None は「API で見ていない」（FSDS は常に None）
    items: str | None = None


@dataclass(frozen=True)
class AddMetasResult:
    new_count: int
    skipped_count: int


@dataclass(frozen=True)
class PutFsdsResult:
    inserted: int
    # 既存行（API 由来を含む）を FSDS の値で上書きした数
    overwritten: int


@dataclass(frozen=True)
class MergeApiResult:
    inserted: int
    # FSDS 由来の行に items だけを補った数（共通列は触っていない）
    items_filled: int
    # API 由来の行を API の値で更新した数
    api_updated: int
    unchanged: int


def _naive_utc(value: datetime) -> datetime:
    """naive は UTC とみなし、aware は UTC へ変換して tzinfo を外す。"""
    if value.tzinfo is None:
        return value
    return value.astimezone(UTC).replace(tzinfo=None)


def _now_naive_utc(now: datetime | None) -> datetime:
    return _naive_utc(now or datetime.now(UTC))


def _items_source(items: str | None) -> str | None:
    """`items` を持つなら出所は API（FSDS は items を持たない）。"""
    return None if items is None else SOURCE_API


def add_submission_metas(
    session: Session,
    cik: int,
    filings: tuple[ParsedFiling, ...],
    *,
    now: datetime | None = None,
    source: str = SOURCE_FSDS,
) -> AddMetasResult:
    """冪等に追加する。既存 (cik, accn) は飛ばす。

    ⚠ テストの下ごしらえ用。本番コードは `put_fsds_submission_metas` /
    `merge_api_submission_metas` を使う（計画 2026-09-23-b5 の G5）。
    挿入行の `metadata_source` は `source`、`items_source` は `items` があれば API。

    事前確認で大半は弾けるが、別プロセス・別セッションが同じ (cik, accn) を
    同時に取り込むと、事前確認をすり抜けて一意制約違反になりうる。
    その保険として、挿入1件ごとに savepoint（begin_nested）で囲み、
    IntegrityError が出たらその行だけ既存扱い（skipped）にして続行する。
    """
    existing = set(
        session.scalars(
            select(SubmissionMeta.accn).where(SubmissionMeta.cik == cik)
        )
    )
    stamp = _now_naive_utc(now)
    new_count = 0
    skipped = 0
    seen: set[str] = set()
    for filing in filings:
        if filing.accn in existing or filing.accn in seen:
            skipped += 1
            continue
        seen.add(filing.accn)
        try:
            with session.begin_nested():
                session.add(
                    SubmissionMeta(
                        cik=cik,
                        accn=filing.accn,
                        form=filing.form,
                        filing_date=filing.filing_date,
                        # aware（例: JST）が来ても naive UTC 規約を守る
                        acceptance_datetime=_naive_utc(filing.acceptance_datetime),
                        report_date=filing.report_date,
                        is_amendment=filing.is_amendment,
                        fetched_at=stamp,
                        fye=filing.fye,
                        filing_fy=filing.filing_fy,
                        filing_fp=filing.filing_fp,
                        metadata_source=source,
                        items=filing.items,
                        items_source=_items_source(filing.items),
                    )
                )
        except IntegrityError:
            # savepoint だけロールバックされる。ここまでは (cik, accn) の
            # 一意制約違反と決め打ちできない（NOT NULL 違反等の別原因もありうる）。
            # ロールバック後に実在を照会し、他プロセスが先に入れていた場合だけ
            # 既存扱い（skipped）にする。実在しなければ別原因なので再送出する
            if (
                session.scalars(
                    select(SubmissionMeta.accn).where(
                        SubmissionMeta.cik == cik,
                        SubmissionMeta.accn == filing.accn,
                    )
                ).first()
                is None
            ):
                raise
            skipped += 1
        else:
            new_count += 1
    # 既存リポジトリ（facts_repo 等）と同じく、リポジトリ層で commit する
    session.commit()
    return AddMetasResult(new_count=new_count, skipped_count=skipped)


def _dedup(filings: tuple[ParsedFiling, ...]) -> list[ParsedFiling]:
    """同じ accn は最初の1件だけ使う（add_submission_metas の `seen` と同じ規則）。"""
    seen: set[str] = set()
    out: list[ParsedFiling] = []
    for filing in filings:
        if filing.accn in seen:
            continue
        seen.add(filing.accn)
        out.append(filing)
    return out


def _existing_rows(session: Session, cik: int) -> dict[str, SubmissionMeta]:
    return {
        row.accn: row
        for row in session.scalars(
            select(SubmissionMeta).where(SubmissionMeta.cik == cik)
        )
    }


def _set_common(row: SubmissionMeta, filing: ParsedFiling) -> None:
    """共通列（出所を `metadata_source` が表す5列）を書く。"""
    row.form = filing.form
    row.filing_date = filing.filing_date
    # aware（例: JST）が来ても naive UTC 規約を守る
    row.acceptance_datetime = _naive_utc(filing.acceptance_datetime)
    row.report_date = filing.report_date
    row.is_amendment = filing.is_amendment


def put_fsds_submission_metas(
    session: Session,
    cik: int,
    filings: tuple[ParsedFiling, ...],
    *,
    now: datetime | None = None,
) -> PutFsdsResult:
    """FSDS の提出を書く。FSDS が正（裁定#2 ①）なので、既存行は出所を問わず上書きする。

    ⚠ `items` / `items_source` は触らない（API が補った値を FSDS は持たない）。
    ⚠ 作業用コピーにだけ使う（排他は run_lock が持つ）ので savepoint の保険は掛けない。
    """
    existing = _existing_rows(session, cik)
    stamp = _now_naive_utc(now)
    inserted = overwritten = 0
    for filing in _dedup(filings):
        row = existing.get(filing.accn)
        if row is None:
            row = SubmissionMeta(cik=cik, accn=filing.accn, items=None, items_source=None)
            session.add(row)
            inserted += 1
        else:
            overwritten += 1
        _set_common(row, filing)
        row.fye = filing.fye
        row.filing_fy = filing.filing_fy
        row.filing_fp = filing.filing_fp
        row.metadata_source = SOURCE_FSDS
        row.fetched_at = stamp
    session.commit()
    return PutFsdsResult(inserted=inserted, overwritten=overwritten)


def delete_stale_fsds_metas(
    session: Session, keep: Collection[tuple[int, str]]
) -> int:
    """今回の FSDS に無い FSDS 由来の行を消す。API 由来の行は残す（計画 G4）。

    `keep` は今回の FSDS に在る (cik, accn)。⚠ 組で照合する（accn だけで照合しない）。
    件数が多いので一時表へ入れて NOT EXISTS で消す。
    """
    session.execute(
        text(
            "CREATE TEMP TABLE IF NOT EXISTS _fsds_keep "
            "(cik INTEGER NOT NULL, accn TEXT NOT NULL, PRIMARY KEY (cik, accn))"
        )
    )
    session.execute(text("DELETE FROM _fsds_keep"))
    if keep:
        session.execute(
            text("INSERT INTO _fsds_keep (cik, accn) VALUES (:cik, :accn)"),
            [{"cik": cik, "accn": accn} for cik, accn in keep],
        )
    # DML の戻り値は CursorResult（rowcount を持つ）。`Session.execute` の注釈は Result
    result = cast(
        CursorResult[Any],
        session.execute(
            text(
                "DELETE FROM submission_meta"
                " WHERE metadata_source = 'fsds' AND NOT EXISTS ("
                "SELECT 1 FROM _fsds_keep k "
                "WHERE k.cik = submission_meta.cik AND k.accn = submission_meta.accn)"
            )
        ),
    )
    session.execute(text("DROP TABLE _fsds_keep"))
    session.commit()
    return int(result.rowcount or 0)


def merge_api_submission_metas(
    session: Session,
    cik: int,
    filings: tuple[ParsedFiling, ...],
    *,
    now: datetime | None = None,
    commit: bool = True,
) -> MergeApiResult:
    """submissions API の提出を書く（裁定#2 ②）。

    - 無い → API 由来として挿入
    - FSDS 由来の行 → `items` だけを補う。⚠ 共通列と fye / filing_fy / filing_fp に触らない
    - API 由来の行 → API が持ち主なので更新する

    `commit=False` なら commit せず flush までにする（毎日の取り込みが、財務の行・株式数と
    同じ保存点の中で入れるため）。
    """
    existing = _existing_rows(session, cik)
    stamp = _now_naive_utc(now)
    inserted = items_filled = api_updated = unchanged = 0
    for filing in _dedup(filings):
        row = existing.get(filing.accn)
        if row is None:
            row = SubmissionMeta(cik=cik, accn=filing.accn, metadata_source=SOURCE_API)
            _set_common(row, filing)
            row.items = filing.items
            row.items_source = _items_source(filing.items)
            row.fetched_at = stamp
            session.add(row)
            inserted += 1
        elif row.metadata_source == SOURCE_FSDS:
            if filing.items is None or (
                row.items == filing.items and row.items_source == SOURCE_API
            ):
                unchanged += 1
                continue
            row.items = filing.items
            row.items_source = SOURCE_API
            items_filled += 1
        else:
            _set_common(row, filing)
            if filing.items is not None:
                row.items = filing.items
                row.items_source = SOURCE_API
            row.fetched_at = stamp
            api_updated += 1
    if commit:
        session.commit()
    else:
        session.flush()
    return MergeApiResult(
        inserted=inserted,
        items_filled=items_filled,
        api_updated=api_updated,
        unchanged=unchanged,
    )


def acceptance_map(session: Session, cik: int) -> dict[str, SubmissionMeta]:
    """accn → メタ。Point-in-time 判定（4-1-5-1章）の結合に使う。"""
    rows = session.scalars(
        select(SubmissionMeta).where(SubmissionMeta.cik == cik)
    )
    return {row.accn: row for row in rows}


def fye_sources(session: Session, *, cik: int) -> list[FyeSource]:
    """`select_fye`（12-7-2章 (2)）へ渡す材料を組む。

    ⚠ `fye` と `report_date` の両方を持つ提出だけを返す。`FyeSource` は
    `fye` / `period` / `accepted` の3つとも必須で、欠けた提出はそもそも
    グリッドの材料にならない（推測で埋めない）。
    ⚠ `acceptance_datetime` は naive UTC で保存されているので、そのまま渡す。
    変換を挟むと `FyeSource.__post_init__` が aware を拒む。
    """
    rows = session.scalars(
        select(SubmissionMeta)
        .where(SubmissionMeta.cik == cik)
        # 呼び出しごとに並びが変わらないようにする（DB の返す順に任せない）
        .order_by(SubmissionMeta.acceptance_datetime, SubmissionMeta.accn)
    )
    sources: list[FyeSource] = []
    for row in rows:
        if row.fye is None or row.report_date is None:
            continue
        sources.append(
            FyeSource(
                fye=row.fye,
                period=row.report_date,
                accepted=row.acceptance_datetime,
            )
        )
    return sources
