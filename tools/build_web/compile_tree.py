"""フォルダの下の `.py` を `.pyc`（ソースの隣に置く形）にする。Python 3.14 で動かす（標準ライブラリだけ）。

使い方（ビルドが Python 3.14 で呼ぶ。`bundle.python314()`）:
    python -I compile_tree.py <フォルダ> <実行時のパスの前置き>

- 時刻を含めない（`unchecked-hash`）。同じソースから、いつ・どこで作っても同じバイト列になる。
- `.pyc` に書く元のファイル名（`co_filename`）は `<前置き>/<フォルダからの相対パス>` にする。
  作業フォルダの場所（ビルドごとに違う）を `.pyc` に残さないため。
- 標準出力に 1 行ずつ `OK <相対パス>` か `FAIL <相対パス>`（コンパイルできなかったもの）を出す。
  終了コードは常に 0（失敗の扱いは呼び出し側が決める）。
- `.py` は消さない（呼び出し側が、`.pyc` のあるものを入れずに配る）。
"""

import py_compile
import sys
from pathlib import Path


def main(argv: list[str]) -> int:
    root = Path(argv[1])
    prefix = argv[2].rstrip("/")
    for source in sorted(root.rglob("*.py")):
        rel = source.relative_to(root).as_posix()
        try:
            py_compile.compile(
                str(source),
                cfile=str(source.with_suffix(".pyc")),
                dfile=f"{prefix}/{rel}",
                doraise=True,
                invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH,
            )
        except (py_compile.PyCompileError, SyntaxError, ValueError):
            print(f"FAIL {rel}")
        else:
            print(f"OK {rel}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
