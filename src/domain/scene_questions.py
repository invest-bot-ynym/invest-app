"""場面ごとの質問（設計 29-4）。数字にできない教えを、決める直前に 1 行だけ見せる。答えは保存しない。

売買のどちらも勧めない文にする。もとの考えは `docs/research/2026-12-31-sayings-and-terms.md` の 1-5 と
`docs/research/2026-12-31-great-investors.md` の 5 章。
"""

from collections.abc import Mapping

from src.analysis.signals import SignalKind

BEFORE_BUYING = "何で稼ぐ会社か、ひとことで言えますか"

_OLD_HIGH = "前の高値に戻るのを、待っているだけではありませんか"

# 載っていない合図では、質問を出さない
SIGNAL_QUESTION: Mapping[SignalKind, str] = {
    SignalKind.STOP: "持っていなければ、この値段で買いますか",
    SignalKind.TRAIL: _OLD_HIGH,
    SignalKind.DRAWDOWN: _OLD_HIGH,
}
