#!/usr/bin/env bash
# 置き場①（配置用リポジトリの gh-pages）へ書く。計画: docs/plans/2026-12-12-browser-runtime-p3.md Task 12。
#
# 使い方: bash deploy/pages_write.sh <app|data> <フォルダ>
#   app  : <フォルダ>（`python -m tools.build_web` の site）の、`data/` 以外で置き換える。今の `data/` は残す
#   data : <フォルダ>/data/（`python -m tools.build_data` の出力）で `data/` だけを置き換える。残すのは
#          新しい manifest の data_id のフォルダと、置き換える前の manifest の data_id のフォルダだけ
#   どちらも、今の公開データの市場の版（manifest の `schema_head`）が <フォルダ>/data/manifest.json の版と違えば、
#   今の公開データは写さない（新しいアプリは読めず、許可リストも違うので、下の検査で必ず止まる）。市場の版が変わる配布は
#   app → data の順にする。data を書くまでの間、アプリは「まだこのアプリの版になっていません」と出す
#
# 手順: 今の gh-pages を浅く取り（無ければ空）、先頭の commit を控える → 新しい木を、今の木から必要な部分を
# 写して作る（消す操作は無い）→ 組み上がった木を検査する（`check_public_tree(…, allow_previous=True)` と
# `check_site_tree`。外れたら送らずに止まる）→ 親の無い 1 コミットにして、控えた commit が先頭のときだけ上書きで送る
# （`--force-with-lease`。gh-pages が無かった初回は、無いことを条件にする）。拒まれたら最初からやり直す（3 回まで）。
# app と data は同じ gh-pages に書くので、ワークフローは同じ concurrency の組（pages-write）で順に動かす。
# 写す前に、入力のフォルダにリンク（ジャンクションを含む）があれば止める。commit の前に、組んだ木の全ファイルと
# git が見ているファイル（ls-files）が同じことを確かめる（`.gitignore` などで落ちたものがあれば止める）。
#
# 環境変数（ワークフローは PAGES_TOKEN だけを渡す。ほかは既定のまま）:
#   PAGES_TOKEN   あれば、送り先への認証に使う（Actions は github.token）。ログには出さない
#   PAGES_REMOTE  送り先（既定 https://github.com/$GITHUB_REPOSITORY.git。試験は裸のリポジトリを渡す）
#   PAGES_BRANCH  送り先のブランチ（既定 gh-pages）
#   PAGES_PYTHON  検査に使う Python（既定 python）
#   PAGES_WORK    作業用のフォルダ（まだ無いパス。既定は $RUNNER_TEMP か $TMPDIR の下に作る）
# 作業用のフォルダは消さずに残す（ランナーのジョブの一時の場所は、ジョブの終わりに捨てられる）。
set -euo pipefail

usage() {
  echo "使い方: pages_write.sh <app|data> <フォルダ>" >&2
  exit 2
}

[ "$#" -eq 2 ] || usage
mode="$1"
folder="$2"
case "$mode" in
  app | data) ;;
  *) usage ;;
esac
[ -d "$folder" ] || { echo "フォルダが無い: $folder" >&2; exit 2; }
folder="$(cd "$folder" && pwd)"

branch="${PAGES_BRANCH:-gh-pages}"
remote="${PAGES_REMOTE:-}"
if [ -z "$remote" ]; then
  [ -n "${GITHUB_REPOSITORY:-}" ] || { echo "PAGES_REMOTE も GITHUB_REPOSITORY も無い" >&2; exit 2; }
  remote="https://github.com/${GITHUB_REPOSITORY}.git"
fi
py="${PAGES_PYTHON:-python}"
script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
repo_root="$(cd "$script_dir/.." && pwd)"

if [ "$mode" = app ]; then
  [ -f "$folder/index.html" ] || { echo "$folder に index.html が無い（app の一式ではない）" >&2; exit 2; }
else
  [ -f "$folder/data/manifest.json" ] || { echo "$folder/data/manifest.json が無い（data の出力ではない）" >&2; exit 2; }
fi

# 入力のフォルダにリンク（シンボリックリンク・Windows のジャンクション）があれば、写す前に止める。
# `cp -a` はジャンクションを辿り、リンク先の中身を普通のファイルとして写してしまうため。
# $1 = 見るフォルダ、$2 以降 = そのフォルダの直下で見ない名前（app で写さない `.git`・`data`）
check_no_links() {
  "$py" - "$@" <<'PY'
import os
import sys
from pathlib import Path

root = Path(sys.argv[1])
skip_top = set(sys.argv[2:])


def is_link(path: Path) -> bool:
    return path.is_symlink() or path.is_junction()


def stop(path: Path) -> None:
    try:
        shown = path.relative_to(root).as_posix() or root.name
    except ValueError:
        shown = path.name
    print(f"リンクがある（写さずに止めた）: {shown}", file=sys.stderr)
    raise SystemExit(1)


if is_link(root):
    stop(root)
for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
    here = Path(dirpath)
    if here == root:
        dirnames[:] = [name for name in dirnames if name not in skip_top]
    for name in dirnames:
        if is_link(here / name):
            stop(here / name)
    for name in filenames:
        if is_link(here / name):
            stop(here / name)
PY
}

