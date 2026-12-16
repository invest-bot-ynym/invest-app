"""本番 DB を作業用コピーで差し替えるための部品（B-4）。

正本: docs/specs/2026-09-19-db-swap-design.md 2-1節
（「sidecar の回収手順」「手順9」「手順11 が失敗したとき」、世代の記録 a・b・c）。

⚠ **このモジュールは手順の部品だけを持つ。** 手順の順序・ロック・窓記録は
`src/market/fsds/import_run.py` の責務で、ここでは扱わない。

⚠ **SQLAlchemy を使わず `sqlite3` で開く**（`recover_sidecars` など）。
接続を確実に閉じたことを、このモジュールの中で言い切れるようにするため
（Windows では開いたままの接続があると `os.replace` そのものが失敗する）。
"""

import hashlib
import os
import shutil
import sqlite3
from pathlib import Path

from alembic.config import Config

from alembic import command

# SQLite の sidecar。⚠ `-shm` を忘れない（設計「sidecar の回収手順」）
SIDECAR_SUFFIXES = ("-journal", "-wal", "-shm")

# リポジトリのルート。alembic.ini とマイグレーションの置き場を cwd に依存させない
_REPO_ROOT = Path(__file__).resolve().parents[2]
_ALEMBIC_INI = _REPO_ROOT / "alembic.ini"
_ALEMBIC_SCRIPTS = _REPO_ROOT / "alembic"

# sha256 を計算するときの読み込み単位
_CHUNK = 1024 * 1024


class SwapError(Exception):
    """差し替えの前提が満たされない。次の手順へ進まない（fail-closed）。"""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


def _sidecar_path(db: Path, suffix: str) -> Path:
    return db.with_name(db.name + suffix)


