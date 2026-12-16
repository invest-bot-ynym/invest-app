"""FSDS キャッシュの状態遷移（計画 B-3 の Task 5・設計 13-2節の手順0〜8）。

⚠ 手順7（審査）は自動化しない（計画 D6）。`list_quarantined` で一覧できるだけで、
基準の入れ替えは `approve_quarantined` を明示的に呼んだときだけ行う。

⚠ `fetch_to_file` をここから直接呼ばない。`fetch` は
「URL と保存先を受けて保存し、書いたバイト数を返す」関数として呼び出し側が注入する
（テストがネットワークへ出ないようにするため。既定で `fetch_to_file` を包んだものを
使うのは呼び出し側＝CLI の責務）。
"""

import uuid
from collections.abc import Callable
from contextlib import ExitStack
from datetime import datetime
from enum import Enum, auto
from pathlib import Path

from src.market.fsds.archive import check_archive, sha256_of
from src.market.fsds.cache_record import (
    CacheRecord,
    append_history,
    history_path,
    read_record,
    record_path,
    write_record,
)
from src.market.fsds.quarter import Quarter

#: URL と保存先を受けて保存し、書いたバイト数を返す取得関数の型。
FetchFn = Callable[[str, Path], int]


class FetchOutcome(Enum):
    """`ensure_quarter` が返す結果（設計 13-2節の手順0〜8に対応）。"""

    UNCHANGED = auto()  # 手順3: 記録と一致し、そのまま使う
    BASELINE_CREATED = auto()  # 手順0: 初回。2回の取得が一致して基準を作った
    QUARANTINED = auto()  # 手順6: 2回とも新しい SHA で安定 → 隔離
    REPAIRED = auto()  # 手順5: 2回が食い違う → 破損として取り直した


class CacheIntegrityError(Exception):
    """キャッシュの記録と実体が整合しない。取り込みは中止する（計画 B-4a の D11）。"""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


def _zip_path(cache_dir: Path, quarter: Quarter) -> Path:
    return cache_dir / quarter.zip_name()


def _tmp_dir(cache_dir: Path) -> Path:
    path = cache_dir / "tmp"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _quarantine_dir(cache_dir: Path) -> Path:
    path = cache_dir / "quarantine"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _quarantine_zip_path(cache_dir: Path, quarter: Quarter, sha256: str) -> Path:
    return _quarantine_dir(cache_dir) / f"{quarter}_{sha256[:12]}.zip"


#: 手順5 の「破棄して取り直す」の上限（計画 D7）。
#: ⚠ 上限が無いと、上流が不安定なとき無限に取り直す（1回 60〜128MB）。
_MAX_REPAIR_ATTEMPTS = 3


def _quarantine_record_path(cache_dir: Path, quarter: Quarter, sha256: str) -> Path:
    return _quarantine_dir(cache_dir) / f"{quarter}_{sha256[:12]}.json"


def _fetch_to_tmp(
    cache_dir: Path, quarter: Quarter, fetch: FetchFn
) -> tuple[Path, str, int]:
    """1回取得して一時領域へ置き、(パス, SHA-256, バイト数) を返す（手順2）。

    ⚠ **`sha256_of` の失敗でも一時ファイルを残さない**（裁定 R5）。
    呼び出し側の `ExitStack` は**戻り値を受け取ってから**登録するので、
    この関数の中で落ちると届かない。**同型を6箇所塞いで1箇所だけ残すと、
    次に触った人がそこから同じ穴を再発させる。**

    ⚠ `fetch` 自体の失敗はここで扱わなくてよい。`fetch_to_file` は
    失敗したとき `dest` を作らない（成功時の `os.replace` でしか作られない）。
    """
    tmp_path = _tmp_dir(cache_dir) / f"{quarter}.{uuid.uuid4().hex}.zip"
    size = fetch(quarter.zip_url(), tmp_path)
    try:
        sha = sha256_of(tmp_path)
    except OSError:
        tmp_path.unlink(missing_ok=True)
        raise
    return tmp_path, sha, size