if [ "$mode" = app ]; then
  check_no_links "$folder" .git data || exit 1
else
  check_no_links "$folder/data" || exit 1
fi

work="${PAGES_WORK:-}"
if [ -z "$work" ]; then
  work="$(mktemp -d "${RUNNER_TEMP:-${TMPDIR:-/tmp}}/pages-write.XXXXXX")"
else
  [ ! -e "$work" ] || { echo "PAGES_WORK は、まだ無いパスにする: $work" >&2; exit 2; }
  mkdir -p "$work"
fi

auth=""
if [ -n "${PAGES_TOKEN:-}" ]; then
  # secret そのものは自動で伏せられるが、base64 にした値は伏せられないので明示する
  auth="$(printf 'x-access-token:%s' "$PAGES_TOKEN" | base64 | tr -d '\n')"
  # Actions の中だけ（外で出すと、base64 にしたトークンがそのまま出力に残る）
  if [ "${GITHUB_ACTIONS:-}" = "true" ]; then
    echo "::add-mask::${auth}"
  fi
fi

git_remote() {
  if [ -n "$auth" ]; then
    git -c "http.extraheader=AUTHORIZATION: basic ${auth}" "$@"
  else
    git "$@"
  fi
}

# 木の検査。外れたら 1 を返す（送らない）。cwd を repo_root にして tools.build_data を import する
check_tree() {
  (cd "$repo_root" && "$py" - "$1" <<'PY'
import sys
from pathlib import Path

from tools.build_data.allowlist import check_public_tree, check_site_tree

root = Path(sys.argv[1])
try:
    check_public_tree(root, allow_previous=True)
    check_site_tree(root)
except ValueError as exc:
    print(f"検査で止めた（送らない）: {exc}", file=sys.stderr)
    raise SystemExit(1)
PY
  )
}

# 作った木の全ファイル（`.git` を除く）と、git が見ているファイル（`git ls-files`）が同じことを確かめる。
# `.gitignore`・`info/exclude`・入れ子の `.git` などで git が黙って落とすものがあれば、送らずに止める
# （落ちたまま送ると、壊れたサイトが公開される）。`publish_site.push_tree` の同じ検査と同じ考え方
check_git_view() {
  "$py" - "$1" <<'PY'
import os
import subprocess
import sys
from pathlib import Path

root = Path(sys.argv[1])
done = subprocess.run(
    ["git", "-C", str(root), "ls-files", "-z"], capture_output=True, check=False
)
if done.returncode != 0:
    print("git ls-files に失敗した（送らずに止めた）", file=sys.stderr)
    raise SystemExit(1)
tracked = {raw.decode("utf-8", "replace") for raw in done.stdout.split(b"\0") if raw}
actual = set()
for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
    here = Path(dirpath)
    if here == root and ".git" in dirnames:
        dirnames.remove(".git")
    for name in filenames:
        actual.add((here / name).relative_to(root).as_posix())
dropped = sorted(actual - tracked)
missing = sorted(tracked - actual)
if dropped or missing:
    sample = ", ".join((dropped or missing)[:3])
    print(
        f"git が見ているファイルと木のファイルが違う（git が落とした {len(dropped)} 件・木に無い {len(missing)} 件。例: {sample}）。送らずに止めた",
        file=sys.stderr,
    )
    raise SystemExit(1)
PY
}

# manifest.json の data_id を出す（16 進の文字だけ。読めなければ 1）
manifest_id() {
  "$py" - "$1" <<'PY'
import json
import re
import sys

try:
    with open(sys.argv[1], "rb") as stream:
        body = json.loads(stream.read(4 * 1024 * 1024).decode("utf-8"))
    data_id = body["data_id"]
    if not isinstance(data_id, str) or not re.fullmatch(r"[0-9a-f]{1,64}", data_id):
        raise ValueError
except (OSError, ValueError, KeyError, TypeError):
    raise SystemExit(1)
print(data_id)
PY
}

# 2 つの manifest.json の `schema_head`（市場の版）が、どちらも読めて違うときだけ 0。読めなければ 1（判断は後の検査に任せる）
other_version() {
  "$py" - "$1" "$2" <<'PY'
import json
import sys

heads = []
for path in sys.argv[1:3]:
    try:
        with open(path, "rb") as stream:
            head = json.loads(stream.read(4 * 1024 * 1024).decode("utf-8"))["schema_head"]
    except (OSError, ValueError, KeyError, TypeError):
        raise SystemExit(1)
    if not isinstance(head, str) or not head:
        raise SystemExit(1)
    heads.append(head)
raise SystemExit(0 if heads[0] != heads[1] else 1)
PY
}

