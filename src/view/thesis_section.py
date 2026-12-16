"""銘柄詳細の「投資理由と条件」節（4a Task 7）。

汎用の銘柄詳細（`holding_general.py`）と Rotation 詳細（`rotation_detail.py`）の
両方から使う共通ヘルパ。`StoredInstrument` の4欄（投資理由・継続条件・見直し条件・
売却理由）から、記入のある欄だけを表示用の行に組み替える。
"""

from src.storage.instruments_repo import StoredInstrument

THESIS_EMPTY_TEXT = "投資理由と条件はまだ記入がありません（設定 › 銘柄の編集）"

# 表示順は 投資理由 → 継続条件 → 見直し条件 → 売却理由（依頼の指定どおり）
_THESIS_FIELDS = (
    ("投資理由", "thesis"),
    ("継続条件", "hold_conditions"),
    ("見直し条件", "review_conditions"),
    ("売却理由", "exit_reasons"),
)


def thesis_rows(stored: StoredInstrument) -> tuple[tuple[str, str], ...]:
    """記入のある欄だけをラベルと本文のペアで返す（記入が無ければ空タプル）。"""
    return tuple(
        (label, text)
        for label, attr in _THESIS_FIELDS
        if (text := getattr(stored, attr)) is not None
    )
