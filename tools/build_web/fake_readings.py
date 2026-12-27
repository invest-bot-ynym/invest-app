"""架空の本文と 3 社の回答の行を作る（`fake_data.build_fake_personal` が使う）。

本文の組み立て・回答の切り出し・照合は、本番と同じ部品（`src/ai/`）を通す。事実の値も回答の文もすべて架空。
`src` を読めるようにしてから（`fake_data._ensure_repo_on_path` の後で）import する。
"""

from collections.abc import Mapping
from dataclasses import asdict, dataclass
from datetime import date, datetime
from typing import Any

from src.ai.intake import read_answer
from src.ai.points import POINTS_VERSION, points_to_json
from src.ai.policy import POLICY_VERSION
from src.ai.prompt import (
    BuiltPrompt,
    Fact,
    HoldingFacts,
    build_holding_prompt,
    facts_to_json,
)
from src.analysis.segments import Segment
from src.storage.analysis_repo import KIND_HOLDING, StoredPrompt, prompt_key

_AT = datetime(2026, 12, 1, 9, 0)


@dataclass(frozen=True)
class _Answer:
    """1 社の回答。`rows` は論点の鍵 → （向き, 理由）。無い論点の行は書かない（読み取れない例になる）。"""

    service: str
    gist: str
    rows: Mapping[str, tuple[str, str]]
    counter: str
    unknown: str
    next_fact: str


@dataclass(frozen=True)
class _Asked:
    prompt_id: int
    instrument_id: int
    source: HoldingFacts
    answers: tuple[_Answer, ...]


def _smps(basis: date, *, above_average: str) -> HoldingFacts:
    day = f"{basis:%Y/%m/%d}"
    return HoldingFacts(
        ticker="SMPS",
        name="Sample Semiconductor Inc.",
        basis_date=basis,
        segment=Segment.ROTATION,
        conditions=frozenset(),
        facts=(
            Fact("distance_from_high", "高値からの距離（終値 ÷ 直近 252 取引日の終値の高値 − 1）", "-4.2%", day),
            Fact("excess_return", "指数に対する上昇率（S&P 500 との差）", "+11.5%", day),
            Fact("above_average", "50 日平均との差（終値 ÷ 50 日移動平均 − 1）", above_average, day),
            Fact("month_return", "直近 21 取引日の上昇率", "+3.1%", day),
            Fact("revenue_growth", "売上の伸び（直近 4 四半期の合計 ÷ その前の 4 四半期の合計 − 1）", "+14.0%", "2026/09/30"),
            Fact("gross_profit_growth", "粗利益の伸び（同じ比べ方）", "+9.0%", "2026/09/30"),
            Fact("share_change", "株式数の変化（加重平均。前の年の同じ期と比べる）", "+0.8%", "2026/09/30"),
        ),
        basis_period_end=date(2026, 9, 30),
    )  # fmt: skip


def _smpa(basis: date) -> HoldingFacts:
    return HoldingFacts(
        ticker="SMPA",
        name="Sample Pharma Inc.",
        basis_date=basis,
        segment=Segment.CORE,
        conditions=frozenset(),
        facts=(
            Fact("payout_ratio", "配当性向（配当の支払い ÷ 純利益）", "68.0%", "2026/09/30"),
            Fact("fcf_coverage", "フリーキャッシュフローで配当を何回払えるか", "1.3 回", "2026/09/30"),
            Fact("dividend_streak", "配当を増やし続けた年数", "12 年", "2025/12/31"),
            Fact("dps_ttm", "1 株あたりの配当（直近 4 四半期の合計）", "1.72 ドル", "2026/09/30"),
            Fact("debt", "有利子負債", "前の年より +6.0%", "2026/09/30"),
            Fact("operating_cf", "営業キャッシュフロー", "前の年より -3.0%", "2026/09/30"),
        ),
        basis_period_end=date(2026, 9, 30),
    )  # fmt: skip


