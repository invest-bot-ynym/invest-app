"""DB を scoring の Provider 形式へ橋渡しする。

src/scoring/ は DB も HTTP も知らないので、FinancialFact・SubmissionMeta を
ここで CandidateFact へ変換する。
メタ（form / acceptance_datetime）が無い accn の fact は
acceptance=None のまま渡す（選択側が除外する。推測で埋めない）。

⚠ **取得経路は1本だけ**（設計書 13-1節の⑦-f・⑨）。
**companyconcept のファイルキャッシュを読む経路は B-5 で撤去した**
（B-2 で `concept_fetch` へ移し、B-5 で `concept_fetch` ごと消した）。
**具象の Provider に残すと、取得経路を1本にしたあとも第2のデータ源が
クラスの中に残る。**
"""

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from src.scoring.point_in_time import CandidateFact
from src.storage.models import FinancialFact
from src.storage.submissions_repo import acceptance_map


class DbFactsProvider:
    """1銘柄ぶんの Provider。cik 固定で作る。"""

    def __init__(self, session: Session, *, cik: int) -> None:
        self._session = session
        self._cik = cik
        self._meta = acceptance_map(session, cik)

    def _meta_fields(self, accn: str) -> tuple[str | None, datetime | None]:
        meta = self._meta.get(accn)
        if meta is None:
            return None, None
        return meta.form, meta.acceptance_datetime

    def candidates(
        self, *, taxonomy: str, tag: str, unit: str
    ) -> list[CandidateFact]:
        rows = self._session.scalars(
            # ⚠ `unit` もここで絞る（計画 2026-09-21-b2 の D1）。
            # 呼び出し側の後追い絞り込みに頼ると、絞らずに使った経路で
            # 別単位の値が混ざる
            select(FinancialFact).where(
                FinancialFact.cik == self._cik,
                FinancialFact.taxonomy == taxonomy,
                FinancialFact.tag == tag,
                FinancialFact.unit == unit,
            )
        )
        out: list[CandidateFact] = []
        for row in rows:
            form, acceptance = self._meta_fields(row.accn)
            out.append(
                CandidateFact(
                    tag=row.tag, unit=row.unit, start=row.start, end=row.end,
                    val=row.val, scale=row.scale, accn=row.accn,
                    # ⚠ SEC が明示した四半期数をそのまま渡す（設計 7-2節）。
                    # 渡さないと選択側が start/end から推定し直すことになる
                    qtrs=row.qtrs, form=form, acceptance=acceptance,
                )
            )
        return out
