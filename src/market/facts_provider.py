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

⚠ 作り直し② A 部 判断 8: **1 つのタグに経路は 1 本**。`ANALYSIS_ITEMS` のタグ
（粗利益・配当など）は `analysis_facts` だけ、ほかのタグは `financial_facts` だけを
読む。2 つの表を混ぜない（同じタグ名の行が両方にあっても片方しか読まない）。
`analysis_facts` の行は提出の時点を `submission_meta`（無ければ `filed` の 2 日後）
から決める。
"""

from datetime import date, datetime, time, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from src.market.analysis_items import ANALYSIS_TAGS
from src.scoring.point_in_time import CandidateFact
from src.storage.models import AnalysisFact, FinancialFact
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
        """タグごとに経路は 1 本。`ANALYSIS_ITEMS` のタグは `analysis_facts` だけ、
        ほかは `financial_facts` だけを読む（作り直し② A 部 判断 8）。
        この分岐の中身は `_financial_candidates` / `_analysis_candidates` に置き、
        それぞれが 1 つの表だけを引く（`tests/test_market_facts_provider_single_source.py`
        が各メソッドの形を縛る）。"""
        if tag in ANALYSIS_TAGS:
            return self._analysis_candidates(taxonomy=taxonomy, tag=tag, unit=unit)
        return self._financial_candidates(taxonomy=taxonomy, tag=tag, unit=unit)

    def _analysis_acceptance(
        self, accn: str, filed: date
    ) -> datetime:
        """提出の時点（判断 4）。`submission_meta` に accn があればその
        `acceptance_datetime`、無ければ `filed`（米国東部の日付）の 2 日後の
        00:00（UTC・naive）。EDGAR は 22:00（東部）まで受け付けるので、翌日 00:00
        UTC では受付より前になりうる。先読みしない側に倒す。"""
        meta = self._meta.get(accn)
        if meta is not None and meta.acceptance_datetime is not None:
            return meta.acceptance_datetime
        return datetime.combine(filed + timedelta(days=2), time.min)

    def _analysis_candidates(
        self, *, taxonomy: str, tag: str, unit: str
    ) -> list[CandidateFact]:
        rows = self._session.scalars(
            select(AnalysisFact).where(
                AnalysisFact.cik == self._cik,
                AnalysisFact.taxonomy == taxonomy,
                AnalysisFact.tag == tag,
                AnalysisFact.unit == unit,
            )
        )
        out: list[CandidateFact] = []
        for row in rows:
            meta_form, _ = self._meta_fields(row.accn)
            out.append(
                CandidateFact(
                    tag=row.tag, unit=row.unit, start=row.start, end=row.end,
                    val=row.val, scale=row.scale, accn=row.accn,
                    qtrs=row.qtrs, form=meta_form or row.form,
                    acceptance=self._analysis_acceptance(row.accn, row.filed),
                )
            )
        return out

    def _financial_candidates(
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
