"""境界写像（3b-0）。共通受け渡し形式 → 契約レコード。

DB 保存・3b-0 固定入力・Score run 記録が参照する直列形式
（docs/specs/2026-09-01-3b0-datum-contract-design.md 3節）。
メモリ内は型（values.py）が不正状態を構造で禁止する。レコードは
直列形式なので型では守れず、validate_record が組み合わせ規則を守る。

レコードは非可逆（inputs / AdoptedFact / scale は落ちる）。
完全な由来は型の側で確認する。
"""

from dataclasses import dataclass

from src.scoring.point_in_time import CandidateFact
from src.scoring.provenance import BalanceValue, QuarterValue, TtmValue
from src.scoring.values import (
    Available,
    Datum,
    Missing,
    MissingKind,
    NotAcquired,
)

# Missing.detail に入る SelectionStatus 値 → selection_status 列の値
# （GPT 引き継ぎ 2026-08-31 の5値のうち判定不能2種）
_SELECTION_BY_DETAIL = {
    "order_undeterminable": "filing_order_undetermined",
    "intra_submission_undeterminable": "fact_within_filing_undetermined",
}

_PROVENANCES = frozenset(
    {"reported_3m", "ytd_difference", "fy_less_q1q2q3", "not_applicable"}
)
_UNDETERMINED_SELECTIONS = frozenset(
    {"not_applicable", "filing_order_undetermined",
     "fact_within_filing_undetermined"}
)


@dataclass(frozen=True)
class DatumRecord:
    """契約5フィールド＋補足 detail の直列形式。

    detail は組み合わせ規則の対象外だが、レコードの等価比較には含まれる
    （原因追跡のため保持する）。
    """

    acquisition_status: str  # "ok" | "temporary_error" | "request_error"
    result_status: str | None  # "value" | "data_missing" | "undetermined" | None
    value: int | None
    selection_status: str  # "selected" | "not_applicable" |
    #   "filing_order_undetermined" | "fact_within_filing_undetermined" |
    #   "not_evaluated"
    provenance: str  # "reported_3m" | "ytd_difference" | "fy_less_q1q2q3" |
    #   "not_applicable"
    detail: str = ""


def _selection_from_detail(detail: str) -> str:
    """detail の**完全一致**だけで写す。

    部分文字列一致は使わない（説明文に状態名が混ざったときの誤マッチ防止。
    2026-09-01 pl）。一致しない detail（no_same_day_fact など選択段階以外の
    判定不能）は not_applicable。

    ⚠ 旧・経路プレフィックスの剥がしは廃止した（設計 12-5節。balances.py が
    detail の先頭へ経路名を付けるのをやめ、detail は素の
    `SelectionStatus.value` に揃った）。
    """
    return _SELECTION_BY_DETAIL.get(detail, "not_applicable")


def to_record(
    datum: Datum[QuarterValue | TtmValue | BalanceValue | CandidateFact],
) -> DatumRecord:
    """型 → レコード。唯一の生成点（ここ以外でレコードを組み立てない）。"""
    if isinstance(datum, Available):
        inner = datum.value
        provenance = (
            inner.source_kind.value
            if isinstance(inner, QuarterValue)
            else "not_applicable"
        )
        return DatumRecord(
            acquisition_status="ok",
            result_status="value",
            value=inner.val,
            selection_status="selected",
            provenance=provenance,
        )
    if isinstance(datum, Missing):
        if datum.kind is MissingKind.COMPARISON_BASIS_CHANGED:
            # 3b-2 で result_status の語彙ごと拡張する。黙って data_missing へ
            # 写すと状態が失われるため契約違反として止める（設計 3節）
            raise ValueError("comparison_basis_changed は初版レコードの対象外")
        if datum.kind is MissingKind.UNDETERMINABLE:
            return DatumRecord(
                acquisition_status="ok",
                result_status="undetermined",
                value=None,
                selection_status=_selection_from_detail(datum.detail),
                provenance="not_applicable",
                detail=datum.detail,
            )
        if datum.kind is MissingKind.DATA_INSUFFICIENT:
            return DatumRecord(
                acquisition_status="ok",
                result_status="data_missing",
                value=None,
                selection_status="not_applicable",
                provenance="not_applicable",
                detail=datum.detail,
            )
        raise ValueError(f"未対応の MissingKind: {datum.kind!r}")
    if not isinstance(datum, NotAcquired):
        # Available / Missing / NotAcquired 以外は Datum の契約違反
        # （python -O でも消えない検査。設計 3節・運用の指示で assert を禁止）
        raise ValueError(f"未知の Datum: {datum!r}")
    return DatumRecord(
        acquisition_status=datum.kind.value,
        result_status=None,
        value=None,
        selection_status="not_evaluated",
        provenance="not_applicable",
        detail=datum.detail,
    )


def validate_record(record: DatumRecord) -> None:
    """組み合わせ規則の表（Datum 契約設計 3節）。不正なら ValueError。"""
    if record.acquisition_status in ("temporary_error", "request_error"):
        if (
            record.result_status is not None
            or record.value is not None
            or record.selection_status != "not_evaluated"
            or record.provenance != "not_applicable"
        ):
            raise ValueError(f"不正な組み合わせ: {record}")
        return
    if record.acquisition_status != "ok":
        raise ValueError(f"未知の acquisition_status: {record.acquisition_status}")
    if record.result_status == "value":
        # 由来を持てるのは値ありだけ（3由来 or not_applicable）
        if (
            record.value is None
            or record.selection_status != "selected"
            or record.provenance not in _PROVENANCES
        ):
            raise ValueError(f"不正な組み合わせ: {record}")
        return
    if record.result_status == "data_missing":
        if (
            record.value is not None
            or record.selection_status != "not_applicable"
            or record.provenance != "not_applicable"
        ):
            raise ValueError(f"不正な組み合わせ: {record}")
        return
    if record.result_status == "undetermined":
        if (
            record.value is not None
            or record.selection_status not in _UNDETERMINED_SELECTIONS
            or record.provenance != "not_applicable"
        ):
            raise ValueError(f"不正な組み合わせ: {record}")
        return
    raise ValueError(f"未知の result_status: {record.result_status}")
