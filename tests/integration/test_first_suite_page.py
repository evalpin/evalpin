"""The files and the commands of ``docs/first-suite.md`` run, and their output is correct (#74)."""

from __future__ import annotations

import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import TYPE_CHECKING, Final

import pytest

from evalpin import cli

if TYPE_CHECKING:
    from collections.abc import Iterator

ROOT: Final = Path(__file__).resolve().parents[2]
TEXT: Final = (ROOT / "docs" / "first-suite.md").read_text(encoding="utf-8")
BLOCKS: Final[dict[str, str]] = dict(
    re.findall(r"<!-- ([a-z]+: \S+) -->\n```[a-z]+\n(.*?)```\n", TEXT, re.S)
)
KEY: Final = "page-key-0123456789"  # gitleaks:allow
FIRST: Final = {
    "You charged my card two times.": "billing",
    "The app closes when I open a photo.": "Bug.",
    "Can I export my data?": "question",
    "When do I get my money back?": "billing",
    "Since the update I cannot log in.": "question",
}
AFTER_THE_CORRECTION: Final = {
    "The app closes when I open a photo.": "bug",
    "Since the update I cannot log in.": "bug",
}


class Handler(BaseHTTPRequestHandler):
    """Play the model of the page. The corrected prompt gives two different replies."""

    def do_POST(self) -> None:
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        system, user = (message["content"] for message in request["messages"])
        replies = FIRST | (AFTER_THE_CORRECTION if "Write only the label" in system else {})
        message = {"role": "assistant", "content": replies[user]}
        answer = {
            "choices": [{"message": message, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": len(system + user) // 4, "completion_tokens": 2},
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
    """Let the test of this file connect to the local server. The rest stays blocked."""
    return True


@pytest.fixture
def url() -> Iterator[str]:
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as httpd:
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        yield f"http://127.0.0.1:{httpd.server_port}/v1"
        httpd.shutdown()
        thread.join()


def replace(path: Path, old: str, new: str) -> None:
    text = path.read_text(encoding="utf-8")
    assert text.count(old) == 1
    path.write_text(text.replace(old, new), encoding="utf-8")


def test_the_example_of_the_page(
    tmp_path: Path, url: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def run(name: str) -> str:
        """Run the commands of a block, compare each exit code, and return the output."""
        block = BLOCKS[f"commands: {name}"]
        commands = re.findall(r"^evalpin (.+?) +# exit (\d)$", block, re.M)
        assert len(commands) == block.count("\n")
        output = ""
        for command, code in commands:
            result = cli.main(command.split())
            out, err = capsys.readouterr()
            assert result == int(code), out + err
            output += out
        return output.replace("host 127.0.0.1", "host api.openai.com")

    assert TEXT.count("\n```") == 2 * len(BLOCKS)  # each block has a marker
    monkeypatch.chdir(tmp_path)
    for name in ("cases.jsonl", "prompt.yaml", "evalpin.yaml"):
        Path(name).write_text(BLOCKS[f"file: {name}"], encoding="utf-8")
    replace(Path("evalpin.yaml"), "https://api.openai.com/v1", url)

    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    assert BLOCKS["output: plan"] in run("plan")
    monkeypatch.setenv("OPENAI_API_KEY", KEY)
    assert BLOCKS["output: record"] in run("record")
    with Path("evalpin.yaml").open("a", encoding="utf-8") as file:
        file.write(BLOCKS["lines: gate"])
    monkeypatch.delenv("OPENAI_API_KEY")  # the page says that this run makes no call
    assert BLOCKS["output: gate"] in run("gate")
    old = re.findall(r"^    content: \"Give.*\n", BLOCKS["file: prompt.yaml"], re.M)
    replace(Path("prompt.yaml"), old[0], BLOCKS["lines: prompt"])
    monkeypatch.setenv("OPENAI_API_KEY", KEY)
    assert BLOCKS["output: prompt"] in run("prompt")