def _create_baseline(
    cache_dir: Path, quarter: Quarter, fetch: FetchFn, now: datetime
) -> FetchOutcome:
    """手順0: 2回取得して一致するまで基準を作らない。

    ⚠ 記録が無い初回だけでなく、「記録はあるが信用できない」と判定したときも
    ここを通す（裁定 D16 の判定表の3行目）。同じ手順を2箇所に書くと、
    片方だけ直してもう片方が壊れるため、切り出して両方から呼ぶ。

    ⚠ 一時ファイルの後始末は `ExitStack` へ一括で登録する（裁定 R4）。
    「取得してから `replace`／`unlink` に届くまでの間に例外で抜ける」同型が
    この関数と `ensure_quarter` に計7箇所あり、個別の try/finally では必ず漏れる。
    """
    rec_path = record_path(cache_dir, quarter)
    with ExitStack() as stack:

        def fetch_tmp() -> tuple[Path, str, int]:
            """一時ファイルへ取得し、この `with` を抜けるときの後始末を登録する。

            ⚠ `replace` で移動済みなら `unlink(missing_ok=True)` は何もしない。
            だから正常系の即時 unlink と二重になっても害が無い。
            """
            tmp, sha, size = _fetch_to_tmp(cache_dir, quarter, fetch)
            stack.callback(tmp.unlink, missing_ok=True)
            return tmp, sha, size

        tmp1, sha1, size1 = fetch_tmp()
        tmp2, sha2, _size2 = fetch_tmp()
        if sha1 != sha2:
            # ⚠ 一致しなければ基準を作らない。1〜8 へは入らない。
            tmp1.unlink(missing_ok=True)
            tmp2.unlink(missing_ok=True)
            raise ValueError(
                f"初回の2回取得が一致しません（{quarter}）: {sha1} != {sha2}"
            )
        check = check_archive(tmp1)
        tmp2.unlink(missing_ok=True)
        if not check.ok:
            # ⚠ 壊れた zip を基準にしない（設計 13-2節の冒頭）。
            tmp1.unlink(missing_ok=True)
            raise ValueError(
                f"検査に落ちた zip を基準にできません（{quarter}）: {check.detail}"
            )
        tmp1.replace(_zip_path(cache_dir, quarter))
        write_record(
            rec_path,
            CacheRecord(
                quarter=quarter,
                url=quarter.zip_url(),
                fetched_at=now,
                sha256=sha1,
                size_bytes=size1,
                check_ok=check.ok,
                check_detail=check.detail,
            ),
        )
        return FetchOutcome.BASELINE_CREATED


def _baseline_zip_is_intact(cache_dir: Path, quarter: Quarter, sha256: str) -> bool:
    """正規 zip が実在し、その SHA-256 が記録と一致するか（裁定 D16）。

    ⚠ 実在しないときは SHA を計算しない（開けないファイルを読もうとしない）。
    ⚠ 結果をキャッシュしない・省略しない。省略すると
    「記録だけを信じて実体を確かめない」状態に戻る。
    """
    zip_path = _zip_path(cache_dir, quarter)
    if not zip_path.exists():
        return False
    return sha256_of(zip_path) == sha256


