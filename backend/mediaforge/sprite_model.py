"""SpriteKiln（YAML の 3D モデル → 8 方向／横向きのドット絵）の裏方。CPU だけ・モデルなし・同じ入力なら同じ画素。

専用の venv（runtimes/spritekiln/.venv。`./mf.sh env build spritekiln`）の spritekiln CLI を、配列引数・
固定の作業フォルダ・上限つきで呼ぶ。YAML は文字列で受け、ホストのパスは受けない（参照は名前だけ。
検査は sprite_model_scan.py）。入口は validate / render / review / schema / examples の 5 つ。
出力の登録は sprite_outputs.render_model_assets（1 つの出口）。
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import signal
import subprocess
import tempfile
from typing import Any

from .config import REPOSITORY_ROOT
from .sprite_runtime import KILN_ROOT as RUNTIME_ROOT
PYTHON = RUNTIME_ROOT / ".venv" / "bin" / "python"
SCAN_SCRIPT = REPOSITORY_ROOT / "backend" / "mediaforge" / "sprite_model_scan.py"  # bundle は同じ相対位置へ同梱
EXAMPLES_DIR = REPOSITORY_ROOT / "vendor" / "spritekiln-examples"
TEMPLATES_DIR = REPOSITORY_ROOT / "creative" / "spritekiln"  # MediaForge 自作の見本（vendor は固定の版なので別に置く）
EXPECTED_VERSION = "0.4.0"

MAX_YAML_BYTES = 128 * 1024
MAX_REPLY_BYTES = 512 * 1024
MAX_THREADS = "4"  # 重い CPU の並列は 4 までに抑える
DIRECTIONS = ("s", "se", "e", "ne", "n", "nw", "w", "sw")
DOC_TOPICS = ("spec", "modeling", "animation", "workflow", "art-direction", "recipe", "style", "splash-to-model")
NAME = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
LOCATION = re.compile(r"^(?:(?P<level>error|warning):\s*)?(?P<file>[^\s:]+):(?P<line>\d+):(?P<column>\d+):\s*(?P<message>.*)$")


class ModelError(RuntimeError):
    code = "model_failed"


class ModelUnavailable(ModelError):
    code = "model_runtime_missing"


class ModelInvalid(ModelError):
    code = "invalid_model_spec"


def _scrub(text: str, *roots: Path) -> str:
    for root in roots:
        text = text.replace(str(root), "<work>")
    return text


def _run(args: list[str], *, cwd: Path, timeout: float) -> tuple[int, str, str]:
    if not PYTHON.is_file():
        raise ModelUnavailable("SpriteKiln runtime is missing; install it from the 2D game assets screen or run ./mf.sh env build spritekiln")
    env = {
        "PATH": "/usr/bin:/bin", "HOME": str(cwd), "PYTHONHASHSEED": "0", "NO_COLOR": "1",
        "NUMBA_CACHE_DIR": str(RUNTIME_ROOT / ".numba-cache"), "NUMBA_NUM_THREADS": MAX_THREADS,
        "OMP_NUM_THREADS": MAX_THREADS, "OPENBLAS_NUM_THREADS": MAX_THREADS,
    }
    try:
        proc = subprocess.Popen(  # noqa: S603 - 配列引数・固定の実行ファイル
            [str(PYTHON), "-I", *args], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            cwd=cwd, env=env, start_new_session=True,
        )
    except OSError as exc:
        raise ModelError("spritekiln failed to start") from exc
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        os.killpg(proc.pid, signal.SIGKILL)
        proc.communicate()
        raise ModelError("spritekiln timed out") from exc
    decode = lambda b: b[:MAX_REPLY_BYTES].decode("utf-8", "replace")  # noqa: E731
    return proc.returncode, decode(out), decode(err)


def version() -> str:
    with tempfile.TemporaryDirectory(prefix="mf-kiln-") as work:
        _, out, _ = _run(["-m", "spritekiln", "--version"], cwd=Path(work), timeout=30)
    return out.strip()


def _prepare(yaml_text: str, work: Path) -> tuple[Path, str]:
    """YAML を作業フォルダへ書く。検査（形・参照・量）に通らなければ ModelInvalid。"""
    if not isinstance(yaml_text, str) or not yaml_text.strip():
        raise ModelInvalid("yaml is required")
    if len(yaml_text.encode("utf-8")) > MAX_YAML_BYTES:
        raise ModelInvalid(f"yaml is over {MAX_YAML_BYTES // 1024} KiB")
    if "\x00" in yaml_text:
        raise ModelInvalid("yaml contains a NUL byte")
    spec_dir = work / "spec"
    spec_dir.mkdir()
    path = spec_dir / "model.yaml"
    path.write_text(yaml_text, encoding="utf-8")
    code, out, err = _run([str(SCAN_SCRIPT), str(path)], cwd=work, timeout=30)
    try:
        verdict = json.loads(out)
    except json.JSONDecodeError as exc:
        raise ModelError(_scrub(err, work)[-300:] or "scan failed") from exc
    if not verdict.get("ok"):
        raise ModelInvalid(str(verdict.get("error")))
    name = verdict.get("name")
    if not isinstance(name, str):
        # 構文の誤り。validate に file:line:column で答えさせる
        return path, "model"
    return path, name


def _items(text: str, work: Path) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for line in _scrub(text, work).splitlines():
        line = line.strip().replace("model.yaml", "model.yaml")
        match = LOCATION.match(line)
        if match:
            items.append({"level": match["level"] or "error", "line": int(match["line"]),
                          "column": int(match["column"]), "message": match["message"][:400]})
        elif line.startswith(("error:", "warning:")):
            level, _, message = line.partition(":")
            items.append({"level": level, "line": None, "column": None, "message": message.strip()[:400]})
    return items


def validate(yaml_text: str, *, timeout: float = 60.0) -> dict[str, Any]:
    """YAML を検査する。エラーは line・column つき（file は model.yaml 固定）。"""
    with tempfile.TemporaryDirectory(prefix="mf-kiln-") as work_name:
        work = Path(work_name)
        try:
            path, _ = _prepare(yaml_text, work)
        except ModelInvalid as exc:
            return {"ok": False, "errors": [{"level": "error", "line": None, "column": None, "message": str(exc)}],
                    "warnings": [], "summary": None}
        code, out, err = _run(["-m", "spritekiln", "validate", str(path)], cwd=work, timeout=timeout)
    combined = [i for i in _items(out + "\n" + err, work)]
    errors = [i for i in combined if i["level"] == "error"]
    warnings = [i["message"] if i["line"] is None else i for i in combined if i["level"] == "warning"]
    summary = next((ln[3:].strip() for ln in out.splitlines() if ln.startswith("OK:")), None)
    if code != 0 and not errors:
        errors = [{"level": "error", "line": None, "column": None,
                   "message": _scrub((err or out).strip(), work)[-400:] or "validation failed"}]
    return {"ok": code == 0 and not errors, "errors": errors, "warnings": warnings, "summary": summary}


def _dir_args(directions: list[str] | None, animations: list[str] | None) -> list[str]:
    args: list[str] = []
    if directions:
        if any(d not in DIRECTIONS for d in directions):
            raise ModelInvalid(f"directions must be among {', '.join(DIRECTIONS)}")
        args += ["--dirs", ",".join(directions)]
    if animations:
        if any(not NAME.fullmatch(a) for a in animations):
            raise ModelInvalid("animation names must be plain names")
        args += ["--anims", ",".join(animations)]
    return args


def render(
    yaml_text: str, out_dir: Path, *, directions: list[str] | None = None, animations: list[str] | None = None,
    size: int | None = None, draft: bool = False, timeout: float = 900.0,
) -> dict[str, Any]:
    """YAML を描き、out_dir（存在しない）へ書く。返事: 名前・出力フォルダ・QA・時間。"""
    if size is not None and not 8 <= size <= 256:
        raise ModelInvalid("size must be within 8..256")
    out_dir = Path(os.path.abspath(out_dir))
    if out_dir.exists():
        raise ModelError("output directory must not exist")
    out_dir.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="mf-kiln-") as work_name:
        work = Path(work_name)
        path, name = _prepare(yaml_text, work)
        args = ["-m", "spritekiln", "render", str(path), "-o", str(work / "out"), "--jobs", "2",
                *_dir_args(directions, animations)]
        if size:
            args += ["--size", str(size)]
        if draft:
            args.append("--draft")
        code, out, err = _run(args, cwd=work, timeout=timeout)
        if code != 0:
            raise ModelInvalid(_scrub((err or out).strip(), work)[-600:] or "render failed")
        produced = work / "out"
        if not produced.is_dir():
            raise ModelError("render produced nothing")
        qa: dict[str, Any] = {}
        qa_file = produced / "qa.json"
        if qa_file.is_file():
            try:
                qa = json.loads(qa_file.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                qa = {}
        warnings = [ln.strip()[len("warning:"):].strip() for ln in (out + err).splitlines() if ln.strip().startswith("warning:")]
        timing = next((ln.strip().split(" -> ")[0] for ln in out.splitlines() if " frames in " in ln), "")
        produced.rename(out_dir)
    return {"name": name, "directory": out_dir, "qa": qa, "warnings": warnings, "log": timing, "draft": draft}


def compare(yaml_text: str, reference_png: bytes, *, direction: str = "e", animation: str | None = None,
            frame: int | None = None, pitch_correction: bool = True, timeout: float = 300.0) -> dict[str, Any]:
    """モデルの描画を参照画像と並べて比べる（`spritekiln ref compare`）。返事: 比較シート PNG・IoU・数値の所見。

    pitch_correction=False は、参照を人型の正面図のカメラ傾き（cos(pitch)）で縮めずにそのまま比べる。
    傾きのあるカメラの spec に真横の参照を当てるときに切る。view: side の spec は傾きが 0 で、元から縮めない。"""
    if direction not in DIRECTIONS:
        raise ModelInvalid(f"direction must be among {', '.join(DIRECTIONS)}")
    if animation is not None and not NAME.fullmatch(animation):
        raise ModelInvalid("animation name must be a plain name")
    if frame is not None and not 0 <= frame <= 999:
        raise ModelInvalid("frame must be within 0..999")
    with tempfile.TemporaryDirectory(prefix="mf-kiln-") as work_name:
        work = Path(work_name)
        path, _ = _prepare(yaml_text, work)
        reference = work / "reference.png"
        reference.write_bytes(reference_png)
        args = ["-m", "spritekiln", "ref", "compare", str(path), str(reference), "--dir", direction,
                "-o", str(work / "cmp")]
        if animation:
            args += ["--anim", animation]
        if frame is not None:
            args += ["--frame", str(frame)]
        if not pitch_correction:
            args.append("--no-pitch-correction")
        code, out, err = _run(args, cwd=work, timeout=timeout)
        if code != 0:
            raise ModelInvalid(_scrub((err or out).strip(), work)[-600:] or "compare failed")
        sheet = work / "cmp" / f"compare_{direction}.png"
        data = work / "cmp" / f"compare_{direction}.json"
        if not sheet.is_file():
            raise ModelError("compare produced no image")
        report = json.loads(data.read_text(encoding="utf-8")) if data.is_file() else {}
        return {"png": sheet.read_bytes(), "iou": report.get("iou"), "report": report,
                "text": _scrub(out, work).strip()[-3000:]}


def review(yaml_text: str, *, directions: list[str] | None = None, animations: list[str] | None = None,
           timeout: float = 600.0) -> dict[str, Any]:
    """SpriteKiln の数値の講評（値・コントラスト・材質ごとの画素・keep の特徴）。画像を見られない側向け。"""
    with tempfile.TemporaryDirectory(prefix="mf-kiln-") as work_name:
        work = Path(work_name)
        path, _ = _prepare(yaml_text, work)
        args = ["-m", "spritekiln", "review", str(path), "-o", str(work / "review"), "--jobs", "2",
                *_dir_args(directions, animations)]
        code, out, err = _run(args, cwd=work, timeout=timeout)
        if code != 0:
            raise ModelInvalid(_scrub((err or out).strip(), work)[-600:] or "review failed")
        report: dict[str, Any] = {}
        for candidate in sorted((work / "review").rglob("review.json")):
            report = json.loads(candidate.read_text(encoding="utf-8"))
            break
    table = [ln for ln in _scrub(out, work).splitlines() if ln.strip() and not ln.startswith(("report:", "sheet:"))]
    return {"text": "\n".join(table), "report": report}


# ------------------------------------------------------------------ 書き方と例

def _data_dir() -> Path:
    found = sorted((RUNTIME_ROOT / ".venv" / "lib").glob("python3*/site-packages/spritekiln/data"))
    if not found:
        raise ModelUnavailable("SpriteKiln runtime is missing; install it from the 2D game assets screen or run ./mf.sh env build spritekiln")
    return found[0]


def schema(topic: str | None = None) -> dict[str, Any]:
    """topic を省くと JSON Schema と文書の一覧。topic=<文書名> でその文書（英語・SpriteKiln の AI 向け手引き）。"""
    data = _data_dir()
    if topic is None:
        return {"json_schema": json.loads((data / "spec.schema.json").read_text(encoding="utf-8")),
                "topics": list(DOC_TOPICS),
                "hint": "Read topic=spec first, then modeling and animation; workflow is the working loop."}
    if topic not in DOC_TOPICS:
        raise ModelInvalid(f"topic must be one of {', '.join(DOC_TOPICS)}")
    return {"topic": topic, "text": (data / "agent" / f"{topic}.md").read_text(encoding="utf-8")}


def _kind_summary(path: Path) -> str:
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith(("summary:", "  summary:")):
            return line.split(":", 1)[1].strip()[:160]
    return ""


def examples(name: str | None = None) -> dict[str, Any]:
    """CC0 の例（同梱）・組み込みのテンプレートとキット。name を渡すとその YAML を返す。"""
    data = _data_dir()
    sources: dict[str, Path] = {}
    for path in sorted(EXAMPLES_DIR.glob("*.yaml")):
        sources[f"example:{path.stem}"] = path
    for path in sorted(TEMPLATES_DIR.glob("*.yaml")):
        sources[f"mediaforge:{path.stem}"] = path
    for kind in ("templates", "kits"):
        for path in sorted((data / kind).glob("*.yaml")):
            sources[f"{kind[:-1]}:{path.stem}"] = path
    if name is None:
        return {"examples": {k: ("CC0 character: " if k.startswith("example:") else "")
                             + ("MediaForge template: " if k.startswith("mediaforge:") else "") + _kind_summary(v)
                             for k, v in sources.items()},
                "hint": "Start from a template (`extends: humanoid`) or an example, and add `use:` kits."}
    if name not in sources and ":" not in name:
        # 名前だけでも通す（knight → example:knight）。複数に当たるときは曖昧として一覧を添える。
        hits = [k for k in sources if k.split(":", 1)[1] == name]
        if len(hits) == 1:
            name = hits[0]
        elif hits:
            raise ModelInvalid(f"ambiguous example name {name!r}; use one of {', '.join(hits)}")
    if name not in sources:
        raise ModelInvalid(f"unknown example; choose from {', '.join(sources)}")
    return {"name": name, "yaml": sources[name].read_text(encoding="utf-8")}
