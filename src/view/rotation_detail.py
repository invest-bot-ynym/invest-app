"""保有詳細 `/holdings/{ticker}` の Rotation 詳細画面の組み立て
（設計 `docs/specs/2026-09-23-rotation-decision-design.md` R4・R5・3-2・3-3・6章・9-6章。
計画 `docs/plans/2026-09-24-3c6-rotation-mvp.md` Task 9）。

決算日の入力フォームは判定履歴の有無に関わらず出す（9-6章「入力は保有詳細画面の
フォームから行う」）。POST の保存・検証エラーの再表示は `src/app.py` が担う。
ここでは GET で読める判定履歴（`RotationSnapshot`）と、渡された決算日入力・
Valuation の値を表示用に組み替える。

表示順は `CLAUDE.md`「最重要のUX原則」のとおり:
30秒要約 → 良い変化 → 注意点 → 前回からの変化 → 次に確認すること → 根拠 → 詳細。

命令形・行動指示ラベルは出さない（計画 Global Constraints）。色だけで状態を
示さないため、状態を表す値はすべて `StatusBadge` を通す。記号の対応表・書式関数は
`src.view.rotation`（カード）・`src.view.format`・`src.view.badge` を再利用する
（二重に定義しない）。
"""

import json
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal

from src.scoring.rotation_decision import RotationState
from src.storage.instruments_repo import StoredInstrument
from src.storage.models import RotationSnapshot
from src.storage.portfolio import to_holding
from src.view import format as fmt
from src.view.ai_opinions import AiOpinionsView
from src.view.badge import Status, StatusBadge
from src.view.entry_values import detail_entry_rows
from src.view.financial_trends import FinancialTrendsView
from src.view.nav import build_nav
from src.view.rotation import (
    BACKFILLED_TEXT,
    EVENT_RISK_STATUS,
    HUNDRED,
    MICROS_PER_DOLLAR,
    MISSING_LABEL,
    TREND_HEALTH_STATUS,
    UNJUDGED_TEXT,
    held_badge,
    state_badge,
    state_detail_text,
)
from src.view.rotation_charts import RotationChartsView
from src.view.sections import NavItem, RowValueView
from src.view.thesis_section import THESIS_EMPTY_TEXT, thesis_rows

# R4「常に次の注意を並べて表示する」の固定文（設計 R4）
STOP_EXECUTION_CAUTION_TEXT = (
    "逆指値は設定価格で約定するとは限らない。"
    "決算などで窓を開けて下落すると、設定価格を大きく下回って約定しうる"
)

_NOT_EVALUATED = "? 未評価"

# 材料 D1〜D8 の日本語名（設計 9-2章の表）
_MATERIAL_LABELS: dict[str, str] = {
    "D1": "高値・安値の切り上げ構造の崩れ",
    "D2": "直近スイング安値の割れ",
    "D3": "重要支持線の割れ",
    "D4": "50日線割れの定着",
    "D5": "20日線割れの定着",
    "D6": "下落日の出来高増加",
    "D7": "Relative Strength の悪化",
    "D8": "RSI・MACD の悪化",
}
_MATERIAL_ORDER = tuple(f"D{i}" for i in range(1, 9))

# Condition（`src.scoring.trend_stage.Condition` の値）→ 記号。
# MET は「!」・NOT_MET は「－」・UNAVAILABLE は「?」（依頼の指定どおり）
_CONDITION_STATUS: dict[str, Status] = {
    "met": Status.CAUTION,
    "not_met": Status.UNCHANGED,
    "unavailable": Status.MISSING,
}
_CONDITION_LABEL: dict[str, str] = {
    "met": "MET",
    "not_met": "NOT_MET",
    "unavailable": "UNAVAILABLE",
}

# R4 の根拠（basis）の日本語（設計 R4「出力: …根拠（例「直近スイング安値＋ATR の余地」）」）
_STOP_BASIS_LABEL: dict[str, str] = {
    "swing_low_atr": "直近スイング安値＋ATR の余地",
    "support": "重要支持線の少し下",
    "sma50": "50日線の少し下",
    "sma20": "20日線の少し下",
    "previous": "前回の候補を維持（下げない）",
}

