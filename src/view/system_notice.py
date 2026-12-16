"""システムの状態を表す表示部品。

HOME_SCREEN.md 11章「投資の状態とシステムの状態を混ぜない」への対応。
記号・色・読み上げ名は SystemState から一意に決まり、呼び出し側から渡せない。

投資判断の状態は badge.py の Status が持つ。互いに渡せないよう別の型にしてある。
見た目（? と neutral）は Status.MISSING と同じになるが、これは「値が読めない」と
いう意味が同じであることの反映であって、型を共有しているわけではない。
"""

from dataclasses import dataclass
from enum import StrEnum


class SystemState(StrEnum):
    """システムの状態。必要になったものだけを足す。"""

    ERROR = "error"
    """値そのものを読み出せない。人が手を打っても直らないことがある。"""

    ACTION_REQUIRED = "action_required"
    """人が決まった手順を踏めば直る。⚠ ERROR と混ぜない（打ち手の有無が違う）。"""


# ERROR は「値そのものが読めない」ので、データ不足と同じ ? / neutral で示す。
# 琥珀（warning）は「人の作業が要る」専用
# （DESIGN_TOKENS.md「状態の表し方」／2026-08-13 の裁定）。
# ⚠ ACTION_REQUIRED はまさにその「人の作業が要る」なので ! / warning を使う。
_SYMBOL: dict[SystemState, str] = {
    SystemState.ERROR: "?",
    SystemState.ACTION_REQUIRED: "!",
}
_COLOR: dict[SystemState, str] = {
    SystemState.ERROR: "neutral",
    SystemState.ACTION_REQUIRED: "warning",
}
_READING: dict[SystemState, str] = {
    SystemState.ERROR: "システムエラー",
    SystemState.ACTION_REQUIRED: "対応が必要",
}


@dataclass(frozen=True)
class SystemNotice:
    """システムの状態の通知。state と message の両方が無いと作れない。"""

    state: SystemState
    message: str

    def __post_init__(self) -> None:
        if not isinstance(self.state, SystemState):
            raise TypeError(
                f"state は SystemState のメンバーだけを受け付ける（渡された値: {self.state!r}）"
            )
        if not self.message:
            raise ValueError("message は必須。記号だけの通知は作れない")

    @property
    def symbol(self) -> str:
        return _SYMBOL[self.state]

    @property
    def color_token(self) -> str:
        return _COLOR[self.state]

    @property
    def screen_reader_label(self) -> str:
        """読み上げ用。記号ではなく状態名を語で伝える。"""
        return f"{_READING[self.state]}、{self.message}"
