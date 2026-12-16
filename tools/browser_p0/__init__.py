"""全面の見直しの P0（確かめる）で使う道具。配信されるアプリ（src/）には含めない。

計画: docs/plans/2026-12-05-browser-runtime-p0.md
"""

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]


def require_outside_repo(*paths: Path) -> None:
    """書き込み先がこのリポジトリの中（ルートそのものを含む）なら止める。

    計測の結果・本番の複製から作った切り出し・架空の DB を、誤って git の対象に置かないため
    （`data/private/` もリポジトリの中として止める。CLAUDE.md「Git へ絶対に入れないもの」）。
    シンボリックリンクは解決してから比べる。
    """
    for path in paths:
        resolved = path.resolve()
        if resolved == REPO_ROOT or REPO_ROOT in resolved.parents:
            raise SystemExit(f"書き込み先はリポジトリの外に置く: {path}")