def _existing_sidecars(db: Path) -> list[Path]:
    return [p for p in (_sidecar_path(db, s) for s in SIDECAR_SUFFIXES) if p.exists()]


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(_CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _integrity_rows(conn: sqlite3.Connection) -> list[tuple[object, ...]]:
    return list(conn.execute("PRAGMA integrity_check").fetchall())


def _check_integrity(db: Path) -> None:
    """`integrity_check` が厳密に `ok` の1行であることを確かめ、接続を閉じる。"""
    try:
        conn = sqlite3.connect(db)
        try:
            rows = _integrity_rows(conn)
        finally:
            conn.close()
    except sqlite3.Error as exc:
        raise SwapError(f"{db}: integrity_check を実行できません: {exc}") from exc
    if rows != [("ok",)]:
        raise SwapError(f"{db}: integrity_check が ok ではありません: {rows[:5]}")


def recover_sidecars(db: Path) -> None:
    """設計「sidecar の回収手順」1〜6。満たさなければ `SwapError`。

    ⚠ `-journal` を手で消さない（未回復の巻き戻しを失う）。
    SQLite 自身に hot journal のロールバックと WAL の反映をさせる。
    """
    if not db.is_file():
        raise SwapError(f"{db}: DB ファイルがありません")
    try:
        conn = sqlite3.connect(db)
        try:
            # 1. 開くだけでは hot journal のロールバックが発火しない。ページを読ませる
            conn.execute("SELECT count(*) FROM sqlite_master").fetchall()
            # 2. WAL の内容を本体へ反映し、-wal を空にする
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
            # 3. 整合性（厳密に ok の1行）
            rows = _integrity_rows(conn)
        finally:
            # 4. 全接続を閉じる
            conn.close()
    except sqlite3.Error as exc:
        raise SwapError(f"{db}: sidecar を回収できません: {exc}") from exc
    if rows != [("ok",)]:
        raise SwapError(f"{db}: integrity_check が ok ではありません: {rows[:5]}")
    # 5. sidecar が1つも残っていないこと
    left = _existing_sidecars(db)
    if left:
        names = ", ".join(p.name for p in left)
        raise SwapError(f"{db}: 回収後も sidecar が残っています: {names}")


def generation_of(db: Path) -> dict[str, object]:
    """本番 DB の世代（設計 2-1節 b・c）。JSON 化できる値だけで返す。

    ⚠ 本体だけでなく sidecar も含める。WAL モードの更新は `-wal` にしか
    現れず、本体の更新時刻・サイズ・ハッシュが変わらないことがある。
    """
    st = db.stat()
    sidecars: dict[str, object] = {}
    for suffix in SIDECAR_SUFFIXES:
        path = _sidecar_path(db, suffix)
        if path.exists():
            sidecars[suffix] = {
                "exists": True,
                "size": path.stat().st_size,
                "sha256": _sha256(path),
            }
        else:
            sidecars[suffix] = {"exists": False, "size": None, "sha256": None}
    return {
        "mtime_ns": st.st_mtime_ns,
        "size": st.st_size,
        "sha256": _sha256(db),
        "sidecars": sidecars,
    }


def make_backup(db: Path, dest: Path) -> dict[str, object]:
    """回収済みの DB を複製し、整合性と SHA-256 で検証する（手順4）。

    ⚠ WAL の反映（手順2〜3）より後に呼ぶ。先に取ると `-wal` にしか無い
    コミット済みの内容を含まないバックアップになる。
    """
    if dest.exists():
        raise SwapError(f"{dest}: バックアップ先が既にあります（上書きしません）")
    left = _existing_sidecars(db)
    if left:
        names = ", ".join(p.name for p in left)
        raise SwapError(f"{db}: 回収されていない sidecar があります: {names}")
    shutil.copy2(db, dest)
    copied = _existing_sidecars(dest)
    if copied:
        names = ", ".join(p.name for p in copied)
        raise SwapError(f"{dest}: バックアップに sidecar があります: {names}")
    _check_integrity(dest)
    source_sha = _sha256(db)
    backup_sha = _sha256(dest)
    if source_sha != backup_sha:
        raise SwapError(
            f"{dest}: バックアップの sha256 が元と一致しません"
            f"（元 {source_sha} / 複製 {backup_sha}）"
        )
    return {"path": str(dest), "sha256": backup_sha, "size": dest.stat().st_size}


def make_working_copy(db: Path, dest: Path) -> None:
    """作業用コピーを作る（手順5）。既にあれば上書きしない。"""
    if dest.exists():
        raise SwapError(f"{dest}: 作業用コピーが既にあります（上書きしません）")
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(db, dest)


def _alembic_config(work: Path) -> Config:
    cfg = Config(str(_ALEMBIC_INI))
    cfg.set_main_option("script_location", _ALEMBIC_SCRIPTS.as_posix())
    # ⚠ env.py はここで差し込んだ URL を DATABASE_URL より優先する
    # （alembic/env.py の _resolved_url）。空にすると本番設定へ当たる
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{work.as_posix()}")
    # market 系統は personal の表を見ない。ATTACH 先は一時の空 DB にして、
    # 本番の置き場（data/private/personal.db）に空ファイルを作らせない
    cfg.attributes["personal_path"] = Path(":memory:")
    return cfg


def prepare_schema(work: Path, *, clear_submission_meta: bool) -> None:
    """作業用コピーを方式B のスキーマへ上げる（手順6）。

    初回（本番が方式A）は API 由来の旧行を消す（`clear_submission_meta=True`）。
    2回目以降は消さない（API 由来の行を残すため。計画 2026-09-23-b5 の G4）。
    ⚠ `financial_facts` はマイグレーション `3e6b1c94af27` が自分で空にする。
    """
    if not work.is_file():
        raise SwapError(f"{work}: 作業用コピーがありません")
    if clear_submission_meta:
        _clear_submission_meta(work)
    command.upgrade(_alembic_config(work), "head")


def _clear_submission_meta(work: Path) -> None:
    try:
        conn = sqlite3.connect(work)
        try:
            conn.execute("DELETE FROM submission_meta")
            conn.commit()
        finally:
            conn.close()
    except sqlite3.Error as exc:
        raise SwapError(f"{work}: submission_meta を空にできません: {exc}") from exc


def _drive(path: Path) -> str:
    return os.path.normcase(os.path.splitdrive(str(path.resolve()))[0])


def promote(work: Path, prod: Path) -> None:
    """作業用コピーを本番の位置へ原子的に置く（手順10）。

    ⚠ `os.replace` が原子的なのは同一ボリューム内だけ。
    ⚠ `shutil.move` や「削除してから rename」にしない。
    """
    if _drive(work.parent) != _drive(prod.parent):
        raise SwapError(
            f"作業用コピー {work} と本番 {prod} のドライブが違います"
            "（os.replace が原子的になりません）"
        )
    os.replace(work, prod)


def restore(backup: Path, prod: Path, quarantine_dir: Path) -> None:
    """設計「手順11 が失敗したとき」3〜4。

    疑わしい本番を本体と sidecar ごと隔離し（⚠ 消さない・integrity_check を
    条件にしない）、検証済みバックアップを本番の位置へ原子的に置く。
    ⚠ 窓記録の更新と、復元後の検査（5 以降）は呼び出し側の責務。
    """
    if not backup.is_file():
        raise SwapError(f"{backup}: バックアップがありません")
    backup_sidecars = _existing_sidecars(backup)
    if backup_sidecars:
        names = ", ".join(p.name for p in backup_sidecars)
        raise SwapError(f"{backup}: バックアップに sidecar があります: {names}")

    # 先に複製を一時名で作って検証する（失敗しても本番へは触れていない）
    tmp = prod.with_name(f".{prod.name}.restore-{os.getpid()}.tmp")
    if tmp.exists():
        raise SwapError(f"{tmp}: 復元用の一時ファイルが既にあります")
    shutil.copy2(backup, tmp)
    backup_sha = _sha256(backup)
    tmp_sha = _sha256(tmp)
    if backup_sha != tmp_sha:
        # 自分が今作った一時ファイルだけを片付ける
        tmp.unlink()
        raise SwapError(
            f"{tmp}: 復元用の複製の sha256 がバックアップと一致しません"
            f"（バックアップ {backup_sha} / 複製 {tmp_sha}）"
        )

    # 3. 疑わしい本番を本体と sidecar ごと同一世代として隔離する
    quarantine_dir.mkdir(parents=True, exist_ok=True)
    targets = [
        p
        for p in (prod, *(_sidecar_path(prod, s) for s in SIDECAR_SUFFIXES))
        if p.exists()
    ]
    for src in targets:
        if (quarantine_dir / src.name).exists():
            raise SwapError(
                f"{quarantine_dir / src.name}: 隔離先が既にあります（上書きしません）"
            )
    # 本体は最後に動かす。⚠ sidecar を1つでも本番の横へ残したまま次へ進まない
    # （古い -journal が残ると、置いたバックアップへ hot journal として
    # 巻き戻しが当たる）。途中で失敗したら例外で止まり、4 へは進まない
    for src in sorted(targets, key=lambda p: p == prod):
        os.replace(src, quarantine_dir / src.name)

    # 4. 検証済みの複製を本番の位置へ原子的に置く
    os.replace(tmp, prod)
