"""Chapter summaries. A small local web server plays the part of llama-server."""

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from roughcut.config import Summarizer
from roughcut.ingest import summaries
from roughcut.ingest.summaries import LONGEST_SUMMARY, LONGEST_TEXT, NO_SPEECH, add_summaries
from roughcut.schemas.chunk_index import Chapter

CHAPTERS = [Chapter(id=f"ch{number:02d}", recording="rec01", start=number, end=number + 1.0) for number in range(1, 4)]
TEXTS = ["first text", "second text", ""]


@pytest.fixture
def settings(tmp_path):
    for name in ("llama-server.exe", "small.gguf"):
        (tmp_path / name).write_text("not a program", encoding="utf-8")
    return Summarizer.model_validate({"server": "llama-server.exe", "model": "small.gguf"}, context={"base_dir": tmp_path})


@pytest.fixture
def model(monkeypatch):
    """The answers it gives, in order. The last one repeats. Counts its starts and stops, and keeps the questions."""
    class Model(BaseHTTPRequestHandler):
        answers: list[str | bytes] = [json.dumps({"summary": "A cat\n appears."})]
        asked: list[str] = []
        running = started = 0

        def log_message(self, *_):
            pass

        def do_GET(self):
            self.send_response(200)
            self.end_headers()

        def do_POST(self):
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            answer = Model.answers[min(len(Model.asked), len(Model.answers) - 1)]
            Model.asked.append(request["messages"][-1]["content"])
            if isinstance(answer, bytes):
                self.wfile.write(answer)
                return
            body = json.dumps({"choices": [{"message": {"content": answer}}]}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    class Process:
        def __init__(self, command, **_):
            self.server = HTTPServer(("127.0.0.1", int(command[command.index("--port") + 1])), Model)
            threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
            Model.running += 1
            Model.started += 1

        def poll(self):
            return None

        def kill(self):
            self.server.shutdown()
            self.server.server_close()
            Model.running -= 1

        def wait(self):
            pass

    monkeypatch.setattr(summaries.subprocess, "Popen", Process)
    return Model


def written(chapters: list[Chapter]) -> list[str | None]:
    return [chapter.summary for chapter in chapters]


def test_each_chapter_is_summarized_once(model, settings):
    first = add_summaries(CHAPTERS, TEXTS, [], settings)
    assert written(first) == ["A cat appears.", "A cat appears.", NO_SPEECH]
    again = add_summaries(CHAPTERS, ["new text", *TEXTS[1:]], first, settings)
    assert written(again) == written(first)
    assert model.asked == ["first text", "second text", "new text"]
    add_summaries(CHAPTERS, ["new text", *TEXTS[1:]], again, settings)
    assert (model.started, model.running) == (2, 0)


def test_without_the_model_nothing_is_started(model):
    assert add_summaries(CHAPTERS, TEXTS, [], None) == CHAPTERS
    assert model.started == 0


def test_long_texts_and_answers_are_shortened(model, settings):
    model.answers = [json.dumps({"summary": "x" * 500})]
    chapters = add_summaries(CHAPTERS[:1], ["a" * 50000 + "b" * 50000], [], settings)
    assert len(chapters[0].summary) == LONGEST_SUMMARY
    assert len(model.asked[0]) <= LONGEST_TEXT + 5
    assert (model.asked[0][0], model.asked[0][-1]) == ("a", "b")


@pytest.mark.parametrize("damaged", [
    "no json", "[]", '{"summary": null}', '{"summary": 5}', b"", b"HTTP/1.1 200 OK\r\nContent-Length: 500\r\n\r\n{", b"something else\r\n\r\n",
], ids=["no json", "a list", "null", "a number", "server stopped", "server stopped in the answer", "another program answers"])
def test_ingest_goes_on_when_the_model_fails(model, settings, capsys, damaged):
    """The transcription before this step can take an hour, and its index is saved after it."""
    model.answers = [*model.answers, damaged]
    assert written(add_summaries(CHAPTERS, TEXTS, [], settings)) == ["A cat appears.", None, NO_SPEECH]
    assert "warning: 1 chapters have no summary" in capsys.readouterr().out
    assert model.running == 0


def test_ingest_goes_on_when_the_server_file_is_no_program(settings, capsys):
    assert written(add_summaries(CHAPTERS, TEXTS, [], settings)) == [None, None, NO_SPEECH]
    assert "warning: 2 chapters have no summary" in capsys.readouterr().out


def test_ingest_goes_on_without_the_model_file(settings, capsys):
    settings.model.unlink()
    assert written(add_summaries(CHAPTERS, TEXTS, [], settings)) == [None, None, NO_SPEECH]
    assert "file not found" in capsys.readouterr().out
