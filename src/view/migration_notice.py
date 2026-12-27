"""マイグレーションの突き合わせ結果を、画面の帯へ出す形に変える。

⚠ **文面には「何をすればいいか」を必ず入れる。**状態だけ伝えて手順を伝えないと、
毎回ここを調べ直すことになる（最重要のUX原則「短く・分かりやすく・根拠付きで」）。

⚠ **`UNKNOWN` を「問題なし」に倒さない。**読めなかったこと自体を人へ伝える。
黙って隠すと、まさにこの仕組みが防ごうとしている「静かに壊れる」状態に戻る。
"""

from typing import assert_never

from src.browser.runtime import is_browser
from src.storage.migration_state import MigrationState, MigrationStatus
from src.view.system_notice import SystemNotice, SystemState

# ⚠ `-m alembic upgrade head` にしない。それは market の系統だけを上げ、personal（別の系統）は上げない
# （2026-12-09。personal に p0002 を足したとき、案内どおりに打っても帯が消えないことを実物で確かめた）
UPGRADE_COMMAND = ".\\.venv\\Scripts\\python.exe -m src.storage.migrate"

# ⚠ **どこで実行するかまで書く。**コマンドだけ出しても、別の場所で打つと
# `src` と `alembic.ini` が見つからずに失敗する。
_WHERE = f"プロジェクトのフォルダで {UPGRADE_COMMAND} を実行してください"

_UNAPPLIED_MESSAGE = f"保存の仕組みが未適用です。{_WHERE}"
_UNKNOWN_MESSAGE = f"保存の仕組みの適用状況を確認できませんでした。{_WHERE}"
# ⚠ FOREIGN では upgrade の手順を出さない。未知の版に対しては実行そのものが
# 失敗するので、出すと「試したのに直らない」だけ損をする
_FOREIGN_MESSAGE = (
    "保存したデータの版が、いまのコードにありません。"
    "コードを新しい版へ更新するか、DB の取り違えがないか確かめてください"
)
# ⚠ LEGACY_SPLIT_NEEDED でも upgrade の手順は出さない。空の DB を作らないよう upgrade 側が止まるので、
# 出すと「試したのに直らない」だけ損をする
_LEGACY_SPLIT_MESSAGE = (
    "旧い 1 ファイルの DB（app.db）のままです。"
    "tools/split_db.py で market.db と personal.db に分けてから起動し直してください"
    "（README の「DB は 2 ファイルです」の節）"
)


# ブラウザ（スマホ）では PC のコマンドを打てない。版の違いはアプリの一式が古いか、置き場が古いかなので、再読み込みを案内する
_BROWSER_MESSAGE = "アプリの版と、保存したデータの版が合いません。再読み込みしてください"
_BROWSER_UNKNOWN_MESSAGE = "データの版を確認できません。再読み込みしてください"


def build_migration_notice(state: MigrationState) -> SystemNotice | None:
    """帯に出す通知を作る。問題なければ None（＝帯を出さない）。"""
    if state.status is not MigrationStatus.OK and is_browser():
        unknown = state.status is MigrationStatus.UNKNOWN
        message = _BROWSER_UNKNOWN_MESSAGE if unknown else _BROWSER_MESSAGE
        return SystemNotice(SystemState.ACTION_REQUIRED, message)
    match state.status:
        case MigrationStatus.OK:
            return None
        case MigrationStatus.UNAPPLIED:
            return SystemNotice(SystemState.ACTION_REQUIRED, _UNAPPLIED_MESSAGE)
        case MigrationStatus.FOREIGN:
            return SystemNotice(SystemState.ACTION_REQUIRED, _FOREIGN_MESSAGE)
        case MigrationStatus.UNKNOWN:
            return SystemNotice(SystemState.ACTION_REQUIRED, _UNKNOWN_MESSAGE)
        case MigrationStatus.LEGACY_SPLIT_NEEDED:
            return SystemNotice(SystemState.ACTION_REQUIRED, _LEGACY_SPLIT_MESSAGE)
        case _ as unreachable:
            # MigrationStatus を足したらここで mypy が落ちる
            # （if の連鎖では網羅漏れを拾えない）
            assert_never(unreachable)
