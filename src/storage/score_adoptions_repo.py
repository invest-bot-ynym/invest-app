"""スコア採用由来（`score_adoptions`）の保存。

⚠ 書き込みは `replace_scores`（`screening_scores_repo.py`）と同じ形。
commit はこの層が行う。
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime

from sqlalchemy import delete
from sqlalchemy.orm import Session

from src.storage.models import ScoreAdoption, ScreeningRun
from src.storage.screening_runs_repo import ensure_score_writable


@dataclass(frozen=True)
class AdoptionRow:
    """1採用値ぶんの書き込み内容（`AdoptedFact` をそのまま写す＋所属指標）。"""

    security_id: int
    metric: str
    tag: str
    unit: str
    accn: str
    start: date | None
    end: date
    qtrs: int | None
    acceptance: datetime


def replace_adoptions(
    session: Session,
    run_id: int,
    rows: Sequence[AdoptionRow],
) -> int:
    """その run の採用由来を丸ごと置き換え、書いた件数を返す。

    ⚠ 部分的に書き足さない。**同じ run を2度計算したら前の結果は捨てる**
    （途中まで古い結果が混ざると、どこで不整合が起きたか特定できない）。
    ⚠ **書けるのは実行中（running）の run だけ。** 許す状態の宣言は
    `screening_runs_repo._SCORE_WRITABLE_FROM`（検査は `ensure_score_writable`）。
    公開中の run へ書けると画面が読んでいる内容が黙って入れ替わり、検証済みの run へ
    書けると**未検証の内容がそのまま公開される**（market 5-8章）。
    ⚠ **存在しない run へも書けない。** 外部キーを張らない方針（models.py）なので、
    孤児行が作れてしまう。ここで止める。
    """
    run = session.get(ScreeningRun, run_id)
    if run is None:
        raise ValueError(f"run が見つからない: {run_id}")
    ensure_score_writable(run)
    session.execute(
        delete(ScoreAdoption).where(ScoreAdoption.run_id == run_id)
    )
    session.add_all(
        ScoreAdoption(
            run_id=run_id,
            security_id=r.security_id,
            metric=r.metric,
            tag=r.tag,
            unit=r.unit,
            accn=r.accn,
            start=r.start,
            end=r.end,
            qtrs=r.qtrs,
            acceptance=r.acceptance,
        )
        for r in rows
    )
    session.commit()
    return len(rows)
