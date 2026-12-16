"""`python -m tools.build_web --out <まだ無いフォルダ> [--cache <フォルダ>]`。"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from tools.build_web import DEFAULT_WEB_DIR, BuildArgs, BuildError, build, bundle


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="配る一式（site/）を作る（データは架空だけ）")
    parser.add_argument("--out", type=Path, required=True, help="まだ無いフォルダ（リポジトリの外）")
    parser.add_argument(
        "--cache", type=Path, help="Pyodide の取得物のキャッシュ（既定は %%LOCALAPPDATA%%\\investment-dashboard\\pyodide-cache）"
    )
    parser.add_argument(
        "--web-dir", type=Path, default=DEFAULT_WEB_DIR, help="殻・Worker・Service Worker の原本（既定は web/）"
    )
    parser.add_argument(
        "--no-snapshot",
        action="store_true",
        help="スナップショットの部品を入れない（Pyodide への修正も非公開の機能も使わない一式。設計 4-5）",
    )
    parser.add_argument(
        "--github-api",
        default=bundle.DEFAULT_GITHUB_API,
        help="GitHub の API の宛先（web/worker/ をつないだ worker.js の定数になる。既定は本物。e2e だけ偽の宛先にする）",
    )
    parser.add_argument(
        "--twelve-api",
        default=bundle.DEFAULT_TWELVE_API,
        help="Twelve Data の API の宛先（worker.js の定数 __TWELVE_API__ になる。既定は本物。e2e だけ偽の宛先にする）",
    )
    parser.add_argument(
        "--test-hooks",
        action="store_true",
        help="試験の入口（?test=1 とパスキーの差し替え）を入れる（e2e 用。既定は入れない）",
    )
    parser.add_argument("--fake-rows", type=Path, help="架空の personal.db の表ごとの行数の JSON")
    parser.add_argument(
        "--data",
        type=Path,
        help="公開データ: tools.build_data の --out に渡したフォルダ（一式の根の data/ に写す。無ければ株価なしの架空の market から作る）",
    )
    ns = parser.parse_args(argv)
    # 出力をファイルやパイプへ送ると cp932 になり、表せない文字で落ちるため
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    sys.stderr.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    args = BuildArgs(
        no_snapshot=ns.no_snapshot,
        fake_rows=ns.fake_rows,
        github_api=ns.github_api,
        twelve_api=ns.twelve_api,
        test_hooks=ns.test_hooks,
        data=ns.data,
    )
    try:
        result = build(ns.out, cache=ns.cache, web_dir=ns.web_dir, args=args)
    except BuildError as exc:
        print(f"ビルドを止めた: {exc}", file=sys.stderr)
        return 1
    print("site", result.site)
    print("build_id", result.build_id)
    print("build_seq", result.build_seq)
    print("snapshot_identifier", result.snapshot_identifier or "なし")
    print("data_id", result.data_id)
    for component in result.components:
        print("component", component.name, component.version, component.source, component.size)
    total = 0
    for path in sorted(result.site.rglob("*")):
        if path.is_file():
            size = path.stat().st_size
            total += size
            print("file", path.relative_to(result.site).as_posix(), size)
    print("total_bytes", total)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
