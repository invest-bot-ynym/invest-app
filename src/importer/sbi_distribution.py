"""SBI証券「配当金・分配金履歴」CSVのパーサ。

DBもFastAPIも知らない純粋関数（配当CSV取り込み仕様 4章）。
前置き行・サマリー行を読み飛ばし、明細ヘッダー以降を解釈する。
1行でも壊れていればファイル全体を形式エラーにする（歯抜け防止）。
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

# SBIの明細ヘッダー。これと完全一致する行から下が明細
_HEADER = ("受渡日", "口座", "商品", "銘柄名", "数量", "受取額(税引後・円)")
_US_PRODUCT = "米国株式"
# 銘柄名末尾のティッカー（例: SMPA / BRK.B）。米国株式の行のみ抽出する
_TICKER_PATTERN = re.compile(r"[A-Z][A-Z0-9.\-]*")


@dataclass(frozen=True)
class ParsedDividend:
    """明細1行。quantity / amount_jpy はカンマ除去済みの Decimal 文字列。"""

    received_on: date
    account: str
    product: str
    name: str
    ticker: str | None
    quantity: str
    amount_jpy: str
    dedup_key: str


class DistributionFormatError(Exception):
    """配当CSVとして解釈できない。明細行の形式エラーは messages に行番号付きで入る
    （デコード失敗・ヘッダー欠如など明細行に紐づかないエラーは行番号を持たない）。
    """

    def __init__(self, messages: tuple[str, ...]) -> None:
        super().__init__("、".join(messages))
        self.messages = messages


def _decimal_text(raw: str, label: str, line_num: int, errors: list[str]) -> str | None:
    """カンマを除いて Decimal として検証し、文字列のまま返す。"""
    cleaned = raw.replace(",", "").strip()
    try:
        value = Decimal(cleaned)
    except InvalidOperation:
        errors.append(f"{line_num}行: {label}を数値として読めません")
        return None
    if not value.is_finite():
        # Decimal は "NaN" / "Infinity" も例外なく受理してしまうため、別途弾く
        errors.append(f"{line_num}行: {label}を数値として読めません")
        return None
    return cleaned


def _extract_ticker(product: str, name: str) -> str | None:
    if product != _US_PRODUCT:
        return None
    tokens = name.split()
    if len(tokens) < 2:
        return None
    last = tokens[-1]
    if _TICKER_PATTERN.fullmatch(last):
        return last
    return None


def _dedup_key(cells: tuple[str, ...], occurrence: int) -> str:
    # "|".join だとセル内容に "|" が含まれた場合に境界があいまいになり、
    # 別内容なのに同じキーになりうる（最終レビュー指摘）。境界を保持する
    # JSON配列でシリアライズしてからハッシュ化する
    source = json.dumps([*cells, occurrence], ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(source.encode("utf-8")).hexdigest()


def parse_distribution_csv(raw: bytes) -> tuple[ParsedDividend, ...]:
    """配当CSVを明細タプルへ変換する。全か無か（仕様 4章）。"""
    try:
        text = raw.decode("cp932")
    except UnicodeDecodeError as exc:
        raise DistributionFormatError(
            ("Shift_JIS のCSVとして読めません。SBIの配当CSVか確認してください",)
        ) from exc

    reader = csv.reader(io.StringIO(text))
    errors: list[str] = []
    parsed: list[tuple[tuple[str, ...], ParsedDividend]] = []
    seen_header = False
    occurrences: Counter[tuple[str, ...]] = Counter()

    try:
        for row in reader:
            if not seen_header:
                if tuple(row) == _HEADER:
                    seen_header = True
                continue
            if not row or all(not cell.strip() for cell in row):
                continue
            line_num = reader.line_num
            if len(row) != len(_HEADER):
                errors.append(f"{line_num}行: 列数が{len(_HEADER)}ではありません")
                continue
            received_raw, account, product, name, quantity_raw, amount_raw = row
            try:
                received_on = datetime.strptime(received_raw, "%Y/%m/%d").date()
            except ValueError:
                errors.append(f"{line_num}行: 受渡日を日付として読めません")
                continue
            quantity = _decimal_text(quantity_raw, "数量", line_num, errors)
            amount = _decimal_text(amount_raw, "受取額", line_num, errors)
            if quantity is None or amount is None:
                continue
            content = (received_raw, account, product, name, quantity, amount)
            occurrence = occurrences[content]
            occurrences[content] += 1
            parsed.append(
                (
                    content,
                    ParsedDividend(
                        received_on=received_on,
                        account=account,
                        product=product,
                        name=name,
                        ticker=_extract_ticker(product, name),
                        quantity=quantity,
                        amount_jpy=amount,
                        dedup_key=_dedup_key(content, occurrence),
                    ),
                )
            )
    except csv.Error as exc:
        # 巨大なフィールド（field larger than field limit）などは reader の
        # イテレーション自体が例外を投げる。素通りさせず形式エラーに変換する
        raise DistributionFormatError(
            (f"{reader.line_num}行: CSVとして読み取れません（フィールドが大きすぎる可能性があります）",)
        ) from exc

    if not seen_header:
        raise DistributionFormatError(
            ("明細ヘッダーが見つかりません。SBIの配当CSVか確認してください",)
        )
    if errors:
        raise DistributionFormatError(tuple(errors))
    return tuple(item for _, item in parsed)
