"""The web server of the dashboard, asked over real connections on a free port."""

import asyncio
import json
import socket
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from pathlib import Path

import pytest
import uvicorn
import yaml

from roughcut.dashboard import __main__ as start
from roughcut.dashboard import checks, pick_folder, resolve_state, server
from roughcut.dashboard.checks import run_checks
from roughcut.dashboard.resolve_state import ResolveState, ask_resolve
from roughcut.dashboard.server import Visitors, make_app
from roughcut.dashboard.steps import Runner
from roughcut.dashboard.videos import review_folder
from roughcut.errors import RecordingError, RoughcutError

CLOSED = ResolveState(problem="Resolve is closed")
CORNER = "drawbox=x=iw*3/4:y=ih*3/4:w=iw/4:h=ih/4:c=white:t=fill"


@pytest.fixture(scope="module")
def footage(make_obs_file, tmp_path_factory):
    """Two recordings whose names are against their dates, one that is still being written, and other files."""
    folder = tmp_path_factory.mktemp("footage")
    make_obs_file(folder / "2026-01-02 10-00-00.mkv", seconds=1, size="320x180", video_filter=CORNER)
    make_obs_file(folder / "2026-01-01 10-00-00.mkv", seconds=2, size="320x180", rate="30")
    (folder / "2026-01-03 10-00-00.mkv").write_bytes(b"\x1a\x45\xdf\xa3 not finished")
    (folder / "notes.txt").write_text("x", encoding="utf-8")
    return folder


@pytest.fixture
def config_path(tmp_path, footage):
    (tmp_path / "projects").mkdir()
    settings = {"video_id": "one", "resolve_project_name": "One", "raw_footage_dir": footage.as_posix(), "recording_order": ["2026-01-02 10-00-00.mkv"]}
    (tmp_path / "projects" / "one.yaml").write_text(yaml.safe_dump(settings), encoding="utf-8")
    return tmp_path / "config.yaml"


@pytest.fixture
def visitors():
    return Visitors()


@pytest.fixture
def ask(config_path, visitors, tmp_path):
    """Send a request like the page does. Returns the status, the headers and the content."""
    page = tmp_path / "page"
    page.mkdir()
    (page / "index.html").write_text("the page", encoding="utf-8")
    listener = socket.create_server(("127.0.0.1", 0))
    runner = Runner(config_path)
    running = uvicorn.Server(uvicorn.Config(make_app(config_path, visitors, runner, lambda: CLOSED, page), log_level="critical", timeout_graceful_shutdown=1))
    thread = threading.Thread(target=running.run, kwargs={"sockets": [listener]}, daemon=True)
    thread.start()

    def run(method: str, path: str, body: object = None, **headers: str | None):
        connection = HTTPConnection("127.0.0.1", listener.getsockname()[1], timeout=20)
        usual = {"X-Roughcut": "1", "Content-Type": "application/json", "Sec-Fetch-Site": "same-origin"}
        sent = {name: value for name, value in (usual | {name.replace("_", "-"): value for name, value in headers.items()}).items() if value is not None}
        connection.request(method, path, None if body is None else json.dumps(body), sent)
        answer = connection.getresponse()
        content = answer.read()
        connection.close()
        is_json = answer.headers.get("content-type", "").startswith("application/json")
        return answer.status, answer.headers, json.loads(content) if is_json else content

    run.port = listener.getsockname()[1]
    run.runner = runner
    yield run
    runner.stop()
    running.should_exit = True
    thread.join(10)
    assert not thread.is_alive()


@pytest.mark.parametrize(("headers", "is_allowed"), [
    ({}, True),
    ({"Host": "localhost:8765"}, True),
    ({"Sec_Fetch_Site": None}, True),
    ({"Sec_Fetch_Site": "none"}, True),
    ({"Sec_Fetch_Site": "cross-site"}, False),
    ({"Sec_Fetch_Site": "same-site"}, False),
    ({"Host": "evil.example"}, False),
    ({"Host": "127.0.0.1.evil.example:8765"}, False),
    ({"Host": "localhost@evil.example"}, False),
])
def test_other_websites_can_neither_read_nor_write(ask, config_path, headers, is_allowed):
    path = config_path.parent / "projects" / "one.yaml"
    before = path.read_bytes()
    assert ask("GET", "/api/videos", **headers)[0] == (200 if is_allowed else 403)
    assert ask("PUT", "/api/videos/one/webcam", {"box": [1, 2, 30, 40]}, **headers)[0] == (200 if is_allowed else 403)
    assert (path.read_bytes() != before) == is_allowed


