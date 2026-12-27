"""表示ラベルの集約先。view と storage の両方が使うため domain に置く。

**表示に出る日本語はここに集める。** 散らすと改名のたびに拾い漏れが出る
（設計書 6-1）。内部名（enum 値・CSS トークン名）は英語のまま変えない。
"""

from fractions import Fraction

from src.analysis.candidates import (
    MAX_OVER_21_DAYS,
    MAX_OVER_SMA,
    MAX_SHARE_INCREASE,
    MIN_DISTANCE_FROM_HIGH,
    MIN_GROSS_PROFIT_TO_ASSETS,
    MIN_STREAK_YEARS,
    MULTIBAGGER_MAX_SHARE_INCREASE,
    NOT_OVEREXTENDED,
)
from src.analysis.segments import Segment
from src.analysis.signals import SignalKind
from src.domain.types import EntryPriceSource

# 並びはこの定義順（一覧・ホームの組・フォームの選択肢が使う）
SEGMENT_LABEL: dict[Segment, str] = {
    Segment.CORE: "長期保有",
    Segment.ROTATION: "乗換戦略",
    Segment.MULTIBAGGER: "育成戦略",
}

# 候補の一覧と、候補について AI に渡す本文に、必ず添える断り
PROVISIONAL_CAUTION = "この条件の値は仮で、過去のデータでは確かめていません"
SEGMENT_CAUTION: dict[Segment, str] = {
    Segment.CORE: PROVISIONAL_CAUTION,
    Segment.ROTATION: PROVISIONAL_CAUTION,
    Segment.MULTIBAGGER: "これは 10 倍になった銘柄に共通していた特徴で、事前に当てる力は確かめられていません",
}

# 持っていない銘柄の画面のボタンで候補に登録して移った先（資料を読む・仮説を作る・AI に聞く）に出す知らせ
REGISTERED_TEXT = "候補に登録しました"

# 買値の出どころの表示名。約定以外は「参考」の印を付け、実際に買った値段と見分けられるようにする
ENTRY_PRICE_SOURCE_LABEL: dict[EntryPriceSource, str] = {
    EntryPriceSource.FILL: "約定",
    EntryPriceSource.LEGACY_AVERAGE: "旧平均単価（参考）",
    EntryPriceSource.CLOSE_REFERENCE: "終値（参考）",
    EntryPriceSource.UNKNOWN: "不明（参考）",
}

# 明朝の見出し（`.screen-head__title`）に出る文言。
# ⚠ ここへ集めるのは、見出し用フォントのサブセットが拾える場所を1つに保つため。
# ルート（app.py）へ直接書くと `tools/subset_font.py` の収集先から外れ、
# **その文言だけ豆腐（□）になる**（2026-09-10 の再レビューで判明）。
INSTRUMENT_FORM_TITLE: dict[str, str] = {
    "new_holding": "銘柄を登録する",
    "new_candidate": "要調査銘柄を追加する",
    "edit_holding": "銘柄を編集する",
    "edit_candidate": "要調査銘柄を編集する",
}


def compare_title(held: str, other: str) -> str:
    """2 銘柄の比べの画面の見出し（これも見出し用フォントの対象）。"""
    return f"{held} と {other}"


# 持っている銘柄の操作の画面の見出し（これも見出し用フォントの対象）
POSITION_TITLE: dict[str, str] = {
    "sold": "全部売った",
    "segment": "枠を付け替える",
    "hold": "持ち始める",
    "undo_sold": "売却の取り消し",
    "undo_segment": "付け替えの取り消し",
}

SIGNAL_KIND_LABEL: dict[SignalKind, str] = {
    SignalKind.STOP: "損切りの線",
    SignalKind.TRAIL: "利益を守る線",
    SignalKind.TIMEOUT: "時間切れ",
    SignalKind.DRAWDOWN: "急落",
    SignalKind.GROWTH_WORSE: "育ち方の悪化",
    SignalKind.VTI_LAG: "VTI との比べ",
    SignalKind.THESIS_BROKEN: "仮説の崩れ",
    SignalKind.THESIS_STALLED: "仮説の停滞",
    SignalKind.DIVIDEND_CUT: "減配",
}


