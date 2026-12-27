"""貼り戻した回答を、渡した本文と照らす（作り直し③ 設計 7-2。純粋関数）。

何が見つかったかを出すだけで、読みが正しいかは判定しない。保存のときに 1 回だけ照らし、結果を回答の行に持つ。
語と数字の一致で見つけるだけなので、見逃しはある（AI の読みは合図の判定に使わない）。
"""

import json
import re
import unicodedata
from collections.abc import Collection, Mapping, Sequence
from dataclasses import asdict, dataclass
from decimal import Decimal
from typing import Literal

from src.ai.answer_parser import ParsedAnswer, ref_numbers
from src.ai.points import Point
from src.ai.readings import Direction

ADVICE_VERSION = 2
_NUMBERS_SHOWN = 10

CodeResult = Literal["match", "mismatch", "missing"]


@dataclass(frozen=True)
class AnswerCheck:
    """論点は鍵で持つ（`extra_points` だけは、本文に無い番号なので番号のまま）。"""

    code: CodeResult
    missing_points: tuple[str, ...] = ()  # 答えの行が無い論点
    extra_points: tuple[str, ...] = ()  # 本文に無い論点の番号
    unknown_refs: tuple[str, ...] = ()  # 本文に無い事実の番号
    loose_points: tuple[str, ...] = ()  # 結んでいない事実を根拠にした論点
    unsupported_points: tuple[str, ...] = ()  # 向きを書いたのに、根拠の番号が無い論点
    unknown_numbers: tuple[str, ...] = ()  # 渡していない数値（10 個まで）
    more_numbers: int = 0  # 10 個を超えた分の数
    advice: tuple[tuple[str, str], ...] = ()  # （行動の勧めらしい語, その文）


# ---- 数値 ----

# 比べないもの。日付・年・月数と四半期の数・書類の種類・論点と事実の番号
_IGNORED_RE = re.compile(
    r"\d{4}-\d{1,2}-\d{1,2}"
    r"|\d{4}/\d{1,2}(?:/\d{1,2})?(?!\d)"
    r"|\d{4} ?年度?(?: ?\d{1,2} ?月(?: ?\d{1,2} ?日)?)?"
    r"|(?<!\d)\d{1,2} ?月(?: ?\d{1,2} ?日)?"
    r"|(?<![\d.])\d{1,2}/\d{1,2}(?![\d.%])"
    r"|(?<!\d)\d{1,3} ?(?:か月|ヶ月|カ月|ヵ月|ケ月|四半期)"
    r"|(?<![A-Za-z0-9])(?:10|8)-[KQ](?![A-Za-z])"
    r"|(?<![A-Za-z0-9])[PFM]\d{1,3}(?![0-9A-Za-z])"
)
_NUMBER_RE = re.compile(r"(?<![A-Za-z0-9.])([+-]?)(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?(?![A-Za-z0-9])(%?)")
# 「22.2%-22.7%」「5.8億ドル-6.9億ドル」の間のハイフンは、範囲の印で、負の符号ではない
_RANGE_RE = re.compile(r"(?<=[%ル])-(?=\d)")
_YEARS = range(1990, 2100)
_SHOWN_LENGTH = 24  # 画面に出す数値の長さ


@dataclass(frozen=True)
class _Number:
    shown: str
    sign: str  # "+"・"-"・""（符号なし）
    size: Decimal


def _numbers(text: str) -> list[_Number]:
    plain = unicodedata.normalize("NFKC", text).replace("\u2212", "-")
    plain = _RANGE_RE.sub(" ", plain)
    found = []
    for sign, whole, decimals, percent in _NUMBER_RE.findall(_IGNORED_RE.sub(" ", plain)):
        digits = whole.replace(",", "")
        if not decimals and len(digits) == 1:
            continue
        bare = not (decimals or sign or percent or "," in whole)
        if bare and len(digits) == 4 and int(digits) in _YEARS:
            continue
        shown = f"{sign}{whole}{decimals}{percent}"
        if len(shown) > _SHOWN_LENGTH:
            shown = f"{shown[:_SHOWN_LENGTH]}…"
        found.append(_Number(shown, sign, Decimal(digits + decimals)))
    return found


