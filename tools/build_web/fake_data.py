"""配る一式に入れる架空のデータを作る（P1 Task 5）。

- 中身はすべて架空。ticker と値は `docs/design/SAMPLE_DATA.md` のものだけを使い、行数は固定値。
- 本番の `data/private/` には触れない。DB の場所の環境変数（`DATABASE_URL`・`PERSONAL_DB_PATH`・
  `PRICES_DB_PATH`・`INVESTMENT_DASHBOARD_PROD_DB`）は、作業用のフォルダに向けてから `src` を使う（`isolated_env`）。
- `build_fake_market`・`build_fake_personal` は、alembic で head まで上げた DB に行を入れる。
  株価の 4 表は personal・market には無く、`build_fake_prices` が架空の prices.db に入れる。
  日時はすべて固定の値（作り直しても同じバイト列になる）。
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import sys
import tempfile
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from tools.build_data.extract import PublicData

REPO = Path(__file__).resolve().parents[2]

FAKE_PASSPHRASE = "架空の合言葉 p1-0001"
FAKE_SCRYPT_N = 2**17
# 封印のヘッダーに入れる値（通し番号 1・固定の保存日時）
FAKE_SAVED_AT = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)

_ENV_NAMES = ("DATABASE_URL", "PERSONAL_DB_PATH", "PRICES_DB_PATH", "INVESTMENT_DASHBOARD_PROD_DB")
_TS = "2026-12-01 09:00:00"
_RUN_DATE = "2026-12-01"
_BAR_START = date(2026, 8, 4)
_BAR_COUNT = 120

# docs/design/SAMPLE_DATA.md の ticker（ACME は架空の銘柄）。id は 1 から並べる
_SECURITIES = (
    ("SMPA", "Sample Pharma Inc.", "NYSE", 0),
    ("SMPE", "Sample Total Market ETF", "NYSE Arca", 1),
    ("SMPS", "Sample Semiconductor Inc.", "NASDAQ", 0),
    ("ACME", "ACME Robotics Inc.", "NASDAQ", 0),
    ("ABBV", "AbbVie Inc.", "NYSE", 0),
    ("AVGO", "Broadcom Inc.", "NASDAQ", 0),
    ("GIS", "General Mills Inc.", "NYSE", 0),
    ("KMB", "Kimberly-Clark Corp.", "NYSE", 0),
    ("KO", "Coca-Cola Co.", "NYSE", 0),
    ("LMT", "Lockheed Martin Corp.", "NYSE", 0),
    ("MO", "Altria Group Inc.", "NYSE", 0),
    ("MSFT", "Microsoft Corp.", "NASDAQ", 0),
    ("PEP", "PepsiCo Inc.", "NASDAQ", 0),
    ("PG", "Procter & Gamble Co.", "NYSE", 0),
    ("SWK", "Stanley Black & Decker Inc.", "NYSE", 0),
    ("TROW", "T. Rowe Price Group Inc.", "NASDAQ", 0),
    # 株価の基準にする ETF（本物の公開の core も securities を絞らないので入る。`price_fetch` は SPY が securities に無いと止まる）
    ("SPY", "SPDR S&P 500 ETF Trust", "NYSE Arca", 1),
)
_CIK_BASE = 9_100_000  # 実在しない番号（架空）

# スクリーニングの点数（Radar）。（ticker, 成長, 収益性, 健全性, バリュエーション, テクニカル, リスク控除）。None は算出できなかった軸
_RADAR = (
    ("SMPS", 82, 78, 74, 61, 70, -2),
    ("ACME", 90, 55, 62, 48, 77, -4),
    ("SMPA", 40, 66, 58, 85, 52, -6),
    ("ABBV", 64, 72, 50, 66, 59, -3),
    ("AVGO", 88, 80, 60, None, 81, 0),
    ("GIS", 35, 58, 64, 72, 45, -1),
    ("KMB", 33, 60, 55, 70, 48, -2),
    ("KO", 42, 74, 66, 63, 56, 0),
    ("LMT", 52, 68, 61, 58, 64, -3),
    ("MO", 28, 71, 40, 80, 41, -8),
    ("MSFT", 86, 84, 83, 44, 79, 0),
    ("PEP", 38, 69, 59, 68, 50, -1),
)
# 乗換戦略・育成戦略のスコア（ticker, 成長, 収益性, 健全性, バリュエーション, テクニカル, リスク控除）
_ROTATION = (
    ("SMPS", 78, 76, 72, 60, 74, -2),
    ("SMPA", 38, 64, 56, 83, 50, -6),
    ("PEP", 40, 70, 58, 66, 52, -1),
)
_MULTIBAGGER = (
    ("ACME", 92, 58, 60, 50, 78, -4),
    ("AVGO", 89, 79, 61, 55, 80, 0),
    ("MSFT", 84, 83, 82, 46, 77, 0),
)
_AXES = ("growth", "profitability", "soundness", "valuation", "technical")


@contextmanager
def isolated_env(folder: Path) -> Iterator[None]:
    """DB の場所の環境変数を `folder` の中に向ける（終わったら元に戻す）。本番の `data/private/` に触れないため。"""
    folder.mkdir(parents=True, exist_ok=True)
    saved = {name: os.environ.get(name) for name in _ENV_NAMES}
    market = folder / "market.db"
    os.environ["DATABASE_URL"] = f"sqlite:///{market.as_posix()}"
    os.environ["PERSONAL_DB_PATH"] = str(folder / "personal.db")
    os.environ["PRICES_DB_PATH"] = str(folder / "prices.db")
    os.environ["INVESTMENT_DASHBOARD_PROD_DB"] = str(market)
    try:
        yield
    finally:
        for name, value in saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


def _ensure_repo_on_path() -> None:
    if str(REPO) not in sys.path:
        sys.path.insert(0, str(REPO))


def expected_heads() -> tuple[str, str]:
    """（market の head, personal の head）。`src.storage.migrate.expected_heads()` と同じ。"""
    _ensure_repo_on_path()
    with tempfile.TemporaryDirectory(prefix="fake-heads-") as folder, isolated_env(Path(folder)):
        from src.storage.migrate import expected_heads as _expected

        return _expected()


def _empty_dbs(market: Path | None, personal: Path | None) -> None:
    """片方（または両方）の DB を、まだ無いパスに alembic で head まで上げて作る。もう片方は捨てる一時の場所に作る。"""
    _ensure_repo_on_path()
    with tempfile.TemporaryDirectory(prefix="fake-db-") as folder, isolated_env(Path(folder)):
        from src.storage.migrate import upgrade_all

        for target in (market, personal):
            if target is not None and target.exists():
                raise FileExistsError(target)
        market_path = market or Path(folder) / "other-market.db"
        personal_path = personal or Path(folder) / "other-personal.db"
        upgrade_all(f"sqlite:///{market_path.as_posix()}", personal_path)


def build_empty_personal(path: Path) -> None:
    """空の personal（head）を `path`（まだ無いパス）に作る。スナップショットの確認用の DB（設計 4-5）。"""
    _empty_dbs(None, path)


def _compact_into(build: Callable[[Path], None], path: Path) -> None:
    """`build` で一時の場所に作った DB を、`VACUUM INTO` で詰め直して `path`（まだ無いパス）に書く。

    マイグレーションが消した表の跡（空きページ）や消した行の残りを、配る DB に持ち込まない。
    同じ入力からは同じバイト列になる（`tools/build_data/allowlist.py` の `_require_no_leftovers` が、空きページが無いことを確かめる）。
    """
    if path.exists():
        raise FileExistsError(path)
    with tempfile.TemporaryDirectory(prefix="fake-compact-") as folder:
        raw = Path(folder) / "raw.db"
        build(raw)
        conn = sqlite3.connect(raw)
        try:
            conn.execute("VACUUM INTO ?", (str(path),))
        finally:
            conn.close()


def build_check_market(path: Path) -> None:
    """一式に入れる確認用の market（`data/check-market.db`）を作る。`build_fake_market` を詰め直したもの。"""
    _compact_into(build_fake_market, path)


def build_check_personal(path: Path) -> None:
    """一式に入れる確認用の personal（`data/check-personal.db`）を作る。`build_empty_personal` を詰め直したもの。"""
    _compact_into(build_empty_personal, path)


def _insert(conn: sqlite3.Connection, table: str, columns: Sequence[str], rows: Sequence[Sequence[object]]) -> None:
    placeholders = ",".join("?" for _ in columns)
    conn.executemany(
        f'INSERT INTO "{table}" ({",".join(columns)}) VALUES ({placeholders})',
        rows,
    )


def build_fake_market(path: Path) -> None:
    """市場データ（market.db）に、スクリーニングの画面に出る架空の行を入れる（株価つきの採点）。`path` はまだ無いパス。"""
    _build_market(path, priced=True)


def build_fake_market_unpriced(path: Path) -> None:
    """`build_fake_market` と同じ銘柄・財務の軸で、株価なしの採点にした市場データ。`path` はまだ無いパス。

    本物の `python -m src.market.cli scores --without-prices` が作る形（`tests/test_score_overlay.py` の
    `test_scores_without_prices_has_no_price_axes` と、同じ入力で採点して確かめた値）にする:
    - 全行で価格の 2 軸（`valuation_score`・`technical_score`）が NULL
    - Radar は財務 3 軸だけで決まるので、状態・点・丸め前の値・減点は株価つきと同じ。欠けた価格の 2 軸が
      `insufficient_axes` に（軸の名前の並び順で）入る
    - Rotation・Multibagger は `data_insufficient`・`final` と `base_exact` が NULL・`risk_total` が 0・
      `insufficient_axes` が `valuation,technical`
    - 採点の run は `price_run_id`・`price_as_of` が空
    """
    _build_market(path, priced=False)


def _build_market(path: Path, *, priced: bool) -> None:
    _empty_dbs(path, None)
    conn = sqlite3.connect(path)
    try:
        _insert(
            conn,
            "securities",
            ("id", "symbol", "cik", "name", "exchange", "is_etf", "is_test_issue", "financial_status",
             "eligibility", "reason", "updated_at"),
            [
                (i + 1, symbol, _CIK_BASE + i + 1, name, exchange, is_etf, 0, None, "eligible", None, _TS)
                for i, (symbol, name, exchange, is_etf) in enumerate(_SECURITIES)
            ],
        )  # fmt: skip
        _insert(
            conn,
            "screening_runs",
            ("id", "as_of", "status", "rule_version", "started_at", "finished_at", "note", "price_run_id",
             "price_as_of"),
            [(1, _TS, "published", "fake-1", _TS, _TS, "架空のデータ",
              1 if priced else None, _RUN_DATE if priced else None)],
        )  # fmt: skip
        ids = {symbol: i + 1 for i, (symbol, *_rest) in enumerate(_SECURITIES)}
        names = {symbol: name for symbol, name, *_rest in _SECURITIES}
        score_rows: list[tuple[object, ...]] = []
        for kind, table in (("radar", _RADAR), ("rotation", _ROTATION), ("multibagger", _MULTIBAGGER)):
            for symbol, *axes_and_risk in table:
                axes = axes_and_risk[:5]
                risk = axes_and_risk[5]
                missing = [axis for axis, value in zip(_AXES, axes, strict=True) if value is None]
                scored = [v for v in axes if v is not None]
                # 5 軸が揃った行だけ総合スコアを持つ（保存の約束）。値は軸の平均（架空）
                final = round(sum(scored) / len(scored)) + risk if not missing else None
                status = "scored" if not missing else "data_insufficient"
                base_exact = f"{final}/1" if final is not None else None
                insufficient = ",".join(missing)
                if not priced:
                    axes = [*axes[:3], None, None]
                    if kind == "radar":
                        insufficient = ",".join(sorted({*missing, "valuation", "technical"}))
                    else:
                        status, final, base_exact, risk = "data_insufficient", None, None, 0
                        insufficient = "valuation,technical"
                score_rows.append(
                    (
                        1, ids[symbol], _CIK_BASE + ids[symbol], symbol, names[symbol], kind,
                        status, final, base_exact, risk, *axes,
                        insufficient, "", "", _TS,
                    )
                )  # fmt: skip
        _insert(
            conn,
            "screening_scores",
            ("run_id", "security_id", "cik", "symbol", "name", "score_kind", "status", "final", "base_exact",
             "risk_total", "growth_score", "profitability_score", "soundness_score", "valuation_score",
             "technical_score", "insufficient_axes", "not_acquired_axes", "out_of_scope_axes", "computed_at"),
            score_rows,
        )  # fmt: skip
        conn.commit()
        conn.execute("VACUUM")
    finally:
        conn.close()


# ---- 公開データ（置き場①の `data/`）と上書き（置き場③）。P3 判断 16・24 ----

FAKE_PUBLIC_BUILT_AT = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
# 上書きの基準の取引日は、株価つきの架空の run の基準日（`_RUN_DATE`）と同じ
FAKE_OVERLAY_TRADE_DATE = date.fromisoformat(_RUN_DATE)
FAKE_OVERLAY_FETCHED_AT = datetime(2026, 12, 2, 0, 10, 0)  # 時差なし（UTC）。`score_overlay` の約束


def build_fake_public_data(out: Path) -> PublicData:
    """株価なしの架空の market から、公開データを `out/data/` に作る（`tools.build_data` と同じ切り出し）。

    `out` はまだ無いパス。中に `data/manifest.json` と `data/<data_id>/core.db.gz`・`facts-NN.db.gz` ができる。
    作った木は切り出しの中で許可リストの検査を通る（株価つきの行が入っていれば止まる）。
    """
    _ensure_repo_on_path()
    from tools.build_data import extract

    if out.exists():
        raise FileExistsError(out)
    with tempfile.TemporaryDirectory(prefix="fake-public-") as folder:
        market = Path(folder) / "market.db"
        build_fake_market_unpriced(market)
        return extract.build_public_data(market, out, now=FAKE_PUBLIC_BUILT_AT)


def _published_rows_of(market: Path) -> dict[tuple[int, str], dict[str, object]]:
    """市場データの公開中の採点の行（`score_overlay.published_rows`）。"""
    _ensure_repo_on_path()
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    from src.market.score_overlay import published_rows

    engine = create_engine(f"sqlite:///{market.as_posix()}")
    try:
        with Session(engine) as session:
            return published_rows(session)
    finally:
        engine.dispose()


def fake_overlay_files(base_data_id: str) -> dict[str, bytes]:
    """置き場③に置く架空の上書き一式 `{"manifest.json": …, "overlay-<16 桁>.json.gz": …}`。

    株価なしの行と株価つきの行を `score_overlay.build_overlay` で比べて作る（Actions の `score-overlay` と同じ道具）。
    `base_data_id` は、上書きの元にした公開データの版（`build_fake_public_data` の `data_id`）。
    `base_rows_sha256` は株価なしの行のハッシュで、公開データの manifest の同じ名前の値と一致する。
    """
    _ensure_repo_on_path()
    from src.market import score_overlay

    with tempfile.TemporaryDirectory(prefix="fake-overlay-") as folder:
        unpriced = Path(folder) / "unpriced.db"
        priced = Path(folder) / "priced.db"
        build_fake_market_unpriced(unpriced)
        build_fake_market(priced)
        base = _published_rows_of(unpriced)
        full = _published_rows_of(priced)
    body = score_overlay.build_overlay(
        base,
        full,
        base_data_id=base_data_id,
        trade_date=FAKE_OVERLAY_TRADE_DATE,
        fetched_at=FAKE_OVERLAY_FETCHED_AT,
    )
    digest = hashlib.sha256(body).hexdigest()
    version = score_overlay.OverlayVersion(
        trade_date=FAKE_OVERLAY_TRADE_DATE,
        fetched_at=FAKE_OVERLAY_FETCHED_AT,
        base_data_id=base_data_id,
        base_rows_sha256=score_overlay.rows_sha256(base),
        file=f"overlay-{digest[:16]}.json.gz",
        sha256=digest,
        rows=len(score_overlay.parse_overlay(body, today=FAKE_OVERLAY_TRADE_DATE).rows),
    )
    return {
        score_overlay.MANIFEST_NAME: score_overlay.build_overlay_manifest([version]),
        version.file: body,
    }


# 架空の株価で日足を持つ銘柄（id は `_SECURITIES` の並びの id。SPY は並びの最後）
_PRICE_SYMBOLS = (("SMPS", 3), ("ACME", 4), ("SPY", len(_SECURITIES)))


def build_fake_prices(path: Path) -> None:
    """株価の DB（prices.db）に、架空の完了した価格 run 1 つと、SMPS・ACME・SPY の日足を入れる。`path` はまだ無いパス。

    日足は 120 本（`_BAR_COUNT`）× 調整の 2 通り（`splits`・`all`）。表は `ensure_prices_schema` で作る
    （本物と同じ形）。日時はすべて固定の値。
    """
    _ensure_repo_on_path()
    if path.exists():
        raise FileExistsError(path)
    with tempfile.TemporaryDirectory(prefix="fake-prices-") as folder, isolated_env(Path(folder)):
        from src.storage.engine import build_engine
        from src.storage.prices_schema import ensure_prices_schema

        # market と personal は使わない（空のまま捨てる一時の場所に向ける）。表を作るのは prices だけ
        engine = build_engine(
            f"sqlite:///{(Path(folder) / 'unused-market.db').as_posix()}",
            personal_path=Path(folder) / "unused-personal.db",
            prices_path=path,
        )
        try:
            ensure_prices_schema(engine)
        finally:
            engine.dispose()
    targets = [[symbol, mode] for symbol, _id in sorted(_PRICE_SYMBOLS) for mode in ("all", "splits")]
    conn = sqlite3.connect(path)
    try:
        _insert(
            conn,
            "price_fetch_runs",
            ("id", "as_of_date", "screening_run_id", "status", "started_at", "finished_at", "note",
             "targets_json", "outputsize"),
            [(1, _RUN_DATE, 1, "completed", _TS, _TS, "",
              json.dumps(sorted(targets), separators=(",", ":")), 300)],
        )  # fmt: skip
        _insert(
            conn,
            "price_selections",
            ("price_run_id", "security_id", "symbol", "basis", "rank", "radar_score", "status", "reason"),
            [
                (
                    1, security_id, symbol, "benchmark" if symbol == "SPY" else "holding", rank,
                    None if symbol == "SPY" else 60 + rank, "selected", "",
                )
                for rank, (symbol, security_id) in enumerate(_PRICE_SYMBOLS, start=1)
            ],
        )  # fmt: skip
        bars = []
        for symbol, security_id in _PRICE_SYMBOLS:
            # 銘柄ごとに基準の値を少しずらす（180 ドルから緩やかに上がる架空の値動き。整数のマイクロ単位）
            base = 180_000_000 + (security_id % 5) * 7_000_000
            for mode in ("splits", "all"):
                for i in range(_BAR_COUNT):
                    close = base + i * 150_000 + ((i * 37) % 11 - 5) * 400_000
                    bars.append(
                        (1, security_id, mode, (_BAR_START + timedelta(days=i)).isoformat(),
                         close - 300_000, close + 900_000, close - 900_000, close, 1_000_000 + i * 1_000,
                         "twelve_data")
                    )  # fmt: skip
        _insert(
            conn,
            "price_bars",
            ("price_run_id", "security_id", "adjustment_mode", "bar_date", "open_micros", "high_micros",
             "low_micros", "close_micros", "volume", "source"),
            bars,
        )  # fmt: skip
        _insert(
            conn,
            "price_api_calls",
            ("price_run_id", "called_at", "symbol", "adjustment_mode", "credits", "outcome", "detail"),
            [(1, _TS, symbol, mode, 1, "ok", "") for symbol, _id in _PRICE_SYMBOLS for mode in ("splits", "all")],
        )
        conn.commit()
        conn.execute("VACUUM")
    finally:
        conn.close()


_THESIS = {
    "SMPA": ("配当を長く受け取れる体力があるか確かめる（架空）。", "配当性向が高すぎない。", "減配の発表があった。"),
    "SMPE": ("市場全体に広く分散する土台（架空）。", "経費率が低いまま。", "運用方針が変わった。"),
    "SMPS": ("決算ごとに需要の回復を確かめる（架空）。", "売上の回復が続いている。", "在庫が積み上がった。"),
    "ACME": ("事業の成長そのものを根拠にする（架空）。", "売上の伸びが続いている。", "成長が止まった。"),
    "KO": ("安定した配当の候補（架空）。", "配当の継続。", "利益率の低下。"),
    "AVGO": ("成長と収益性の両方を見たい候補（架空）。", "売上の伸びが続く。", "利益率が崩れた。"),
}
# （id, ticker, 名前, 種類, 区分, 戦略, 状態, 数量, 平均取得単価〔セント〕）
_INSTRUMENTS = (
    (1, "SMPA", "サンプル製薬", "stock", "core", None, "holding", "120", 2850),
    (2, "SMPE", "サンプル全米株式ETF", "etf", "core", None, "holding", "45", 26800),
    (3, "SMPS", "サンプル半導体", "stock", "satellite", "rotation", "holding", "60", 18230),
    (4, "ACME", "アクメ・ロボティクス（架空銘柄）", "stock", "satellite", "multibagger", "holding", "40", 4500),
    (5, "KO", "コカ・コーラ", "stock", "core", None, "candidate", None, None),
    (6, "AVGO", "ブロードコム", "stock", "satellite", "multibagger", "candidate", None, None),
)
# 受取（受取日, 銘柄, 銘柄名, 数量, 税引後の円）
_DIVIDENDS = (
    ("2025-12-15", "SMPA", "サンプル製薬", "120", "5480"),
    ("2025-12-26", "SMPE", "サンプル全米株式ETF", "45", "4700"),
    ("2026-03-10", "SMPA", "サンプル製薬", "120", "5560"),
    ("2026-03-30", "SMPE", "サンプル全米株式ETF", "45", "4460"),
    ("2026-06-12", "SMPA", "サンプル製薬", "120", "5560"),
    ("2026-06-28", "SMPE", "サンプル全米株式ETF", "45", "4600"),
)
# 回答のあるプロンプト（id, 銘柄の id, ticker, 基準日, 回答[(社, 見立て, 要約)]）
_PROMPTS = (
    (1, 3, "SMPS", "2026-10-20", (("claude", "steady", "需要の回復は続いているが、在庫を確かめたい（架空）。"),)),
    (
        2, 3, "SMPS", "2026-11-20",
        (
            ("claude", "good", "決算後の見通しが改善している（架空）。"),
            ("chatgpt", "steady", "大きな変化は見当たらない（架空）。"),
            ("gemini", "steady", "指標は横ばい（架空）。"),
        ),
    ),
    (3, 1, "SMPA", "2026-11-21", (("claude", "caution", "配当性向が高い点に注意（架空）。"),)),
)  # fmt: skip


def _text(label: str) -> str:
    return f"{label}（架空の文章）。"


def build_fake_personal(path: Path) -> None:
    """個人データ（personal.db）に、ホーム・保有・設定・履歴の画面に出る架空の行を入れる。`path` はまだ無いパス。"""
    _empty_dbs(None, path)
    conn = sqlite3.connect(path)
    try:
        _insert(
            conn,
            "instruments",
            ("id", "ticker", "name", "kind", "classification", "strategy", "status", "quantity",
             "average_cost_cents", "created_at", "updated_at", "thesis", "hold_conditions",
             "review_conditions", "exit_reasons"),
            [
                (*row, _TS, _TS, _THESIS[row[1]][0], _THESIS[row[1]][1], _THESIS[row[1]][2], None)
                for row in _INSTRUMENTS
            ],
        )  # fmt: skip
        _insert(
            conn,
            "dividends",
            ("received_on", "account", "product", "name", "ticker", "quantity", "amount_jpy", "dedup_key",
             "source_file", "imported_at"),
            [
                (day, "特定", "米国株式", name, ticker, quantity, amount, f"fake-p1-{i}", "fake.csv", _TS)
                for i, (day, ticker, name, quantity, amount) in enumerate(_DIVIDENDS)
            ],
        )  # fmt: skip
        _insert(
            conn,
            "app_settings",
            ("id", "rotation_limit_cents", "multibagger_limit_cents", "max_holdings", "protection_ready_pct",
             "protection_active_pct", "protection_trailing_pct", "earnings_risk_days", "updated_at"),
            [(1, 3_000_000, 5_000_000, None, 10, 20, 30, 5, _TS)],
        )  # fmt: skip
        # 株価の 4 表は personal には無い（prices.db。`build_fake_prices`）。判定履歴は銘柄と取引日で 1 件
        # （価格 run の番号の列は無い。p0003）
        evidence = {
            "start_date": "2026-08-04",
            "weeks_since_start": 17,
            "gain_from_start": "0.100000",
            "overheat": "0.050000",
            "stop": {"pct_from_close": "-0.100000"},
            "materials": {},
            "trend_missing": False,
        }
        _insert(
            conn,
            "rotation_snapshots",
            ("instrument_id", "symbol", "evaluation_date", "average_cost_cents", "close_micros",
             "definition_version", "protection_stage", "protection_stage_max", "trend_stage", "trend_health",
             "stop_price_micros", "stop_basis", "event_risk", "earnings_date", "state", "reasons",
             "unevaluated", "evidence", "created_at"),
            [
                (3, "SMPS", _RUN_DATE, 18_230, 198_200_000, "rotation-mvp-1", "NORMAL", "NORMAL", None, None,
                 None, None, None, "2027-01-27", "hold_condition_kept", "[]", "[]",
                 json.dumps(evidence, sort_keys=True), _TS)
            ],
        )  # fmt: skip
        _insert(
            conn,
            "earnings_dates",
            ("instrument_id", "earnings_date", "entered_at"),
            [(3, "2027-01-27", _TS)],
        )
        prompt_rows = []
        answer_rows = []
        for prompt_id, instrument_id, ticker, basis, answers in _PROMPTS:
            prompt_rows.append(
                (prompt_id, instrument_id, ticker, "regular", basis, _text(f"{ticker} のプロンプト"),
                 f"{prompt_id:064x}", json.dumps({"fake": True}), _TS)
            )
            for service, evaluation, summary in answers:
                answer_rows.append(
                    (prompt_id, service, _text(f"{service} の回答"), evaluation, summary,
                     _text("良い点"), _text("注意点"), _text("判断を変える条件"), _TS)
                )
        _insert(
            conn,
            "analysis_prompts",
            ("id", "instrument_id", "symbol", "kind", "basis_date", "prompt_text", "prompt_sha256",
             "facts_json", "created_at"),
            prompt_rows,
        )  # fmt: skip
        _insert(
            conn,
            "analysis_answers",
            ("prompt_id", "ai_service", "raw_text", "evaluation", "summary", "pros", "cons", "conditions",
             "pasted_at"),
            answer_rows,
        )  # fmt: skip
        _insert(
            conn,
            "rule_changes",
            ("occurred_at", "instrument_id", "symbol", "field", "old_value", "new_value", "reason"),
            [(_TS, None, None, "rotation_limit", "2500000", "3000000", "架空の理由（上限の見直し）")],
        )
        conn.commit()
        conn.execute("VACUUM")
    finally:
        conn.close()


# ---- 置き場②（P2）に置く、分けて封じたファイル一式 ----

_VAULT_MAIN_PATH = "vault/main.enc"
_VAULT_ARCHIVE_PREFIX = "vault/archive/"
# 先月以前の行（固定の日時）。今日が 2026-12 以降なら、これらがチャンクになる（`tests/test_worker_entry_p2.py` と同じ形）
_OLD_PROMPTS = (
    (4, 3, "SMPS", "regular", "2026-10-04", _text("SMPS の 10 月のプロンプト"), f"{4:064x}", "{}", "2026-10-05 08:00:00"),
    (5, 1, "SMPA", "regular", "2026-11-09", _text("SMPA の 11 月のプロンプト"), f"{5:064x}", "{}", "2026-11-10 08:00:00"),
)
_OLD_ANSWERS = (
    (100, 4, "claude", _text("claude の 10 月の回答"), "good", "10 月の要約（架空）。", "良い点", "注意点", "条件",
     "2026-10-05 09:00:00"),
    (102, 5, "chatgpt", _text("chatgpt の 11 月の回答"), "steady", "11 月の要約（架空）。", "良い点", "注意点", "条件",
     "2026-11-11 09:00:00"),
)  # fmt: skip


def build_vault_personal(path: Path) -> None:
    """置き場②に置く個人データの DB。`build_fake_personal` に、先月以前の回答（月ごとのチャンクになる行）を足す。

    ブラウザの e2e で PC のサーバーの画面と比べるときは、PC 側もこの DB を使う（置き場の中身と同じにするため）。
    """
    build_fake_personal(path)
    conn = sqlite3.connect(path)
    try:
        _insert(
            conn,
            "analysis_prompts",
            ("id", "instrument_id", "symbol", "kind", "basis_date", "prompt_text", "prompt_sha256", "facts_json",
             "created_at"),
            _OLD_PROMPTS,
        )  # fmt: skip
        _insert(
            conn,
            "analysis_answers",
            ("id", "prompt_id", "ai_service", "raw_text", "evaluation", "summary", "pros", "cons", "conditions",
             "pasted_at"),
            _OLD_ANSWERS,
        )  # fmt: skip
        conn.commit()
    finally:
        conn.close()


def fake_vault_files(*, passphrase: str = FAKE_PASSPHRASE, today: date) -> dict[str, bytes]:
    """架空の個人データを分けて封じた、置き場②のファイル一式 `{"vault/main.enc": …, "vault/archive/<表>/<YYYY-MM>.enc": …}`。

    PC の道具（`tools/personal_vault.py` の `_seal_all`）と同じ規則: `split_personal` で分け、kdf は
    `DEFAULT_KDF`・通し番号 1・前のハッシュは 0 埋め・新しい salt で、main の目録にチャンクの暗号文の sha256 を入れる。
    違いは、`today` を引数で受けること（`_seal_all` は今の日付）と、保存日時を `FAKE_SAVED_AT` に固定すること。
    今月より前の行がチャンクになる（先月以前の行を `build_vault_personal` が足す）ので、`today` が 2026-12-01 以降なら
    チャンクが 1 つ以上できる。scrypt が遅い（1 回 約 1 秒）ので、使う側は 1 度作って使い回してよい。
    """
    _ensure_repo_on_path()
    from src.storage import vault_split, vault_v2

    with tempfile.TemporaryDirectory(prefix="fake-vault-") as folder:
        plain = Path(folder) / "personal.db"
        build_vault_personal(plain)
        split = vault_split.split_personal(plain.read_bytes(), today=today)
    kdf = vault_v2.DEFAULT_KDF
    salt = vault_v2.new_salt()
    key = vault_v2.subkey(vault_v2.derive_root(passphrase, salt, kdf), "personal")
    chunks = {
        path: vault_v2.seal_chunk(data, key=key, kdf=kdf, salt=salt) for path, data in split.chunks.items()
    }
    manifest = vault_v2.Manifest(chunks={path: vault_v2.cipher_hash(blob).hex() for path, blob in chunks.items()})
    header = vault_v2.MainHeader(kdf=kdf, salt=salt, seq=1, saved_at=FAKE_SAVED_AT, prev_hash=bytes(32))
    files = dict(chunks)
    files[_VAULT_MAIN_PATH] = vault_v2.seal_main(split.main_db, manifest, key=key, header=header)
    return files


def open_vault_files(files: Mapping[str, bytes], passphrase: str = FAKE_PASSPHRASE) -> bytes:
    """置き場②のファイル一式を開き、目録と照らして、戻した personal の DB のバイト列を返す。

    見るのは `vault/main.enc` と `vault/archive/` の下だけ（`README.md` など、ほかのパスは無視する）。
    合言葉が違えば `VaultError`、目録とチャンクが合わなければ `ValueError`。
    """
    _ensure_repo_on_path()
    from src.storage import vault_split, vault_v2

    main_blob = files.get(_VAULT_MAIN_PATH)
    if main_blob is None:
        raise ValueError(f"{_VAULT_MAIN_PATH} がありません")
    peeked = vault_v2.peek_header(main_blob)
    key = vault_v2.subkey(vault_v2.derive_root(passphrase, peeked.salt, peeked.kdf), "personal")
    _header, manifest, main_db = vault_v2.open_main(main_blob, key=key)
    archive = {path: blob for path, blob in files.items() if path.startswith(_VAULT_ARCHIVE_PREFIX)}
    if set(manifest.chunks) != set(archive):
        raise ValueError("main の目録とチャンクのファイルが一致しません")
    plains: dict[str, bytes] = {}
    for path, blob in archive.items():
        if vault_v2.cipher_hash(blob).hex() != manifest.chunks[path]:
            raise ValueError(f"チャンクの内容が目録と違います: {path}")
        plains[path] = vault_v2.open_chunk(blob, key=key)
    return vault_split.join_personal(main_db, plains)


def seal_personal(plain: Path, out: Path) -> None:
    """personal.db を `vault.seal` で `FAKE_PASSPHRASE`・n=`FAKE_SCRYPT_N` で封じて `out`（まだ無いパス）に書く。"""
    _ensure_repo_on_path()
    from src.storage import vault

    if out.exists():
        raise FileExistsError(out)
    salt = vault.new_salt()
    key = vault.derive_key(FAKE_PASSPHRASE, salt, n=FAKE_SCRYPT_N)
    header = vault.VaultHeader(counter=1, saved_at=FAKE_SAVED_AT)
    out.write_bytes(vault.seal(plain.read_bytes(), key=key, salt=salt, header=header))
