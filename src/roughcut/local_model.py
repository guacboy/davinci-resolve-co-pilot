"""Run a language model on this computer with llama.cpp and get answers in a fixed form."""

import http.client
import json
import socket
import subprocess
import tempfile
import time
import urllib.request
from pathlib import Path
from typing import Self

from roughcut.errors import LocalModelError

CONTEXT_TOKENS = 12288  # for each question
START_SECONDS = 180
ANSWER_SECONDS = 120
# System proxies must not see requests to this computer.
LOCAL = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class LocalModel:
    """Runs llama-server while the with block lasts, so the graphics memory is free again afterwards."""

    def __init__(self, server: Path, model: Path, adapter: Path | None = None, at_once: int = 1):
        self.server = server
        self.model = model
        self.adapter = adapter
        self.at_once = at_once  # questions that are answered at the same time

    def __enter__(self) -> Self:
        for path in (self.server, self.model, self.adapter):
            if path and not path.is_file():
                raise LocalModelError(f"file not found: {path}")
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        self.url = f"http://127.0.0.1:{port}"
        self.log = tempfile.TemporaryFile()
        command = [
            str(self.server), "--model", str(self.model), "--host", "127.0.0.1", "--port", str(port),
            "--ctx-size", str(CONTEXT_TOKENS * self.at_once), "--parallel", str(self.at_once), "--gpu-layers", "999", "--reasoning-budget", "0", "--no-webui",
        ]
        if self.adapter:
            command += ["--lora", str(self.adapter)]
        try:
            self.process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=self.log, stderr=subprocess.STDOUT)
        except OSError as error:
            self.log.close()
            raise LocalModelError(f"{self.server} cannot be started ({error.strerror})") from error
        try:
            self._wait_until_ready()
        except BaseException:
            self.__exit__()
            raise
        return self

    def __exit__(self, *_) -> None:
        self.process.kill()
        self.process.wait()
        self.log.close()

    def ask(self, instructions: str, question: str, schema: dict, max_tokens: int) -> dict:
        """The answer follows the JSON schema, because the server only lets the model write what fits."""
        request = {
            "messages": [{"role": "system", "content": instructions}, {"role": "user", "content": question}],
            "temperature": 0, "max_tokens": max_tokens,
            "chat_template_kwargs": {"enable_thinking": False},  # training uses the text without it too
            "response_format": {"type": "json_schema", "json_schema": {"name": "answer", "schema": schema}},
        }
        try:
            answer = self._ask("/v1/chat/completions", json.dumps(request).encode(), ANSWER_SECONDS)
            found = json.loads(json.loads(answer)["choices"][0]["message"]["content"])
            if not isinstance(found, dict):
                raise ValueError("it is not an object")
        except (OSError, http.client.HTTPException, ValueError, LookupError, TypeError) as error:
            raise LocalModelError(f"the local model gave no usable answer ({error})") from error
        return found

    def _ask(self, path: str, body: bytes | None, seconds: float) -> bytes:
        request = urllib.request.Request(self.url + path, body, {"Content-Type": "application/json"})
        with LOCAL.open(request, timeout=seconds) as response:
            return response.read()

    def _wait_until_ready(self) -> None:
        deadline = time.monotonic() + START_SECONDS
        while time.monotonic() < deadline:
            if self.process.poll() is not None:
                self.log.seek(0)
                last = self.log.read().decode("utf-8", "replace").strip().splitlines()[-3:]
                raise LocalModelError("llama-server stopped while loading the model:\n  " + "\n  ".join(last))
            try:
                self._ask("/health", None, 2)
                return
            except (OSError, http.client.HTTPException):
                time.sleep(0.3)  # refused or busy while the model loads
        raise LocalModelError(f"the model was not ready after {START_SECONDS} seconds")