def _unknown_numbers(answer: str, prompt: str) -> tuple[str, ...]:
    """回答にあって本文に無い数値（出てきた順・重なりなし）。

    符号の無い数値は、大きさが合えばよい（「12.5% 下がった」）。符号のある数値は、逆の向きを見つける。
    """
    given = _numbers(prompt)
    sizes = {number.size for number in given}
    signed = {(number.sign or "+", number.size) for number in given}
    unknown = [
        number.shown
        for number in _numbers(answer)
        if (number.size not in sizes if not number.sign else (number.sign, number.size) not in signed)
    ]
    return tuple(dict.fromkeys(unknown))


# ---- 行動の勧めらしい語 ----

_ADVICE_RE = re.compile(
    r"(?:買う|売る|購入す|売却す|買い増す|買い増しす|持ち続ける|保有す|保有を続ける|手放す|利益確定す|損切りす)べき"
    r"|買い時|売り時|買い場"
    # 2 銘柄の比べの回答で出やすい語。「乗り換えるべきかは、この材料では言えない」は勧めではない
    r"|(?:乗り換える|乗換える|選ぶ)べき(?!か(?!と(?:思|考)))"
)
# 打ち消しの文（「推奨ではありません」）は数えない語。上の語は、打ち消しても行動の勧めになる
_ADVICE_UNLESS_DENIED_RE = re.compile(
    r"買い増し|買い推奨|売り推奨|(?:売却|購入|買い|売り|保有|乗り換え|乗換え)を(?:お?勧め|おすすめ|推奨)"
    r"|おすすめ|お勧め|オススメ|推奨します|推奨され|推奨できます"
)
_DENIED_RE = re.compile(r"(?:では|は|も|を)?(?:ない|なく|ありません|しません|していません|行いません|避け)")
# 固定の指示を写した文
_COPIED_RE = re.compile(r"書かない|書かず|書きません|書いていません|依頼者")


# 語の途中に入る太字などの記号（「**買い**時です」）
_EMPHASIS_RE = re.compile(r"[*_`]")


def _advice(text: str) -> tuple[tuple[str, str], ...]:
    found = []
    plain = _EMPHASIS_RE.sub("", unicodedata.normalize("NFKC", text))
    for sentence in re.split(r"[。\n]", plain):
        if _COPIED_RE.search(sentence):
            continue
        word = _ADVICE_RE.search(sentence)
        if word is None:
            word = _ADVICE_UNLESS_DENIED_RE.search(sentence)
            if word is not None and _DENIED_RE.search(sentence, word.end()):
                continue
        if word is not None:
            found.append((word.group(), sentence.strip()))
    return tuple(found)


# ---- 照合 ----


def _code_result(found: str | None, expected: str) -> CodeResult:
    if found is None:
        return "missing"
    return "match" if found == expected else "mismatch"


def _unclaimed_numbers(raw_text: str, skip: str, *, prompt_text: str, match_code: str) -> tuple[str, ...]:
    """`skip`（AI が境目を決めて書く節）を除いた回答にあって、本文に無い数値。"""
    claims, _, rest = raw_text.rpartition(skip) if skip else (raw_text, "", "")
    # 印は 6 文字の英数字なので、数字だけの並びに見えることがある
    return _unknown_numbers(f"{claims}\n{rest}".replace(match_code, " "), prompt_text)


def check_answer(
    raw_text: str,
    parsed: ParsedAnswer,
    *,
    prompt_text: str,
    match_code: str,
    points: Sequence[Point],
    fact_numbers: Collection[str],
) -> AnswerCheck:
    by_no = {point.no: point for point in points}
    cited = [ref for row in parsed.rows.values() for ref in row.refs]
    cited += [ref for ref in ref_numbers(raw_text) if ref.startswith("F")]
    rows = [(by_no[no], row) for no, row in parsed.rows.items() if no in by_no]
    # 「次に確かめる事実」には、読みが変わる境目を AI が決めて書く（本文に無くて当たり前）ので、数値を照らさない
    unknown = _unclaimed_numbers(
        raw_text, parsed.next_facts or "", prompt_text=prompt_text, match_code=match_code
    )
    return AnswerCheck(
        code=_code_result(parsed.match_code, match_code),
        missing_points=tuple(point.key for point in points if point.no not in parsed.rows),
        extra_points=tuple(no for no in parsed.rows if no not in by_no),
        unknown_refs=tuple(dict.fromkeys(ref for ref in cited if ref not in fact_numbers)),
        loose_points=tuple(
            point.key
            for point, row in rows
            if any(ref in fact_numbers and ref not in point.facts for ref in row.refs)
        ),
        unsupported_points=tuple(
            point.key
            for point, row in rows
            if row.direction not in (None, Direction.UNKNOWN) and not row.refs
        ),
        unknown_numbers=unknown[:_NUMBERS_SHOWN],
        more_numbers=max(0, len(unknown) - _NUMBERS_SHOWN),
        advice=_advice(raw_text),
    )