# 状態名（`RotationState` の値）ごとの「次に確認すること」（設計 3-2章・R4・3-3章）。
# 命令形にしない（依頼の指定どおり）
_NEXT_CHECKS: dict[str, tuple[str, ...]] = {
    RotationState.EXIT_CONDITION_MET.value: (
        "Trend が BROKEN でなくなるか（50日線を回復して定着するか）",
        "運用方針の注記: 利益保護中に明確な売却条件が成立したら一括売却を基本候補にする"
        "（アプリは売却量を決めない）",
    ),
    RotationState.PROTECTION_STRENGTHENED.value: (
        "逆指値候補の価格",
        "決算日までの営業日数",
    ),
    RotationState.HOLD_CONDITION_KEPT.value: (
        "次の価格 run 後の判定で状態が変わっていないか",
    ),
    RotationState.UNDETERMINED.value: (
        "未評価の入力を埋める（決算日の入力・価格の取得）",
    ),
}

# 前回からの変化で比べる列（ラベル・前回値・今回値の取り方は _changes が持つ）
_CHANGE_LABELS = (
    "状態名",
    "利益保護",
    "Trend Stage",
    "Trend 健全度",
    "Event Risk",
    "逆指値候補の価格",
)


@dataclass(frozen=True)
class MaterialRowView:
    """Trend Stage の下降側材料1件（D1〜D8。設計 9-2章）。"""

    label: str
    badge: StatusBadge


@dataclass(frozen=True)
class ComparisonRowView:
    """前回からの変化の1行（「前回 X → 今回 Y」）。"""

    label: str
    previous_text: str
    current_text: str


@dataclass(frozen=True)
class PreEarningsItemView:
    """決算前の評価項目の1行（設計 R5）。自動で出せない項目は「? 未評価」。"""

    label: str
    value_text: str


@dataclass(frozen=True)
class EvidenceView:
    """根拠（R1〜R5）。設計 6章「根拠」。"""

    gain_text: str
    protection_stage_text: str
    protection_stage_max_text: str
    trend_stage_text: str
    trend_health_badge: StatusBadge
    materials: tuple[MaterialRowView, ...]
    start_date_text: str
    weeks_since_start_text: str
    gain_from_start_text: str
    overheat_text: str
    stop_price_text: str
    stop_basis_text: str
    stop_pct_from_close_text: str
    stop_pct_vs_cost_text: str
    earnings_date_text: str
    earnings_days_text: str
    event_risk_badge: StatusBadge


@dataclass(frozen=True)
class EarningsFormView:
    """決算日の入力フォーム（設計 9-6章）。判定履歴の有無に関わらず出す。

    `latest_text` は保存済みの決算日（`earnings_dates` の最新行）があるときだけ。
    `settled_text` はその日付が判定履歴の評価日より前（＝決算が済んでいる）ときだけ。
    `error_text` は直前の POST が日付として読めなかったときだけ（保存はしていない）。
    """

    action: str
    latest_text: str | None
    settled_text: str | None
    error_text: str | None


@dataclass(frozen=True)
class DetailInfoView:
    """詳細（折りたたみ）。定義バージョン・trend_missing。"""

    definition_version: str
    trend_missing_text: str


@dataclass(frozen=True)
class RotationDetailView:
    """保有詳細 `/holdings/{ticker}` の Rotation 詳細（設計 6章）。

    `snapshot` が無ければ `unjudged_text` だけを出す（他の節は描かない）。
    `earnings_form` は判定履歴の有無に関わらず必ず持つ（9-6章）。
    `thesis_rows`・`thesis_empty_text`・`prompt_href`（4a Task 7）も判定の有無と
    無関係に必ず持つ（4欄は Rotation の判定と無関係）。
    """

    ticker: str
    name: str
    nav: tuple[NavItem, ...]
    earnings_form: EarningsFormView
    thesis_rows: tuple[tuple[str, str], ...] = ()
    thesis_empty_text: str | None = None
    prompt_href: str = ""
    unjudged_text: str | None = None
    evaluation_date_text: str | None = None
    state_badge: StatusBadge | None = None
    reason_text: str | None = None
    good_changes: tuple[str, ...] = ()
    cautions: tuple[str, ...] = ()
    pre_earnings_items: tuple[PreEarningsItemView, ...] = ()
    changes: tuple[ComparisonRowView, ...] = ()
    changes_none_text: str | None = None
    next_checks: tuple[str, ...] = ()
    evidence: EvidenceView | None = None
    detail: DetailInfoView | None = None
    charts: RotationChartsView | None = None
    financial_trends: FinancialTrendsView | None = None
    ai_opinions: AiOpinionsView | None = None
    held_badge: StatusBadge | None = None
    # 買った日・1株の買値・買値から（見出しと値）。値の作り方は一覧と同じ（entry_values）
    entry_rows: tuple[tuple[str, RowValueView], ...] = ()
    backfilled_text: str | None = None


