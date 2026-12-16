"""事実の収集（DB → `PromptFacts`。設計 4a Task 5）。

Python が既に確定させた値だけを集める（**計算し直さない**）。Rotation・業績推移の
文面は既存の表示モデル（`build_rotation_detail` / `build_financial_trends`）を
そのまま使い、ラベル表を `src/ai/` へ二重管理しない（監督裁定 K1）。

節の順序: スコア → 株価とテクニカル → 含み損益（乗換だけ）→ Rotation の判定
（乗換だけ）→ 財務（FY）→ 配当（CORE だけ）。
"""

from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction

from sqlalchemy.orm import Session

from src.ai.compare import EVALUATION_LABEL
from src.ai.prompt import DATA_MISSING, FactLine, FactSection, PromptFacts
from src.ai.services import AI_SERVICES
from src.domain.types import Classification, SatelliteStrategy, SecurityKind
from src.market.financial_trends import load_financial_trends
from src.market.price_metric_inputs import (
    PRICE_METRICS,
    PriceMetricSnapshot,
    load_price_metrics,
)
from src.scoring.strategy_spec import ScoreKind, ScoreStatus
from src.scoring.values import Available
from src.storage.analysis_repo import answers_for, latest_answered_prompt
from src.storage.dividends_repo import list_receipts
from src.storage.instruments_repo import StoredInstrument
from src.storage.models import RotationSnapshot
from src.storage.rotation_snapshots_repo import latest_snapshot, previous_snapshot
from src.storage.screening_scores_repo import (
    PublishedScores,
    StoredScore,
    read_published,
)
from src.storage.securities_repo import cik_for_symbol
from src.view import format as fmt
from src.view.financial_trends import build_financial_trends
from src.view.holding_general import KIND_TEXT, classification_text
from src.view.rotation_detail import build_rotation_detail, gain_ratio

# 軸ラベルの正本は screening 画面（二重管理しない。K1 と同じ考え方を軸名にも適用）。
# 保存側の軸キー "soundness" だけ画面側の属性名 "financial_health" と綴りが違う
# （screening_scores_repo._sorted_stored のコメントと同じ対応）
from src.view.screening import AXIS_LABEL

_AXIS_SCREENING_ATTR = {"soundness": "financial_health"}

# 株価由来8指標のラベルと単位区分（依頼の指定表）。
# kind: "percent"（signed_percent）／"point"（小数1桁＋ポイント）／
# "number"（小数1桁のみ）／"times"（小数1桁＋倍）
_PRICE_METRIC_META: dict[str, tuple[str, str]] = {
    "trend": ("トレンド（株価・SMA50・SMA200 の乖離の平均）", "percent"),
    "relative_strength": ("相対強度（S&P 500 対比）", "point"),
    "rsi": ("RSI(14)（過熱補正後）", "number"),
    "macd": ("MACD ヒストグラム ÷ 終値", "percent"),
    "volume": ("出来高の増減 × トレンドの向き", "percent"),
    "earnings_yield": ("益回り", "percent"),
    "fcf_yield": ("FCF 利回り", "percent"),
    "pbr": ("PBR", "times"),
}

_DIVIDEND_YEARS = 5

# B7: 回答が貼られているのに評価が切り出せなかったときの表示（未貼付とは別扱い）
_UNREADABLE = "読み取れなかった"

# StoredAnswer.evaluation（AnalysisEvaluation.value の文字列）→ 表示語。
# 表は src/ai/compare.py の EVALUATION_LABEL が正本（二重管理しない）
_EVALUATION_TEXT: dict[str, str] = {
    evaluation.value: label for evaluation, label in EVALUATION_LABEL.items()
}

# スコアの状態コードの表示名（画面側に表が無いのでここに置く。4値は strategy_spec.ScoreStatus）。
# 内部コード（scored 等）をそのまま AI へ渡さない
_SCORE_STATUS_TEXT = {
    ScoreStatus.SCORED.value: "算出済み",
    ScoreStatus.DATA_INSUFFICIENT.value: DATA_MISSING,
    ScoreStatus.NOT_ACQUIRED.value: "未取得",
    ScoreStatus.MODEL_OUT_OF_SCOPE.value: "対象外（スコアの適用範囲外）",
}


def _axis_label(key: str) -> str:
    attr = _AXIS_SCREENING_ATTR.get(key, key)
    return AXIS_LABEL.get(attr, key)


def _score_kind(instrument: StoredInstrument) -> str:
    """K2: 区分でスコア種別を選ぶ。"""
    if instrument.classification is Classification.CORE:
        return ScoreKind.RADAR.value
    if instrument.strategy is SatelliteStrategy.ROTATION:
        return ScoreKind.ROTATION.value
    return ScoreKind.MULTIBAGGER.value


