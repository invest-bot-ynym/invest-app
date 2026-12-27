"""3 社に渡す本文の組み立て（作り直し③ 設計 5 章。純粋関数。DB にもテンプレートにも触れない）。

順は「決まり → 枠 → 事実 → 論点 → 答え方」。事実に F01…、論点に P1… の番号を振る。

- どの立った論点にも結ばない事実は、本文に入れない
- 照合の印は本文だけから作る 6 文字。回答の 1 行目に書かせ、別の本文への回答を貼ったときに気づけるようにする
- 上限を超えるときは、年度ごとの値を古い期から落とす。それでも超えれば作らない
"""

import hashlib
import json
from collections.abc import Callable, Iterator, Sequence
from dataclasses import asdict, dataclass
from datetime import date

from src.ai.memos import MemoText, number_memos
from src.ai.points import Condition, NumberedFact, Point, number_points, specs_for
from src.ai.policy import DIRECTION_BASIS, POLICY_LINES, POLICY_VERSION, SEGMENT_PURPOSE
from src.ai.readings import ASPECT_WORDS, DIRECTION_LABEL, Direction
from src.analysis.segments import Segment
from src.domain.labels import SEGMENT_LABEL

DATA_MISSING = "データ不足"
# ChatGPT は 10,000 字を超える貼り付けを添付に変える
PROMPT_LIMIT = 9_000

# 本文にだけある見出しの行。回答の代わりに本文が貼られたのを見つけるのにも使う
ANSWER_SECTION = "## 4. 答え方"
THESIS_ANSWER_SECTION = "## 3. 答え方"  # 仮説の下書きの本文には、論点の章が無い
FACTS_SECTION = "## 2. 事実（番号つき。数値は依頼者の側で計算し終えた確定値）"

# 読み違えやすい 0・O・1・I を除いた 32 文字
_CODE_ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"
_CODE_LENGTH = 6
_PERIOD_SEPARATOR = " ／ "
# 仮説があるときの、向きの基準（設計 5-3）
_THESIS_BASIS = "この仮説（会社が見込みどおりに伸びること）"


@dataclass(frozen=True)
class Fact:
    """事実 1 つ。`periods` があるもの（年度ごとの値）は、`value` の代わりに新しい期から並べる。"""

    key: str
    name: str  # 計算の向きと単位が分かる名前
    value: str
    as_of: str | None = None
    periods: tuple[str, ...] = ()


@dataclass(frozen=True)
class HoldingFacts:
    """1 銘柄（持っている銘柄か、候補）の本文の材料。`notes` は事実の後に添える断り書き。

    `basis_period_end` は会社の材料の決算期（本文には使わず、本文の行に残す）。
    `thesis_lines` は仮説のある multibagger の保有だけ（`thesis_id` はその仮説）。`memos` は新しい順。
    `frame_notes` は枠の行の後に添える断り（候補だけ）。
    """

    ticker: str
    name: str
    basis_date: date
    segment: Segment
    conditions: frozenset[Condition]
    facts: tuple[Fact, ...]
    notes: tuple[str, ...] = ()
    basis_period_end: date | None = None
    thesis_lines: tuple[str, ...] = ()
    memos: tuple[MemoText, ...] = ()
    thesis_id: int | None = None
    is_candidate: bool = False
    frame_notes: tuple[str, ...] = ()


@dataclass(frozen=True)
class BuiltPrompt:
    text: str
    match_code: str
    facts: tuple[NumberedFact, ...]
    points: tuple[Point, ...]


class PromptTooLongError(ValueError):
    """年度の値を 1 期まで減らしても、本文が上限を超える。"""


def match_code(text: str) -> str:
    """本文（印の欄を空にしたもの）の SHA-256 から作る 6 文字。"""
    number = int.from_bytes(hashlib.sha256(text.encode("utf-8")).digest()[:4], "big")
    letters = []
    for _ in range(_CODE_LENGTH):
        number, index = divmod(number, len(_CODE_ALPHABET))
        letters.append(_CODE_ALPHABET[index])
    return "".join(letters)


def sealed(render: Callable[[str], str]) -> tuple[str, str]:
    """（本文, 照合の印）。`render` は印を受けて本文を組む。印は、印の欄を空にした本文から作る。"""
    code = match_code(render(""))
    return render(code), code


def head_lines(subject: str, basis_date: date, code: str) -> list[str]:
    """題の行と、役割と決まりの章。`subject` は「SMPA サンプル製薬 の資料と数字の説明」の形。"""
    title = (
        f"# {subject}"
        f"（基準日 {basis_date.isoformat()}・指示の版 {POLICY_VERSION}・照合の印 {code}）"
    )
    return [title, "", "## 0. 役割と決まり", *POLICY_LINES]


def answer_lead(code: str) -> str:
    """答え方の章の 1 行目。"""
    return f"最初の行に「照合の印: {code}」と書き、続けて次の 5 つの見出しを、この順で、見出しの文字を変えずに書いてください。"


def periods_note(periods: int) -> str:
    return f"長さの上限のため、年度ごとの値は新しい {periods} 期だけにして、古い期は省いた"


def _memo_note(count: int) -> str:
    if count == 0:
        return "長さの上限のため、資料メモは省いた"
    return f"長さの上限のため、資料メモは新しい {count} 件だけにした"


def shrink_steps(longest: int, memos: int) -> Iterator[tuple[int, int, tuple[str, ...]]]:
    """上限に収まるまで試す（年度の期数, 資料メモの数, 省いたことの断り）。

    年度の値を古い期から 1 期まで減らし、次に古いほうの資料メモを落とす。
    """
    steps = [(periods, memos) for periods in range(max(longest, 1), 0, -1)]
    steps += [(1, count) for count in range(memos - 1, -1, -1)]
    for periods, count in steps:
        notes: tuple[str, ...] = ()
        if periods < longest:
            notes = (periods_note(periods),)
        if count < memos:
            notes = (*notes, _memo_note(count))
        yield periods, count, notes