# $1 の直下のものを $2 へ写す（`.git`・`data` とその別名は除く。除くものは $3 以降）
copy_top() {
  local src="$1" dst="$2"
  shift 2
  local entry name skip x
  while IFS= read -r -d '' entry; do
    name="$(basename "$entry")"
    skip=0
    for x in "$@"; do
      [ "$name" = "$x" ] && skip=1
    done
    [ "$skip" -eq 1 ] || cp -a "$entry" "$dst/"
  done < <(find "$src" -mindepth 1 -maxdepth 1 -print0)
}

# 1 回の試み。0=送れた / 75=取れなかった・拒まれた（やり直す）/ ほか=止める
attempt_once() {
  local n="$1"
  local dir="$work/attempt-$n"
  local old="$dir/old" new="$dir/new"
  local expected="" lsrc=0
  mkdir -p "$old" "$new"
  git -C "$old" init -q
  git -C "$old" config core.autocrlf false

  git_remote ls-remote --exit-code --heads "$remote" "refs/heads/$branch" >/dev/null 2>"$dir/ls.err" || lsrc=$?
  case "$lsrc" in
    0)
      git_remote -C "$old" fetch -q --depth 1 "$remote" "refs/heads/$branch" || exit 75
      expected="$(git -C "$old" rev-parse FETCH_HEAD)"
      git -C "$old" checkout -q --detach FETCH_HEAD || exit 75
      ;;
    2) ;; # gh-pages がまだ無い（初回）
    *)
      cat "$dir/ls.err" >&2
      exit 75
      ;;
  esac

  if [ "$mode" = app ]; then
    copy_top "$folder" "$new" .git data
    if other_version "$folder/data/manifest.json" "$old/data/manifest.json"; then
      echo "今の公開データは、このアプリと市場の版が違うので残さない（毎日の処理が作り直すまで、アプリは開かない）"
    elif [ -d "$old/data" ]; then
      cp -a "$old/data" "$new/"
    fi
  else
    local new_id prev_id=""
    new_id="$(manifest_id "$folder/data/manifest.json")" || { echo "$folder/data/manifest.json の data_id を読めない" >&2; exit 1; }
    [ -d "$folder/data/$new_id" ] || { echo "$folder/data/$new_id（manifest の data_id のフォルダ）が無い" >&2; exit 1; }
    copy_top "$old" "$new" .git data
    mkdir -p "$new/data"
    if other_version "$folder/data/manifest.json" "$old/data/manifest.json"; then
      echo "前の公開データは、市場の版が違うので残さない"
    elif [ -f "$old/data/manifest.json" ]; then
      prev_id="$(manifest_id "$old/data/manifest.json")" || prev_id=""
    fi
    cp -a "$folder/data/manifest.json" "$new/data/"
    cp -a "$folder/data/$new_id" "$new/data/"
    if [ -n "$prev_id" ] && [ "$prev_id" != "$new_id" ] && [ -d "$old/data/$prev_id" ]; then
      cp -a "$old/data/$prev_id" "$new/data/"
    fi
  fi

  check_tree "$new" || exit 1

  git -C "$new" init -q -b "$branch"
  git -C "$new" config core.autocrlf false
  git -C "$new" -c core.excludesFile= add -A
  check_git_view "$new" || exit 1
  git -C "$new" -c user.name=invest-bot-ynym -c user.email=invest-bot-ynym@users.noreply.github.com \
    -c commit.gpgsign=false commit -q -m "pages: ${mode} (run ${GITHUB_RUN_ID:-local})"

  # 控えた commit が先頭のときだけ上書きする（初回は expected が空＝gh-pages が無いことが条件）
  git_remote -C "$new" push -q "--force-with-lease=${branch}:${expected}" "$remote" "HEAD:refs/heads/${branch}" || exit 75
  echo "送った: ${mode}（commit $(git -C "$new" rev-parse --short HEAD)・${n} 回目）"
}

max_attempts=3
n=1
while :; do
  set +e
  ( set -e; attempt_once "$n" )
  rc=$?
  set -e
  if [ "$rc" -eq 0 ]; then
    exit 0
  fi
  if [ "$rc" -ne 75 ]; then
    echo "pages_write を止めた（終了コード ${rc}）" >&2
    exit "$rc"
  fi
  if [ "$n" -ge "$max_attempts" ]; then
    echo "pages_write: ${max_attempts} 回やり直しても送れなかった" >&2
    exit 1
  fi
  echo "送れなかった（先に別の書き込みが入った・取れなかった）。最初からやり直す（${n}/${max_attempts}）" >&2
  n=$((n + 1))
done
