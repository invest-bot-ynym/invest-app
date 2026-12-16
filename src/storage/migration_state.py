"""マイグレーションの突き合わせ結果の型。

⚠ **alembic も sqlalchemy の接続も import しない。**ブラウザの中（Pyodide）では alembic を読まずに
動かすので、画面の帯（`view/migration_notice.py`）と起動の確認（`app.py`・`schema_heads.py`）が
この型だけを読めるよう、`migration_check.py` から切り出した（P1 Task 3）。
`migration_check` からも今までどおり import できる。
"""

from dataclasses import dataclass
from enum import StrEnum, auto


class MigrationStatus(StrEnum):
    """突き合わせの結果。"""

    OK = auto()
    """DB の版がコードの head と一致している。"""

    UNAPPLIED = auto()
    """DB の版が head の祖先、または一度も適用されていない。`upgrade head` で直る。"""

    FOREIGN = auto()
    """DB の版がこのコードに無い。⚠ `upgrade head` では直らない。

    古いコードへ戻した／別系統の DB を指している、のどちらか。
    未知の版に対して `upgrade` を走らせると、実行そのものが失敗する。
    """

    UNKNOWN = auto()
    """版を読めなかった。⚠ 「問題なし」と読み替えないこと。"""

    LEGACY_SPLIT_NEEDED = auto()
    """旧 1 ファイルの app.db のまま。split_db で分けるまで upgrade では直らない。

    DB には接続せずに（空のファイルを作らずに）判定する。起動時だけが出す。
    """


@dataclass(frozen=True)
class MigrationState:
    """突き合わせの結果と、その根拠になった2つの版。"""

    status: MigrationStatus
    db_revision: str | None
    code_head: str | None

    def __post_init__(self) -> None:
        if self.status is MigrationStatus.OK and self.db_revision != self.code_head:
            raise ValueError(
                "OK なのに版が食い違っている"
                f"（db={self.db_revision!r} head={self.code_head!r}）"
            )
        if self.status is MigrationStatus.UNAPPLIED and self.db_revision == self.code_head:
            raise ValueError("UNAPPLIED なのに版が一致している")
        if self.status is MigrationStatus.FOREIGN and self.db_revision is None:
            raise ValueError("FOREIGN は「このコードに無い版」なので db_revision が要る")
