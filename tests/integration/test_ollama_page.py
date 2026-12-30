"""``examples/ollama/`` passes ``check``, and the commands of ``docs/ollama.md`` run (#71).

A local server plays Ollama. It gives the replies of the recordings, which came from the real model.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

import pytest

from evalpin import cli
from evalpin.config import LlmRubricGraderConfig, load_project
from evalpin.graders import build_judge
from evalpin.graders.rubric import InvalidGradeError

if TYPE_CHECKING:
    from collections.abc import Iterator

ROOT: Final = Path(__file__).resolve().parents[2]
EXAMPLE: Final = ROOT / "examples" / "ollama"
TEXT: Final = (ROOT / "docs" / "ollama.md").read_text(encoding="utf-8")
BLOCKS: Final[dict[str, str]] = dict(
    re.findall(r"<!-- ([a-z]+: \S+) -->\n```[a-z]+\n(.*?)```\n", TEXT, re.S)
)
CASES: Final[list[dict[str, Any]]] = [
    json.loads(line) for line in (EXAMPLE / "cases.jsonl").read_text(encoding="utf-8").splitlines()
]


def recorded(case_id: str) -> str:
    path = EXAMPLE / ".evalpin" / "recordings" / "order-number" / f"{case_id}.json"
    text = json.loads(path.read_text(encoding="utf-8"))["response"]["text"]
    assert isinstance(text, str)
    return text


def commands(block: str) -> list[tuple[str, str]]:
    return re.findall(r"^evalpin (.+?) +# exit (\d)", BLOCKS[f"commands: {block}"], re.M)


class Server(ThreadingHTTPServer):
    requests: list[dict[str, Any]]


class Handler(BaseHTTPRequestHandler):
    server: Server

    def do_POST(self) -> None:
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.requests.append(request)
        asked = request["messages"][-1]["content"]
        (case,) = [c["id"] for c in CASES if c["vars"]["message"] == asked]
        message = {"role": "assistant", "content": recorded(case)}
        answer = {
            "model": request["model"],
            "choices": [{"message": message, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 50, "completion_tokens": 6},
        }
        body = json.dumps(answer).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002 - the base name
        """Print nothing."""


@pytest.fixture
def allow_loopback() -> bool:
    """Let the tests of this file connect to the local server. The rest stays blocked."""
    return True


@pytest.fixture
def clone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Make a clone that contains the example, as the first commands of the page do."""
    origin = tmp_path / "origin"
    shutil.copytree(EXAMPLE, origin / "examples" / "ollama")
    user = ["-c", "user.name=test", "-c", "user.email=test@example.invalid"]
    for argv in (
        ["init", "-q", "-b", "main", str(origin)],
        ["-C", str(origin), "add", "."],
        ["-C", str(origin), *user, "commit", "-q", "-m", "example"],
        ["clone", "-q", "--depth", "1", origin.as_uri(), str(tmp_path / "evalpin")],
    ):
        subprocess.run(["git", *argv], check=True, timeout=60)  # noqa: S603, S607
    folder = tmp_path / "evalpin" / "examples" / "ollama"
    monkeypatch.chdir(folder)
    return folder


@pytest.fixture
def server(clone: Path) -> Iterator[Server]:
    config = (clone / "evalpin.yaml").read_text(encoding="utf-8")
    assert config.count("http://localhost:11434/v1") == 1
    with Server(("127.0.0.1", 0), Handler) as httpd:
        httpd.requests = []
        url = f"http://127.0.0.1:{httpd.server_port}/v1"
        (clone / "evalpin.yaml").write_text(
            config.replace("http://localhost:11434/v1", url), encoding="utf-8"
        )
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        yield httpd
        httpd.shutdown()
        thread.join()


@pytest.mark.usefixtures("clone")
def test_the_example_passes_check_with_the_output_of_the_page(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert [(command, str(cli.main(command.split()))) for command, _ in commands("look")] == (
        commands("look")
    )
    assert capsys.readouterr().out == BLOCKS["output: check"]
    assert all(recorded(case["id"]) == case["expected"] for case in CASES)


def test_the_commands_of_the_page_record_the_same_files(
    clone: Path, server: Server, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    name, value = re.findall(r"^export (\w+)=(\S+)$", BLOCKS["commands: record"], re.M)[0]
    monkeypatch.setenv(name, value)
    before = {path: path.read_bytes() for path in (clone / ".evalpin").rglob("*.json")}
    calls = []
    for command, code in commands("record"):
        assert str(cli.main(command.split())) == code, capsys.readouterr()
        calls.append(len(server.requests))
    assert calls == [0, 8, 8]
    # The replies of the page are the replies of the recordings, so only the URL and the number of tokens can differ.
    for path, content in before.items():
        if path.name != "scores.json":
            old, new = json.loads(content), json.loads(path.read_bytes())
            assert new["response"] == old["response"]
    request = server.requests[0]
    assert {key: request[key] for key in ("model", "temperature", "seed", "max_tokens")} == {
        "model": "qwen2.5:1.5b-instruct",
        "temperature": 0,
        "seed": 1,
        "max_tokens": 20,
    }


def test_the_config_of_the_page_is_the_config_of_the_example() -> None:
    assert BLOCKS["file: evalpin.yaml"] == (EXAMPLE / "evalpin.yaml").read_text(encoding="utf-8")


def test_the_judge_of_the_page_and_the_message_for_an_answer_that_is_not_json(clone: Path) -> None:
    with (clone / "evalpin.yaml").open("a", encoding="utf-8") as file:
        file.write(BLOCKS["file: judge.yaml"])
    config = load_project(clone / "evalpin.yaml").loaded.config
    judge = config.suites[0].graders[1]
    assert isinstance(judge, LlmRubricGraderConfig)
    assert judge.params["response_format"] == {"type": "json_object"}
    with pytest.raises(InvalidGradeError) as caught:
        build_judge(judge, config.providers["ollama"]).grade("I refuse.", "Hello.")
    assert f"| `no valid grade: {caught.value.problem}` |" in TEXT
    # This grader has response_format already.
    assert caught.value.fix == "Use a different judge model."
    assert "If it is there already, use a different judge model." in TEXT
