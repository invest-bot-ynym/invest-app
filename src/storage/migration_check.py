"""DB に当たっているマイグレーションと、コード側の head を突き合わせる。

⚠ **この検査は起動処理から呼ぶ。だから例外を外へ出さない。**
読めない事情（ファイルが無い・権限が無い・DB が壊れている）はすべて
`UNAPPLIED` ではなく `UNKNOWN` に倒す。「未適用だ」と断定できるのは、
**実際に版を読めて、それが head と違ったとき**だけである。

⚠ **検査は読むだけで、黙って `upgrade` しない。**自動で当てると、壊れていることに
気づく機会そのものが消える（実 DB の変更は事前確認が要る＝共通CLAUDE.md「破壊的操作」）。

⚠ **SQLite は接続した時点で空のファイルを作る**（避けられない）。
これは `storage/deps.py` が言う「import しただけでは DB に触れない」に反しない
——あちらは import 時の話で、この検査は起動処理（lifespan）から呼ぶため。
**テーブルは作らない**ので、次の検査でも「一度も適用していない」と正しく読める。
"""

import logging
from pathlib import Path

from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError

# 型は `migration_state` へ移した（alembic を読まずに型だけ使えるように。P1 Task 3）。
# 今までの `from src.storage.migration_check import MigrationState, MigrationStatus` も動く
from src.storage.migration_state import MigrationState, MigrationStatus

__all__ = [
    "ALEMBIC_INI",
    "MigrationState",
    "MigrationStatus",
    "check_migrations",
    "code_head_revision",
    "db_revision",
    "known_revisions",
]

logger = logging.getLogger(__name__)

# ⚠ **カレントディレクトリに頼らない。**`alembic.ini` を相対パスで開くと、
# リポジトリの外から uvicorn を起動したときに head を読めず、
# **正しく適用済みでも「未適用かもしれない」帯が出続ける**（2026-09-15 の
# Codex レビューで指摘。実測でも再現した）。帯が常時出れば読み飛ばされるので、
# これは検出の仕組みそのものを無効にする。
# `script_location` は ini 側で `%(here)s/alembic` なので、ini の絶対パスさえ
# 渡せば versions も正しく解決される。
PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
ALEMBIC_INI = str(PROJECT_ROOT / "alembic.ini")


def code_head_revision(config_path: str = ALEMBIC_INI) -> str | None:
    """コード側（`alembic/versions/`）の head を返す。読めなければ None。

    ⚠ **head が分岐していると突き合わせが成り立たない**ので、そのときも None を返す。
    """
    try:
        script = ScriptDirectory.from_config(Config(config_path))
        heads = script.get_heads()
    except Exception:
        # 設定ファイルが無い・versions が壊れている等。起動を止めない
        logger.warning("コード側の head を読めませんでした", exc_info=True)
        return None
    if len(heads) != 1:
        return None
    return heads[0]


def known_revisions(config_path: str = ALEMBIC_INI) -> frozenset[str]:
    """このコードが持っているリビジョン id の全体。読めなければ空。

    ⚠ **「head と違う」だけでは未適用と決められない。**古いコードへ戻したときや
    別系統の DB を指したときは、DB の版がここに無い＝`upgrade head` では直らない
    （未知の版に対しては実行そのものが失敗する）。
    """
    try:
        script = ScriptDirectory.from_config(Config(config_path))
        return frozenset(revision.revision for revision in script.walk_revisions())
    except Exception:
        logger.warning("コード側のリビジョン一覧を読めませんでした", exc_info=True)
        return frozenset()


def db_revision(engine: Engine) -> str | None:
    """DB に記録されている版を返す。テーブルが無ければ None。

    ⚠ **接続できないときは例外を出す。**「テーブルが無い（= None）」と
    「そもそも読めない」を呼び出し側で分けられるようにするため。
    """
    with engine.connect() as conn:
        return MigrationContext.configure(conn).get_current_revision()


def check_migrations(engine: Engine, config_path: str = ALEMBIC_INI) -> MigrationState:
    """DB とコードの版を突き合わせる。⚠ 例外は外へ出さない。"""
    head = code_head_revision(config_path)
    if head is None:
        return MigrationState(MigrationStatus.UNKNOWN, None, None)

    try:
        current = db_revision(engine)
    except (SQLAlchemyError, OSError):
        logger.warning("DB 側の版を読めませんでした", exc_info=True)
        return MigrationState(MigrationStatus.UNKNOWN, None, head)

    if current == head:
        return MigrationState(MigrationStatus.OK, current, head)
    if current is None:
        # 一度も適用していない。upgrade head で直る
        return MigrationState(MigrationStatus.UNAPPLIED, None, head)
    if current in known_revisions(config_path):
        return MigrationState(MigrationStatus.UNAPPLIED, current, head)
    return MigrationState(MigrationStatus.FOREIGN, current, head)
