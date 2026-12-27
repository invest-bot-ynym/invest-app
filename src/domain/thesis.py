"""multibagger の仮説の下書きの型（作り直し③ 設計 11-2）。"""

from dataclasses import dataclass

WHAT_GROWS_MAX = 600  # 「何が伸びるか」の字数（`theses` の表の検査と同じ）


@dataclass(frozen=True)
class ThesisDraft:
    """1 社の下書き。`what_grows` のほかは、回答に無ければ空。"""

    what_grows: str  # 何が伸びるか
    basis: str  # その根拠
    in_numbers: str  # 数字への表れ方
    unknowns: str  # 資料から言えないこと
    break_events: str  # 崩れたと分かる出来事