def _matching_score(published: PublishedScores | None, ticker: str) -> StoredScore | None:
    if published is None:
        return None
    return next((row for row in published.scores if row.symbol == ticker), None)


def _score_section(published: PublishedScores | None, row: StoredScore | None) -> FactSection:
    if published is None or row is None:
        return FactSection("スコア", ())
    as_of = fmt.ymd(published.finished_at.date()) if published.finished_at is not None else None
    lines = [
        FactLine("総合", str(row.final) if row.final is not None else DATA_MISSING, as_of),
        FactLine("状態", _SCORE_STATUS_TEXT.get(row.status, row.status), as_of),
    ]
    lines.extend(
        FactLine(_axis_label(axis), str(value) if value is not None else DATA_MISSING, as_of)
        for axis, value in row.axis_scores.items()
    )
    lines.append(FactLine("Risk 減点", str(row.risk_total), as_of))
    insufficient_text = (
        "・".join(_axis_label(axis) for axis in row.insufficient_axes)
        if row.insufficient_axes
        else "なし"
    )
    lines.append(FactLine("不足の軸", insufficient_text, as_of))
    return FactSection("スコア", tuple(lines))


def _decimal1_text(value: Decimal) -> str:
    """符号つき小数1桁（％なし）。マイナスは U+2212（`format.MINUS`）。"""
    amount = value.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
    sign = fmt.MINUS if amount < 0 else ""
    return f"{sign}{abs(amount)}"


def _format_price_metric(value: Fraction, kind: str) -> str:
    decimal = Decimal(value.numerator) / Decimal(value.denominator)
    if kind == "percent":
        return fmt.signed_percent(decimal)
    text = _decimal1_text(decimal)
    if kind == "point":
        return f"{text}ポイント"
    if kind == "times":
        return f"{text}倍"
    return text


def _price_section(snapshot: PriceMetricSnapshot, row: StoredScore | None) -> FactSection:
    """K3: security_id は `_score_section` と同じ行から。スコアが無ければ節ごと `データ不足`。"""
    if row is None:
        return FactSection("株価とテクニカル", ())
    as_of = fmt.ymd(snapshot.evaluation_date) if snapshot.evaluation_date is not None else None
    metrics = snapshot.metrics_for(row.security_id)
    lines = []
    for key in PRICE_METRICS:
        label, kind = _PRICE_METRIC_META[key]
        datum = metrics[key]
        value_text = _format_price_metric(datum.value, kind) if isinstance(datum, Available) else DATA_MISSING
        lines.append(FactLine(label, value_text, as_of))
    return FactSection("株価とテクニカル", tuple(lines))


def _gain_section(latest: RotationSnapshot | None) -> FactSection:
    """K4 訂正版: 乗換の保有だけ。平均取得単価が無ければ DATA_MISSING。"""
    ratio = gain_ratio(latest) if latest is not None else None
    value_text = fmt.signed_percent(ratio) if ratio is not None else DATA_MISSING
    as_of = fmt.ymd(latest.evaluation_date) if latest is not None else None
    return FactSection("含み損益", (FactLine("含み損益率", value_text, as_of),))


def _rotation_section(
    instrument: StoredInstrument,
    latest: RotationSnapshot | None,
    previous: RotationSnapshot | None,
) -> FactSection:
    detail = build_rotation_detail(instrument, latest, previous)
    if latest is None:
        return FactSection("Rotation の判定", (), note=detail.unjudged_text)
    as_of = detail.evaluation_date_text
    lines: list[FactLine] = []
    if detail.state_badge is not None:
        lines.append(FactLine("状態", detail.state_badge.text, as_of))
    if detail.reason_text is not None:
        lines.append(FactLine("理由", detail.reason_text, as_of))
    lines.extend(FactLine("良い変化", text, as_of) for text in detail.good_changes)
    lines.extend(FactLine("注意点", text, as_of) for text in detail.cautions)
    lines.extend(FactLine("次に確認すること", text, as_of) for text in detail.next_checks)
    return FactSection("Rotation の判定", tuple(lines))


def _financial_section(session: Session, instrument: StoredInstrument, now: datetime) -> FactSection:
    if instrument.kind is SecurityKind.ETF:
        return FactSection("財務（FY）", (), note="ETF のため財務の節はありません")
    cik = cik_for_symbol(session, instrument.ticker)
    if cik is None:
        return FactSection("財務（FY）", ())
    trends = load_financial_trends(session, cik=cik, as_of=now)
    view = build_financial_trends(trends, is_etf=False)
    lines = tuple(
        FactLine(f"{chart.title} {row.period_text}", row.value_text, None)
        for chart in view.charts
        for row in chart.rows
    )
    return FactSection("財務（FY）", lines)


