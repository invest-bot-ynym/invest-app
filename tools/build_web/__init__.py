"""配る一式（`site/`）を作る道具。計画: docs/plans/2026-12-08-browser-runtime-p1.md Task 5。

使い方（リポジトリの直下で）:
    python -m tools.build_web --out <まだ無いフォルダ> [--cache <フォルダ>] [--github-api <URL>]
        [--twelve-api <URL>] [--data <tools.build_data の --out のフォルダ>] [--test-hooks]
    python -m tools.build_web.serve <out>/site --port 8765    # 手元で配信する

`<out>/site/` に、殻の `index.html` と `sw.js`（置き場の根）と `b/<build_id>/`（ほかのファイル）と、
公開データの `data/`（置き場の根。`build_id` にも Service Worker の `FILES` にも入れない）を作る。
殻・Worker・Service Worker（`web/` の JS と HTML）は原本をそのまま受け取り、置き換えの印だけ埋める
（印の約束は `bundle.py`）。データは架空だけ（`fake_data.py`）。`--data` を省くと、株価なしの架空の market から
公開データを作る。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path

from tools.browser_p0 import REPO_ROOT, require_outside_repo
from tools.build_web import bundle, pyodide_fetch
from tools.build_web.bundle import BuildArgs, Component
from tools.build_web.errors import BuildError

__all__ = ["BuildArgs", "BuildError", "BuildResult", "build"]

DEFAULT_WEB_DIR = REPO_ROOT / "web"


@dataclass(frozen=True)
class BuildResult:
    site: Path
    build_id: str
    files: dict[str, str]  # 配るパス（site からの相対）→ sha256（sw.js を除く全ファイル）
    build_seq: int = 0
    components: tuple[Component, ...] = field(default=())
    snapshot_identifier: str | None = None  # スナップショットなし（--no-snapshot）なら None
    data_id: str = ""  # 一式の根の `data/` に置いた公開データの版（`data/manifest.json` の `data_id`）


def build(
    out: Path,
    *,
    cache: Path | None = None,
    web_dir: Path = DEFAULT_WEB_DIR,
    args: BuildArgs = BuildArgs(),
    build_seq: int | None = None,
    compiled_cache: Path | None = None,
) -> BuildResult:
    """`<out>/site/` を作る。`out` はまだ無いフォルダ（`out` と `cache` がリポジトリの中なら止まる）。

    作業用の途中の物（`<out>/stage1`・`<out>/work`）も `out` の中に残る（配るのは `site/` だけ）。
    `compiled_cache` は、部品（wheel）を `.pyc` にした結果を取っておくフォルダ。e2e だけが渡す（毎回同じ 18 個を
    コンパイルし直すのが、一式づくりの時間の約 6 割だった。2026-12-23）。本番の一式と CLI は渡さず、毎回作る。
    """
    cache = cache if cache is not None else pyodide_fetch.default_cache_dir()
    out = out.resolve()
    require_outside_repo(out, cache, *([compiled_cache] if compiled_cache is not None else []))
    bundle.check_web_dir(web_dir)
    bundle.check_build_args(args)
    bundle.check_public_data_arg(args)
    # 既にあるフォルダ（空でも）には書かない。前の作業の途中の物と混ざらないようにする
    if out.exists():
        raise BuildError(f"既にある: {out}（まだ無いフォルダを指定する）")
    site = out / "site"

    stage1 = out / "stage1"
    work = out / "work"
    components = bundle.build_stage1(stage1, work, cache=cache, args=args, compiled_cache=compiled_cache)
    build_id = bundle.compute_build_id(stage1, web_dir, args)
    seq = build_seq if build_seq is not None else int(time.time())
    identifier: str | None = None
    extra: dict[str, str] = {}
    if not args.no_snapshot:
        from src.browser.snapshot import HEALTH_PATHS

        identifier = bundle.snapshot_identifier(stage1, web_dir, test_hooks=args.test_hooks)
        extra[bundle.SNAPSHOT_JSON] = bundle.snapshot_json(identifier, seq, HEALTH_PATHS)
    files = bundle.assemble_site(site, stage1, web_dir, build_id=build_id, build_seq=seq, extra=extra, args=args)
    # 公開データは一式を並べた後に置く（build_id にも sw.js の FILES にも入れないため）
    data_id = bundle.place_public_data(site, work, args)
    return BuildResult(
        site=site,
        build_id=build_id,
        files=files,
        build_seq=seq,
        components=components,
        snapshot_identifier=identifier,
        data_id=data_id,
    )
