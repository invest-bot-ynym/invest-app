"""SEC submissions API の取得・解析・保存（設計 4-1-5-1章 a）。

- 生の応答はファイルキャッシュへそのまま保存する（取得キャッシュと
  採用判定の分離。設計 8-2章）
- 初版は filings.recent（直近1,000件）だけを取り込む。古い提出の追加
  ファイルは取らない。メタ不明の accn は選択側で候補から外れるので、
  件数を観測してから対応を判断する（本計画「確定する設計判断」）
- 書き込みは `merge_api_submission_metas`（FSDS 由来の行の共通列には触らず、
  items だけを補う。analysis-framework-review 8章 裁定#2 ②）
- 補充する期間は `since` 以降に受理された提出だけ（計画 2026-09-23-b5 の G6 契約④）。
  古いページ（filings.files）は取りに行かず、`since` まで届かなかったことだけを返す
"""

import json
import logging
import os
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path

from sqlalchemy.orm import Session

from src.storage.submissions_repo import (
    MergeApiResult,
    ParsedFiling,
    merge_api_submission_metas,
)

logger = logging.getLogger(__name__)

_BASE = "https://data.sec.gov/submissions"
_NANOSECONDS_PER_DAY = 86_400 * 1_000_000_000


class SubmissionsFormatError(Exception):
    """応答が想定と違う。この CIK の取り込みは中止する。"""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


@dataclass(frozen=True)
class SubmissionsImportResult:
    # 件数の意味は `merge_api_submission_metas` の戻り値（MergeApiResult）と同じ
    inserted: int
    items_filled: int
    api_updated: int
    from_cache: bool
    dropped: int = 0
    parsed_total: int = 0
    # 古いページがあり、recent の最古が since より新しい＝補充が窓の起点まで届いていない
    short_of_since: bool = False


@dataclass(frozen=True)
class SubmissionsParseResult:
    """統計つきの解析結果（旧 `concept_fetch.ConceptParseResult` に倣った。B-5 で撤去）。

    ⚠ `total` は応答にあった行数（accns の件数）。`dropped == total` かつ
    `total > 0` なら「行はあったのに1件も取り込めなかった」状態を示す。
    この判定・対応は呼び出し側（CLI）の責務とする。
    """

    rows: tuple[ParsedFiling, ...]
    dropped: int
    total: int
    # filings.files（古いページの一覧）が空でないリストか
    has_older_pages: bool = False


def submissions_url(cik: int) -> str:
    return f"{_BASE}/CIK{cik:010d}.json"


def cache_path(cache_dir: Path, cik: int) -> Path:
    return cache_dir / "submissions" / f"CIK{cik:010d}.json"


def _write_atomic(path: Path, body: str) -> None:
    """一時ファイル → replace の原子的経路で書く。

    ⚠ 一時ファイル名は固定名にしない。同じ対象を2プロセスが同時に
    取得したとき、固定名だと互いの一時ファイルを上書きしてしまう。
    pid と uuid を含めて一意にし、try/finally で確実に後始末する。
    """
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
    try:
        tmp.write_text(body, encoding="utf-8")
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def _to_date(text: object) -> date | None:
    if not isinstance(text, str) or not text:
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def _to_naive_utc(text: object) -> datetime | None:
    """`2026-05-05T16:30:00.000Z` → naive UTC。読めなければ None。

    ⚠ タイムゾーンの無い時刻は受理しない（API 契約は Z 付き UTC。
    契約外の入力を UTC と誤認すると時点判定の正本が静かに壊れる）。
    ⚠ JSON 由来の値は文字列とは限らない（数値・null・リスト等）。
    `fromisoformat` は非文字列で `TypeError` を送出するため、入口で
    文字列かどうかを確認してから渡す。
    """
    if not isinstance(text, str) or not text:
        return None
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(UTC).replace(tzinfo=None)