def ensure_quarter(
    cache_dir: Path, quarter: Quarter, *, fetch: FetchFn, now: datetime
) -> FetchOutcome:
    """1四半期を取得し、記録と突き合わせる（設計 13-2節の手順0〜8）。

    ⚠ 記録（メタデータ）だけを信じず、正規 zip の実体も毎回確かめる（裁定 D16）。
    設計 13-2節の冒頭は「壊れたキャッシュを正規として扱うと、再実行しても
    復旧できない」ことを避けよと定める。記録の SHA とだけ突き合わせていると、
    正規 zip が消えていても壊れていても、上流が同じ SHA を返す限り
    `UNCHANGED` を返し続け、何度再実行しても復旧しない。
    ⚠ 記録と zip を原子的に更新することはできない以上、書き込みの途中で落ちる窓は
    必ず残る。窓を狭めるのではなく、入口で不変条件を回復させる（次回の実行が
    自己修復する）ほうが強い、という判断（裁定 D16）。

    ⚠ 一時ファイルの後始末は `ExitStack` へ一括で登録する（裁定 R4）。
    取得後に `replace`／`unlink` へ届く前の例外で 60〜128MB が残る同型が
    多数あり、個別の try/finally を積むと必ずどれかを書き忘れる。
    """
    rec_path = record_path(cache_dir, quarter)
    record = read_record(rec_path)

    if record is None:
        # 手順0: 記録が無い（初回）。
        return _create_baseline(cache_dir, quarter, fetch, now)

    # 手順1〜6 を反復で回す（計画 D7）。
    # ⚠ 再帰にしない。上流が不安定なとき（v2,v3,v4,… と毎回変わる）
    # 上限が無いと無限に潜り、1段ごとに 60〜128MB をダウンロードする。
    # ⚠ 内側の結果を握りつぶさない。取り直した先で隔離になったら
    # QUARANTINED を返す（REPAIRED で隠すと、審査待ちが積まれたことが
    # 呼び出し側へ伝わらない）。
    repaired = False
    with ExitStack() as stack:

        def fetch_tmp() -> tuple[Path, str, int]:
            """一時ファイルへ取得し、この `with` を抜けるときの後始末を登録する。

            ⚠ `replace` で移動済みなら `unlink(missing_ok=True)` は何もしない。
            だから正常系の即時 unlink と二重になっても害が無い。
            """
            tmp, sha, size = _fetch_to_tmp(cache_dir, quarter, fetch)
            stack.callback(tmp.unlink, missing_ok=True)
            return tmp, sha, size

        for _ in range(_MAX_REPAIR_ATTEMPTS):
            # 手順1: 記録が既にあっても、キャッシュヒットで済ませず毎回取得し直す。
            tmp1, sha1, size1 = fetch_tmp()

            # 裁定 D16: SHA を比べる前に、正規 zip の実体を確かめる。
            if not _baseline_zip_is_intact(cache_dir, quarter, record.sha256):
                if sha1 == record.sha256:
                    # 実体は壊れている（または消えている）が、上流は記録どおり。
                    # 今回の取得物で正規 zip を復旧する。
                    tmp1.replace(_zip_path(cache_dir, quarter))
                    return FetchOutcome.REPAIRED
                # 実体も上流も記録と違う＝記録そのものが信用できない。
                # ⚠ 記録を無いものとして手順0 をやり直す（2回取得して一致を確かめ、
                # 検査してから基準を作る）。壊れた記録を基準に残すと、以後の
                # 判定がすべてその記録を土台にしてしまう。
                # ⚠ 手順0 が改めて2回取得するので、今回の取得物は残骸にしない。
                tmp1.unlink(missing_ok=True)
                return _create_baseline(cache_dir, quarter, fetch, now)

            if sha1 == record.sha256:
                # 手順3: 記録と一致 → そのまま使う。
                tmp1.unlink(missing_ok=True)
                # ⚠ 取り直しを経てここへ来たなら、復旧が起きた事実を返す。
                return FetchOutcome.REPAIRED if repaired else FetchOutcome.UNCHANGED

            # 手順4: 記録と不一致 → もう一度取得し、2回の取得結果どうしを突き合わせる。
            # ⚠ 記録と比べるのではなく、新しい取得同士を比べる。
            tmp2, sha2, _size2b = fetch_tmp()
            if sha1 != sha2:
                # 手順5: 2回が一致しない → ローカルの破損または通信の異常。
                # 破棄して取り直す（次の反復へ）。
                tmp1.unlink(missing_ok=True)
                tmp2.unlink(missing_ok=True)
                repaired = True
                continue
            break
        else:
            # ⚠ 上限に達した＝取り直しても安定しない。黙って諦めず、基準も書き換えない。
            raise ValueError(
                f"取り直しても SHA が安定しません（{quarter}）: "
                f"{_MAX_REPAIR_ATTEMPTS}回で打ち切り"
            )

        # 手順6: 2回とも新しい SHA で安定 →「上流改訂の候補」として隔離する。
        # ⚠ 基準（記録・zip）は書き換えない。
        # ⚠ 検査に落ちていても隔離は続ける（計画 D8）。壊れた zip 1件で
        # 取り込み全体を止めない。基準にさせないのは approve_quarantined の役目。
        check = check_archive(tmp1)
        tmp1.replace(_quarantine_zip_path(cache_dir, quarter, sha1))
        tmp2.unlink(missing_ok=True)
        write_record(
            _quarantine_record_path(cache_dir, quarter, sha1),
            CacheRecord(
                quarter=quarter,
                url=quarter.zip_url(),
                fetched_at=now,
                sha256=sha1,
                size_bytes=size1,
                check_ok=check.ok,
                check_detail=check.detail,
            ),
        )
        return FetchOutcome.QUARANTINED


def verified_zip(cache_dir: Path, quarter: Quarter) -> tuple[Path, CacheRecord]:
    """取り込みに使う正規 zip を、記録と実体の両方を確かめてから返す（D11）。

    ⚠ **再取得しない・記録を書き換えない**。取り込みはネットワークへ出ない
    （計画 B-4a の E6）。整合しない四半期があれば、直すのは `ensure_quarter`
    （fsds-fetch）の役目であって、ここでは止めるだけにする。
    ⚠ 記録だけを信じず、実体の SHA-256 を毎回計算する（裁定 D16 の同型）。
    """
    record = read_record(record_path(cache_dir, quarter))
    if record is None:
        raise CacheIntegrityError(f"キャッシュの記録がありません（{quarter}）")
    if not record.check_ok:
        raise CacheIntegrityError(
            f"検査に落ちた記録です（{quarter}）: {record.check_detail}"
        )
    zip_path = _zip_path(cache_dir, quarter)
    if not zip_path.exists():
        raise CacheIntegrityError(f"正規の zip がありません（{quarter}）: {zip_path}")
    actual = sha256_of(zip_path)
    if actual != record.sha256:
        raise CacheIntegrityError(
            f"正規の zip が記録と一致しません（{quarter}）: "
            f"記録 {record.sha256} に対し実体 {actual}"
        )
    return zip_path, record