def _dividend_section(session: Session, instrument: StoredInstrument, now: datetime) -> FactSection:
    """K5 訂正版: CORE だけ。暦年ごとの回数・受取合計の前年比 %。額は載せない。"""
    receipts = list_receipts(session)
    if receipts is None:
        return FactSection("配当（受取の推移）", ())
    by_year: dict[int, list[Decimal]] = {}
    for receipt in receipts:
        if receipt.ticker != instrument.ticker:
            continue
        by_year.setdefault(receipt.received_on.year, []).append(receipt.amount_jpy)
    if not by_year:
        return FactSection("配当（受取の推移）", ())

    current_year = now.year
    years = sorted(by_year, reverse=True)[:_DIVIDEND_YEARS]
    lines = []
    for year in years:
        amounts = by_year[year]
        count = len(amounts)
        if year == current_year:
            lines.append(FactLine(f"{year}年（途中）", f"回数: {count}回", None))
            continue
        prev_amounts = by_year.get(year - 1)
        if not prev_amounts:
            ratio_text = "－"
        else:
            total = sum(amounts)
            prev_total = sum(prev_amounts)
            ratio_text = (
                "－" if prev_total == 0 else fmt.signed_percent((total / prev_total - 1) * 100)
            )
        lines.append(FactLine(f"{year}年", f"回数: {count}回 / 前年比: {ratio_text}", None))
    return FactSection("配当（受取の推移）", tuple(lines))


def _evaluation_text(evaluation: str | None) -> str:
    if evaluation is None:
        return _UNREADABLE
    return _EVALUATION_TEXT.get(evaluation, _UNREADABLE)


def _previous_text(session: Session, instrument: StoredInstrument) -> str:
    """B7: 回答が1件以上ある直近プロンプトの見立てを本文にする（30秒要約・根拠は載せない）。"""
    prompt = latest_answered_prompt(session, instrument_id=instrument.id, kind="regular")
    if prompt is None:
        return "前回の記録はありません"

    answer_by_service = {
        answer.ai_service: answer for answer in answers_for(session, prompt.id)
    }

    summary_parts = [
        f"{service.label} {_evaluation_text(answer_by_service[service.key].evaluation)}"
        if service.key in answer_by_service
        else f"{service.label} 未貼付"
        for service in AI_SERVICES
    ]
    lines = [
        f"前回（基準日 {fmt.ymd(prompt.basis_date)}）の見立て: " + " ／ ".join(summary_parts)
    ]

    for service in AI_SERVICES:
        answer = answer_by_service.get(service.key)
        if answer is None:
            continue
        lines.append(f"### {service.label} が挙げた「判断を変える条件」")
        lines.append(answer.conditions if answer.conditions else f"- {_UNREADABLE}")

    return "\n".join(lines)


def collect_prompt_facts(
    session: Session, instrument: StoredInstrument, *, now: datetime
) -> PromptFacts:
    """プロンプト本文に渡す事実一式を集める（純粋に読み出すだけ。例外は握らない）。"""
    is_core = instrument.classification is Classification.CORE
    is_rotation = (
        instrument.classification is Classification.SATELLITE
        and instrument.strategy is SatelliteStrategy.ROTATION
    )

    published = read_published(session, score_kind=_score_kind(instrument))
    score_row = _matching_score(published, instrument.ticker)

    # 1銘柄分だけ計算する（全選定行だと毎回約15秒かかっていた。C1 Task 0）。
    # スコア行が無ければ節ごと「データ不足」なので、価格 run の日付だけ要る
    # （None を渡すと全行の計算に戻るので、存在しない id の -1 を渡して0行にする）
    price_snapshot = load_price_metrics(
        session, security_id=score_row.security_id if score_row is not None else -1
    )
    sections = [
        _score_section(published, score_row),
        _price_section(price_snapshot, score_row),
    ]

    if is_rotation:
        latest = latest_snapshot(session, instrument.id)
        previous = (
            previous_snapshot(session, instrument.id, before=latest.evaluation_date)
            if latest is not None
            else None
        )
        sections.append(_gain_section(latest))
        sections.append(_rotation_section(instrument, latest, previous))

    sections.append(_financial_section(session, instrument, now))

    if is_core:
        sections.append(_dividend_section(session, instrument, now))

    basis_date = (
        fmt.ymd(price_snapshot.evaluation_date)
        if price_snapshot.evaluation_date is not None
        else fmt.ymd(now.date())
    )

    return PromptFacts(
        ticker=instrument.ticker,
        name=instrument.name,
        basis_date=basis_date,
        classification_text=classification_text(instrument),
        kind_text=KIND_TEXT[instrument.kind],
        thesis=instrument.thesis,
        hold_conditions=instrument.hold_conditions,
        review_conditions=instrument.review_conditions,
        exit_reasons=instrument.exit_reasons,
        sections=tuple(sections),
        previous_text=_previous_text(session, instrument),
    )
