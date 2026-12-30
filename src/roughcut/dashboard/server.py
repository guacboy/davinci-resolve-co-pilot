"""The local web server behind the dashboard."""

import asyncio
import time
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Annotated

from fastapi import FastAPI, Query, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from starlette.datastructures import Headers

from roughcut.dashboard.checks import Check, run_checks
from roughcut.dashboard.pick_folder import pick_folder
from roughcut.dashboard.resolve_state import ResolveState, ask_resolve
from roughcut.dashboard.videos import FolderReport, LibraryForm, VideoForm, Videos, form_of, review_folder, still, webcam_box
from roughcut.dashboard.window import add_shortcut
from roughcut.errors import ConfigError, RoughcutError
from roughcut.schemas.base import Box

PAGE = Path(__file__).parents[3] / "dashboard" / "dist"
HOSTS = ("127.0.0.1", "localhost")
OWN_HEADER = "x-roughcut"  # other websites cannot send it without asking this server first, and it never agrees
SAME_PAGE = (None, "same-origin", "none")
SAFE = {
    b"content-security-policy": b"default-src 'self'; img-src 'self' blob:; frame-ancestors 'none'",
    b"x-content-type-options": b"nosniff",
    b"cache-control": b"no-store",
}
PING_SECONDS = 10


class Guard:
    """Refuses everything that does not come from the page itself. Any website can send requests to this computer."""

    def __init__(self, app: Callable):
        self.app = app

    async def __call__(self, scope: dict, receive: Callable, send: Callable) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        is_own = headers.get("host", "").rsplit(":", 1)[0] in HOSTS and headers.get("sec-fetch-site") in SAME_PAGE
        if scope["path"].startswith("/api/") and not is_own or scope["method"] not in ("GET", "HEAD") and OWN_HEADER not in headers:
            await JSONResponse({"problem": "this request did not come from the dashboard"}, 403)(scope, receive, send)
            return

        async def send_safely(message: dict) -> None:
            if message["type"] == "http.response.start":
                message["headers"] = [*message["headers"], *SAFE.items()]
            await send(message)

        await self.app(scope, receive, send_safely)


class Visitors:
    """Counts the open pages, so the server can end when the last one is closed."""

    def __init__(self):
        self.count = 0
        self.left_at = time.monotonic()

    async def stay(self) -> AsyncIterator[str]:
        self.count += 1
        try:
            while True:
                yield ": here\n\n"
                await asyncio.sleep(PING_SECONDS)
        finally:
            self.count -= 1
            self.left_at = time.monotonic()

    def gone_for(self) -> float:
        return 0.0 if self.count else time.monotonic() - self.left_at


class VideoEntry(BaseModel):
    name: str
    problem: str | None = None
    has_webcam: bool = False


class VideoSettings(BaseModel):
    form: VideoForm
    webcam: list[float] | None


class FolderQuestion(BaseModel):
    title: str
    start: str = ""


class RecordingsQuestion(BaseModel):
    folder: str
    order: list[str] = []


class WebcamForm(BaseModel):
    box: Box


def make_app(config_path: Path, visitors: Visitors, ask: Callable[[], ResolveState] = ask_resolve, page: Path = PAGE) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(Guard)
    videos = Videos(config_path)

    @app.exception_handler(RoughcutError)
    def explain(_: Request, error: RoughcutError) -> JSONResponse:
        return JSONResponse({"problem": str(error)}, 400)

    @app.get("/api/hello")
    def hello() -> dict[str, str]:
        return {"program": "roughcut", "config": str(videos.config_path)}

    @app.get("/api/stay")
    async def stay() -> StreamingResponse:
        return StreamingResponse(visitors.stay(), media_type="text/event-stream")

    @app.get("/api/checks")
    def checks() -> list[Check]:
        return run_checks(videos.config_path, ask)

    @app.get("/api/resolve")
    def resolve() -> ResolveState:
        return ask()

    @app.get("/api/library")
    def library() -> LibraryForm | None:
        return videos.library()

    @app.put("/api/library")
    def set_library(form: LibraryForm) -> None:
        videos.set_library(form)

    @app.post("/api/folder")
    def folder(question: FolderQuestion) -> str | None:
        return pick_folder(question.title, question.start)

    @app.post("/api/recordings")
    def recordings(question: RecordingsQuestion) -> FolderReport:
        return review_folder(question.folder, question.order)

    @app.post("/api/shortcut")
    def shortcut() -> None:
        add_shortcut(videos.config_path)

    @app.get("/api/videos")
    def all_videos() -> list[VideoEntry]:
        return [_entry(videos, name) for name in videos.names()]

    @app.post("/api/videos")
    def create(form: VideoForm) -> str:
        return videos.create(form)

    @app.get("/api/videos/{name}")
    def one_video(name: str) -> VideoSettings:
        project = videos.load(name)
        return VideoSettings(form=form_of(project), webcam=project.webcam)

    @app.put("/api/videos/{name}")
    def change(name: str, form: VideoForm) -> None:
        videos.change(name, form)

    @app.get("/api/videos/{name}/still")
    def picture(name: str, share: Annotated[float, Query(ge=0, lt=1)] = 0.5) -> Response:
        return Response(still(videos.load(name), share), media_type="image/jpeg")

    @app.post("/api/videos/{name}/webcam/find")
    def find(name: str) -> list[float] | None:
        return webcam_box(videos.load(name))

    @app.put("/api/videos/{name}/webcam")
    def set_webcam(name: str, form: WebcamForm) -> None:
        videos.set_webcam(name, form.box)

    app.mount("/", StaticFiles(directory=page, html=True))
    return app


def _entry(videos: Videos, name: str) -> VideoEntry:
    try:
        return VideoEntry(name=name, has_webcam=videos.load(name).webcam is not None)
    except ConfigError as error:
        return VideoEntry(name=name, problem=str(error))