_ASKED = (
    _Asked(
        1, 3, _smps(date(2026, 10, 20), above_average="+9.8%"),
        (
            _Answer(
                "claude",
                "売上と粗利益は伸びている。株価は 50 日平均から離れており、上がりすぎの面がある（架空）。",
                {
                    "momentum": ("良い", "高値に近く、指数より上がっている"),
                    "overheat": ("悪い", "50 日平均との差が +9.8% ある"),
                    "growth": ("良い", "売上が +14.0% 伸びている"),
                    "dilution": ("良い", "株式数の変化は +0.8% にとどまる"),
                },
                "売上の伸びより粗利益の伸びが低い", "在庫の増え方は資料に無い", "次の四半期の粗利益の伸び",
            ),
        ),
    ),
    _Asked(
        2, 3, _smps(date(2026, 11, 20), above_average="+5.0%"),
        (
            _Answer(
                "claude",
                "売上と粗利益は伸び、株価の強さも続いている（架空）。",
                {
                    "momentum": ("良い", "高値からの距離が -4.2% と小さい"),
                    "overheat": ("良い", "50 日平均との差が +5.0% に縮んだ"),
                    "growth": ("良い", "売上が +14.0% 伸びている"),
                    "dilution": ("良い", "株式数の変化は +0.8% にとどまる"),
                },
                "売上の伸びより粗利益の伸びが低い", "在庫の増え方は資料に無い", "次の四半期の粗利益の伸び",
            ),
            _Answer(
                "chatgpt",
                "業績は伸びているが、株価が先に上がっている（架空）。",
                {
                    "momentum": ("良い", "指数より +11.5% 高い"),
                    "overheat": ("悪い", "平均からの離れが +5.0% 残っている"),
                    "growth": ("どちらとも言えない", "粗利益の伸びが売上の伸びに届いていない"),
                    "dilution": ("良い", "増え方が小さい"),
                },
                "半導体の需要の波が大きい", "受注の残りは資料に無い", "粗利益の伸びが売上の伸びを上回るか",
            ),
            _Answer(
                "gemini",
                "全体に良い状態が続いている（架空）。",
                {
                    "momentum": ("良い", "高値の近くにいる"),
                    "overheat": ("分からない", "平均との差だけでは決められない"),
                    "growth": ("良い", "業界の平均の 7.7% を上回る"),
                },
                "ありません", "競合との差は資料に無い", "次の決算の売上",
            ),
        ),
    ),
    _Asked(
        3, 1, _smpa(date(2026, 11, 21)),
        (
            _Answer(
                "claude",
                "配当は利益と現金で払えているが、負債が増えている（架空）。",
                {
                    "dividend_cover": ("良い", "配当性向が 68.0% で、現金で 1.3 回払える"),
                    "dividend_trend": ("良い", "12 年続けて増やしている"),
                    "balance": ("悪い", "負債が増え、営業キャッシュフローが減っている"),
                },
                "薬の特許の期限は資料に無い", "負債の返済の時期", "次の年度の営業キャッシュフロー",
            ),
        ),
    ),
)  # fmt: skip


def _stored(asked: _Asked, built: BuiltPrompt) -> StoredPrompt:
    source = asked.source
    return StoredPrompt(
        id=asked.prompt_id,
        instrument_id=asked.instrument_id,
        symbol=source.ticker,
        kind=KIND_HOLDING,
        basis_date=source.basis_date,
        prompt_text=built.text,
        prompt_sha256=prompt_key(built.text, 1, None),
        facts_json=facts_to_json(built.facts),
        created_at=_AT,
        policy_version=POLICY_VERSION,
        points_version=POINTS_VERSION,
        points_json=points_to_json(built.points),
        match_code=built.match_code,
        position_no=1,
        segment=source.segment.value,
        thesis_id=None,
        basis_period_end=source.basis_period_end,
        counter_symbol=None,
    )


def _raw_text(answer: _Answer, built: BuiltPrompt) -> str:
    rows = [
        f"{point.no} | {answer.rows[point.key][0]} | 根拠 {','.join(point.facts)} | {answer.rows[point.key][1]}"
        for point in built.points
        if point.key in answer.rows
    ]
    lines = (
        f"照合の印: {built.match_code}", "", "## 要点", answer.gist, "", "## 論点ごとの読み", *rows, "",
        "## 逆の見方", f"- {answer.counter}", "", "## 資料から言えないこと", f"- {answer.unknown}", "",
        "## 次に確かめる事実", f"- {answer.next_fact}",
    )  # fmt: skip
    return "\n".join(lines)


def _sql(values: Mapping[str, Any]) -> dict[str, Any]:
    """日付と日時を、SQLAlchemy が SQLite に書くのと同じ文字にする（日時はマイクロ秒つき。比べるときに形がそろう）。"""

    def text(value: Any) -> Any:
        if isinstance(value, datetime):
            return value.isoformat(sep=" ", timespec="microseconds")
        return value.isoformat() if isinstance(value, date) else value

    return {name: text(value) for name, value in values.items()}


def reading_rows() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """（`analysis_prompts` の行, `analysis_answers` の行）。列の名前 → 値。"""
    prompts, answers = [], []
    for asked in _ASKED:
        built = build_holding_prompt(asked.source)
        stored = _stored(asked, built)
        prompts.append(_sql(asdict(stored)))
        for answer in asked.answers:
            draft, _check, _code = read_answer(_raw_text(answer, built), stored)
            answers.append(
                _sql({"prompt_id": stored.id, "ai_service": answer.service, **asdict(draft), "pasted_at": _AT})
            )
    return prompts, answers
