"""毎日の決算の取り込み（P3 Task 5。判断 7・8・22・28）。

毎日の Actions が、前日までに SEC に出た 10-K・10-Q を 1 件ずつ取り込み、`market.db` を更新する。
PC の FSDS の取り込み（人の承認つき）は、四半期ごとの突き合わせとして残る。

- `index.py`: 四半期の full-index（form.idx）から、その日の提出の一覧を取り出す
- `holidays.py`: EDGAR が提出を受け付けない平日（連邦の祝日の規則と、臨時の休み）
- `convert.py`: companyfacts を、FSDS と同じ行の規則で財務の行・株式数へ直す
- `ingest.py`: 提出 1 件の取り込み・追いつき・株式数の取り直し
"""


class SecDailyError(Exception):
    """毎日の取り込みを続けられない（一覧の形が違う・休みでない平日に 1 行も無い・追いつきの起点が無い）。

    取り込みは止める。次の回でやり直せる（済んだ提出は記録があるので二重に入らない）。
    """

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message
