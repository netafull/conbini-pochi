#!/usr/bin/env python3
"""JSONの読み書きの共通関数。

- read_json: ファイルが無ければ default を返す。ファイルはあるのに JSON として
  読めないとき(壊れている)は、既定値で続けず BrokenJSONError で止める。
  基準ファイル(商品JSON・pending.json)が壊れたまま既定値で進むと、
  「初回検出日が今日に戻る」「商品ページが掃除で消える」といった静かな破損になるため。
- write_json_atomic: 同じディレクトリの一時ファイルに書いてから os.replace で
  置き換える。書き込み途中で落ちても、元のファイルが半端な内容にならない。
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path


class BrokenJSONError(RuntimeError):
    """既存のJSONファイルが壊れていて読めない。メッセージにファイルパスを含む。"""


_MISSING = object()


def read_json(path: Path, default=_MISSING):
    """JSONを読む。ファイルが無いときだけ default を返す(default省略時は FileNotFoundError)。
    壊れていれば BrokenJSONError(パス入り)。"""
    path = Path(path)
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        if default is _MISSING:
            raise
        return default
    try:
        return json.loads(text)
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        raise BrokenJSONError(f"JSONが壊れています: {path} ({e})") from e


def write_text_atomic(path: Path, text: str) -> None:
    """同じディレクトリの一時ファイル経由で os.replace する。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def write_json_atomic(path: Path, data, **dumps_kwargs) -> None:
    """json.dumps(data, **dumps_kwargs) を原子的に書き込む。"""
    write_text_atomic(path, json.dumps(data, **dumps_kwargs))
