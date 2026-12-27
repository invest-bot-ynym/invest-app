"""1 社ぶんの財務の入力の組み立て（決算期末の月と、正規化した財務の値）。

財務の材料（`analysis_inputs.py`）・評価の入力（`valuation_inputs.py`）・財務の推移
（`financial_trends.py`）が共用する。

⚠ `src/scoring/` へ DB 依存を持ち込まないため、Provider の生成はここが行う。
"""

from datetime import datetime

from sqlalchemy.orm import Session

from src.market.facts_provider import DbFactsProvider
from src.scoring.metrics import MetricInputs, collect_inputs
from src.scoring.periods import grid_month, select_fye
from src.storage.submissions_repo import fye_sources


def resolve_fye_month(session: Session, *, cik: int, as_of: datetime) -> int | None:
    """決算期末グリッドの月（`fye_month`）を提出メタから決める（計画 D3。設計
    docs/specs/2026-09-19-fsds-import-design.md 10章・12-7-2 (2)）。

    ⚠ 既定値で 12 を当てない（12月決算以外の会社が静かに壊れる）。
    決まらなければ `None` を返す。呼び出し側はそれをそのまま `fye_month` に渡し、
    期間指標は「データ不足」になる（B-1 の D5）。

    ⚠ **`select_fye` の docstring は「`accepted` が最も新しい提出の `fye` を
    全行へ当ててはいけない」と警告しているが、ここは承知のうえで会社ごとに
    1つ選んでいる。**呼び出し元（`collect_inputs` 等）が受け取るのが会社単位の
    `fye_month` 1つだけで、行ごとに渡す口が無いため（計画 D3 の注意）。
    ⚠ **決算期を変更した企業では、変更前の年度も新しい決算月のグリッドで
    分類される。**行ごとの選択は B-4 以降で、この制限は Task 13 で
    `docs/DEVELOPMENT_STATUS.md` へ記録する。
    ⚠ **`as_of` による足切りは効いている**（`select_fye` の条件1）ので、
    過去時点のスコアへ `as_of` より後の提出が混じることは無い。
    """
    sources = fye_sources(session, cik=cik)
    latest_period = max((s.period for s in sources), default=None)
    fye = (
        select_fye(sources, row_end=latest_period, as_of=as_of)
        if latest_period is not None
        else None
    )
    return grid_month(fye) if fye is not None else None


def collect_financial_inputs(
    session: Session, *, cik: int, as_of: datetime
) -> tuple[DbFactsProvider, MetricInputs]:
    """1社ぶんの財務入力を評価時点 `as_of` で組み立てる。

    provider も返す（3c-4 の普通株主資本 `collect_common_equity` が同じ provider を使うため）。
    """
    provider = DbFactsProvider(session, cik=cik)
    fye_month = resolve_fye_month(session, cik=cik, as_of=as_of)
    return provider, collect_inputs(provider, as_of=as_of, fye_month=fye_month)
