"""検証記録のダミーシナリオ5種。値はすべて架空（SAMPLE_DATA.md と一致させる）。"""

from datetime import date, datetime

from src.domain.history import (
    AnalysisEvaluation,
    AnalysisKind,
    AnalysisRecord,
    AnswerDigest,
    ChangeKind,
    HistorySnapshot,
)

HISTORY_DEFAULT_SCENARIO = "normal"

_UPDATED_AT = datetime(2026, 7, 28, 9, 0)


def _normal_records() -> tuple[AnalysisRecord, ...]:
    return (
        AnalysisRecord(
            ticker="SMPA",
            name="サンプル製薬",
            analyzed_on=date(2026, 7, 28),
            kind=AnalysisKind.EARNINGS,
            basis_date=date(2026, 7, 28),
            answers=(
                AnswerDigest(
                    ai_label="Claude",
                    evaluation=AnalysisEvaluation.GOOD,
                    summary=(
                        "増収は小幅だがコスト削減で利益率が改善した。"
                        "配当性向は88%から82%へ下がった。継続条件は維持されている。"
                    ),
                ),
                AnswerDigest(
                    ai_label="ChatGPT",
                    evaluation=AnalysisEvaluation.GOOD,
                    summary="配当性向の低下で注意点が解消に向かっている。",
                ),
                AnswerDigest(
                    ai_label="Gemini",
                    evaluation=AnalysisEvaluation.STEADY,
                    summary="利益率の改善は確認できるが、増収率の鈍さは引き続き注視したい。",
                ),
            ),
            change_kind=ChangeKind.IMPROVED,
            change_text="▲ 変わった社: Claude（注意→良好）、ChatGPT（注意→良好）",
        ),
        AnalysisRecord(
            ticker="SMPE",
            name="サンプル全米株式ETF",
            analyzed_on=date(2026, 7, 27),
            kind=AnalysisKind.REGULAR,
            basis_date=date(2026, 7, 27),
            answers=(
                AnswerDigest(
                    ai_label="Claude",
                    evaluation=AnalysisEvaluation.STEADY,
                    summary="市場全体に連動する性格に変化はない。経費率の変更もない。",
                ),
                AnswerDigest(
                    ai_label="ChatGPT",
                    evaluation=AnalysisEvaluation.STEADY,
                    summary="分配金利回りは前回とほぼ同じ。積立を継続する。",
                ),
                AnswerDigest(
                    ai_label="Gemini",
                    evaluation=AnalysisEvaluation.STEADY,
                    summary="構成銘柄の分布にも大きな変化は見られない。",
                ),
            ),
            change_kind=ChangeKind.SAME,
            change_text="－ 前回と同じ",
        ),
        AnalysisRecord(
            ticker="SMPS",
            name="サンプル半導体",
            analyzed_on=date(2026, 7, 25),
            kind=AnalysisKind.THESIS_CHECK,
            basis_date=date(2026, 7, 25),
            answers=(
                AnswerDigest(
                    ai_label="Claude",
                    evaluation=AnalysisEvaluation.CAUTION,
                    summary=(
                        "「産業向け需要の回復」という仮説は崩れていないが、"
                        "回復時期が後ろへずれた。見直し条件には達していない。"
                    ),
                ),
                AnswerDigest(
                    ai_label="Gemini",
                    evaluation=AnalysisEvaluation.CAUTION,
                    summary="在庫調整の長期化を示す指標が増えている。",
                ),
            ),
            change_kind=ChangeKind.WORSENED,
            change_text="▼ 変わった社: Claude（維持→注意）、Gemini（維持→注意）",
        ),
        AnalysisRecord(
            ticker="KO",
            name="コカ・コーラ",
            analyzed_on=date(2026, 7, 22),
            kind=AnalysisKind.DIVIDEND_SAFETY,
            basis_date=date(2026, 7, 22),
            answers=(
                AnswerDigest(
                    ai_label="Claude",
                    evaluation=AnalysisEvaluation.GOOD,
                    summary="配当はフリーキャッシュフローの範囲に収まっている。",
                ),
                AnswerDigest(
                    ai_label="ChatGPT",
                    evaluation=AnalysisEvaluation.CAUTION,
                    summary="新興国通貨の変動が増配ペースの重荷になっている。",
                ),
                AnswerDigest(
                    ai_label="Gemini",
                    evaluation=AnalysisEvaluation.STEADY,
                    summary="増配の余力は前回とほぼ同水準で推移している。",
                ),
            ),
            change_kind=ChangeKind.MIXED,
            change_text="! 社によって逆向き: Claude（維持→良好）、ChatGPT（良好→注意）",
        ),
        AnalysisRecord(
            ticker="MSFT",
            name="マイクロソフト",
            analyzed_on=date(2026, 7, 20),
            kind=AnalysisKind.COUNTER_VIEW,
            basis_date=date(2026, 7, 20),
            answers=(
                AnswerDigest(
                    ai_label="ChatGPT",
                    evaluation=AnalysisEvaluation.STEADY,
                    summary="割高さへの反論は前回と同じ内容だった。",
                ),
            ),
            change_kind=ChangeKind.NO_DATA,
            change_text="? データ不足",
        ),
        AnalysisRecord(
            ticker="SMPA",
            name="サンプル製薬",
            analyzed_on=date(2026, 7, 15),
            kind=AnalysisKind.EARNINGS_COMPARE,
            basis_date=date(2026, 7, 15),
            answers=(
                AnswerDigest(
                    ai_label="Claude",
                    evaluation=None,
                    summary=None,
                ),
                AnswerDigest(
                    ai_label="Gemini",
                    evaluation=AnalysisEvaluation.CAUTION,
                    summary="前回決算と比べて主力薬の売上成長が鈍い。ガイダンスは据え置き。",
                ),
            ),
            change_kind=ChangeKind.WORSENED,
            change_text="▼ 変わった社: Gemini（良好→注意）",
        ),
        AnalysisRecord(
            ticker="SMPS",
            name="サンプル半導体",
            analyzed_on=date(2026, 7, 10),
            kind=AnalysisKind.STOCK_COMPARE,
            basis_date=date(2026, 7, 10),
            answers=(
                AnswerDigest(
                    ai_label="Claude",
                    evaluation=AnalysisEvaluation.STEADY,
                    summary="同業のADIと比較すると、利回りはSMPSが上、成長期待はADIが上。",
                ),
                AnswerDigest(
                    ai_label="ChatGPT",
                    evaluation=AnalysisEvaluation.STEADY,
                    summary="ポートフォリオでの役割の違いを確認した。",
                ),
            ),
            change_kind=ChangeKind.SAME,
            change_text="－ 前回と同じ",
        ),
        AnalysisRecord(
            ticker="SMPA",
            name="サンプル製薬",
            analyzed_on=date(2026, 7, 5),
            kind=AnalysisKind.REGULAR,
            basis_date=date(2026, 7, 5),
            answers=(
                AnswerDigest(
                    ai_label="Claude",
                    evaluation=AnalysisEvaluation.GOOD,
                    summary="高い利回りと特許切れリスクのバランスを初回評価した。",
                ),
            ),
            change_kind=ChangeKind.FIRST,
            change_text="－ 初回",
        ),
    )