def test_change_without_the_own_header_is_refused(ask, config_path):
    """A form on another website can send this in a browser without sec-fetch-site."""
    for method, path in (("PUT", "/api/videos/one/webcam"), ("POST", "/api/shortcut"), ("POST", "/"), ("OPTIONS", "/api/videos")):
        status, headers, _ = ask(method, path, {"box": [1, 2, 30, 40]}, X_Roughcut=None, Sec_Fetch_Site=None)
        assert (status, headers.get("access-control-allow-origin")) == (403, None)
    assert "webcam" not in (config_path.parent / "projects" / "one.yaml").read_text(encoding="utf-8")


def test_page_and_its_protection(ask):
    status, headers, content = ask("GET", "/")
    assert (status, content) == (200, b"the page")
    assert "frame-ancestors 'none'" in headers["content-security-policy"] and headers["cache-control"] == "no-store"
    assert [ask("GET", path)[0] for path in ("/../config.yaml", "/%2e%2e/config.yaml", "/..%5cconfig.yaml", "/docs", "/openapi.json")] == [404] * 5


def test_videos_over_the_page(ask, config_path, footage):
    form = {"video_id": "caf\u00e9 #2 100%", "resolve_project_name": "Two", "raw_footage_dir": str(footage)}
    assert ask("POST", "/api/videos", form)[::2] == (200, form["video_id"])
    address = "/api/videos/caf%C3%A9%20%232%20100%25"
    assert ask("GET", address)[2] == {
        "form": form | {"raw_footage_dir": footage.as_posix(), "video_dir": "", "voiceover_dir": "", "final_video_dir": "", "recording_order": []}, "webcam": None,
    }
    assert ask("PUT", f"{address}/webcam", {"box": [75, 75, 100, 100]})[0] == 200
    (config_path.parent / "projects" / "broken.yaml").write_text("video_id: [\n", encoding="utf-8")
    listed = {entry["name"]: (entry["has_webcam"], entry["problem"] is None) for entry in ask("GET", "/api/videos")[2]}
    assert listed == {form["video_id"]: (True, True), "one": (False, True), "broken": (False, False)}


@pytest.mark.parametrize("box", [[1, 2, 3], [50, 50, 40, 60], [0, 0, 101, 100], [0, 0, None, 100], "all"])
def test_wrong_box_is_refused(ask, config_path, box):
    path = config_path.parent / "projects" / "one.yaml"
    before = path.read_bytes()
    status, _, content = ask("PUT", "/api/videos/one/webcam", {"box": box})
    assert (status, bool(content["detail"][0]["msg"]), path.read_bytes()) == (422, True, before)


@pytest.mark.parametrize(("path", "status"), [
    ("/api/videos/one/still?share=0", 200), ("/api/videos/one/still?share=0.9", 200), ("/api/videos/one/still?share=1", 422),
    ("/api/videos/one/still?share=-0.1", 422), ("/api/videos/one/still?share=nan", 422), ("/api/videos/none/still", 400),
])
def test_still(ask, path, status):
    found, headers, content = ask("GET", path)
    assert found == status
    if status == 200:
        assert headers["content-type"] == "image/jpeg" and content.startswith(b"\xff\xd8")


