"""ビルドが止まる理由を表す例外。`tools.build_web` が再公開する（循環 import を避けるため別ファイルに置く）。"""


class BuildError(ValueError):
    """配る一式を作れない（部品の版・取得物・依存・入力の不備）。文言に原因と対象を書く。"""
