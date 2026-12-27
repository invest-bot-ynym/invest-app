"""検証記録のダミーシナリオ5種。値はすべて架空（SAMPLE_DATA.md と一致させる）。"""

from datetime import date, datetime

from src.domain.history import AnalysisRecord, AnswerDigest, HistorySnapshot

HISTORY_DEFAULT_SCENARIO = "normal"

_UPDATED_AT = datetime(2026, 7, 28, 9, 0)
_RAW = "架空の原文です。"


def _normal_records() -> tuple[AnalysisRecord, ...]:
    return (
        AnalysisRecord(
            ticker="SMPS",
            name="サンプル半導体",
            analyzed_on=date(2026, 7, 28),
            kind="holding",
            basis_date=date(2026, 7, 28),
            answers=(
                AnswerDigest("Claude", "売上は伸びたが、株価は高値から離れている。", _RAW),
                AnswerDigest("ChatGPT", "伸びは続いている。上がりすぎではない。", _RAW),
                AnswerDigest("Gemini", "株式数が増えており、1 株の取り分が薄まった。", _RAW),
            ),
            headline="! 読みが割れた論点: 1／5（株価の強さ）",
            changes=("! 読みが変わった論点: 売上と粗利益の伸び（Claude どちらとも言えない→良い）",),
        ),
        AnalysisRecord(
            ticker="SMPA",
            name="サンプル製薬",
            analyzed_on=date(2026, 7, 27),
            kind="holding",
            basis_date=date(2026, 7, 27),
            answers=(
                AnswerDigest("Claude", "配当は現金で賄えている。負債は増えていない。", _RAW),
                AnswerDigest("Gemini", "配当性向は高めだが、FCF で払えている。", _RAW),
            ),
            headline="－ 割れた論点はありません（比べられた論点 4／4・2 社）",
            changes=("－ 前回と同じ",),
        ),
        AnalysisRecord(
            ticker="SMPA",
            name="サンプル製薬",
            analyzed_on=date(2026, 7, 15),
            kind="holding",
            basis_date=date(2026, 7, 15),
            answers=(AnswerDigest("Claude", "増配は続いているが、伸びは小さい。", _RAW),),
            headline="? 回答は 1 社だけです（Claude）",
            changes=("－ 初回",),
        ),
        AnalysisRecord(
            ticker="KO",
            name="コカ・コーラ",
            analyzed_on=date(2026, 7, 5),
            kind="regular",
            basis_date=date(2026, 7, 5),
            answers=(
                AnswerDigest("Claude", "配当の継続に変わりは無い。", _RAW, old_evaluation="▲ 良好"),
                AnswerDigest("ChatGPT", None, _RAW, old_evaluation="? 読み取れず"),
            ),
            is_old_form=True,
        ),
    )


def _missing_records() -> tuple[AnalysisRecord, ...]:
    """読み取れなかった回答がある行。"""
    return (
        AnalysisRecord(
            ticker="SMPS",
            name="サンプル半導体",
            analyzed_on=date(2026, 7, 28),
            kind="holding",
            basis_date=date(2026, 7, 28),
            answers=(
                AnswerDigest("Claude", None, _RAW),
                AnswerDigest("ChatGPT", None, _RAW),
            ),
            headline="? 比べられる論点がありません（1 社だけ・読み取れなかった）",
            changes=("? 比べられません",),
        ),
        AnalysisRecord(
            ticker="SMPA",
            name="サンプル製薬",
            analyzed_on=date(2026, 7, 27),
            kind="holding",
            basis_date=date(2026, 7, 27),
            answers=(AnswerDigest("Gemini", None, _RAW),),
            headline="? 回答は 1 社だけです（Gemini）",
            changes=("－ 初回",),
        ),
    )


_SCENARIOS: dict[str, HistorySnapshot] = {
    "normal": HistorySnapshot(records=_normal_records(), updated_at=_UPDATED_AT),
    "loading": HistorySnapshot(is_loading=True),
    "error": HistorySnapshot(
        updated_at=_UPDATED_AT, readable=False, error_unavailable_items=("検証記録",)
    ),
    "empty": HistorySnapshot(updated_at=_UPDATED_AT),
    "missing": HistorySnapshot(records=_missing_records(), updated_at=_UPDATED_AT),
}


HISTORY_SCENARIO_NAMES: tuple[str, ...] = tuple(_SCENARIOS)


def get_history_scenario(name: str) -> HistorySnapshot:
    """未知の name は KeyError（ルートが 404 に変換する）。"""
    return _SCENARIOS[name]
