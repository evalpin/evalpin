"""The example of ``docs/spend-cap.md`` runs, and each number of the page is correct (#76)."""

from __future__ import annotations

import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import TYPE_CHECKING, Final

import pytest

from evalpin import cli, ledger
from evalpin.config import DEFAULT_MAX_CALLS, OpenAICompatibleProviderConfig, load_project
from evalpin.messages import Message

if TYPE_CHECKING:
    from collections.abc import Iterator

ROOT: Final = Path(__file__).resolve().parents[2]
TEXT: Final = (ROOT / "docs" / "spend-cap.md").read_text(encoding="utf-8")
FLAT: Final = " ".join(TEXT.split())
BLOCKS: Final[dict[str, str]] = dict(
    re.findall(r"<!-- ([a-z]+: \S+) -->\n```[a-z]+\n(.*?)```\n", TEXT, re.S)
)
KEY: Final = "page-key-0123456789"  # gitleaks:allow
SCORES: Final = Path(".evalpin/scores.json")


class Server(ThreadingHTTPServer):
    """Play the provider. ``usage`` is what it reports for each call."""

    usage: tuple[int, int] | None = None
    reply: str = "Paris"
    limits: list[int]


class Handler(BaseHTTPRequestHandler):
    server: Server

    def do_POST(self) -> None:
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.limits.append(request["max_completion_tokens"])
        message = {"role": "assistant", "content": self.server.reply}
        answer: dict[str, object] = {"choices": [{"message": message, "finish_reason": "stop"}]}
        if self.server.usage is not None:
            tokens = zip(("prompt_tokens", "completion_tokens"), self.server.usage, strict=True)
            answer["usage"] = dict(tokens)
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
def server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Server]:
    """Start the provider, and write the example of the page to the current folder."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OPENAI_API_KEY", KEY)
    assert cli.main(["init"]) == 0
    with Server(("127.0.0.1", 0), Handler) as httpd:
        httpd.limits = []
        config = BLOCKS["file: evalpin.yaml"]
        url = f"http://127.0.0.1:{httpd.server_port}/v1"
        assert config.count("https://api.openai.com/v1") == 1
        Path("evalpin.yaml").write_text(
            config.replace("https://api.openai.com/v1", url), encoding="utf-8"
        )
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        yield httpd
        httpd.shutdown()
        thread.join()


def add_a_judge() -> None:
    with Path("evalpin.yaml").open("a", encoding="utf-8") as file:
        file.write(
            "      - id: tone\n"
            "        type: llm-rubric\n"
            "        provider: openai\n"
            "        model: your-model\n"
            "        params: {max_completion_tokens: 1000}\n"
            "        options: {rubric: '2 is polite, 1 is not.', scale: 2}\n"
        )


def last_line(capsys: pytest.CaptureFixture[str]) -> str:
    return capsys.readouterr().out.splitlines()[-1]


def test_each_block_has_a_marker() -> None:
    assert TEXT.count("\n```") == 2 * len(BLOCKS)


def test_the_dry_run(
    server: Server, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY")
    before = {path: path.read_bytes() for path in Path().rglob("*") if path.is_file()}
    commands = re.findall(r"^evalpin (.+?) +# exit (\d)$", BLOCKS["commands: plan"], re.M)
    capsys.readouterr()
    codes, outputs = [], []
    for command, _ in commands:
        codes.append(str(cli.main(command.split())))
        outputs.append(capsys.readouterr().out.replace("host 127.0.0.1", "host api.openai.com"))
    assert codes == [code for _, code in commands] == ["0", "4"]
    assert outputs[0] == BLOCKS["output: plan"]
    assert {path: path.read_bytes() for path in Path().rglob("*") if path.is_file()} == before
    assert server.limits == []


@pytest.mark.usefixtures("server")
def test_the_calculation_of_one_call() -> None:
    table = re.search(r"<!-- example: call -->\n((?:\|.*\n)+)", TEXT)
    assert table is not None
    rows = [[c.strip() for c in row.strip("|").split("|")] for row in table[1].splitlines()[2:]]
    config = load_project(Path("evalpin.yaml")).loaded.config
    suite, provider = config.suites[0], config.providers["openai"]
    assert isinstance(provider, OpenAICompatibleProviderConfig)
    price = provider.prices["your-model"]
    question = json.loads(Path("cases/qa.jsonl").read_text(encoding="utf-8").splitlines()[0])
    texts = ["Answer briefly.", question["vars"]["question"]]
    assert all(f'"{text}"' in TEXT for text in texts)
    messages = [Message("system", texts[0]), Message("user", texts[1])]
    size, limit = ledger.worst_case_input_tokens(messages), suite.params["max_completion_tokens"]
    assert isinstance(limit, int)
    each, once = ledger.TOKENS_PER_MESSAGE, ledger.TOKENS_PER_REQUEST
    assert f"adds {each} tokens for each message, and {once} tokens for the request" in FLAT
    parts = f"{len(texts[0])} + {len(texts[1])}"
    assert rows == [
        [
            f"Input: {parts} bytes, 2 messages, 1 request",
            f"{parts} + {2 * each} + {once} = {size}",
            ledger.usd(price.input_per_mtok),
            ledger.usd(ledger.cost_usd(size, 0, price)),
        ],
        [
            "Output: the limit",
            str(limit),
            ledger.usd(price.output_per_mtok),
            ledger.usd(ledger.cost_usd(0, limit, price)),
        ],
        ["Sum", "", "", ledger.usd(ledger.cost_usd(size, limit, price))],
    ]


@pytest.mark.parametrize(
    ("usage", "cost", "text"),
    [
        ((23, 100), "$0.004184", "23 input tokens and 100 output tokens, the run costs $0.004184"),
        (None, "$0.08079", "reports no token counts, `record` uses the worst case"),
    ],
)
def test_the_real_cost(
    server: Server,
    capsys: pytest.CaptureFixture[str],
    usage: tuple[int, int] | None,
    cost: str,
    text: str,
) -> None:
    assert text in FLAT
    server.usage = usage
    assert cli.main(["record"]) == 0
    assert last_line(capsys) == f"result: exit 0 OK (4 of 4 recordings written, 4 calls, {cost})"
    assert server.limits == [2000] * 4  # evalpin sends the limit with each request


def test_a_cap_below_the_highest_cost_stops_before_the_first_call(server: Server) -> None:
    assert cli.main(["record", "--max-cost", "0.05"]) == 4
    assert server.limits == []


def test_a_provider_that_ignores_the_limit(
    server: Server, capsys: pytest.CaptureFixture[str]
) -> None:
    """The run costs more than its cap. The next run continues, and it has a full cap again."""
    server.usage = (23, 6000)
    scores = SCORES.read_bytes()
    assert cli.main(["record"]) == 4
    assert last_line(capsys) + "\n" == BLOCKS["output: ignored"]
    assert SCORES.read_bytes() == scores
    assert cli.main(["record"]) == 0
    assert "(2 of 2 recordings written, 2 calls, $0.120092)" in last_line(capsys)
    assert SCORES.read_bytes() != scores
    assert len(server.limits) == 4


def test_the_call_cap_stops_the_run_and_the_next_run_continues(
    server: Server, capsys: pytest.CaptureFixture[str]
) -> None:
    server.usage = (23, 100)
    assert cli.main(["record", "--max-calls", "3"]) == 4
    assert "(3 of 4 recordings written, 3 calls, " in last_line(capsys)
    assert cli.main(["record", "--max-calls", "3"]) == 0
    assert "(1 of 1 recording written, 1 call, " in last_line(capsys)


def test_a_provider_that_counts_more_input_tokens(
    server: Server, capsys: pytest.CaptureFixture[str]
) -> None:
    """The output obeys the limit, but the call costs more than its worst case."""
    server.usage = (60_000, 2000)
    assert cli.main(["record"]) == 4
    assert "(1 of 4 recordings written, 1 call, $0.14)" in last_line(capsys)


def test_max_cost_replaces_a_cap_that_a_pull_request_raised(server: Server) -> None:
    config = Path("evalpin.yaml")
    text = config.read_text(encoding="utf-8")
    assert text.count("max_cost_usd: 0.10") == 1
    config.write_text(text.replace("max_cost_usd: 0.10", "max_cost_usd: 1000"), encoding="utf-8")
    assert cli.main(["record", "--max-cost", "0.05"]) == 4
    assert server.limits == []


def test_with_a_judge_the_dry_run_is_an_estimate(
    server: Server, capsys: pytest.CaptureFixture[str]
) -> None:
    """A long reply makes the grades more expensive, so the run stops after the replies."""
    add_a_judge()
    capsys.readouterr()
    assert cli.main(["record", "--all", "--dry-run", "--max-cost", "0.19"]) == 0
    output = capsys.readouterr().out
    assert "estimated cost $0.189928 with no retry" in output
    assert "about $0.189928 with no retry)" in output
    assert "highest possible cost" not in output
    assert "at most" not in output

    server.usage = (23, 2000)
    server.reply = "word " * 3000
    assert cli.main(["record", "--max-cost", "0.19"]) == 4
    assert "the grades do not fit in the spend cap" in capsys.readouterr().err
    assert server.limits == [2000] * 4
    server.reply = '{"score": 2, "reason": "polite"}'
    server.limits.clear()
    assert cli.main(["record", "--max-cost", "1"]) == 0
    assert server.limits == [1000] * 4  # the grades only


def test_a_dry_run_does_not_test_the_call_cap(server: Server) -> None:
    row = re.search(r"^\| Call cap \|.*\| (\d+) \|$", TEXT, re.M)
    assert row is not None
    assert int(row[1]) == DEFAULT_MAX_CALLS
    assert f"For more than {row[1]} calls, " in FLAT
    assert cli.main(["record", "--all", "--dry-run", "--max-calls", "3"]) == 0
    assert cli.main(["record", "--all", "--max-calls", "3"]) == 4
    assert server.limits == []