def gain_ratio(snapshot: RotationSnapshot) -> Decimal | None:
    """含み益率（%換算済み）。買値が未入力・0以下なら `None`（設計 R1）。

    `src.ai.facts` からも共有で使う（二重定義しない）。
    """
    if snapshot.entry_price_micros is None or snapshot.entry_price_micros <= 0:
        return None
    close = Decimal(snapshot.close_micros) / MICROS_PER_DOLLAR
    cost = Decimal(snapshot.entry_price_micros) / MICROS_PER_DOLLAR
    return (close / cost - 1) * HUNDRED


def _money_text(micros: int | None) -> str | None:
    if micros is None:
        return None
    return fmt.money(Decimal(micros) / MICROS_PER_DOLLAR)


def _ratio_text(value: str | None) -> str:
    """evidence に入った比率の文字列（例 "0.123456"）を符号つき%へ。無ければ「?」。"""
    if value is None:
        return "?"
    return fmt.signed_percent(Decimal(value) * HUNDRED)


def _weeks_text(weeks: int | None) -> str:
    return f"{weeks}週" if weeks is not None else "?"


def _days_text(days: int | None) -> str:
    return f"{days}営業日" if days is not None else "?"


def _material_badge(condition: str | None) -> StatusBadge:
    key = condition if condition is not None else "unavailable"
    return StatusBadge(
        _CONDITION_STATUS.get(key, Status.MISSING),
        _CONDITION_LABEL.get(key, "UNAVAILABLE"),
    )


def _trend_health_badge(health: str | None) -> StatusBadge:
    if health is None:
        return StatusBadge(Status.MISSING, MISSING_LABEL)
    return StatusBadge(TREND_HEALTH_STATUS.get(health, Status.MISSING), health)


def _event_risk_badge(risk: str | None) -> StatusBadge:
    if risk is None:
        return StatusBadge(Status.MISSING, "決算日未入力")
    return StatusBadge(EVENT_RISK_STATUS.get(risk, Status.MISSING), risk)


def _good_changes(snapshot: RotationSnapshot, gain_ratio: Decimal | None) -> tuple[str, ...]:
    """良い変化（設計6章）。含み益がプラス・Trend が NORMAL・Event Risk が LOW。無ければ「該当なし」。"""
    items: list[str] = []
    if gain_ratio is not None and gain_ratio > 0:
        items.append(f"含み益がプラス（{fmt.signed_percent(gain_ratio)}）")
    if snapshot.trend_health == "NORMAL":
        items.append(f"Trend が NORMAL（{snapshot.trend_stage or '?'}）")
    if snapshot.event_risk == "LOW":
        items.append("Event Risk が LOW")
    return tuple(items) if items else ("該当なし",)


def _cautions(snapshot: RotationSnapshot, evidence: dict[str, object]) -> tuple[str, ...]:
    """注意点（設計6章・R4・R5）。常に逆指値の約定注意を末尾に添える。"""
    items: list[str] = []
    health = snapshot.trend_health
    if health in ("WARNING", "BROKEN"):
        items.append(f"Trend が {health}（{snapshot.trend_stage or '?'}）")
    risk = snapshot.event_risk
    if risk in ("HIGH", "EARNINGS_RISK"):
        days = evidence.get("earnings_days")
        detail = f"（決算まで{days}営業日）" if days is not None else ""
        items.append(f"Event Risk が {risk}{detail}")
    unevaluated = json.loads(snapshot.unevaluated) if snapshot.unevaluated else []
    if unevaluated:
        items.append(f"未評価の部品: {'・'.join(unevaluated)}")
    items.append(STOP_EXECUTION_CAUTION_TEXT)
    return tuple(items)


def _pre_earnings_items(
    gain_ratio: Decimal | None, valuation_score: int | None
) -> tuple[PreEarningsItemView, ...]:
    """決算前の評価項目（設計 R5）。自動で出せるのは含み益と Valuation（公開中の
    ROTATION スコア）だけ。無ければ「?」のまま（欠損を「問題なし」と読ませない）。
    """
    gain_text = fmt.signed_percent(gain_ratio) if gain_ratio is not None else "?"
    valuation_text = str(valuation_score) if valuation_score is not None else "?"
    return (
        PreEarningsItemView("含み益", gain_text),
        PreEarningsItemView("Valuation", valuation_text),
        PreEarningsItemView("Fundamental Momentum", _NOT_EVALUATED),
        PreEarningsItemView("決算のギャップ Risk", _NOT_EVALUATED),
        PreEarningsItemView("市場の期待", _NOT_EVALUATED),
        PreEarningsItemView("Guidance の期待", _NOT_EVALUATED),
        PreEarningsItemView("決算を跨ぐ Risk/Reward", _NOT_EVALUATED),
    )