def shown_value(fact: Fact, periods: int) -> str:
    """事実の値。年度ごとの値は、新しい `periods` 期だけ。"""
    return _PERIOD_SEPARATOR.join(fact.periods[:periods]) if fact.periods else fact.value


def numbered(facts: Sequence[Fact], keys: set[str], periods: int) -> tuple[NumberedFact, ...]:
    used = [fact for fact in facts if fact.key in keys]
    return tuple(
        NumberedFact(
            no=f"F{index:02d}",
            key=fact.key,
            name=fact.name,
            value=shown_value(fact, periods),
            as_of=fact.as_of,
        )
        for index, fact in enumerate(used, start=1)
    )


def fact_line(fact: NumberedFact) -> str:
    tail = "" if fact.as_of is None else f"（{fact.as_of}）"
    return f"{fact.no} {fact.name}: {fact.value}{tail}"


def point_line(point: Point, good_word: str = "良い") -> str:
    return f"{point.no} {point.question}（{good_word}＝{point.good}。事実 {'・'.join(point.facts)}）"


def answer_rules(words: Sequence[Direction], direction_note: str, code: str) -> str:
    """答え方の章。`words` は向きの 4 語、`direction_note` は何についての向きかの文。"""
    return f"""{answer_lead(code)}

## 要点
3 文以内。

## 論点ごとの読み
論点 1 つにつき 1 行。形は次のとおり（縦棒で区切る。向きは 4 語のどれか 1 つ。{direction_note}）:
P1 | {"／".join(DIRECTION_LABEL[word] for word in words)} | 根拠 F01,F02 | 理由を 1 文で

## 逆の見方
箇条書きで 3 つまで。上の読みに反する材料と、読みの限界。無ければ「ありません」と書く。

## 資料から言えないこと
箇条書き。

## 次に確かめる事実
箇条書き。どの数字がどうなったら、どの論点の読みが変わるか。"""


def segment_line(segment: Segment) -> str:
    return f"- 枠: {SEGMENT_LABEL[segment]}（{SEGMENT_PURPOSE[segment]}）"


def _text(
    source: HoldingFacts,
    facts: Sequence[NumberedFact],
    points: Sequence[Point],
    notes: Sequence[str],
    code: str,
) -> str:
    """`facts` は事実の後に資料メモの行（M01…）を続けたもの。"""
    thesis = bool(source.thesis_lines)
    basis = _THESIS_BASIS if thesis else DIRECTION_BASIS[source.segment]
    parts = [
        *head_lines(f"{source.ticker} {source.name} の資料と数字の説明", source.basis_date, code),
        "",
        "## 1. 枠と仮説" if thesis else "## 1. 枠",
        f"{segment_line(source.segment)}{'の候補' if source.is_candidate else ''}",
        *(f"- {line}" for line in (*source.frame_notes, *source.thesis_lines)),
        "",
        FACTS_SECTION,
        *(fact_line(fact) for fact in facts),
        *(f"- {note}" for note in notes),
        "",
        "## 3. 論点",
        *(point_line(point) for point in points),
        "",
        ANSWER_SECTION,
        answer_rules(ASPECT_WORDS, f"{basis}にとっての向きです", code),
    ]
    return "\n".join(parts) + "\n"


def build_holding_prompt(source: HoldingFacts, *, limit: int = PROMPT_LIMIT) -> BuiltPrompt:
    """1 銘柄（持っている銘柄か、候補）の読みの本文を組む。上限に収まらなければ `PromptTooLongError`。"""
    all_memos = number_memos(source.memos)
    # 期数は、資料メモを全部入れたときに立つ論点の事実で決める（メモを落とすのは 1 期まで減らした後）
    conditions = source.conditions - {Condition.MEMO}
    if all_memos:
        conditions |= {Condition.MEMO}
    every = {key for spec in specs_for(source.segment, conditions) for key in spec.facts}
    longest = max((len(f.periods) for f in source.facts if f.key in every), default=0)
    for periods, count, extra in shrink_steps(longest, len(all_memos)):
        # 資料メモを全部落としたら、資料メモの論点は立てない
        specs = specs_for(source.segment, conditions if count else conditions - {Condition.MEMO})
        keys = {key for spec in specs for key in spec.facts}
        facts = (*numbered(source.facts, keys, periods), *all_memos[:count])
        points = number_points(
            specs, {fact.key: fact.no for fact in facts}, thesis=bool(source.thesis_lines)
        )
        notes = (*source.notes, *extra)
        text, code = sealed(lambda code: _text(source, facts, points, notes, code))
        if len(text) <= limit:
            return BuiltPrompt(text=text, match_code=code, facts=facts, points=points)
    raise PromptTooLongError(f"本文が {limit} 字に収まりません")


def facts_to_json(facts: Sequence[NumberedFact]) -> str:
    return json.dumps([asdict(fact) for fact in facts], ensure_ascii=False)


def facts_from_json(text: str | None) -> tuple[NumberedFact, ...]:
    """保存した事実。前の形の行や壊れた行は空（画面を止めない）。"""
    if not text:
        return ()
    try:
        items = json.loads(text)
        if not isinstance(items, list):
            return ()
        return tuple(
            NumberedFact(
                no=str(item["no"]),
                key=str(item["key"]),
                name=str(item["name"]),
                value=str(item["value"]),
                as_of=None if item["as_of"] is None else str(item["as_of"]),
            )
            for item in items
        )
    except (ValueError, TypeError, KeyError):
        return ()
