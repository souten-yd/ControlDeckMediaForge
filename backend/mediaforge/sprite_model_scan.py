"""SpriteKiln の YAML を実行前に検査する小さな門（spritekiln の venv の Python で `-I` 付きで動かす）。

core の venv には PyYAML を入れない。検査は専用 venv 側で行い、stdout に JSON を 1 つ返す。
拒否するもの: 複数文書・エイリアス（YAML 爆弾）・過大な節の数と深さ・ホストのファイルを指し得る参照
（palette / extends / use.kit は英数字の「名前」だけ。review.background は不可。パスは不可）。
標準ライブラリと PyYAML 以外を import しない。
"""

from __future__ import annotations

import json
import re
import sys

import yaml

NAME = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
MAX_NODES = 40000
MAX_DEPTH = 40


def scan(text: str) -> str | None:
    """問題があれば 1 行の理由、無ければ None。"""
    nodes = 0
    depth = 0
    documents = 0
    try:
        for event in yaml.parse(text):
            if isinstance(event, yaml.AliasEvent):
                return "YAML aliases (*name) are not allowed"
            if isinstance(event, yaml.DocumentStartEvent):
                documents += 1
                if documents > 1:
                    return "only one YAML document is allowed"
            if isinstance(event, (yaml.MappingStartEvent, yaml.SequenceStartEvent)):
                depth += 1
                if depth > MAX_DEPTH:
                    return "YAML is nested too deeply"
            elif isinstance(event, (yaml.MappingEndEvent, yaml.SequenceEndEvent)):
                depth -= 1
            if isinstance(event, (yaml.ScalarEvent, yaml.MappingStartEvent, yaml.SequenceStartEvent)):
                nodes += 1
                if nodes > MAX_NODES:
                    return "YAML is too large"
        data = yaml.safe_load(text)
    except yaml.YAMLError:
        return None  # 構文の誤りは spritekiln validate が file:line:column 付きで返す
    return _walk(data, "")


def _check_name(where: str, entry: object) -> str | None:
    if not isinstance(entry, str) or not NAME.fullmatch(entry):
        return f"{where}: only a plain name is allowed here (letters, digits, _ and -), not a path"
    return None


def _walk(data: object, _path: str) -> str | None:
    """ファイルを指し得る場所だけを見る（部品や材質が palette・kit という名前でも誤検知しない）。"""
    if not isinstance(data, dict):
        return None
    for key in ("palette", "extends"):
        value = data.get(key)
        if value is not None:
            for entry in value if isinstance(value, list) else [value]:
                problem = _check_name(key, entry)
                if problem:
                    return problem
    uses = data.get("use")
    if isinstance(uses, list):
        for index, use in enumerate(uses):
            if isinstance(use, dict) and "kit" in use:
                problem = _check_name(f"use[{index}].kit", use["kit"])
                if problem:
                    return problem
    review = data.get("review")
    if isinstance(review, dict) and review.get("background") is not None:
        return "review.background is not allowed (no image files)"
    if "kit" in data and not isinstance(data.get("kit"), dict):
        return _check_name("kit", data.get("kit"))
    return None


NAME_FIELD = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
MAX_SIZE = 256
MAX_CLIPS = 24
MAX_FRAMES = 64


def limits(text: str) -> tuple[str | None, str | None]:
    """（名前, 理由）。名前は出力ファイル名に使うので厳しく見る。描画の量を上限で抑える。"""
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError:
        return None, None
    if not isinstance(data, dict):
        return None, None  # 形の誤りは spritekiln validate が答える
    name = data.get("name")
    if not isinstance(name, str) or not NAME_FIELD.fullmatch(name):
        return None, "name: required, letters, digits, _ and - only (up to 40 characters)"
    size = data.get("size")
    if isinstance(size, int) and not isinstance(size, bool) and not 8 <= size <= MAX_SIZE:
        return name, f"size must be within 8..{MAX_SIZE}"
    clips = data.get("animations")
    if isinstance(clips, dict):
        if len(clips) > MAX_CLIPS:
            return name, f"too many animations (up to {MAX_CLIPS})"
        for clip, body in clips.items():
            if not isinstance(body, dict):
                continue
            frames = body.get("frames")
            keys = body.get("keys")
            if isinstance(frames, int) and not isinstance(frames, bool) and frames > MAX_FRAMES:
                return name, f"animations.{clip}.frames is over {MAX_FRAMES}"
            if isinstance(keys, list) and len(keys) > MAX_FRAMES:
                return name, f"animations.{clip}.keys is over {MAX_FRAMES}"
    return name, None


def main() -> int:
    text = open(sys.argv[1], encoding="utf-8").read()
    reason = scan(text)
    name = None
    if reason is None:
        name, reason = limits(text)
    print(json.dumps({"ok": reason is None, "error": reason, "name": name}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
