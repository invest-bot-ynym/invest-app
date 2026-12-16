"""公開データ（置き場①の `data/`）の切り出しの道具。計画: docs/plans/2026-12-12-browser-runtime-p3.md Task 4。

使い方（リポジトリの直下で）:
    python -m tools.build_data --market <market.db> --out <まだ無いフォルダ（リポジトリの外）>

- `allowlist.py`: 公開してよい表・列の許可リストと、外へ出す前の検査（不変条件 M1）
- `extract.py`: `market.db` から core と facts の 64 分割と `manifest.json` を作る
"""
