"""`python -m tools.build_data --market <db> --out <まだ無いフォルダ>`。

公開データ（core と facts の 64 分割と manifest）を作る。結果の表示は件数・大きさ（バイト）・時間だけ
（銘柄・値は出さない）。前の日の `data_id` のフォルダを 1 つ残すのは、置き場へ書く側の役目（判断 18）。
"""

from __future__ import annotations

import argparse
import sqlite3
import statistics
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

from tools.browser_p0 import require_outside_repo
from tools.build_data import extract


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="公開データ（core と facts の 64 分割）を作る")
    parser.add_argument("--market", type=Path, required=True, help="切り出しの元の market.db（読み取り専用で開く）")
    parser.add_argument("--out", type=Path, required=True, help="まだ無いフォルダ（リポジトリの外）")
    args = parser.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    sys.stderr.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    out: Path = args.out
    # 本番の複製から作った切り出しを書くので、リポジトリの中には置かない
    require_outside_repo(out)
    started = time.perf_counter()
    try:
        result = extract.build_public_data(args.market, out, now=datetime.now(UTC))
    except (ValueError, FileExistsError, sqlite3.Error, OSError) as exc:
        print(f"切り出しを止めた: {exc}", file=sys.stderr)
        return 1
    seconds = time.perf_counter() - started
    files = result.manifest["files"]
    facts = [entry["bytes"] for name, entry in files.items() if name != "core.db.gz"]
    print(f"data_id {result.data_id}")
    print(f"files {len(files)}")
    print(f"core_bytes {files['core.db.gz']['bytes']}")
    print(f"facts_bytes_max {max(facts)}")
    print(f"facts_bytes_median {int(statistics.median(facts))}")
    print(f"total_bytes {sum(entry['bytes'] for entry in files.values())}")
    print(f"quarantined {len(result.manifest['quarantined'])}")
    print(f"seconds {seconds:.1f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