def check_thesis_answer(
    raw_text: str,
    *,
    found_code: str | None,
    prompt_text: str,
    match_code: str,
    numbers: Collection[str],
    skip: str = "",
    memo_text: str = "",
) -> AnswerCheck:
    """仮説の下書きの照合（照合の印・本文に無い番号・渡していない数字・行動の勧め）。論点の行は無い。

    事実の番号（F）は回答の全部から、資料メモの番号（M）は `memo_text`（番号を根拠に使う節）だけから拾う。
    ほかの節の「M1」などは、番号ではない語のことがある。`skip` の節の数値は照らさない。
    """
    cited = [ref for ref in ref_numbers(raw_text) if ref.startswith("F")]
    cited += [ref for ref in ref_numbers(memo_text) if ref.startswith("M")]
    unknown = _unclaimed_numbers(raw_text, skip, prompt_text=prompt_text, match_code=match_code)
    return AnswerCheck(
        code=_code_result(found_code, match_code),
        unknown_refs=tuple(ref for ref in cited if ref not in numbers),
        unknown_numbers=unknown[:_NUMBERS_SHOWN],
        more_numbers=max(0, len(unknown) - _NUMBERS_SHOWN),
        advice=_advice(raw_text),
    )


def check_to_json(check: AnswerCheck) -> str:
    return json.dumps({**asdict(check), "advice_version": ADVICE_VERSION}, ensure_ascii=False)


_LIST_FIELDS = (
    "missing_points",
    "extra_points",
    "unknown_refs",
    "loose_points",
    "unsupported_points",
    "unknown_numbers",
)
_CODES: tuple[CodeResult, ...] = ("match", "mismatch", "missing")


def check_from_json(text: str | None) -> AnswerCheck | None:
    """保存した照合の結果。無い・壊れているときは None（画面を止めない）。"""
    if not text:
        return None
    try:
        data = json.loads(text)
        code = next(code for code in _CODES if code == data["code"])
        lists = {name: tuple(str(item) for item in data[name]) for name in _LIST_FIELDS}
        return AnswerCheck(
            code=code,
            more_numbers=int(data["more_numbers"]),
            advice=tuple((str(word), str(sentence)) for word, sentence in data["advice"]),
            **lists,
        )
    except (ValueError, TypeError, KeyError, StopIteration):
        return None


# ---- 画面に出す文 ----


def advice_notice(check: AnswerCheck) -> str | None:
    """行動の勧めらしい語があった社の、要点と理由の代わりに出す文。"""
    if not check.advice:
        return None
    words = "・".join(f"「{word}」" for word in dict.fromkeys(word for word, _ in check.advice))
    return f"! 行動の勧めらしい語がありました（{words}）。原文で確かめてください"


def notices(check: AnswerCheck, labels: Mapping[str, str]) -> tuple[str, ...]:
    """照合で見つかったこと。`labels` は論点の鍵 → 短い名前。"""

    def names(keys: Sequence[str]) -> str:
        return "・".join(labels.get(key, key) for key in keys)

    found = []
    if check.code == "mismatch":
        found.append("! 照合の印が違います（別の本文への回答かもしれません）")
    elif check.code == "missing":
        found.append("? 照合の印がありません（どの本文への回答かを確かめられません）")
    if check.missing_points:
        found.append(f"! 答えの無い論点: {names(check.missing_points)}")
    if check.extra_points:
        found.append(f"! 本文に無い論点に答えています: {'・'.join(check.extra_points)}")
    if check.unknown_refs:
        found.append(f"! 本文に無い番号を根拠にしています: {'・'.join(check.unknown_refs)}")
    if check.loose_points:
        found.append(f"? 結んでいない番号を根拠にした論点: {names(check.loose_points)}")
    if check.unsupported_points:
        found.append(f"? 根拠の番号が無い論点: {names(check.unsupported_points)}")
    if check.unknown_numbers:
        more = f" ほか {check.more_numbers} 個" if check.more_numbers else ""
        found.append(f"! 渡していない数字があります: {'・'.join(check.unknown_numbers)}{more}")
    advice = advice_notice(check)
    if advice is not None:
        found.append(advice)
    return tuple(found)