def _parse_filings(payload: str) -> SubmissionsParseResult:
    """filings.recent の列指向データを行へ直す。行と統計を返す。

    accn か acceptanceDateTime の無い行は捨てる（Point-in-time 判定に
    使えないため。捨てた件数は warning ログに残し、呼び出し側へも返す）。
    ⚠ 必須列（accessionNumber・acceptanceDateTime）の欠落・長さ不一致は
    書式異常とする。
    ⚠ 全行 drop（0件成功）はここでは例外にしない。行はあった（total>0）のに
    1件も取り込めない状態を検知できるよう、drop 件数と応答の行数を
    `parse_submissions_with_stats` 経由で呼び出し側（CLI）へ返す。
    """
    try:
        raw = json.loads(payload)
    except ValueError as exc:
        raise SubmissionsFormatError("submissions の応答を読めません") from exc
    recent = (
        raw.get("filings", {}).get("recent") if isinstance(raw, dict) else None
    )
    if not isinstance(recent, dict) or not isinstance(
        recent.get("accessionNumber"), list
    ):
        raise SubmissionsFormatError("submissions の応答が想定と違います")

    accns = recent["accessionNumber"]

    # ⚠ 戻り値は `list[object]`。JSON 由来の要素は文字列とは限らず（数値・null・
    #    リスト等）、ここでは要素の検証をしていない。`list[str | None]` と書くと
    #    検証していない主張になるため広く取る（下流の `_to_date` /
    #    `_to_naive_utc` / `isinstance(accn, str)` が入口で弾く）
    def required_column(name: str) -> list[object]:
        values = recent.get(name)
        if not isinstance(values, list) or len(values) != len(accns):
            raise SubmissionsFormatError(
                f"submissions の必須列が欠けています: {name}"
            )
        return values

    def optional_column(name: str) -> list[object]:
        values = recent.get(name)
        if isinstance(values, list) and len(values) == len(accns):
            return values
        # 任意列は欠けても全行 None として行の側で扱う
        return [None] * len(accns)

    forms = optional_column("form")
    filing_dates = optional_column("filingDate")
    acceptances = required_column("acceptanceDateTime")
    report_dates = optional_column("reportDate")
    # ⚠ items は文字列のときだけ採る。"" は「API が見て、項目が無かった」なので
    # None へ潰さない（計画 G2）。非文字列は「読めなかった」として None
    items_column = optional_column("items")

    rows: list[ParsedFiling] = []
    dropped = 0
    for accn, form, filed, accepted, reported, items in zip(
        accns, forms, filing_dates, acceptances, report_dates, items_column,
        strict=True,
    ):
        acceptance = _to_naive_utc(accepted)
        if not isinstance(accn, str) or not accn.strip() or acceptance is None:
            dropped += 1
            continue
        form_text = form.strip() if isinstance(form, str) else ""
        rows.append(
            ParsedFiling(
                accn=accn.strip(),
                form=form_text,
                filing_date=_to_date(filed),
                acceptance_datetime=acceptance,
                report_date=_to_date(reported),
                is_amendment=form_text.endswith("/A"),
                items=items.strip() if isinstance(items, str) else None,
            )
        )
    if dropped:
        logger.warning("submissions の一部の行を取り込めませんでした: %d件", dropped)
    # `raw` が dict であることは上の recent の取り出しで確かめ済み
    files = raw["filings"].get("files")
    return SubmissionsParseResult(
        rows=tuple(rows),
        dropped=dropped,
        total=len(accns),
        has_older_pages=isinstance(files, list) and len(files) > 0,
    )


def parse_submissions(payload: str) -> tuple[ParsedFiling, ...]:
    """`_parse_filings` の行だけを返す（既存シグネチャ・戻り値は変えない）。"""
    return _parse_filings(payload).rows


def parse_submissions_with_stats(payload: str) -> SubmissionsParseResult:
    """統計つきで解析する。全行 drop 等の判定は呼び出し側（CLI）が行う。"""
    return _parse_filings(payload)


def find_filing(payload: str, accn: str) -> ParsedFiling | None:
    """submissions の応答（filings.recent）から、その accn の 1 件だけを取り出す。DB は触らない。

    毎日の取り込み（`src/market/sec_daily/`）が、提出 1 件ごとに使う。応答が読めなければ
    `SubmissionsFormatError`、recent に無ければ None（recent は直近 1,000 件までなので、古い提出は載らない）。
    """
    for row in parse_submissions(payload):
        if row.accn == accn:
            return row
    return None


_SIC_MIN, _SIC_MAX = 100, 9999