def list_quarantined(cache_dir: Path) -> list[CacheRecord]:
    """隔離中の記録の一覧（手順7の入口。審査そのものは自動化しない＝計画 D6）。

    ⚠ **記録だけでなく、対応する zip が実在することも確かめる**（裁定 D16 の同型）。
    隔離の本体は zip であって、記録だけ残っていても審査の対象にならない
    （`approve_quarantined` が zip の不在で弾くので、一覧に出しても承認できない）。

    ⚠ **孤児の記録は実際に生まれる。** 承認が `quarantine_zip.replace` の成功後・
    `write_record` の失敗で中断すると、隔離 zip は正規へ移った後なのに
    隔離の記録だけが残る（`unlink` に到達しない）。そのまま一覧へ出すと、
    **消えない候補が出続け、承認しようとするたびに失敗する。**
    """
    quarantine_dir = cache_dir / "quarantine"
    if not quarantine_dir.exists():
        return []
    records = []
    for path in sorted(quarantine_dir.glob("*.json")):
        record = read_record(path)
        if record is None:
            continue
        if not _quarantine_zip_path(cache_dir, record.quarter, record.sha256).exists():
            continue
        records.append(record)
    return records


def approve_quarantined(cache_dir: Path, quarter: Quarter, sha256: str) -> None:
    """審査を通ったときだけ、基準の SHA を更新する（手順8）。

    ⚠ 隔離されていない sha を承認しようとしたら ValueError
    （審査を経ていない版を無条件で採用できてしまうと、審査の意味が無くなる）。
    ⚠ 隔離 zip の SHA-256 を実際に計算して確かめる（裁定 D16）。存在の確認だけでは、
    隔離後に壊れた zip をそのまま基準にしてしまう。
    ⚠ 差し替える前に、旧基準の記録を履歴へ残す（裁定 D15）。
    ⚠ 旧 zip は残さない（1四半期 128MB × 版数。展開物を持たない方針と合わない）。
    ⚠ 履歴の追記は `replace` と `write_record` より先に行う（fail-closed）。
    追記に失敗しても基準は無傷のまま残り、承認をやり直せる。
    """
    quarantine_zip = _quarantine_zip_path(cache_dir, quarter, sha256)
    quarantine_json = _quarantine_record_path(cache_dir, quarter, sha256)
    record = read_record(quarantine_json)
    if record is None or not quarantine_zip.exists():
        raise ValueError(f"隔離されていません（{quarter}, {sha256}）")
    if not record.check_ok:
        # ⚠ 検査に落ちた候補を基準にしない（計画 D8）。
        # 隔離そのものは止めないが、ここを通すと壊れた zip が基準になる
        # （設計 13-2節の冒頭「壊れたキャッシュを正規として扱うと、
        # 再実行しても復旧できない」）。
        raise ValueError(
            f"検査に落ちた候補は承認できません（{quarter}, {sha256}）: "
            f"{record.check_detail}"
        )

    # ⚠ 記録だけを信じず、隔離 zip の実体も確かめる（裁定 D16）。
    # 検査（check_ok）は隔離した時点の結果でしかないので、隔離後に壊れた zip を
    # 基準として採用してしまう（設計 13-2節の冒頭「壊れたキャッシュを正規として
    # 扱うと、再実行しても復旧できない」）。
    # ⚠ 履歴の追記・差し替えより前に確かめる（fail-closed）。
    actual = sha256_of(quarantine_zip)
    if actual != sha256:
        raise ValueError(
            f"隔離中の zip が壊れています（{quarter}）: "
            f"記録 {sha256} に対し実体 {actual}"
        )

    # ⚠ 差し替える前に、旧基準の記録を履歴へ残す（裁定 D15）。
    # 設計 13-2節は「書き換えてしまうと、改訂が起きた事実そのものが消える」ことを
    # 避けよと定める。承認は基準そのものを置き換えるので、ここで残さないと
    # 「いつ・どの SHA から・どの SHA へ変わったか」を後から辿れなくなる。
    # ⚠ 旧 zip は残さない（128MB×版数。D2 で展開物を持たないと決めた判断と合わない）。
    # ⚠ 履歴の追記に失敗したら、基準を差し替えない（fail-closed）。
    #   追記できないまま差し替えると、記録だけが静かに消える。
    previous = read_record(record_path(cache_dir, quarter))
    if previous is not None:
        append_history(history_path(cache_dir, quarter), previous)

    quarantine_zip.replace(_zip_path(cache_dir, quarter))
    write_record(record_path(cache_dir, quarter), record)
    quarantine_json.unlink(missing_ok=True)