def _changes(
    snapshot: RotationSnapshot, previous: RotationSnapshot | None
) -> tuple[tuple[ComparisonRowView, ...], str | None]:
    """前回からの変化（設計6章）。差が無ければ「変化なし」、前回が無ければ「前回の判定なし」。"""
    if previous is None:
        return (), "前回の判定なし"
    pairs: tuple[tuple[str, object, object], ...] = (
        (_CHANGE_LABELS[0], previous.state, snapshot.state),
        (_CHANGE_LABELS[1], previous.protection_stage_max, snapshot.protection_stage_max),
        (_CHANGE_LABELS[2], previous.trend_stage, snapshot.trend_stage),
        (_CHANGE_LABELS[3], previous.trend_health, snapshot.trend_health),
        (_CHANGE_LABELS[4], previous.event_risk, snapshot.event_risk),
        (
            _CHANGE_LABELS[5],
            _money_text(previous.stop_price_micros),
            _money_text(snapshot.stop_price_micros),
        ),
    )
    rows = tuple(
        ComparisonRowView(label, str(prev) if prev is not None else "?", str(curr) if curr is not None else "?")
        for label, prev, curr in pairs
        if prev != curr
    )
    if not rows:
        return (), "変化なし"
    return rows, None


def _earnings_form_view(
    ticker: str,
    earnings_input: date | None,
    evaluation_date: date | None,
    earnings_error: str | None,
) -> EarningsFormView:
    """決算日の入力フォーム（設計 9-6章）。`earnings_input` は保存済みの最新行
    （`latest_earnings_date`）で、これから入力する値ではない。
    """
    latest_text: str | None = None
    settled_text: str | None = None
    if earnings_input is not None:
        latest_text = f"入力済み: {fmt.ymd(earnings_input)}（次回の rotation 実行で判定に反映）"
        if evaluation_date is not None and earnings_input < evaluation_date:
            settled_text = "決算済み（次回決算日として使わない）"
    return EarningsFormView(
        action=f"/holdings/{ticker}/earnings",
        latest_text=latest_text,
        settled_text=settled_text,
        error_text=earnings_error,
    )


