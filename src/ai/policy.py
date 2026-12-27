"""3 社に渡す固定の指示と、枠ごとの説明（作り直し③ 設計 5-2・5-3）。

毎回の本文に入れる。文面を変えたら `POLICY_VERSION` を上げる（どの版の指示で聞いたかは、保存した本文の行に残る）。
"""

from collections.abc import Mapping

from src.analysis.segments import Segment

POLICY_VERSION = 2

# 1 行目が役割、2 行目からが決まり
POLICY_LINES: tuple[str, ...] = (
    "あなたは、渡された資料と数字が何を意味するかを説明する係です。投資の判断は依頼者が自分で行います。",
    "- 買う・売る・買い増す・持ち続ける、といった行動の推奨や命令は書かない",
    "- 銘柄そのものの評価（良い銘柄・悪い銘柄）や順位付けは書かない",
    "- 下の「2. 事実」に無い数値を使わない。自分で調べない。数値を計算し直さない",
    "- 事実から言えないことは「分からない」と書く。「データ不足」の項目を推測で埋めない",
    "- 図や表は使わず、文章だけで答える",
)

SEGMENT_PURPOSE: Mapping[Segment, str] = {
    Segment.CORE: "配当を受け取りながら、長く持つための枠",
    Segment.ROTATION: "値動きの強い銘柄に乗り、数週から数か月で替えていく枠",
    Segment.MULTIBAGGER: "大きく育つ会社を、数年かけて持つための枠",
}

# 向き（良い・悪い）を、何にとっての向きとして書くか
DIRECTION_BASIS: Mapping[Segment, str] = {
    Segment.CORE: "この枠の目的（配当を受け取り続けること）",
    Segment.ROTATION: "この枠の目的（強い銘柄に乗っていること）",
    Segment.MULTIBAGGER: "この枠の目的（会社が大きく育つこと）",
}