def _percent(value: Fraction) -> str:
    """条件の決まりの文の %（閾値は整数の % だけ）。"""
    sign = "−" if value < 0 else ""
    return f"{sign}{abs(int(value * 100))}%"


# 候補の条件の名前と決まりの文（鍵は `src/analysis/candidates.py` の条件の鍵）。並びは画面に出す順
CONDITION_LABEL: dict[str, str] = {
    "quality": "業績の質",
    "growth": "業績の伸び",
    "strength": "強さ",
    NOT_OVEREXTENDED: "上がりすぎていない",
    "price": "株価",
    "fcf": "FCF",
    "shares": "株式数",
    "gap": "資産の増え方",
    "revenue": "売上の伸び",
    "streak": "増配",
    "no_loss": "損失でない",
    "covered": "配当を賄えている",
}

CONDITION_RULE: dict[str, str] = {
    "quality": (
        f"総資産に対する粗利益が {_percent(MIN_GROSS_PROFIT_TO_ASSETS)} 以上で、"
        f"株式数の増加が 1 年で {_percent(MAX_SHARE_INCREASE)} 以下"
    ),
    "growth": "売上と粗利益が、前の年の同じ四半期より増えている",
    "strength": (
        f"終値が 1 年の高値から {_percent(MIN_DISTANCE_FROM_HIGH)} 以内で、"
        "指数（SPY）と比べた上昇率と、同じ業種の上昇率がプラス"
    ),
    NOT_OVEREXTENDED: (
        f"終値が 50 日平均の +{_percent(MAX_OVER_SMA)} 以内で、"
        f"直近 21 取引日の上昇が +{_percent(MAX_OVER_21_DAYS)} 以内"
    ),
    "price": "最新の株価を確かめられる",
    "fcf": "本業で残る現金（FCF）がプラス",
    "shares": f"株式数の増加が 1 年で {_percent(MULTIBAGGER_MAX_SHARE_INCREASE)} 以下",
    "gap": "総資産の伸びが、利益の伸びより小さい",
    "revenue": "売上が、前の年の同じ四半期より増えている",
    "streak": f"増配が {MIN_STREAK_YEARS} 年以上続いている",
    "no_loss": "直近 4 四半期の純利益が赤字でない",
    "covered": "FCF が、配当の支払い以上ある（銀行と保険は、FCF が本業の稼ぎを表さないことがあります）",
}

# 枠ごとに使う条件
SEGMENT_CONDITIONS: dict[Segment, tuple[str, ...]] = {
    Segment.CORE: ("streak", "no_loss", "covered"),
    Segment.ROTATION: ("quality", "growth", "strength", NOT_OVEREXTENDED, "price"),
    Segment.MULTIBAGGER: ("fcf", "shares", "gap", "revenue", "price"),
}

# 配当の値は 2014 年からの提出だけを持つ（`analysis_items.DIVIDEND_HISTORY_FILED_FROM`）。2025 年度までで比べられるのは
# 13 年ぶんなので、この年数に届いた増配は、もっと前から続いていることがある
_STREAK_KNOWN_YEARS = 13


def streak_text(years: int) -> str:
    """増配の年数の文。データの始まりに届いているときは「以上」を付ける。"""
    return f"{years} 年以上" if years >= _STREAK_KNOWN_YEARS else f"{years} 年"


def second_rotation_notice(count: int) -> str | None:
    """`count` は今ある乗換戦略の保有の数。1 以上で文を返す（拒まない）。

    出す条件は呼ぶ側が決める。登録・付け替え・持ち始めの画面は、自分を除いて 1 つ以上あるとき。
    ホームと一覧は 2 つ以上のとき。
    """
    if count < 1:
        return None
    return f"{SEGMENT_LABEL[Segment.ROTATION]}は 1 銘柄ずつの決まりです（今 {count} 銘柄あります）"
