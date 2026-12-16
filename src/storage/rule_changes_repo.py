"""運用ルール変更の記録の読み書き。追記専用（更新・削除はしない）。

commit はしない。記録は本体の保存と同じトランザクションに乗せる。
片方だけ残ると履歴が嘘になるため（設計書 6-1）。

時刻も呼び出し側から受け取る。本体の updated_at と同じ瞬間にするためで、
ここに時刻の生成を置かない（_now_naive_utc の重複を増やさない意図もある）。
"""

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from src.domain.rule_changes import RuleChange, RuleField

# ドメインの RuleChange と名前が同じなので、ORM 側に別名を付ける
from src.storage.models import RuleChange as RuleChangeRow


@dataclass(frozen=True)
class StoredRuleChange:
    """リポジトリが返す記録1件。値の意味づけは field が決める。"""

    occurred_at: datetime
    field: RuleField
    old_value: str | None
    new_value: str | None
    instrument_id: int | None
    symbol: str | None
    reason: str | None


def add_rule_changes(
    session: Session,
    changes: tuple[RuleChange, ...],
    *,
    occurred_at: datetime,
) -> None:
    """記録を積む。commit はしない（呼び出し側の commit に乗る）。"""
    for change in changes:
        session.add(
            RuleChangeRow(
                occurred_at=occurred_at,
                instrument_id=change.instrument_id,
                symbol=change.symbol,
                field=change.field.value,
                old_value=change.old_value,
                new_value=change.new_value,
                reason=change.reason,
            )
        )


def list_rule_changes(
    session: Session, *, limit: int | None = None
) -> tuple[StoredRuleChange, ...]:
    """新しい順に返す。limit を渡すとその件数だけ読む。

    同じ編集で積んだ複数件は occurred_at が等しくなるので、id を第2の
    並び順にする。これが無いと同時刻の行の順序が実装依存になる。
    """
    stmt = select(RuleChangeRow).order_by(
        RuleChangeRow.occurred_at.desc(), RuleChangeRow.id.desc()
    )
    if limit is not None:
        stmt = stmt.limit(limit)
    return tuple(
        StoredRuleChange(
            occurred_at=row.occurred_at,
            field=RuleField(row.field),
            old_value=row.old_value,
            new_value=row.new_value,
            instrument_id=row.instrument_id,
            symbol=row.symbol,
            reason=row.reason,
        )
        for row in session.execute(stmt).scalars()
    )
