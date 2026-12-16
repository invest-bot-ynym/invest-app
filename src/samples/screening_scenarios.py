"""スクリーニングのダミーシナリオ5種。値はすべて架空（SAMPLE_DATA.md と一致させる）。

normal だけプリセットで中身が変わる。missing は「欠損の見本」なので
プリセットに関係なく同じ3件を返す（見本を2組維持しない）。
"""

from dataclasses import replace
from datetime import datetime

from src.domain.screening import ScreeningPreset, ScreeningResult, ScreeningSnapshot

SCREENING_DEFAULT_SCENARIO = "normal"

_UPDATED_AT = datetime(2026, 7, 27, 7, 10)


def _pg() -> ScreeningResult:
    return ScreeningResult(
        ticker="PG",
        name="プロクター・アンド・ギャンブル",
        score=82,
        reason="連続増配と安定した収益性",
        caution="バリュエーションがやや割高",
        growth=55,
        profitability=85,
        financial_health=78,
        valuation=48,
        technical=66,
        risk_deduction=0,
        score_change=3,
        has_previous=True,
    )


def _kmb() -> ScreeningResult:
    return ScreeningResult(
        ticker="KMB",
        name="キンバリー・クラーク",
        score=76,
        reason="高い配当利回りと財務の安定",
        caution="成長性は低め",
        growth=40,
        profitability=72,
        financial_health=74,
        valuation=70,
        technical=58,
        risk_deduction=-4,
        score_change=0,
        has_previous=True,
    )


def _pep() -> ScreeningResult:
    return ScreeningResult(
        ticker="PEP",
        name="ペプシコ",
        score=74,
        reason="事業の分散と連続増配",
        caution="直近の値動きが弱い",
        growth=52,
        profitability=76,
        financial_health=70,
        valuation=62,
        technical=44,
        risk_deduction=-6,
        score_change=-2,
        has_previous=True,
    )


def _abbv() -> ScreeningResult:
    return ScreeningResult(
        ticker="ABBV",
        name="アッヴィ",
        score=71,
        reason="高利回りと厚いキャッシュフロー",
        caution="特許切れの影響が残る",
        growth=48,
        profitability=80,
        financial_health=55,
        valuation=66,
        technical=60,
        risk_deduction=-12,
        score_change=1,
        has_previous=True,
    )


def _mo() -> ScreeningResult:
    return ScreeningResult(
        ticker="MO",
        name="アルトリア・グループ",
        score=68,
        reason="利回りは最高水準",
        caution="事業の先細りリスク",
        growth=30,
        profitability=82,
        financial_health=60,
        valuation=74,
        technical=50,
        risk_deduction=-18,
        score_change=-1,
        has_previous=True,
    )


def _gis() -> ScreeningResult:
    return ScreeningResult(
        ticker="GIS",
        name="ゼネラル・ミルズ",
        score=65,
        reason="ディフェンシブで安定配当",
        caution="売上の伸びが止まっている",
        growth=35,
        profitability=64,
        financial_health=66,
        valuation=68,
        technical=46,
        risk_deduction=-8,
    )


def _avgo() -> ScreeningResult:
    return ScreeningResult(
        ticker="AVGO",
        name="ブロードコム",
        score=84,
        reason="高成長と増配の両立",
        caution="株価の変動が大きい",
        growth=88,
        profitability=80,
        financial_health=62,
        valuation=45,
        technical=78,
        risk_deduction=-10,
        score_change=5,
        has_previous=True,
    )


def _lmt() -> ScreeningResult:
    return ScreeningResult(
        ticker="LMT",
        name="ロッキード・マーティン",
        score=73,
        reason="受注残と株主還元の厚さ",
        caution="予算動向に左右される",
        growth=55,
        profitability=68,
        financial_health=64,
        valuation=63,
        technical=57,
        risk_deduction=-6,
        score_change=0,
        has_previous=True,
    )


def _trow() -> ScreeningResult:
    return ScreeningResult(
        ticker="TROW",
        name="ティー・ロウ・プライス",
        score=70,
        reason="無借金経営と高い利回り",
        caution="運用資産の流出が続く",
        growth=42,
        profitability=74,
        financial_health=88,
        valuation=72,
        technical=40,
        risk_deduction=-14,
        score_change=-3,
        has_previous=True,
    )


def _swk() -> ScreeningResult:
    return ScreeningResult(
        ticker="SWK",
        name="スタンレー・ブラック・アンド・デッカー",
        score=63,
        reason="増配年数と回復余地",
        caution="業績の回復はこれから",
        growth=50,
        profitability=45,
        financial_health=52,
        valuation=76,
        technical=55,
        risk_deduction=-16,
    )


_PRESET_RESULTS: dict[ScreeningPreset, tuple[ScreeningResult, ...]] = {
    ScreeningPreset.CORE_DIVIDEND: (_pg(), _kmb(), _pep(), _abbv(), _mo(), _gis()),
    ScreeningPreset.SATELLITE: (_avgo(), _lmt(), _trow(), _swk()),
}


def _normal(preset: ScreeningPreset) -> ScreeningSnapshot:
    return ScreeningSnapshot(results=_PRESET_RESULTS[preset], updated_at=_UPDATED_AT)


def _loading(preset: ScreeningPreset) -> ScreeningSnapshot:
    return ScreeningSnapshot(is_loading=True)


def _error(preset: ScreeningPreset) -> ScreeningSnapshot:
    return ScreeningSnapshot(
        readable=False,
        updated_at=_UPDATED_AT,
        error_unavailable_items=("スクリーニング結果",),
    )


def _empty(preset: ScreeningPreset) -> ScreeningSnapshot:
    return ScreeningSnapshot(results=(), updated_at=_UPDATED_AT)


def _missing(preset: ScreeningPreset) -> ScreeningSnapshot:
    # 欠損の3経路（軸・減点・前回比）を上位3件で見せる。preset には依存させない。
    # 評価軸が欠けた PG は総合スコアを持てないので score も落とす（仕様 3-5-b）。
    # 残る2件はリスク減点・前回比だけの欠損なので通常ランキングに残る（仕様 3-5-c）
    results = (
        replace(_pg(), technical=None, score=None),
        replace(_kmb(), risk_deduction=None, score_change=None, has_previous=False),
        replace(_pep(), score_change=None, has_previous=False),
    )
    return ScreeningSnapshot(results=results, updated_at=_UPDATED_AT)


_SCENARIOS = {
    "normal": _normal,
    "loading": _loading,
    "error": _error,
    "empty": _empty,
    "missing": _missing,
}

SCREENING_SCENARIO_NAMES: tuple[str, ...] = tuple(_SCENARIOS)


def get_screening_scenario(name: str, preset: ScreeningPreset) -> ScreeningSnapshot:
    """未知の name は KeyError（ルートが 404 に変換する）。"""
    return _SCENARIOS[name](preset)
