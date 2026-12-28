"""Exercise the HTTP boundary in memory, without a browser, real recordings or Studio."""
import asyncio
import json
import stat
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import urlencode

import pytest
from starlette.datastructures import Headers

from dji360 import gui, workbench

HOST = "127.0.0.1:8765"
ORIGIN = f"http://{HOST}"


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
async def web(tmp_path):
    movie = tmp_path / "draft.mp4"
    movie.write_bytes(b"0123456789")
    source = tmp_path / "footage" / "flight.OSV"
    engine = SimpleNamespace(library=lambda: [{"id": "flight"}], projects=lambda: [],
                             path_for={"flight": source}.__getitem__, video_path={"draft": movie}.__getitem__,
                             run=Mock(return_value={"saved": True}))
    frames = SimpleNamespace(thumbnail=Mock(return_value=b"thumb"), frame=Mock(return_value=b"frame"))
    app = workbench.create_app(tmp_path, 8765, engine=engine, frames=frames)

    async def request(url, body=None, *, headers=None, status=200, method=None):
        path, _, query = url.partition("?")
        method = method or ("GET" if body is None else "POST")
        if isinstance(body, dict):
            body = json.dumps(body).encode()
        body = body or b""
        fields = {"host": HOST, "content-length": str(len(body)), **(headers or {})}
        scope = dict(type="http", asgi={"version": "3.0", "spec_version": "2.4"}, method=method,
                     path=path, query_string=query.encode(), headers=Headers(fields).raw, scheme="http")
        events = []
        chunks = [body[:2], body[2:]] if len(body) > 2 else [body]

        async def receive():
            if not chunks:
                await asyncio.Event().wait()  # The client stays connected until the response ends.
            return {"type": "http.request", "body": chunks.pop(0), "more_body": bool(chunks)}

        async def send(event):
            events.append(event)

        await asyncio.wait_for(app(scope, receive, send), timeout=5)
        data = b"".join(event["body"] for event in events[1:])
        assert events[0]["status"] == status, data
        response_headers = Headers(raw=events[0]["headers"])
        if response_headers.get("content-type") == "application/json":
            data = json.loads(data)
        return SimpleNamespace(data=data, headers=response_headers)

    async with app.router.lifespan_context(app):
        library = await request("/api/library")
        auth = {"origin": ORIGIN, "x-workbench": library.data["token"]}
        yield SimpleNamespace(request=request, auth=auth, engine=engine, frames=frames, library=library, source=source)


@pytest.mark.anyio
async def test_only_the_local_page_can_read_the_library_or_submit_work(web):
    assert web.library.data["files"] == [{"id": "flight"}]
    assert web.library.data["last"] == {}
    assert web.library.headers["cache-control"] == "no-store"
    assert web.library.headers["cross-origin-resource-policy"] == "same-origin"
    assert web.library.headers["x-content-type-options"] == "nosniff"
    local = await web.request("/api/library", headers={"origin": ORIGIN, "sec-fetch-site": "same-origin"})
    assert local.data["token"] and local.data["token"] == web.auth["x-workbench"]
    for bad in ({"host": "localhost:8765"}, {"host": "127.0.0.1:8766"},
                {"origin": "http://127.0.0.1:8766"}, {"origin": "null"}, {"sec-fetch-site": "cross-site"}):
        result = await web.request("/api/library", headers=bad, status=403)
        assert "token" not in result.data
        await web.request("/api/save", {}, headers={**web.auth, **bad}, status=403)
    for headers in ({}, {"origin": ORIGIN}, {"x-workbench": web.auth["x-workbench"]},
                    {"origin": ORIGIN, "x-workbench": "wrong"}):
        await web.request("/api/save", {}, headers=headers, status=403)
    web.engine.run.assert_not_called()


@pytest.mark.anyio
async def test_import_rejects_unsafe_names_partial_uploads_and_overwrites(web, tmp_path):
    def upload(name, data=b"recording", **extra):
        return web.request("/api/import?" + urlencode({"name": name}), data, headers=web.auth, **extra)

    for name in ("../x.OSV", r"..\x.OSV", "folder/x.OSV", "name:stream.OSV", ".hidden.OSV", "NUL.OSV", "script.exe"):
        await upload(name, status=400)
    await upload("empty.OSV", b"", status=400)
    for length in ("2", "20"):
        await web.request("/api/import?name=partial.OSV", b"short",
                          headers={**web.auth, "content-length": length}, status=400)
    folder = tmp_path / "footage" / "imports"
    assert not any(p.is_file() for p in (tmp_path / "footage").rglob("*"))
    for name in ("飞行 1.OSV", "飞行 1.lrf", "飞行 1.SRT"):
        result = await upload(name)
        assert result.data == {"name": name, "size": 9}
        await upload(name, b"replacement", status=400)
        assert (folder / name).read_bytes() == b"recording"
    assert not list(folder.glob("*.part"))


