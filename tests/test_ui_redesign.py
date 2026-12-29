"""画面の刷新（共通の UI キット + 新しい殻）で足した・直したものの試験。

目的ごとに 1 つずつ。何を守るための試験かは各 docstring に書く。

以前の tests/test_frontend_contract.py（141 件）は app.js・styles.css・index.html の
**文字列の一致**を見ていた（「この関数名がある」「この CSS の行がある」）。作り直すと全部落ちる一方で、
見た目や挙動の不具合は 1 つも見つけられなかった（`host.files.export` の誤りも「文字列がある」で通っていた）。
ここでは同じ目的を、作り方に依らない不変条件として持つ。画面そのものの動き（入口・エキスパート・
待ちの表示・320px・日英）は scripts/ui_e2e.mjs が実ブラウザで見る。
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from mediaforge import preferences
from mediaforge.host.client import HostApiError
from mediaforge.host.resources import wait_info

from conftest import wait_terminal
from test_host_execution import generate_input, host_client

ROOT = Path(__file__).resolve().parents[1]
FRONTEND = ROOT / "frontend"

# ControlDeck のブラウザ橋が知っている名前（backend/app/addons/bridge.py の METHOD_CAPABILITY）。
# ここに無い名前はホストが 422 method_not_supported で断る。
HOST_BRIDGE_METHODS = {
    "host.context.get", "host.theme.get", "host.route.open", "host.route.sync", "host.title.set",
    "host.file.pick", "host.file.export", "host.project.pick", "host.job.open", "host.job.subscribe",
    "host.notification.show", "host.permission.has", "host.busy.set",
    "host.audio.record.start", "host.audio.record.stop",
}


def _sources() -> str:
    files = sorted((FRONTEND / "src").glob("*.ts*")) + [FRONTEND / "src/legacy/workspace.js"]
    return "\n".join(path.read_text(encoding="utf-8") for path in files)


def _built() -> str:
    return "\n".join((FRONTEND / name).read_text(encoding="utf-8") for name in ("vendor/forge-kit.js", "app.js"))


# ── ホストの橋・保存・キット ────────────────────────────────────────────────

def test_frontend_calls_only_bridge_methods_the_host_knows():
    """画面が呼ぶ橋の名前は、ホストが知っているものだけであること。

    以前はビューアの保存先を `host.files.export`（複数形）で頼んでいた。ホストにあるのは
    `host.file.export` で、複数形は 422 で断られる——ControlDeck のプロジェクトへの書き出しは
    一度も通っていなかった。名前を文字列の存在で確かめるだけだと同じ誤りを見逃すので、表と突き合わせる。
    """
    called = set(re.findall(r'(?:callHost|host\.call)(?:<[^>]*>)?\(\s*"(host\.[a-z_.]+)"', _sources()))
    assert called, "橋の呼び出しが見つからない（探し方が壊れている）"
    assert called <= HOST_BRIDGE_METHODS, f"ホストに無い名前: {sorted(called - HOST_BRIDGE_METHODS)}"
    built = _built()
    assert "host.files.export" not in built and "host.file.export" in built
    # 書き出しは、空でない名前を必ず渡すキットの口（pickExportTarget）を通ること。
    assert "pickExportTarget(name || \"media-forge\")" in (FRONTEND / "src/legacy/workspace.js").read_text(encoding="utf-8")


def test_frontend_does_not_keep_state_in_browser_storage():
    """好みはサーバーに置くこと。埋め込みの枠は不透明 origin で、ブラウザの保存領域は例外になる。"""
    usage = r"\b(localStorage|sessionStorage)\s*[.\[]|\bindexedDB\s*\.|document\.cookie"
    assert not re.search(usage, _sources())
    assert not re.search(usage, (FRONTEND / "app.js").read_text(encoding="utf-8"))


def test_vendored_kit_is_the_recorded_build():
    """写したキットが、記録した版・sha256 のものであること（写した側で編集しない）。

    キットの正本は ControlDeckSonicForge/frontend/kit。手で書き換えると 2 つの Add-on がずれる。
    """
    record = json.loads((FRONTEND / "vendor/forge-kit.json").read_text(encoding="utf-8"))
    assert record["name"] == "forge-kit" and re.fullmatch(r"\d+\.\d+\.\d+", record["version"])
    for name, digest in record["files"].items():
        assert hashlib.sha256((FRONTEND / "vendor" / name).read_bytes()).hexdigest() == digest, name
    for name in ("vendor/forge-kit.js", "app.js"):
        text = (FRONTEND / name).read_text(encoding="utf-8").lower()
        assert "</script" not in text and "<!--" not in text, name
    # 画面のバンドルに React を二重に入れない（キットの中のものを使う）。
    assert "react.production" not in (FRONTEND / "app.js").read_text(encoding="utf-8")


def test_built_frontend_and_dictionaries_are_current():
    """コミットした成果物（app.js / app.css）がソースと合っていて、文の日英に漏れが無いこと。

    `node frontend/build.mjs --check` は、型・キーの辞書の過不足・中身の文（L("…")・HTML の文字・
    サーバーが返す選択肢の名前）に英語があるか・成果物が古くないか、をまとめて見る。
    node と node_modules（ControlDeck の frontend/node_modules への symlink）が無い環境では飛ばす。
    """
    node = shutil.which("node")
    if node is None or not (ROOT / "node_modules/esbuild").exists():
        pytest.skip("node と node_modules が要る（取得はしない）")
    result = subprocess.run([node, str(FRONTEND / "build.mjs"), "--check"], capture_output=True, text=True, timeout=300)
    assert result.returncode == 0, result.stdout[-2000:] + result.stderr[-2000:]


def test_every_japanese_phrase_in_the_page_has_an_english_one():
    """HTML に直接書いた日本語の文は、すべて英語を持つこと（node が無くても見られる分）。"""
    en_text = (FRONTEND / "src/legacy/en.ts").read_text(encoding="utf-8")
    keys = set(json.loads(f'"{key}"') for key in re.findall(r'^  "((?:[^"\\]|\\.)*)": "', en_text, re.M))
    html = re.sub(r"<!--.*?-->|<script.*?</script>|<svg.*?</svg>", "", (FRONTEND / "index.html").read_text(encoding="utf-8"), flags=re.S)
    japanese = re.compile(r"[぀-ヿ㐀-鿿]")
    phrases = {" ".join(text.split()) for text in re.findall(r">([^<>]+)<", html)}
    phrases |= {" ".join(text.split()) for text in re.findall(r'\b(?:title|aria-label|placeholder|alt)="([^"]*)"', html)}
    missing = sorted(text for text in phrases if japanese.search(text) and text.replace("&amp;", "&") not in keys)
    assert not missing, missing[:10]


# ── 画面の構成 ──────────────────────────────────────────────────────────────

def _page() -> str:
    return (FRONTEND / "index.html").read_text(encoding="utf-8")


def test_page_has_one_shell_and_one_entry_for_3d():
    """殻（ヘッダ・ナビ・設定・エキスパート）はキットが描き、3D の入口は 1 つであること。

    以前は 3D の入口がヘッダの素材スイッチと下タブの 2 か所にあり、簡易 / 詳細の切り替えと
    設定ボタンも HTML に手書きされていた。入口は殻の PurposeBar（作る → 3D）だけにする。
    """
    page = _page()
    for removed in ('id="shell-header"', 'id="shell-nav"', 'id="nav-web-blender"', 'id="create-media-switch"',
                    'id="mode-simple"', 'id="mode-advanced"', 'id="mini-progress"', 'id="model-mini-progress"'):
        assert removed not in page, removed
    assert page.count('id="root"') == 1 and page.count('id="legacy-views"') == 1
    main = (FRONTEND / "src/main.tsx").read_text(encoding="utf-8")
    assert "<Shell" in main and "<PurposeBar" in main and "MiniProgress" in main
    assert re.findall(r'id: "(image|photo|video|3d|game2d)"', main) == ["image", "photo", "video", "3d", "game2d"]
    # 動画は、採用済みの実行環境があるときだけ普段の入口に出す（試験中のものはエキスパートで開く）。
    assert 'expert: !everyday' in main


def test_page_ids_are_unique_and_markers_appear_once():
    """id の重複が無く、サーバーが差し込む印が 1 つずつあること。"""
    page = _page()
    ids = re.findall(r'\bid="([^"]+)"', page)
    duplicated = sorted({value for value in ids if ids.count(value) > 1})
    assert not duplicated, duplicated
    for marker in ("<!-- FORGE_KIT_STYLE -->", "<!-- MEDIA_FORGE_INLINE_STYLE -->", "<!-- FORGE_KIT_SCRIPT -->",
                   "<!-- MEDIA_FORGE_INLINE_SCRIPT -->", "<!-- MEDIA_FORGE_WORKSPACE_CONFIG -->", "<!-- MEDIA_FORGE_CREATIVE_TEMPLATES -->"):
        assert page.count(marker) == 1, marker


def test_detailed_settings_are_expert_only():
    """細かい設定と実験的な機能は、エキスパートのときだけ出ること。隠したものは名前を知らせること。

    詳細の断片（<template data-adv-template>）は切のあいだ DOM に載らない。残りは data-expert の
    塊で、CSS が切のあいだ描かない。隠した設定が既定から変えてあるときは、殻が必ずそれを見せる。
    """
    page = _page()
    assert set(re.findall(r'<template data-adv-template="([a-z]+)">', page)) == {"create", "video", "mask"}
    for block in ("director-control", "scene-framing", "profile-choice", "model-choice", "lora-picker", "pack-section"):
        assert re.search(rf'id="{block}"[^>]*\bdata-expert\b', page), block
    # モデルを探して取り込む画面は普段から出す（React の置き場）。以前の検索と鍵の欄は出さない。
    assert 'id="model-import-root"' in page
    for block in ("catalog-section", "credentials-section"):
        assert re.search(rf'id="{block}"[^>]*\bhidden\b', page), block
    # 実験的なモデルを含む絞り込みと、ファイル形式での絞り込みもエキスパートだけ。
    for name in ("image", "video", "all"):
        assert re.search(rf'data-model-filter="{name}"[^>]*\bdata-expert\b', page), name
    for name in ("glb", "blend"):
        assert re.search(rf'data-library-media="{name}"[^>]*\bdata-expert\b', page), name
    css = (FRONTEND / "src/app.css").read_text(encoding="utf-8")
    assert '#app[data-mode="simple"] [data-expert] { display: none !important; }' in css
    main = (FRONTEND / "src/main.tsx").read_text(encoding="utf-8")
    assert "hiddenCreateSettings()" in main and "ExpertHint" in main


def test_colors_come_from_the_kit_tokens():
    """中身の色は、キットの色（--fk-*）の別名だけで決まること。

    ホストのテーマ（ライト / ダーク・アクセント）はキットが当てる。ここで色を直に決めたり、
    OS の配色（prefers-color-scheme）で上書きしたりすると、ホストがダークでも白く残る所が出る。
    """
    legacy = (FRONTEND / "src/legacy.css").read_text(encoding="utf-8")
    head = legacy[: legacy.index("}")]
    for name in ("bg", "surface", "text", "muted", "border", "accent"):
        assert re.search(rf"--{name}: var\(--fk-", head), name
    assert "prefers-color-scheme" not in legacy
    assert "prefers-color-scheme" not in (FRONTEND / "src/app.css").read_text(encoding="utf-8")


def test_css_does_not_select_on_translated_text():
    """CSS が、訳される文（data-label の中身）で要素を選んでいないこと。英語にしたとたんに外れる。"""
    for name in ("src/legacy.css", "src/app.css"):
        assert not re.search(r'\[data-label="[^"]*[぀-ヿ㐀-鿿]', (FRONTEND / name).read_text(encoding="utf-8")), name


# ── 配信 ────────────────────────────────────────────────────────────────────

def test_workspace_is_self_contained_and_old_routes_are_gone(client):
    """最初の文書が 1 枚で完結していること。旧い 5 タブ時代の場所（/jobs /models /profiles）は返さないこと。"""
    for path in ("/", "/create", "/library", "/activity", "/settings", "/web-blender"):
        response = client.get(path)
        assert response.status_code == 200, path
        assert response.headers["cache-control"] == "no-store"
        assert not re.search(r"<link[^>]+stylesheet|<script[^>]+\bsrc=", response.text), path
        assert "ForgeKit" in response.text and 'id="root"' in response.text
    for path in ("/jobs", "/models", "/profiles"):
        assert client.get(path).status_code == 404, path


# ── 好み ────────────────────────────────────────────────────────────────────

def test_preferences_remember_expert_and_the_chosen_entry(client):
    """エキスパート・言語・最後の入口をサーバーが覚えること（単体表示でも）。

    以前は (1) 単体表示に保存の口が無く、読み込み直すたびに忘れていた (2) 入口の「写真を直す」が
    許される値に入っておらず、選んでも保存が黙って断られていた。
    """
    assert client.get("/workspace-api/preferences").json()["values"]["mode"] == "simple"
    saved = client.put("/workspace-api/preferences", json={"values": {"expert": True, "locale": "en", "create_media": "photo"}})
    assert saved.status_code == 200
    values = client.get("/workspace-api/preferences").json()["values"]
    assert values["expert"] is True and values["locale"] == "en" and values["create_media"] == "photo"
    # 型の違う値・知らない鍵は断る（好みを任意の入れ物にしない）。
    assert client.put("/workspace-api/preferences", json={"values": {"expert": "yes"}}).status_code == 422
    assert client.put("/workspace-api/preferences", json={"values": {"anything": 1}}).status_code == 422
    with pytest.raises(preferences.PreferenceError):
        preferences.validate({"mode": True})


# ── 待ち ────────────────────────────────────────────────────────────────────

def test_wait_info_carries_reason_position_estimate_and_owner_names_only():
    """Resource Broker の返事から、画面に出す分だけを取り出すこと（量や内部の ID は出さない）。"""
    info = wait_info({
        "state": "waiting", "reason": "yield_thrash_cost", "queue_position": 2, "eta_sec": 41.7, "eta_confidence": "measured",
        "blocking": [{"owner": "sonic-forge:job-1", "bytes": 123}, {"owner": "llm:gateway"}, {"owner": "sonic-forge:job-2"}],
    })
    assert info == {"reason": "yield_thrash_cost", "queue_position": 2, "eta_sec": 41, "eta_confidence": "measured",
                    "blocking": ["llm", "sonic-forge"]}
    assert wait_info({"state": "waiting"}) == {"reason": "queue_position"}
    assert "queue_position" not in wait_info({"reason": "x", "queue_position": True})


def _start_two(client, headers):
    with client.websocket_connect("/ws", headers=headers) as socket:
        socket.send_json({"id": "a", "method": "jobs.create",
                          "params": generate_input("first") | {"constraints": {"_fake_delay_sec": 0.5}}})
        first = socket.receive_json()["result"]
        socket.send_json({"id": "b", "method": "jobs.create",
                          "params": generate_input("second") | {"constraints": {"_fake_delay_sec": 0.05}}})
        second = socket.receive_json()["result"]
    return first["id"], second["id"]


def _wait_for(predicate, timeout: float = 4.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.01)
    raise AssertionError("condition was not reached")


def test_a_job_waiting_for_the_gpu_says_why_and_stops_saying_it_afterwards(tmp_path: Path):
    """GPU の順番待ちの間、job が理由・順番・見込み・相手を持つこと。借りられたら消えること。

    以前は phase が waiting_resource になるだけで、理由はホストの Jobs 画面へ送るだけ・手元の job には
    残らなかった。画面は「GPU の空きを待っています」としか出せなかった。
    """
    client, headers, state = host_client(tmp_path, token="valid-user")
    state["serialize_resources"] = True
    with client:
        first, second = _start_two(client, headers)
        store = client.app.state.store

        def enrich():
            for item in state["resource_requests"]:
                if item["state"] == "waiting":
                    item.update({"queue_position": 1, "eta_sec": 30, "eta_confidence": "estimated",
                                 "blocking": [{"owner": "media-forge:other"}]})
                    return True
            return False
        _wait_for(enrich)
        waiting = _wait_for(lambda: (store.get_job(second).wait or {}).get("queue_position") and store.get_job(second))
        assert waiting.phase == "waiting_resource"
        assert waiting.wait == {"reason": "held_by_other_owner", "queue_position": 1, "eta_sec": 30,
                                "eta_confidence": "estimated", "blocking": ["media-forge"]}
        # 一覧（状況の画面が読む口）にも同じものが載る。
        listed = {job.id: job for job in store.list_jobs()}
        assert listed[second].wait == waiting.wait and listed[first].wait is None
        assert wait_terminal(client, first)["status"] == "succeeded"
        finished = wait_terminal(client, second)
        assert finished["status"] == "succeeded" and finished.get("wait") is None


def test_a_brief_host_outage_while_queued_does_not_fail_the_job(tmp_path: Path, monkeypatch):
    """並んでいる間にホストへ一時的に届かなくても、順番待ちごと捨てないこと。

    以前は待ちの poll が 1 回 timeout しただけで FAILED（host_unreachable）にしていた。音楽の生成が
    GPU を使っている間に画像を頼むと、ホストの受理が詰まって poll が切れ、画像が「失敗」になった。
    """
    client, headers, state = host_client(tmp_path, token="valid-user")
    state["serialize_resources"] = True
    with client:
        bridge = client.app.state.host
        original = bridge.resource_status
        failures = {"left": 3, "seen": 0}

        async def flaky(identity, request_id):
            if failures["left"] > 0:
                failures["left"] -= 1
                failures["seen"] += 1
                raise HostApiError("host_unreachable", "ControlDeck Host API is unreachable (ReadTimeout)")
            return await original(identity, request_id)
        monkeypatch.setattr(bridge, "resource_status", flaky)
        first, second = _start_two(client, headers)
        assert wait_terminal(client, first, timeout=8)["status"] == "succeeded"
        done = wait_terminal(client, second, timeout=12)
        assert failures["seen"] == 3
        assert done["status"] == "succeeded", done.get("error")


def test_a_rejected_poll_is_not_retried_forever(tmp_path: Path, monkeypatch):
    """待ち直しても通らない失敗（4xx）は、すぐに失敗として閉じること（一時的な不達と区別する）。"""
    client, headers, state = host_client(tmp_path, token="valid-user")
    state["serialize_resources"] = True
    with client:
        bridge = client.app.state.host

        async def rejected(identity, request_id):
            raise HostApiError("host_request_rejected", "ControlDeck Host API rejected the request with HTTP 403", status_code=403)
        monkeypatch.setattr(bridge, "resource_status", rejected)
        _first, second = _start_two(client, headers)
        done = wait_terminal(client, second, timeout=8)
        assert done["status"] == "failed" and done["error"]["code"] == "host_request_rejected"


def test_a_job_the_host_already_closed_ends_as_canceled_not_failed(tmp_path: Path, monkeypatch):
    """待っている間にホスト側で Job が終わっていたら（409）、失敗ではなく中止として閉じること。

    稼働ログでは、waiting_resource 中の credential refresh が 409 を返し、job が「失敗」になっていた
    （利用者がホストの Jobs 画面で止めただけ）。こちらの失敗ではないので、失敗の一覧に積まない。
    """
    client, headers, state = host_client(tmp_path, token="valid-user")
    state["serialize_resources"] = True
    with client:
        bridge = client.app.state.host
        original = bridge.job_control
        store = client.app.state.store
        target = {"host_job": ""}

        async def closed(identity, host_job_id):
            if host_job_id == target["host_job"]:
                raise HostApiError("host_request_rejected", "ControlDeck Host API rejected the request with HTTP 409", status_code=409)
            return await original(identity, host_job_id)
        monkeypatch.setattr(bridge, "job_control", closed)
        first, second = _start_two(client, headers)
        _wait_for(lambda: store.get_job(second).phase == "waiting_resource")
        target["host_job"] = sorted(state["jobs"])[-1]
        done = wait_terminal(client, second, timeout=8)
        assert done["status"] == "canceled" and done["error"] is None
        assert wait_terminal(client, first, timeout=8)["status"] == "succeeded"


def test_admission_failures_say_whether_waiting_longer_would_help():
    """待ちが許可なしで終わったとき、時間切れと拒否を別の符号で返すこと（画面の文と出口が違う）。"""
    from mediaforge.jobs import JobManager, _transient_host_failure

    assert JobManager._admission_failure("x", state="expired").code == "resource_wait_expired"
    assert JobManager._admission_failure("x", state="rejected").code == "resource_rejected"
    assert JobManager._admission_failure("x").code == "resource_unavailable"
    assert _transient_host_failure(HostApiError("host_unreachable", "x"))
    assert _transient_host_failure(HostApiError("host_request_rejected", "x", status_code=503))
    assert not _transient_host_failure(HostApiError("host_request_rejected", "x", status_code=409))
    assert not _transient_host_failure(HostApiError("invalid_host_response", "x"))
    messages = (FRONTEND / "src/messages.ts").read_text(encoding="utf-8")
    assert messages.count('"error.resource_wait_expired"') == 2 and messages.count('"error.resource_rejected"') == 2


def test_waits_reach_the_shared_job_card():
    """job の待ちが、キットの JobCard（理由・順番・見込み・中止）まで届く形になっていること。"""
    workspace = (FRONTEND / "src/legacy/workspace.js").read_text(encoding="utf-8")
    view = workspace[workspace.index("function jobView(job) {"):workspace.index("function showProgress(job) {")]
    assert 'wait = job.wait || {reason: "unknown"}' in view and '"local_queue"' in view and '"waiting"' in view
    activity = (FRONTEND / "src/activity.tsx").read_text(encoding="utf-8")
    assert "<JobCard job={legacy.jobView(job)}" in activity
    assert "<JobCard job={stage}" in (FRONTEND / "src/main.tsx").read_text(encoding="utf-8")


# ── ゲーム素材（2D） ────────────────────────────────────────────────────────
def test_game2d_entry_lives_in_create_and_does_not_add_a_second_screen():
    """ゲーム素材（2D）の入口は「作る」の中の 1 つで、既存の画面（画像・3D）と重ならないこと。

    目的: 別アプリ・別のナビを作らず、端末内ツールは生成機能の有無によらず普段の入口から使えること。
    生成機能が無いときは案内のみで、サーバーによる生成画面をマウントしない。
    根拠: docs/design-workspace-ux.md の同名の節。実際の両状態は scripts/game2d_local_only_e2e.mjs でも確認する。
    """
    main = (FRONTEND / "src/main.tsx").read_text(encoding="utf-8")
    assert main.count('{ id: "game2d", label: t("purpose.game2d"), icon: "sparkle" },') == 1
    assert 'purpose === "game2d" && <Game2dStudio />' in main
    studio = (FRONTEND / "src/game2d-studio.tsx").read_text(encoding="utf-8")
    local, server = studio.split("function Game2dServerStudio() {", 1)
    assert "const usable = game2dUsable();" in local
    assert "data-g2d-local>" in local and "<ShipLocalPreview />" in local and "<ReviewFrames />" in local
    assert "{usable ? <Game2dServerStudio /> :" in local and 'data-g2d="unavailable"' in local
    assert "data-g2d-submit" not in local.split("export function Game2dStudio() {", 1)[1]
    assert "game2dClient()" in server
    assert "game2d" not in re.findall(r'\{ id: "([a-z0-9]+)", label: t\("fk\.', main)  # ナビには足さない
    workspace = (FRONTEND / "src/legacy/workspace.js").read_text(encoding="utf-8")
    # 中身は React の側（src/game2d-*.tsx）に書き、legacy には入口の切り替えだけを置く。
    assert workspace.count("game2d") < 20 and "g2d-" not in workspace
    assert 'REMEMBERED_MEDIA.has(state.createMedia)' in workspace


def test_game2d_demo_is_never_the_default():
    """見本（その場で描いた図形）は、明示の合図があるときだけ使うこと。本番の埋め込みで偽の絵を出さない。"""
    client = (FRONTEND / "src/game2d-client.ts").read_text(encoding="utf-8")
    assert "__MF_GAME2D_DEMO__" in client and 'standalone && new URLSearchParams(location.search).get("game2d") === "demo"' in client
    assert "client = demo ? createDemoClient(demo) : rpcClient()" in client


def test_game2d_pixels_are_drawn_without_smoothing():
    """ドット絵は最近傍・整数倍で出すこと（にじませない）。"""
    pixels = (FRONTEND / "src/game2d-pixels.tsx").read_text(encoding="utf-8")
    assert "imageSmoothingEnabled = false" in pixels and "integerScale(" in pixels
    css = (FRONTEND / "src/game2d.css").read_text(encoding="utf-8")
    assert "image-rendering: pixelated" in css and "prefers-color-scheme" not in css