def build_rotation_detail(
    instrument: StoredInstrument,
    snapshot: RotationSnapshot | None,
    previous: RotationSnapshot | None,
    *,
    earnings_input: date | None = None,
    earnings_error: str | None = None,
    valuation_score: int | None = None,
    charts: RotationChartsView | None = None,
    financial_trends: FinancialTrendsView | None = None,
    ai_opinions: AiOpinionsView | None = None,
    held_since: date | None = None,
) -> RotationDetailView:
    """保有詳細 `/holdings/{ticker}` の Rotation 詳細を組み立てる（設計6章・9-6章）。

    `snapshot` が `None`（判定履歴が無い）ときも「未判定（rotation 未実行）」に加えて
    決算日フォームは出す（9-6章「判定履歴が無くてもフォームは出す」）。
    `earnings_input` は保存済みの最新の決算日（`latest_earnings_date`）、
    `earnings_error` は直前の POST が日付として読めなかったときのエラー文、
    `valuation_score` は公開中の ROTATION スコアの Valuation（0〜100。無ければ `None`）。
    `charts` は価格チャート・スコア推移（計画 Task 5）。`snapshot` が無いときは渡さない。
    `financial_trends` は根拠節に出す業績の推移（3d-3 Task 5）。`snapshot` が無い
    （未判定）ときは根拠節ごと出ないので渡さない（K7）。
    `held_since` は判定を保留している最初の取引日（P3 Task 2。無ければ `None`）。
    """
    nav = build_nav("/holdings")
    earnings_form = _earnings_form_view(
        instrument.ticker,
        earnings_input,
        snapshot.evaluation_date if snapshot is not None else None,
        earnings_error,
    )
    rows = thesis_rows(instrument)
    thesis_empty_text = None if rows else THESIS_EMPTY_TEXT
    prompt_href = f"/holdings/{instrument.ticker}/prompt"
    if snapshot is None:
        return RotationDetailView(
            ticker=instrument.ticker,
            name=instrument.name,
            nav=nav,
            earnings_form=earnings_form,
            thesis_rows=rows,
            thesis_empty_text=thesis_empty_text,
            prompt_href=prompt_href,
            unjudged_text=UNJUDGED_TEXT,
            ai_opinions=ai_opinions,
            held_badge=held_badge(held_since),
            entry_rows=detail_entry_rows(to_holding(instrument)),
        )

    evidence_raw = json.loads(snapshot.evidence)
    evidence: dict[str, object] = evidence_raw if isinstance(evidence_raw, dict) else {}
    stop_evidence_raw = evidence.get("stop")
    stop_evidence: dict[str, object] = (
        stop_evidence_raw if isinstance(stop_evidence_raw, dict) else {}
    )
    materials_raw = evidence.get("materials")
    materials_evidence: dict[str, object] = materials_raw if isinstance(materials_raw, dict) else {}

    ratio = gain_ratio(snapshot)
    changes, changes_none_text = _changes(snapshot, previous)

    materials = tuple(
        MaterialRowView(
            _MATERIAL_LABELS[code],
            _material_badge(materials_evidence.get(code)),  # type: ignore[arg-type]
        )
        for code in _MATERIAL_ORDER
    )

    start_date = evidence.get("start_date")
    trend_missing = evidence.get("trend_missing")
    trend_missing_list = trend_missing if isinstance(trend_missing, list) else []

    evidence_view = EvidenceView(
        gain_text=(
            fmt.signed_percent(ratio) if ratio is not None else "? 買値未入力"
        ),
        protection_stage_text=snapshot.protection_stage or "?",
        protection_stage_max_text=snapshot.protection_stage_max or "?",
        trend_stage_text=snapshot.trend_stage or "?",
        trend_health_badge=_trend_health_badge(snapshot.trend_health),
        materials=materials,
        start_date_text=str(start_date) if start_date else "?",
        weeks_since_start_text=_weeks_text(evidence.get("weeks_since_start")),  # type: ignore[arg-type]
        gain_from_start_text=_ratio_text(evidence.get("gain_from_start")),  # type: ignore[arg-type]
        overheat_text=_ratio_text(evidence.get("overheat")),  # type: ignore[arg-type]
        stop_price_text=_money_text(snapshot.stop_price_micros) or MISSING_LABEL,
        stop_basis_text=(
            _STOP_BASIS_LABEL.get(snapshot.stop_basis, "?") if snapshot.stop_basis else "?"
        ),
        stop_pct_from_close_text=_ratio_text(stop_evidence.get("pct_from_close")),  # type: ignore[arg-type]
        stop_pct_vs_cost_text=_ratio_text(stop_evidence.get("pct_vs_cost")),  # type: ignore[arg-type]
        earnings_date_text=(
            fmt.ymd(snapshot.earnings_date) if snapshot.earnings_date else "未入力"
        ),
        earnings_days_text=_days_text(evidence.get("earnings_days")),  # type: ignore[arg-type]
        event_risk_badge=_event_risk_badge(snapshot.event_risk),
    )

    detail_view = DetailInfoView(
        definition_version=snapshot.definition_version,
        trend_missing_text="・".join(trend_missing_list) if trend_missing_list else "無し",
    )

    return RotationDetailView(
        ticker=instrument.ticker,
        name=instrument.name,
        nav=nav,
        earnings_form=earnings_form,
        thesis_rows=rows,
        thesis_empty_text=thesis_empty_text,
        prompt_href=prompt_href,
        evaluation_date_text=fmt.ymd(snapshot.evaluation_date),
        state_badge=state_badge(snapshot.state),
        reason_text=state_detail_text(snapshot),
        good_changes=_good_changes(snapshot, ratio),
        cautions=_cautions(snapshot, evidence),
        pre_earnings_items=_pre_earnings_items(ratio, valuation_score),
        changes=changes,
        changes_none_text=changes_none_text,
        next_checks=_NEXT_CHECKS.get(snapshot.state, ()),
        evidence=evidence_view,
        detail=detail_view,
        charts=charts,
        financial_trends=financial_trends,
        ai_opinions=ai_opinions,
        held_badge=held_badge(held_since),
        entry_rows=detail_entry_rows(
            replace(
                to_holding(instrument),
                price=Decimal(snapshot.close_micros) / MICROS_PER_DOLLAR,
            )
        ),
        backfilled_text=BACKFILLED_TEXT if snapshot.backfilled else None,
    )