@pytest.mark.anyio
async def test_import_keeps_a_file_that_appears_after_the_initial_check(web, monkeypatch, tmp_path):
    select_target = workbench.import_target

    def competing_writer(*args):
        path = select_target(*args)
        path.write_bytes(b"first")
        return path

    monkeypatch.setattr(workbench, "import_target", competing_writer)
    await web.request("/api/import?name=flight.OSV", b"second", headers=web.auth, status=400)
    folder = tmp_path / "footage" / "imports"
    assert (folder / "flight.OSV").read_bytes() == b"first"
    assert not list(folder.glob("*.part"))


@pytest.mark.anyio
async def test_import_wont_follow_a_junction_or_a_linked_filename(web, monkeypatch, tmp_path):
    # Simulate reparse points without requiring symlink privileges on Windows.
    folder = tmp_path / "footage" / "imports"
    folder.mkdir()
    original = Path.lstat
    for link in (folder, folder / "flight.OSV"):
        def lstat(path):
            if path == link:
                return SimpleNamespace(st_mode=stat.S_IFREG, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
            return original(path)

        monkeypatch.setattr(Path, "lstat", lstat)
        await web.request("/api/import?name=flight.OSV", b"source", headers=web.auth, status=400)
        assert not list(folder.iterdir())


@pytest.mark.anyio
async def test_jobs_report_progress_prevent_overlap_and_recover_from_errors(web):
    started, release = threading.Event(), threading.Event()

    def run(action, payload, update):
        update("Working")
        started.set()
        assert release.wait(5)
        return {"action": action, **payload}

    async def finished(key):
        async with asyncio.timeout(5):
            while True:
                job = (await web.request("/api/jobs/" + key)).data
                if job["status"] != "running":
                    return job
                await asyncio.sleep(0.01)

    web.engine.run.side_effect = run
    try:
        result = await web.request("/api/render", {"title": "flight"}, headers=web.auth, status=202)
        key = result.data["id"]
        assert await asyncio.to_thread(started.wait, 3)
        current = (await web.request("/api/library")).data["last"]
        assert (current["id"], current["status"], current["message"]) == (key, "running", "Working")
        await web.request("/api/save", {}, headers=web.auth, status=400)
    finally:
        release.set()
    job = await finished(key)
    assert job["status"] == "done" and job["result"] == {"action": "render", "title": "flight"}
    web.engine.run.side_effect = ValueError("bad clip")
    result = await web.request("/api/save", {}, headers=web.auth, status=202)
    failed = await finished(result.data["id"])
    assert failed["status"] == "error" and "bad clip" in failed["message"]
    web.engine.run.side_effect = None
    result = await web.request("/api/save", {}, headers=web.auth, status=202)
    assert (await finished(result.data["id"]))["result"] == {"saved": True}
    await web.request("/api/jobs/missing", status=404)
    await web.request("/api/unknown", {}, headers=web.auth, status=400)
    await web.request("/api/save", b"[]", headers=web.auth, status=400)
    await web.request("/api/save", {}, headers={**web.auth, "content-length": str(workbench.MAX_BODY + 1)}, status=400)
    assert web.engine.run.call_count == 3


@pytest.mark.anyio
async def test_video_seek_download_and_head(web):
    url = "/api/video/draft"
    part = await web.request(url, headers={"range": "bytes=2-5"}, status=206)
    assert part.data == b"2345"
    assert part.headers["content-range"] == "bytes 2-5/10"
    assert part.headers["content-type"] == "video/mp4"
    assert "content-disposition" not in part.headers
    head = await web.request(url, method="HEAD")
    assert head.data == b"" and head.headers["content-length"] == "10"
    download = await web.request(url + "?download=1")
    assert download.data == b"0123456789"
    assert download.headers["content-disposition"].startswith("attachment")
    await web.request(url, headers={"range": "bytes=11-"}, status=416)
    await web.request("/api/video/missing", status=404)


@pytest.mark.anyio
async def test_preview_uses_registered_source_and_interpolated_clip_time(web, monkeypatch):
    monkeypatch.setattr(workbench.media, "require_osv", lambda _: SimpleNamespace(duration=20))
    thumb = await web.request("/api/thumb/flight?t=3")
    assert thumb.data == b"thumb" and thumb.headers["content-type"] == "image/jpeg"
    web.frames.thumbnail.assert_called_once_with(web.source, 3)
    clip = {"file": "flight", "in": 5, "out": 9, "keyframes": [{"t": 0, "yaw": 0}, {"t": 4, "yaw": 60}]}
    payload = {"aspect": "16:9", "index": 0, "time": 2, "clips": [clip]}
    frame = await web.request("/api/frame", payload, headers=web.auth)
    assert frame.data == b"frame" and frame.headers["content-type"] == "image/jpeg"
    path, time, aspect, view = web.frames.frame.call_args.args
    assert (path, time, aspect) == (web.source, 7, "16:9")
    assert view["yaw"] == pytest.approx(30)
    await web.request("/api/frame", {**payload, "index": 1}, headers=web.auth, status=400)
    web.frames.frame.assert_called_once()


@pytest.mark.anyio
async def test_add_key_interpolates_before_transitions_and_rejects_outside_clip(web):
    clip = {"file": "flight", "in": 5, "out": 9, "transition": "roll",
            "keyframes": [{"t": 0, "yaw": 170}, {"t": 4, "yaw": -170}]}
    key = await web.request("/api/key", {"clip": clip, "time": 2}, headers=web.auth)
    assert key.data["t"] == 2 and abs(key.data["yaw"]) == pytest.approx(180)
    assert key.data["roll"] == 0 and key.data["locked"] is True
    sampled = await web.request("/api/view", {"clip": clip, "time": 2, "aspect": "9:16"}, headers=web.auth)
    assert sampled.data == {**key.data, "locked": False}
    await web.request("/api/key", {"clip": clip, "time": 9}, headers=web.auth, status=400)
    await web.request("/api/key", {"clip": {**clip, "file": "other"}, "time": 2}, headers=web.auth, status=404)


@pytest.mark.anyio
async def test_viewer_assets_and_jobs_use_the_authenticated_workbench(web, monkeypatch):
    from dji360 import workbench_tracking

    assert (await web.request("/api/ping")).data["api"] == 4
    for item in ("framing.js", "viewer.js", "review.js", "curves.js", "curves.css"):
        assert (await web.request("/web/" + item)).data
    for action in ("panorama", "track", "preview_clip", "view"):
        await web.request("/api/" + action, {}, status=403)
    frame = {"clip": {"file": "flight", "in": 1, "out": 3}, "time": 1}
    image = Mock(return_value=b"panorama")
    monkeypatch.setattr(workbench_tracking, "panorama", image)
    pano = await web.request("/api/panorama", frame, headers=web.auth)
    assert pano.data == b"panorama" and pano.headers["content-type"] == "image/jpeg"
    image.assert_called_once_with(web.engine, frame)

    async def submit(action, payload):
        response = await web.request("/api/" + action, payload, headers=web.auth, status=202)
        async with asyncio.timeout(5):
            while True:
                job = (await web.request("/api/jobs/" + response.data["id"])).data
                if job["status"] != "running":
                    assert job["action"] == action and job["status"] == "done"
                    return job["result"]
                await asyncio.sleep(.01)

    point = dict(**frame, yaw=10, pitch=-4)
    tracker = Mock(return_value={"samples": 9})
    monkeypatch.setattr(workbench_tracking, "track_point", tracker)
    assert await submit("track", point) == {"samples": 9}
    assert tracker.call_args.args[:2] == (web.engine, point)
    web.engine.run.assert_not_called()
    single = {"clips": [frame["clip"]], "index": 0}
    await submit("preview_clip", single)
    assert web.engine.run.call_args.args[:2] == ("preview_clip", single)


def test_export_jobs_never_stats_unrelated_outputs(monkeypatch, tmp_path):
    folder = tmp_path / "exports"
    folder.mkdir()
    video = folder / "ours.mp4"
    video.write_bytes(b"x" * 100_000)
    other = [tmp_path / "other.mp4", folder / "nested" / "clip.mp4"]
    link = folder / "linked.mp4"
    rows = [(4, str(link), 2, 40), (3, str(other[0]), 2, 30), (2, str(video), 2, 20), (1, str(other[1]), 1, 10)]
    monkeypatch.setattr(gui.draft, "_db_rows", lambda query: rows)
    original = Path.stat

    def guarded_stat(path, *args, **kwargs):
        assert path not in other, "unrelated output was probed"
        if path == link:
            assert not kwargs.get("follow_symlinks", True)
            return SimpleNamespace(st_mode=stat.S_IFLNK)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", guarded_stat)
    assert gui.export_jobs(output_folder=folder) == [
        {"job": 2, "output": str(video), "status": "done", "started": 20, "size_mb": 0.1}]
    assert gui.wait_export(3, 0, output_folder=folder) == {"job": 3, "status": "unknown"}


@pytest.mark.parametrize("moved", [True, False])
def test_start_export_rechecks_folder_and_matches_only_the_new_job(monkeypatch, tmp_path, moved):
    studio = SimpleNamespace(until=Mock())
    for name in ("_check_export_dialogs", "open_project", "open_export_dialog", "set_kind",
                 "set_name", "_row_value", "cancel_export_dialog"):
        monkeypatch.setattr(gui, name, Mock())
    monkeypatch.setattr(gui.draft, "check_export_cut", Mock())
    monkeypatch.setattr(gui, "export_folder", lambda: tmp_path / "changed" if moved else tmp_path)
    old = {"job": 1, "output": str(tmp_path / "flight.mp4")}
    new = [{"job": 3, "output": str(tmp_path / "other.mp4")}, {**old, "job": 2}, old]
    jobs = iter([[old], new])

    def recent(limit, *, output_folder):
        assert output_folder == tmp_path
        return next(jobs)

    monkeypatch.setattr(gui, "export_jobs", recent)
    args = (studio, 42, "flight", False, None, None, None)
    if moved:
        with pytest.raises(gui.StudioError):
            gui.start_export(*args, output_folder=tmp_path)
        gui.cancel_export_dialog.assert_called_once_with(studio)
        studio.until.assert_not_called()
    else:
        assert gui.start_export(*args, output_folder=tmp_path)["job"] == 2
        studio.until.assert_called_once()
        gui.cancel_export_dialog.assert_not_called()