def parse_sic(payload: object) -> int | None:
    """submissions の最上位の `sic`（文字列）を整数にする（作り直し② A 部 判断 7）。

    `payload` は応答の JSON 文字列か、それを読んだ辞書。空・数でない・範囲（100〜9999）の外・
    欠け・読めない応答は None（例外にしない）。
    """
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except ValueError:
            return None
    if not isinstance(payload, dict):
        return None
    raw = payload.get("sic")
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    # 長すぎる数字は範囲の外（`int()` の桁数の上限に当たる前に止める）
    if not (text.isascii() and text.isdigit()) or len(text) > 8:
        return None
    sic = int(text)
    return sic if _SIC_MIN <= sic <= _SIC_MAX else None


def merge_filing_without_commit(
    session: Session, cik: int, filing: ParsedFiling
) -> MergeApiResult:
    """提出メタ 1 件を、commit せずに（flush まで）書く。書き方は `import_submissions` と同じ
    （`merge_api_submission_metas`。FSDS 由来の行の共通列には触らない）。

    毎日の取り込みが、財務の行・株式数と同じ保存点の中で入れ、検査に落ちたら戻すための入口。
    """
    return merge_api_submission_metas(session, cik, (filing,), commit=False)


def import_submissions(
    session: Session,
    *,
    cik: int,
    fetch: Callable[[str], str],
    cache_dir: Path,
    # 提出メタは 10-Q / 10-K 以外（8-K など）でも増えるため、四半期という周期では
    # 説明できない。7日は「最新の提出が反映されるまでの遅れとして許容できる上限」
    # として置いている。遅れを許容できない用途では --max-age-days 0 を指定して取り直す。
    max_age_days: int = 7,
    clock: Callable[[], int] = time.time_ns,
    since: date | None = None,
) -> SubmissionsImportResult:
    """キャッシュ優先で取得し、DB へ冪等に保存する。

    `since` を渡すと、受理日（naive UTC の日付）が `since` 以上の提出だけを保存する
    （計画 G6 契約④）。None なら全行。

    ⚠ 保存するのは「解析に成功した本文」だけ。HTTP 200 の壊れた JSON を
    キャッシュすると、期限まで同じ書式異常を繰り返す。
    壊れたキャッシュ・将来 mtime（クロック変更等）はミス扱いで取り直す。
    書き込みは一時ファイル → replace の原子的経路で行う。
    TTL 判定はナノ秒の整数で行う（float 秒だと `time.time()` との丸め
    誤差で書いた直後の age が負になりうる。Global Constraints の
    「float を経由しない」にも従う）。
    """
    path = cache_path(cache_dir, cik)
    parsed: SubmissionsParseResult | None = None
    from_cache = False
    if path.exists():
        age_ns = clock() - path.stat().st_mtime_ns
        if max_age_days > 0 and 0 <= age_ns < max_age_days * _NANOSECONDS_PER_DAY:
            try:
                parsed = parse_submissions_with_stats(
                    path.read_text(encoding="utf-8")
                )
                from_cache = True
            except SubmissionsFormatError:
                parsed = None  # 壊れたキャッシュはミス扱い
            except (OSError, UnicodeError) as exc:
                # UTF-8 でない・読めないキャッシュ（破損・権限等）。
                # facts_provider.concept_candidates と同じ扱いでミス扱いにする
                logger.warning("submissions のキャッシュを読めません: %s", exc)
                parsed = None
    if parsed is None:
        payload = fetch(submissions_url(cik))
        parsed = parse_submissions_with_stats(payload)  # 解析成功後にだけ保存する
        path.parent.mkdir(parents=True, exist_ok=True)
        _write_atomic(path, payload)
        from_cache = False
    rows = parsed.rows
    if since is not None:
        rows = tuple(r for r in rows if r.acceptance_datetime.date() >= since)
    merged = merge_api_submission_metas(session, cik, rows)
    return SubmissionsImportResult(
        inserted=merged.inserted,
        items_filled=merged.items_filled,
        api_updated=merged.api_updated,
        from_cache=from_cache,
        dropped=parsed.dropped,
        parsed_total=parsed.total,
        short_of_since=_short_of_since(parsed, since),
    )


def _short_of_since(parsed: SubmissionsParseResult, since: date | None) -> bool:
    """古いページがあり、recent の最古が `since` より新しいか（計画 G6）。

    ⚠ 最古は `since` で絞る前の全行で見る（絞った後だと必ず since 以上になる）。
    行が0件なら判定できないので False。
    """
    if since is None or not parsed.has_older_pages or not parsed.rows:
        return False
    oldest = min(r.acceptance_datetime for r in parsed.rows)
    return oldest.date() > since