@pytest.mark.parametrize("raw", ["Q:/not/connected", None])
def test_missing_or_empty_footage_is_explained(ask, config_path, tmp_path, raw):
    empty = tmp_path / "empty"
    empty.mkdir()
    settings = {"video_id": "two", "resolve_project_name": "Two", "raw_footage_dir": raw or empty.as_posix()}
    (config_path.parent / "projects" / "two.yaml").write_text(yaml.safe_dump(settings), encoding="utf-8")
    for method, path in (("GET", "/api/videos/two/still"), ("POST", "/api/videos/two/webcam/find")):
        status, _, content = ask(method, path)
        assert status == 400 and "problem" in content


def test_review_of_a_folder(footage):
    report = review_folder(f'"{footage}\\"', [])
    assert [(file.name[:10], file.is_used, file.rate, file.size, file.problem is None) for file in report.files] == [
        ("2026-01-01", True, "30 fps", "320x180", True), ("2026-01-02", True, "60 fps", "320x180", True), ("2026-01-03", True, "", "", False),
    ]
    assert (report.problems, len(report.warnings)) == ([], 1)


def test_order_of_the_user_stays_when_a_recording_is_gone(footage):
    """The page saves the order it shows, so a wrong one here would change the video."""
    second, first = "2026-01-02 10-00-00.mkv", "2026-01-01 10-00-00.mkv"
    assert [file.name for file in review_folder(str(footage), [second, first]).files if file.is_used] == [second, first]
    report = review_folder(str(footage), [second, "gone.mkv", first])
    assert len(report.problems) == 1 and "gone.mkv" in report.problems[0]
    assert [file.name for file in report.files if file.is_used] == [second, first]


@pytest.mark.parametrize("folder", ["", "footage", "Q:/not/connected"])
def test_unusable_folder_is_explained(folder):
    with pytest.raises(RecordingError):
        review_folder(folder, [])


def test_visitors_are_counted_until_they_leave(ask, visitors):
    assert visitors.count == 0
    pages = []
    for _ in range(2):
        page = HTTPConnection("127.0.0.1", ask.port, timeout=20)
        page.request("GET", "/api/stay")
        pages.append((page, page.getresponse()))
    deadline = time.monotonic() + 5
    while visitors.count < 2 and time.monotonic() < deadline:
        time.sleep(0.02)
    assert (visitors.count, visitors.gone_for()) == (2, 0.0)
    for page, answer in pages:
        answer.close()
        page.close()
    while visitors.count and time.monotonic() < deadline + 5:
        time.sleep(0.02)
    assert visitors.count == 0 and visitors.gone_for() < 10


@pytest.fixture
def ports(monkeypatch):
    """Two free ports in place of the real ones, where the dashboard of the user can be running."""
    holders = [socket.create_server(("127.0.0.1", 0)) for _ in range(2)]
    numbers = [holder.getsockname()[1] for holder in holders]
    for holder in holders:
        holder.close()
    monkeypatch.setattr(start, "PORTS", numbers)
    return numbers


@pytest.fixture
def opened(monkeypatch, tmp_path):
    """The addresses that were opened. No server is started and no window is shown."""
    found = []
    (tmp_path / "index.html").write_text("page", encoding="utf-8")
    monkeypatch.setattr(start, "PAGE", tmp_path)
    monkeypatch.setattr(start, "open_window", found.append)
    monkeypatch.setattr(uvicorn.Server, "run", lambda self, sockets: [taken.close() for taken in sockets])
    return found


def answering(port: int, reply: bytes):
    """Another program that answers every connection with these bytes."""
    listener = socket.create_server(("127.0.0.1", port))

    def serve():
        while True:
            try:
                connection, _ = listener.accept()
            except OSError:
                return
            with connection:
                connection.recv(4096)
                connection.sendall(reply)

    threading.Thread(target=serve, daemon=True).start()
    return listener


