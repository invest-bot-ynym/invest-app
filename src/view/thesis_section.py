"""銘柄詳細の「投資理由と条件」節（4a Task 7）。

銘柄詳細（`holding_detail.py`）で使うヘルパ。`StoredInstrument` の4欄（投資理由・継続条件・見直し条件・
売却理由）から、記入のある欄だけを表示用の行に組み替える。
"""

from src.storage.instruments_repo import StoredInstrument

# 表示順は 投資理由 → 継続条件 → 見直し条件 → 売却理由（依頼の指定どおり）。名前は入力の画面の欄と同じにする
_THESIS_FIELDS = (
    ("買う理由", "thesis"),
    ("持ち続ける条件", "hold_conditions"),
    ("見直す条件", "review_conditions"),
    ("売る条件", "exit_reasons"),
)


def thesis_rows(stored: StoredInstrument) -> tuple[tuple[str, str], ...]:
    """記入のある欄だけをラベルと本文のペアで返す（記入が無ければ空タプル）。"""
    return tuple(
        (label, text)
        for label, attr in _THESIS_FIELDS
        if (text := getattr(stored, attr)) is not None
    )
