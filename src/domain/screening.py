"""スクリーニングの型と状態判定。仕様 docs/specs/2026-07-30-screening-screen-design.md。

Phase 1 はダミーデータの表示だけ。スコアの実計算・前回比の差分計算は
Phase 3（市場データと分析）で行う。ここでは結果を値として持つ。
"""

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from src.domain.list_state import ListState


class Market(StrEnum):
    """市場。値は URL の ?market= にそのまま使う（仕様 4章）。"""

    US = "us"
    JP = "jp"


class ScreeningPreset(StrEnum):
    """米国株の目的別プリセット。値は URL の ?preset= にそのまま使う。"""

    CORE_DIVIDEND = "core_dividend"
    SATELLITE = "satellite"


class ScreeningStrategy(StrEnum):
    """サテライト（`preset=satellite`）で切り替える戦略スコア。

    値は URL の ?strategy= にそのまま使い、`score_kind`（scoring 7章の
    `ScoreKind`）とも同じ文字列にしてある。`preset=satellite` 以外では使わない
    （その他のプリセットは従来どおり Radar を出す。F9）。
    """

    ROTATION = "rotation"
    MULTIBAGGER = "multibagger"


# 5評価軸の属性名。リスク減点はここに含めない（評価軸ではないため。仕様 3-5-c）。
# 日本語ラベルへの変換は表示側（view/screening.py の _AXES）の仕事。
AXIS_FIELDS: tuple[str, ...] = (
    "growth",
    "profitability",
    "financial_health",
    "valuation",
    "technical",
)


@dataclass(frozen=True)
class ScreeningResult:
    """スクリーニング結果の1件。個別株のみ（ETF の扱いは Phase 3 で決める）。

    6軸の値は 0〜100、risk_deduction だけ 0〜-30（減点なしは 0）。
    欠損は None。**値が無い理由は3つあり、画面では区別して出す**
    （scoring 4-7-3章「`? データ不足` / `算出対象外` / `model_out_of_scope` は
    3つとも別状態である」）。値が None の軸のうち、
    `not_acquired_axes` が取得失敗、`out_of_scope_axes` が評価式の対象外で、
    残りが真のデータ不足（`insufficient_axes`）。

    ⚠ **取得失敗を `? データ不足` へ寄せない**（scoring 3-2章。
    `src/scoring/values.py` の `NotAcquired` も同じ禁止を書いている）。
    取得失敗は「再実行すれば結果が変わりうる」ものなので、運用の対処が違う。

    ⚠ 総合スコアを持てるのは5評価軸がすべて揃った行だけ（仕様 3-5-a・5章）。
    1軸でも欠けた行は score を持たず、通常ランキングから外れて
    「データ不足」の一覧へ回る（仕様 3-5-b）。この対応は __post_init__ で強制する
    ——欠損行へ仮のスコアを入れる余地を型の側で塞ぐため。
    """

    ticker: str
    name: str
    score: int | None
    reason: str
    caution: str
    growth: int | None
    profitability: int | None
    financial_health: int | None
    valuation: int | None
    technical: int | None
    risk_deduction: int | None
    # 前回比。ダミーなので差分計算はせず値で持つ。has_previous が False なら
    # score_change は読まない（画面は「－ 初回」を出す）
    score_change: int | None = None
    has_previous: bool = False
    # 値が無い理由（属性名で持つ）。どちらも missing_axes の部分集合で、
    # 互いに重ならない。既定は空＝理由の内訳を持たない（ダミーデータはこちら）
    not_acquired_axes: tuple[str, ...] = ()
    out_of_scope_axes: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        missing = self.missing_axes
        if missing and self.score is not None:
            raise ValueError(
                f"評価軸が欠けた行は総合スコアを持てない（{self.ticker}／"
                f"欠損: {', '.join(missing)}）"
            )
        if not missing and self.score is None:
            raise ValueError(
                f"5評価軸が揃った行は総合スコアを持つ（{self.ticker}）"
            )
        # 理由は「値が無い軸」にしか付かない。値があるのに理由が付いていたら、
        # 画面はその軸を数字で出しつつ取得失敗とも書くことになる
        reasons = self.not_acquired_axes + self.out_of_scope_axes
        stray = tuple(name for name in reasons if name not in missing)
        if stray:
            raise ValueError(
                f"値がある軸へ欠損理由は付けられない（{self.ticker}／"
                f"該当: {', '.join(stray)}）"
            )
        # 1つの軸が2つの理由を同時に持つことはない（scoring 4-7-3章の3状態は排他）
        both = tuple(
            name for name in self.not_acquired_axes if name in self.out_of_scope_axes
        )
        if both:
            raise ValueError(
                f"1つの軸へ2つの欠損理由は付けられない（{self.ticker}／"
                f"該当: {', '.join(both)}）"
            )

    @property
    def missing_axes(self) -> tuple[str, ...]:
        """欠けている評価軸の属性名。揃っていれば空。"""
        return tuple(name for name in AXIS_FIELDS if getattr(self, name) is None)

    @property
    def insufficient_axes(self) -> tuple[str, ...]:
        """真のデータ不足の軸。欠けている軸から取得失敗・対象外を除いたもの。

        ⚠ `missing_axes` との差がそのまま画面の書き分けになる（scoring 4-7-3章）。
        """
        excluded = set(self.not_acquired_axes) | set(self.out_of_scope_axes)
        return tuple(name for name in self.missing_axes if name not in excluded)


@dataclass(frozen=True)
class ScreeningSnapshot:
    """スクリーニング画面の1状態ぶんのデータ。PortfolioSnapshot とは独立。"""

    results: tuple[ScreeningResult, ...] = ()
    updated_at: datetime | None = None
    is_sample: bool = True
    is_loading: bool = False
    readable: bool = True
    error_unavailable_items: tuple[str, ...] = ()


def resolve_screening_state(snapshot: ScreeningSnapshot) -> ListState:
    """基本状態を1つ決める。上から順に見て、最初に当てはまったものを採る。"""
    if snapshot.is_loading:
        return ListState.LOADING

    if not snapshot.readable:
        return ListState.ERROR

    if not snapshot.results:
        return ListState.EMPTY

    return ListState.NORMAL
