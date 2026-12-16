"""取込フォルダの設定。テスト・e2e では IMPORTS_DIR で差し替える。"""

import os
from pathlib import Path

DEFAULT_IMPORTS_DIR = "data/imports"


def imports_dir() -> Path:
    """取込フォルダ。IMPORTS_DIR が空・未設定なら既定（data/imports）。"""
    return Path(os.environ.get("IMPORTS_DIR") or DEFAULT_IMPORTS_DIR)
