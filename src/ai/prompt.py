"""プロンプト本文の組み立て（純粋関数。DBにもテンプレートにも触れない）。

設計 3-4 の4節構成をそのまま文字列にする。Python が出した事実だけを渡し、
AIには「良好／維持／注意／悪化／不明」の見立てと箇条書きだけを書かせる。
行動の推奨・命令・銘柄の順位付けは求めない（CLAUDE.md「絶対に作らないもの」）。
"""

import dataclasses
from dataclasses import dataclass

NOT_ENTERED = "未記入"
DATA_MISSING = "データ不足"
EVALUATION_WORDS = ("良好", "維持", "注意", "悪化", "不明")
OUTPUT_HEADINGS = (
    "## 見立て",
    "## 30秒要約",
    "## 継続する側の根拠",
    "## 慎重になる側の根拠",
    "## 判断を変える条件",
)


@dataclass(frozen=True)
class FactLine:
    """事実1行。"""

    label: str          # 例 "終値"
    value: str          # 例 "123.45 ドル" / DATA_MISSING
    as_of: str | None   # 例 "2026-09-24"（無ければ None）


@dataclass(frozen=True)
class FactSection:
    """事実の節。lines が空なら「データ不足」の1行を出す。"""

    title: str                      # 例 "株価とテクニカル"
    lines: tuple[FactLine, ...]
    note: str | None = None         # 節の先頭に1行（例 "ETF のため財務の節はありません"）


@dataclass(frozen=True)
class PromptFacts:
    """プロンプト本文に必要な事実一式。"""

    ticker: str
    name: str
    basis_date: str                 # "YYYY-MM-DD"（価格の評価日。無ければ表示時点の日付）
    classification_text: str        # "長期保有" / "戦略運用（乗換戦略）" / "戦略運用（育成戦略）"
    kind_text: str                  # "個別株" / "ETF"
    thesis: str | None
    hold_conditions: str | None
    review_conditions: str | None
    exit_reasons: str | None
    sections: tuple[FactSection, ...]
    previous_text: str              # 4a は固定文 "前回の記録はありません"


def _fact_line_text(line: FactLine) -> str:
    if line.as_of is None:
        return f"- {line.label}: {line.value}"
    return f"- {line.label}: {line.value}（{line.as_of}）"


def _fact_section_text(section: FactSection) -> str:
    parts = [f"### {section.title}"]
    if section.note is not None:
        parts.append(section.note)
    if section.lines:
        parts.extend(_fact_line_text(line) for line in section.lines)
    elif section.note is None:
        parts.append(f"- {DATA_MISSING}")
    return "\n".join(parts)


def build_regular_prompt(facts: PromptFacts) -> str:
    """設計 3-4 の通常分析プロンプトを組む。見出しの文字列は変えない。"""
    sections_text = "\n\n".join(_fact_section_text(section) for section in facts.sections)
    evaluation_words = "／".join(EVALUATION_WORDS)
    return f"""# {facts.ticker} {facts.name} の通常分析（基準日 {facts.basis_date}）

## 1. 枠組み
- 区分: {facts.classification_text}（{facts.kind_text}）
- 投資理由: {facts.thesis or NOT_ENTERED}
- 継続条件: {facts.hold_conditions or NOT_ENTERED}
- 見直し条件: {facts.review_conditions or NOT_ENTERED}
- 売却理由: {facts.exit_reasons or NOT_ENTERED}

## 2. Python が確定した事実
{sections_text}

## 3. 前回の見立て
{facts.previous_text}

## 4. 答え方
- 与えた数値だけを使う。自分で調べない。数値を計算し直さない
- 次の見出しと順序で答える（見出しの文字列を変えない）:
  {OUTPUT_HEADINGS[0]}（{evaluation_words} のいずれか1語だけ）
  {OUTPUT_HEADINGS[1]}（3文以内）
  {OUTPUT_HEADINGS[2]}（箇条書き）
  {OUTPUT_HEADINGS[3]}（箇条書き）
  {OUTPUT_HEADINGS[4]}（箇条書き。何がどうなったら見立てが変わるか）
- 買う・売る・買い増す・持ち続けるべき、といった行動の推奨や命令、銘柄の順位付けは書かない
"""


def facts_to_json(facts: PromptFacts) -> dict[str, object]:
    """4b の facts_json 用。dataclasses.asdict でネストした dataclass も辞書化する。"""
    return dataclasses.asdict(facts)