def _normal() -> HistorySnapshot:
    return HistorySnapshot(records=_normal_records(), updated_at=_UPDATED_AT)


def _loading() -> HistorySnapshot:
    return HistorySnapshot(is_loading=True)


def _error() -> HistorySnapshot:
    return HistorySnapshot(
        readable=False,
        updated_at=_UPDATED_AT,
        error_unavailable_items=("検証記録",),
    )


def _empty() -> HistorySnapshot:
    return HistorySnapshot(records=(), updated_at=_UPDATED_AT)


def _missing() -> HistorySnapshot:
    # 欠損の3経路（読み取れなかった評価・比較不能・初回）を3件で見せる
    records = (
        AnalysisRecord(
            ticker="SMPA",
            name="サンプル製薬",
            analyzed_on=date(2026, 7, 28),
            kind=AnalysisKind.EARNINGS,
            basis_date=date(2026, 7, 28),
            answers=(
                AnswerDigest(
                    ai_label="Claude",
                    evaluation=None,
                    summary=None,
                ),
            ),
            change_kind=ChangeKind.NO_DATA,
            change_text="? データ不足",
        ),
        AnalysisRecord(
            ticker="SMPE",
            name="サンプル全米株式ETF",
            analyzed_on=date(2026, 7, 27),
            kind=AnalysisKind.REGULAR,
            basis_date=date(2026, 7, 27),
            answers=(
                AnswerDigest(
                    ai_label="Gemini",
                    evaluation=AnalysisEvaluation.STEADY,
                    summary="前回の分析記録が読めず、変化の比較ができなかった。",
                ),
            ),
            change_kind=ChangeKind.NO_DATA,
            change_text="? データ不足",
        ),
        AnalysisRecord(
            ticker="SMPS",
            name="サンプル半導体",
            analyzed_on=date(2026, 7, 20),
            kind=AnalysisKind.REGULAR,
            basis_date=date(2026, 7, 20),
            answers=(
                AnswerDigest(
                    ai_label="Claude",
                    evaluation=None,
                    summary=None,
                ),
            ),
            change_kind=ChangeKind.FIRST,
            change_text="－ 初回",
        ),
    )
    return HistorySnapshot(records=records, updated_at=_UPDATED_AT)


_SCENARIOS = {
    "normal": _normal,
    "loading": _loading,
    "error": _error,
    "empty": _empty,
    "missing": _missing,
}

HISTORY_SCENARIO_NAMES: tuple[str, ...] = tuple(_SCENARIOS)


def get_history_scenario(name: str) -> HistorySnapshot:
    """未知の name は KeyError（ルートが 404 に変換する）。"""
    return _SCENARIOS[name]()
