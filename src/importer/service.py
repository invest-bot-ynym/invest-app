"""配当CSVの取込サービス。

フォルダを走査して DISTRIBUTION_*.csv だけを処理する。
ファイル単位で全か無か・他ファイルは続行（配当CSV取り込み仕様 5章）。
取込後もファイルは動かさない（冪等なので残っていても害なし）。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from sqlalchemy.orm import Session

from src.importer.sbi_distribution import (
    DistributionFormatError,
    parse_distribution_csv,
)
from src.storage.dividends_repo import add_dividends

logger = logging.getLogger(__name__)

FILE_PATTERN = "DISTRIBUTION_*.csv"  # upload.py と共有する（アップロードの名前検査に同じ規則を使う）
_MAX_ERROR_MESSAGES = 3
# OSError の詳細（サーバーの絶対パス等）を画面・URLへ出さないための固定文言。
# 詳細はログにのみ残す（最終レビュー指摘 DIV-FINAL-08）
_UNREADABLE_ERROR_TEXT = "読み取りに失敗しました"


@dataclass(frozen=True)
class FileOutcome:
    """1ファイルの取込結果。error が入っていれば保存は行われていない。"""

    file_name: str
    new_count: int = 0
    skipped_count: int = 0
    error: str | None = None


@dataclass(frozen=True)
class ImportRunResult:
    outcomes: tuple[FileOutcome, ...]


def _error_summary(messages: tuple[str, ...]) -> str:
    """行エラーは先頭3件＋残り件数に丸める（URLと画面を溢れさせない）。"""
    shown = "、".join(messages[:_MAX_ERROR_MESSAGES])
    rest = len(messages) - _MAX_ERROR_MESSAGES
    if rest > 0:
        return f"{shown}（他{rest}件）"
    return shown


def run_import(
    session: Session, directory: Path, now: datetime | None = None
) -> ImportRunResult:
    """フォルダ内の配当CSVをすべて取り込む。"""
    outcomes: list[FileOutcome] = []
    for path in sorted(directory.glob(FILE_PATTERN)):
        try:
            raw = path.read_bytes()
        except OSError:
            # 読み取り不能（同名のディレクトリ・権限不足など）。例外の詳細（絶対パス等）
            # は画面・URLへ出さずログにのみ残す。このファイルだけ失敗にして他ファイルは続行する
            logger.warning("配当CSVを読み込めません: %s", path, exc_info=True)
            outcomes.append(
                FileOutcome(file_name=path.name, error=_UNREADABLE_ERROR_TEXT)
            )
            continue
        try:
            rows = parse_distribution_csv(raw)
        except DistributionFormatError as exc:
            outcomes.append(
                FileOutcome(file_name=path.name, error=_error_summary(exc.messages))
            )
            continue
        added = add_dividends(session, rows, source_file=path.name, now=now)
        outcomes.append(
            FileOutcome(
                file_name=path.name,
                new_count=added.new_count,
                skipped_count=added.skipped_count,
            )
        )
    return ImportRunResult(outcomes=tuple(outcomes))
