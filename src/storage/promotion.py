"""本番 DB（昇格先）の同定と、そこから導くロックのパス。

⚠ **守る不変条件は「同じ本番昇格先なら、同じロック」**
（正本: docs/specs/2026-09-19-db-swap-design.md 3-1節）。

ロックをソースの置き場（`__file__`）から作ると、リンク worktree から
起動したバッチが別のロックファイルを掴み、主 worktree のバッチと
排他できない。作業用コピーのパスから作ると、B-4 の2つの実行が
別ロックになり、後の `os.replace` が先の更新を失わせる。
どちらも昇格先そのものからパスを導くことで塞ぐ。
"""

import hashlib
import os
import subprocess
from collections.abc import Mapping
from pathlib import Path

# 昇格先を明示的に上書きする環境変数。未設定なら主 worktree から導く
PROD_DB_ENV = "INVESTMENT_DASHBOARD_PROD_DB"
# 主 worktree のルートから見た本番 DB の位置
PROD_DB_RELATIVE = Path("data") / "private" / "market.db"

_LOCK_STEM = "market_import"
# 昇格先の実パスから採る指紋の長さ。16桁あれば実用上ぶつからない
_DIGEST_LENGTH = 16


class PromotionTargetError(Exception):
    """昇格先を同定できない、または本番ではない。実行しない。"""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


def _identity(path: Path) -> str:
    """パスの同一性を判定するための正規形。

    ⚠ `resolve()` だけでは足りない。**Windows は大文字小文字を区別しない**
    ので `market.db` と `MARKET.DB` は同じファイルだが、**対象がまだ存在しない
    ときの `resolve()` は綴りをそろえない**。そのまま比較・ハッシュすると、
    同じ DB に別のロックが生まれる。
    """
    return os.path.normcase(str(path.resolve()))


def main_worktree_root(*, cwd: Path | None = None) -> Path:
    """主 worktree のルート。リンク worktree から呼んでも同じ値を返す。

    ⚠ `--path-format=absolute` を省かないこと。省くと主 worktree では
    `.git` という相対パスが返り、呼び出し時の CWD に依存してしまう
    （2026-09-20 に git 2.55.0 で実測）。
    """
    command = [
        "git",
        "rev-parse",
        "--path-format=absolute",
        "--git-common-dir",
    ]
    try:
        completed = subprocess.run(
            command,
            cwd=cwd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
    except OSError as exc:
        raise PromotionTargetError(
            f"git を実行できないので昇格先を同定できません: {exc}"
        ) from exc
    if completed.returncode != 0:
        detail = completed.stderr.strip() or "（メッセージなし）"
        raise PromotionTargetError(
            "git から主 worktree を同定できません"
            f"（終了コード {completed.returncode}）: {detail}"
        )
    # ⚠ 改行だけを落とす。strip() だと末尾に空白を持つ正当なパスを壊す
    common_dir = completed.stdout.rstrip("\r\n")
    if not common_dir.strip():
        raise PromotionTargetError(
            "git が --git-common-dir に何も返しませんでした"
        )
    # <主worktree>/.git の親が主 worktree のルート
    root = Path(common_dir).resolve().parent
    # ⚠ 次の3つでは、この親が worktree にならないので fail-closed にする。
    # どれも導いた場所に `.git` が無いので、1つの検査でまとめて弾ける。
    #   - bare リポジトリ（共通ディレクトリが repo 自体）
    #   - submodule（<super>/.git/modules/<名前>）
    #   - `git clone --separate-git-dir`（共通ディレクトリが worktree の外）
    #
    # ⚠ `git worktree list --porcelain` の先頭に差し替えてはいけない。
    # 2026-09-20 に git 2.55.0 で実測したところ、`--separate-git-dir` では
    # **あちらも同じ誤った値（共通ディレクトリ自体）を返す**。
    # 置き換えると、誤った本番パスを黙って受け入れることになり、
    # 拒否するより悪い（正本 3-1節）。
    if not (root / ".git").exists():
        raise PromotionTargetError(
            "主 worktree を同定できません（導いた場所: "
            f"{root}）。bare リポジトリ・submodule・"
            "`git clone --separate-git-dir` のいずれかの可能性があります。"
            f"{PROD_DB_ENV} に本番 DB の絶対パスを設定してください"
        )
    return root


def canonical_prod_db(
    *,
    env: Mapping[str, str] | None = None,
    cwd: Path | None = None,
) -> Path:
    """本番 DB（昇格先）の正本。解決済みの絶対パスを返す。"""
    values = os.environ if env is None else env
    override = values.get(PROD_DB_ENV, "").strip()
    if override:
        candidate = Path(override)
        if not candidate.is_absolute():
            raise PromotionTargetError(
                f"{PROD_DB_ENV} には絶対パスを設定してください: {override}"
            )
        return candidate.resolve()
    return (main_worktree_root(cwd=cwd) / PROD_DB_RELATIVE).resolve()


def is_promotion_target(
    candidate: Path,
    *,
    env: Mapping[str, str] | None = None,
    cwd: Path | None = None,
) -> bool:
    """その DB を置き換えると本番を置き換えることになるか。"""
    canonical = canonical_prod_db(env=env, cwd=cwd)
    return _identity(candidate) == _identity(canonical)


def verify_promotion_target(
    candidate: Path,
    *,
    env: Mapping[str, str] | None = None,
    cwd: Path | None = None,
) -> Path:
    """本番でなければ拒否する。返すのは解決済みの実パス。"""
    resolved = candidate.resolve()
    canonical = canonical_prod_db(env=env, cwd=cwd)
    if _identity(resolved) != _identity(canonical):
        raise PromotionTargetError(
            "昇格先が本番ではありません。"
            f"指定: {resolved} / 本番: {canonical}"
        )
    return resolved


def promotion_hash16(target: Path) -> str:
    """昇格先の実パス（resolve＋normcase）から導く16桁の指紋。

    ⚠ ロック（`lock_path_for_db`）と窓記録（`window_record.window_record_path`）が
    同じ指紋を共有する。それぞれで別々に導くと、同じ昇格先なのに別の値になる
    経路が生まれうる（正本 db-swap 設計 6章「hash16 はロックと同じ」）。
    """
    resolved = target.resolve()
    digest = hashlib.sha256(_identity(resolved).encode("utf-8")).hexdigest()
    return digest[:_DIGEST_LENGTH]


def lock_path_for_db(target: Path) -> Path:
    """その DB の実パスから決定的にロックのパスを導く。

    ⚠ 作業用コピーのパスからは導かない。B-4 は作業用コピーで作業して
    最後に本番へ置き換えるので、作業用コピーから導くと2つの実行が
    別ロックになって排他されない（正本 3-1節 213-217行）。
    """
    resolved = target.resolve()
    return resolved.parent / f"{_LOCK_STEM}-{promotion_hash16(resolved)}.lock"


def lock_path_for_promotion(
    target: Path,
    *,
    env: Mapping[str, str] | None = None,
    cwd: Path | None = None,
) -> Path:
    """本番であることを照合してからロックのパスを導く。

    ⚠ B-4 の昇格手順はこちらを使う（本番以外を静かにロックしない）。
    """
    return lock_path_for_db(verify_promotion_target(target, env=env, cwd=cwd))
