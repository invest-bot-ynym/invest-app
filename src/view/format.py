"""表示用の書式。数値を文字列にするのはここだけにする。

DESIGN_TOKENS.md「数値の書き方」と HOME_SCREEN.md 11章「数値の書式」が正。
マイナスは U+2212 を使い、ハイフンと区別する。
"""

from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal

from src.domain.clock import JST

MINUS = "−"

_CENT = Decimal("0.01")
_TENTH = Decimal("0.1")

# DBはUTC保存（datetime.now(UTC) 由来。SQLite往復後はnaiveで読み出される）だが、
# 表示は常にJSTへ変換する。JST の定義は src/domain/clock.py が正本
# （storage が view を import するのを避けるため、domain 側に置いてある。3d-2 Task 1）


def _to_cents(value: Decimal) -> Decimal:
    return value.quantize(_CENT, rounding=ROUND_HALF_UP)


def _to_tenth(value: Decimal) -> Decimal:
    return value.quantize(_TENTH, rounding=ROUND_HALF_UP)


def money(value: Decimal) -> str:
    """$28,401.00 / −$204.00。符号は負のときだけ付ける。"""
    amount = _to_cents(value)
    sign = MINUS if amount < 0 else ""
    return f"{sign}${abs(amount):,.2f}"


_UNIT_PRICE_MAX = Decimal("0.0001")


def unit_price(value: Decimal) -> str:
    """1 株の値段。$270.00 / $270.1234。ふつうは小数 2 桁、細かい値は 4 桁まで（末尾の 0 は落とす）。

    SBI の米国株の約定は小数 4 桁まで出る。2 桁に丸めると、SBI と同じ値を入れたのに違う値に見える
    （999999.9999 が「$1,000,000.00」になる）。編集の欄のプリフィル（`instruments_form._format_entry_price`）と同じ桁。
    """
    amount = value.quantize(_UNIT_PRICE_MAX, rounding=ROUND_HALF_UP)
    sign = MINUS if amount < 0 else ""
    amount = abs(amount)
    if amount == amount.quantize(_CENT):
        return f"{sign}${amount:,.2f}"
    return f"{sign}${amount.normalize():,f}"


def percent(value: Decimal) -> str:
    """36.5% / −5.0%。小数第1位まで。符号は負のときだけ付ける（U+2212）。

    これまでの呼び出し元はすべて正の値（配当利回り等）だったため符号の扱いが
    無かったが、負の値を返す指標（営業利益率など。3d-3）で初めて負が渡るため
    ここで揃える。既存の正の値の見え方は変わらない。
    """
    amount = _to_tenth(value)
    sign = MINUS if amount < 0 else ""
    return f"{sign}{abs(amount)}%"


def signed_percent(value: Decimal) -> str:
    """+7.5% / −6.0%。符号を必ず付ける（丸めて 0 になる値だけは、向きが無いので 0.0%）。"""
    ratio = _to_tenth(value)
    if ratio == 0:
        return "0.0%"
    sign = MINUS if ratio < 0 else "+"
    return f"{sign}{abs(ratio)}%"


def shares(value: Decimal) -> str:
    """120 株。"""
    return f"{value:,.0f} 株"


def ymd(value: date) -> str:
    """2026-09-05。"""
    return value.isoformat()


def month_day(value: date) -> str:
    """7月1日。"""
    return f"{value.month}月{value.day}日"


_WEEKDAYS = "月火水木金土日"


def short_day(value: date, *, today: date) -> str:
    """12月22日。今年でなければ年を付ける。"""
    year = "" if value.year == today.year else f"{value.year}年"
    return f"{year}{month_day(value)}"


def full_day(value: date) -> str:
    """2026年12月22日。入力の誤りの文のように、年まで言う所。"""
    return f"{value.year}年{month_day(value)}"


def day_label(value: date, *, today: date) -> str:
    """12月22日（火）。画面の中の日付は、この書き方と `short_day` にそろえる。"""
    return f"{short_day(value, today=today)}（{_WEEKDAYS[value.weekday()]}）"


def slash_day(value: date, *, year: int | None = None) -> str:
    """7/1。合図の文と表の中の短い日付。`year` と違う年なら 25/12/30。"""
    short = f"{value.month}/{value.day}"
    return short if year is None or value.year == year else f"{value.year % 100:02d}/{short}"


def to_jst(value: datetime) -> datetime:
    """DB の日時を日本時間に直す。naive な値は UTC とみなす。

    naive 判定は tzinfo の有無でなく utcoffset() で行う（tzinfo があっても
    utcoffset() が None なら Python の仕様上 naive）。
    """
    aware = value if value.utcoffset() is not None else value.replace(tzinfo=UTC)
    return aware.astimezone(JST)


def day_and_time(value: datetime, *, today: date) -> str:
    """7月27日 16:10（日本時間）。"""
    local = to_jst(value)
    return f"{short_day(local.date(), today=today)} {local:%H:%M}"


def usd_oku(value: Decimal) -> str:
    """ドルを億単位の短い表記にする（小数1桁で四捨五入し、末尾の 0 は落とす）。

    例: 12_345_000_000 → "123.5億"、100_000_000_000 → "1,000億"、0 → "0億"。
    負は "−" を前に付ける。業績推移のグラフ目盛りで使う（3d-3）。
    ⚠ 単位の「ドル」は付けない。目盛りの欄は幅が約44pxしかなく、
    「1000.0億ドル」では右端からはみ出した（2026-09-24 の実行確認）。
    米ドルであることは節の説明文（`financial_trends.py` の `_LEAD`）に書く。
    """
    oku = _to_tenth(value / Decimal("100000000"))
    sign = MINUS if oku < 0 else ""
    digits = f"{abs(oku):,.1f}".removesuffix(".0")
    return f"{sign}{digits}億"


def fiscal_period(end: date) -> str:
    """"2025年12月期" の形（年度末の年と月）。"""
    return f"{end.year}年{end.month}月期"