@pytest.mark.parametrize("reply", [
    pytest.param(b"HTTP/1.1 200 OK\r\nContent-Length: 4\r\n\r\nhey!", id="website"),
    pytest.param(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\n\r\n", id="not found"),
    pytest.param(b"HTTP/1.1 200 OK\r\nContent-Length: 4\r\n\r\nnull", id="other json"),
    pytest.param(b"SSH-2.0-Other\r\n", id="no website"),
    pytest.param(b"", id="nothing"),
])
def test_port_of_another_program_is_skipped(ports, opened, tmp_path, reply):
    with answering(ports[0], reply):
        start.run_dashboard(tmp_path / "config.yaml")
    assert opened == [f"http://127.0.0.1:{ports[1]}"]


def test_all_ports_taken(ports, opened, tmp_path):
    with answering(ports[0], b""), answering(ports[1], b""), pytest.raises(RoughcutError, match="other programs use the ports"):
        start.run_dashboard(tmp_path / "config.yaml")
    assert opened == []


@pytest.mark.parametrize("change", [str, str.upper, str.lower])
def test_second_start_opens_the_first_window(ask, opened, monkeypatch, config_path, change):
    """A terminal can write the drive letter small, and the shortcut writes it large. Windows sees one file."""
    monkeypatch.setattr(start, "PORTS", [ask.port])
    start.run_dashboard(Path(change(str(config_path))))
    assert opened == [f"http://127.0.0.1:{ask.port}"]


def test_start_serves_the_page_it_checked(ports, opened, monkeypatch, tmp_path):
    apps, sent = [], []

    def keep(self, sockets):
        apps.append(self.config.app)
        for taken in sockets:
            taken.close()

    async def receive():
        await asyncio.Event().wait()  # the visitor stays until the answer is complete

    async def send(event):
        sent.append(event)

    monkeypatch.setattr(uvicorn.Server, "run", keep)
    start.run_dashboard(tmp_path / "config.yaml")
    request = {
        "type": "http", "method": "GET", "path": "/", "raw_path": b"/", "root_path": "", "query_string": b"", "scheme": "http",
        "http_version": "1.1", "headers": [(b"host", f"127.0.0.1:{ports[0]}".encode())],
    }
    asyncio.run(apps[0](request, receive, send))
    assert (sent[0]["status"], b"".join(event.get("body", b"") for event in sent)) == (200, b"page")


def test_page_that_is_not_built_is_explained(opened, tmp_path):
    (tmp_path / "index.html").unlink()
    with pytest.raises(RoughcutError, match="npm run build"):
        start.run_dashboard(tmp_path / "config.yaml")


@pytest.fixture
def claude(monkeypatch, tmp_path):
    """Write the settings of Claude Desktop. The real ones are out of reach."""
    monkeypatch.setenv("APPDATA", str(tmp_path / "roaming"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setattr(checks, "_graphics", lambda: checks.Check(name="Graphics card", state="ok", text=""))

    def write(content: object, folder: str = "roaming/Claude"):
        path = tmp_path / folder / "claude_desktop_config.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content if isinstance(content, str) else json.dumps(content), encoding="utf-8")

    return write


def claude_check(config_path):
    return next(check for check in run_checks(config_path, lambda: CLOSED) if check.name == "Claude Desktop")


def entry(config: Path, command: str = sys.executable) -> dict:
    return {"command": command, "args": ["-m", "roughcut.mcp_server", "--config", str(config)]}


OTHER = {"command": "npx", "args": ["other"], "env": {"PASSWORD": "secret-value"}}


@pytest.mark.parametrize(("servers", "text"), [
    pytest.param(lambda config: {}, "Not connected yet.", id="none"),
    pytest.param(lambda config: {"other": OTHER, "roughcut": entry(config)}, "Connected to this folder.", id="next to another"),
    pytest.param(lambda config: {"r": entry(Path(str(config).upper()), sys.executable.upper())}, "Connected to this folder.", id="other case"),
    pytest.param(lambda config: {"r": entry(config.with_name("old.yaml"))}, "Connected to another folder or Python.", id="old folder"),
    pytest.param(lambda config: {"broken": None, "roughcut": entry(config)}, "Connected to this folder.", id="next to a broken one"),
    pytest.param(lambda config: {"r": {"args": ["-m", "roughcut.mcp_server"]}}, "Connected to another folder or Python.", id="incomplete"),
])
def test_claude_desktop(claude, config_path, servers, text):
    claude({"mcpServers": servers(config_path)})
    found = claude_check(config_path)
    assert (found.text, "secret-value" in found.model_dump_json()) == (text, False)
    if found.state == "warning":
        assert json.loads(found.to_copy)["mcpServers"]["roughcut"]["args"][-1] == config_path.as_posix()


@pytest.mark.parametrize("content", ["", "{", "[]", "null", '{"mcpServers": null}', '{"mcpServers": []}'])
def test_broken_claude_settings(claude, config_path, content):
    claude(content)
    assert claude_check(config_path).text == "Not connected yet."


def test_claude_desktop_from_the_store(claude, config_path):
    claude({"mcpServers": {"roughcut": entry(config_path)}}, "local/Packages/Claude_abc/LocalCache/Roaming/Claude")
    assert claude_check(config_path).state == "ok"


def test_checks_name_what_is_missing(claude, config_path, tmp_path, monkeypatch):
    first = run_checks(config_path, lambda: CLOSED)[0]
    assert (first.state, first.text) == ("error", "There is no config.yaml yet.")
    library = {f"{name}_dir": (tmp_path / name).as_posix() for name in ("sfx", "music", "memes")}
    for name in ("sfx", "music"):
        (tmp_path / name).mkdir()
    config_path.write_text(yaml.safe_dump({"library": library, "workspace_dir": "./workspace"}), encoding="utf-8")
    monkeypatch.setattr(checks.shutil, "which", lambda name: None if name == "ffprobe" else name)
    found = {check.name: (check.state, check.text) for check in run_checks(config_path, lambda: CLOSED)}
    assert found["Library folders"] == ("error", f"Not found:\nmemes: {tmp_path / 'memes'}")
    assert found["ffmpeg"] == ("error", "ffprobe not found.")
    assert found["DaVinci Resolve"] == ("warning", "Resolve is closed")
    assert (found["Style guide"][0], found["Chapter summaries"][0]) == ("warning", "ok")


@pytest.mark.parametrize(("code", "expected"), [
    pytest.param("print('noise'); print('{\"version\": \"21\", \"is_studio\": true}')", ResolveState(version="21", is_studio=True), id="noise before"),
    pytest.param("print('noise')", "could not be asked", id="no answer"),
    pytest.param("print('null')", "could not be asked", id="empty answer"),
    pytest.param("raise SystemExit(3)", "could not be asked", id="crash"),
    pytest.param("import time; time.sleep(20)", "does not answer", id="open dialog"),
])
def test_resolve_that_answers_badly(monkeypatch, code, expected):
    real = resolve_state.subprocess.run
    monkeypatch.setattr(resolve_state, "ANSWER_SECONDS", 2)
    monkeypatch.setattr(resolve_state.subprocess, "run", lambda command, **options: real([sys.executable, "-c", code], **options))
    state = ask_resolve()
    assert state == expected if isinstance(expected, ResolveState) else expected in state.problem


def test_folder_window(ask, monkeypatch):
    """Only one at a time. A cancelled one gives nothing, and the next one opens again."""
    is_open, close = threading.Event(), threading.Event()

    class Closed:
        returncode, stdout = 0, '""'

    def window(*_, **__):
        is_open.set()
        close.wait(10)
        return Closed

    monkeypatch.setattr(pick_folder.subprocess, "run", window)
    with ThreadPoolExecutor(1) as pool:
        first = pool.submit(ask, "POST", "/api/folder", {"title": "Raw footage"})
        assert is_open.wait(10)
        status, _, content = ask("POST", "/api/folder", {"title": "Raw footage"})
        assert (status, "already open" in content["problem"]) == (400, True)
        close.set()
        assert first.result()[::2] == (200, None)
    Closed.stdout = '"D:/Caf\\u00e9"'
    assert ask("POST", "/api/folder", {"title": "Raw footage"})[2] == "D:/Caf\u00e9"


def test_shortcut_belongs_to_this_config(ask, monkeypatch, config_path):
    made = []
    monkeypatch.setattr(server, "add_shortcut", made.append)
    assert ask("POST", "/api/shortcut")[0] == 200
    assert made == [config_path]
