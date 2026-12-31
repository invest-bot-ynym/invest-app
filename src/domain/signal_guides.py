"""合図の説明の文（作り直し② C 部 Task 12）。

決まりの文は持たない（今の設定値の入った `src/view/signal_text.rule_text` を使う）。
`rules_version` は、この説明を見直した時点の合図の決まりの版。`src.analysis.signals.RULES_VERSION` を
写さずに文字で書く（決まりの版が上がったのに説明を見直していないことが、画面で分かるように）。
"""

from collections.abc import Mapping
from dataclasses import dataclass

from src.analysis.signals import SignalKind


@dataclass(frozen=True)
class SignalGuide:
    reason: str
    miss: str  # 外れ
    tested: str | None  # 過去のデータでの試し（`guides.json` の名前）。無ければ None
    rules_version: str
    result: str | None = None  # 試した結果を数字でなく文で出すとき（`tested` が None のときだけ使う）


_THESIS_MISS = "型の値は仮のままです。見張るのは会社全体の数字で、選んだ事業の数字ではありません"
# 試し T5。差がごくわずかなので、数字を並べず文で書く
_BROKEN_RESULT = (
    "過去のデータの試しでは、当たった会社がその後に負けやすいとは確かめられていません。"
    "判定できた会社の多くが、1 年ほどの間に当たりました"
)
# 試し E5・E6（docs/research/2026-12-31-analysis-review.md の 3 節）
_VTI_LAG_RESULT = (
    "過去の株価の試しでは、この合図の後も市場全体に負け続けるとは確かめられていません。"
    "今も上場している銘柄だけで試しました"
)
_STALLED_RESULT = (
    "過去 2 年の決算の試しでは、売上が 15% 以上伸びていた会社の半分ほどが、1 年後に売上の線を下回りました。"
    "珍しい合図ではありません"
)
_VERSION = "signals-1"
_LINE_TRIAL = "T6"  # 損切りと利益を守る線は、同じ試し

GUIDES: Mapping[SignalKind, SignalGuide] = {
    SignalKind.STOP: SignalGuide(
        reason="1 回の損が大きくなる前に手放して、次の銘柄に回すため",
        miss="線を割った後に戻ることがあります。一晩で大きく下げると、線より下で売ることになります",
        tested=_LINE_TRIAL,
        rules_version=_VERSION,
    ),
    SignalKind.TRAIL: SignalGuide(
        reason="上がった後に下げ始めたとき、出ている利益の多くを残すため",
        miss="上がる途中の一時的な下げでも出ます。売った後に、また上がることがあります",
        tested=_LINE_TRIAL,
        rules_version=_VERSION,
    ),
    SignalKind.TIMEOUT: SignalGuide(
        reason="動かない銘柄を長く持ち続けないため。売りの決まりではなく、見直すきっかけです",
        miss="合図の後に上がり始めることがあります",
        tested="T1",
        rules_version=_VERSION,
    ),
    SignalKind.DRAWDOWN: SignalGuide(
        reason="大きく下げたときに、投資理由がまだ成り立つかを確かめるため。売りの決まりではありません",
        miss="この幅の下げは、大きく育った銘柄でもよく起きます",
        tested="T3",
        rules_version=_VERSION,
    ),
    SignalKind.GROWTH_WORSE: SignalGuide(
        reason="10 倍になった銘柄を調べた研究で、利益が資産より速く伸びていたため",
        miss="大きな買収や設備投資をした年にも出ます",
        tested=None,
        rules_version=_VERSION,
    ),
    SignalKind.VTI_LAG: SignalGuide(
        reason="市場全体の ETF に負け続けているなら、持ち続ける理由を確かめるため",
        miss="長く負けた後に伸びる銘柄もあります",
        tested=None,
        rules_version=_VERSION,
        result=_VTI_LAG_RESULT,
    ),
    SignalKind.DIVIDEND_CUT: SignalGuide(
        reason="core は配当を受け取り続けるための枠で、減配はその前提が変わったことを示すため",
        miss=(
            "会社の一部を切り離したとき（スピンオフ）を、減配と数えることがあります。"
            "年の合計が増えた年の、第 4 四半期だけの減配は見落とします"
        ),
        tested=None,
        rules_version=_VERSION,
    ),
    SignalKind.THESIS_BROKEN: SignalGuide(
        reason="仮説の見込みが崩れていないかを、会社全体の数字で確かめるため",
        miss=_THESIS_MISS,
        tested=None,
        rules_version=_VERSION,
        result=_BROKEN_RESULT,
    ),
    SignalKind.THESIS_STALLED: SignalGuide(
        reason="仮説の見込みどおりに数字が進んでいるかを確かめるため",
        miss=_THESIS_MISS,
        tested=None,
        rules_version=_VERSION,
        result=_STALLED_RESULT,
    ),
}
