import json
import re
import sqlite3
from pathlib import Path
from typing import Protocol

from anthropic import beta_tool

from bower_bird.bench_schema import ABSTAIN, ArmOutput, BenchCase
from bower_bird.config import Config
from bower_bird.llm import anthropic_client, first_text

PROMPT = (
    "Answer the question using only what the memory available to you "
    "establishes. If it does not establish an answer, answer {abstain}.\n\n"
    "{context}Question: {probe}\n\n"
    "End your reply with exactly these two lines:\n"
    "ANSWER: <the short answer token, or {abstain}>\n"
    "SOURCES: <session path>:<line number>, ... (empty if none)"
)


class Arm(Protocol):
    """A memory strategy under test, answering one case at a time."""

    name: str

    def answer(self, case: BenchCase) -> ArmOutput:
        """Return the arm's raw final text and token usage for the case."""
        ...


def build_prompt(case: BenchCase, context: str = "") -> str:
    """Wrap the probe in the answer format every arm shares."""
    return PROMPT.format(abstain=ABSTAIN, context=context, probe=case.probe)


def ask(model: str, prompt: str) -> ArmOutput:
    """Send one prompt with no tools and wrap the reply."""
    message = anthropic_client().messages.create(
        model=model,
        max_tokens=Config.llm.bench_max_tokens,
        output_config={"effort": Config.llm.effort},
        messages=[{"role": "user", "content": prompt}],
    )
    return ArmOutput(
        text=first_text(message),
        input_tokens=message.usage.input_tokens,
        output_tokens=message.usage.output_tokens,
    )


class NoMemoryArm:
    """Probe only: what the model knows with no memory."""

    name = "no-memory"

    def __init__(self, model: str, config: Config) -> None:
        """Bind the model under test; no memory needs no config."""
        self.model = model

    def answer(self, case: BenchCase) -> ArmOutput:
        """Ask the probe with no context."""
        return ask(self.model, build_prompt(case))


class DatedNotesArm:
    """The case's dated notes inlined into the prompt."""

    name = "dated-notes"

    def __init__(self, model: str, config: Config) -> None:
        """Bind the model and the vault root the note paths resolve against."""
        self.model = model
        self.vault_root = config.vault_path.parent

    def answer(self, case: BenchCase) -> ArmOutput:
        """Ask the probe with every note up to the cutoff in view."""
        notes = "\n\n".join(
            f"### {path}\n{(self.vault_root / path).read_text()}" for path in case.notes
        )
        return ask(self.model, build_prompt(case, f"Dated notes:\n\n{notes}\n\n"))


def read_tool(files: dict[str, list[str]]):
    """Build the `read` tool over the case's transcripts, keyed by session path."""
    llm = Config.llm

    @beta_tool
    def read(session: str, start: int, end: int) -> str:
        """Read numbered lines from one session transcript.

        Parameters
        ----------
        session : str
            A session path exactly as another tool printed it.
        start : int
            First line number, 1-based.
        end : int
            Last line number, inclusive.

        Returns
        -------
        str
            `<line>: <text>` per line, long lines cut.
        """
        if session not in files:
            return f"unknown session: {session}"
        last = min(end, start + llm.bench_max_hits - 1)
        return "\n".join(
            f"{number}: {files[session][number - 1][: llm.bench_read_chars]}"
            for number in range(max(start, 1), min(last, len(files[session])) + 1)
        )

    return read


def run_tools(model: str, case: BenchCase, tools: list) -> ArmOutput:
    """Run the model in a tool loop over `tools` and sum its token usage."""
    llm = Config.llm
    runner = anthropic_client().beta.messages.tool_runner(
        model=model,
        max_tokens=llm.bench_max_tokens,
        max_iterations=llm.bench_max_turns,
        output_config={"effort": llm.effort},
        messages=[{"role": "user", "content": build_prompt(case)}],
        tools=tools,
    )
    input_tokens = output_tokens = 0
    final = None
    for final in runner:
        input_tokens += final.usage.input_tokens
        output_tokens += final.usage.output_tokens
    return ArmOutput(
        text=first_text(final) if final else "",
        input_tokens=input_tokens,
        output_tokens=output_tokens,
    )


def load_sessions(data_path: Path, case: BenchCase) -> dict[str, list[str]]:
    """Read each of the case's session transcripts into a list of JSONL lines."""
    return {
        session: (data_path / session).read_text().splitlines()
        for session in case.sessions
    }


class RawGrepArm:
    """Tool loop with grep and read over only the case's transcripts."""

    name = "raw-grep"

    def __init__(self, model: str, config: Config) -> None:
        """Bind the model and the data repo the session paths resolve against."""
        self.model = model
        self.data_path = config.bench_data_path

    def answer(self, case: BenchCase) -> ArmOutput:
        """Let the model search the case's sessions, then answer."""
        llm = Config.llm
        files = load_sessions(self.data_path, case)

        @beta_tool
        def grep(pattern: str) -> str:
            """Search every session transcript with a regex.

            Parameters
            ----------
            pattern : str
                Case-insensitive regular expression.

            Returns
            -------
            str
                Matching lines as `<session path>:<line>: <text>`.
            """
            regex = re.compile(pattern, re.IGNORECASE)
            hits = []
            for session, lines in files.items():
                for number, line in enumerate(lines, 1):
                    if match := regex.search(line):
                        start = max(0, match.start() - llm.bench_line_chars // 2)
                        text = line[start : start + llm.bench_line_chars]
                        hits.append(f"{session}:{number}: {text}")
                        if len(hits) == llm.bench_max_hits:
                            return "\n".join(hits) + "\n(truncated)"
            return "\n".join(hits) or "no matches"

        return run_tools(self.model, case, [grep, read_tool(files)])


def flatten_text(content) -> str:
    """Join a tool_result's content, a string or a list of text parts, into text."""
    if isinstance(content, str):
        return content
    return "\n".join(p.get("text", "") for p in content or [] if isinstance(p, dict))


def record_events(record: dict) -> list[tuple[str, str]]:
    """Return the (kind, text) rows one `user` or `assistant` record yields."""
    role = record["type"]
    content = record.get("message", {}).get("content")
    if isinstance(content, str):
        return [(role, content)]
    events = []
    for part in content or []:
        match part.get("type"):
            case "text":
                events.append((role, part.get("text", "")))
            case "tool_use":
                call = json.dumps(part.get("input", {}))
                events.append(("tool_use", f"{part.get('name', '')} {call}"))
            case "tool_result":
                events.append(("tool_result", flatten_text(part.get("content"))))
    return events


def build_event_db(files: dict[str, list[str]]) -> sqlite3.Connection:
    """Load transcript content parts into a read-only in-memory FTS5 table."""
    db = sqlite3.connect(":memory:")
    db.execute(
        "CREATE VIRTUAL TABLE events USING fts5("
        "session UNINDEXED, line UNINDEXED, timestamp UNINDEXED, "
        "kind UNINDEXED, text)"
    )
    for session, lines in files.items():
        for number, raw in enumerate(lines, 1):
            record = json.loads(raw) if raw.strip() else {}
            if record.get("type") not in ("user", "assistant"):
                continue
            db.executemany(
                "INSERT INTO events VALUES (?, ?, ?, ?, ?)",
                [
                    (session, number, record.get("timestamp", ""), kind, text)
                    for kind, text in record_events(record)
                    if text.strip()
                ],
            )
    db.execute("PRAGMA query_only = ON")
    return db


class RawLogArm:
    """Tool loop over a searchable event table built from the case's transcripts."""

    name = "raw-log"

    def __init__(self, model: str, config: Config) -> None:
        """Bind the model and the data repo the session paths resolve against."""
        self.model = model
        self.data_path = config.bench_data_path

    def tools(self, case: BenchCase) -> list:
        """Build the tool set over an event table of only the case's sessions."""
        llm = Config.llm
        files = load_sessions(self.data_path, case)
        db = build_event_db(files)

        @beta_tool
        def sessions() -> str:
            """List the session transcripts available.

            Returns
            -------
            str
                One line per session: path, first and last timestamp, event
                count, and the start of the first user message.
            """
            lines = []
            for path, first, last, count in db.execute(
                "SELECT session, min(timestamp), max(timestamp), count(*) "
                "FROM events GROUP BY session ORDER BY session"
            ).fetchall():
                row = db.execute(
                    "SELECT text FROM events WHERE session = ? AND kind = 'user' "
                    "ORDER BY line LIMIT 1",
                    (path,),
                ).fetchone()
                opening = row[0][:200].replace("\n", " ") if row else ""
                lines.append(f"{path}  {first}  {last}  {count} events  {opening}")
            return "\n".join(lines) or "no sessions"

        @beta_tool
        def search(query: str) -> str:
            """Full-text search over every message and tool call, best match first.

            Parameters
            ----------
            query : str
                SQLite FTS5 query: words, "quoted phrases", OR, NOT, prefix*.

            Returns
            -------
            str
                Hits as `<session path>:<line> [<kind>] <snippet>`, or the
                error text when the query syntax is invalid.
            """
            try:
                rows = db.execute(
                    "SELECT session, line, kind, snippet(events, 4, '', '', '…', 32) "
                    "FROM events WHERE events MATCH ? ORDER BY rank LIMIT ?",
                    (query, llm.bench_max_hits),
                ).fetchall()
            except sqlite3.OperationalError as error:
                return f"error: {error}"
            return (
                "\n".join(
                    f"{session}:{line} [{kind}] {snippet}"
                    for session, line, kind, snippet in rows
                )
                or "no matches"
            )

        @beta_tool
        def sql(query: str) -> str:
            """Run a read-only SQL query over the event table.

            The table is `events(session, line, timestamp, kind, text)`, an
            FTS5 table. `kind` is user, assistant, tool_use or tool_result;
            `line` is the 1-based transcript line number.

            Parameters
            ----------
            query : str
                One SQLite SELECT statement.

            Returns
            -------
            str
                A header line, then tab-separated rows with long cells cut,
                or the error text when the query fails.
            """
            try:
                cursor = db.execute(query)
                rows = cursor.fetchmany(llm.bench_max_hits)
            except sqlite3.Error as error:
                return f"error: {error}"
            header = "\t".join(d[0] for d in cursor.description or [])
            body = (
                "\t".join(str(cell)[: llm.bench_line_chars] for cell in row)
                for row in rows
            )
            return "\n".join([header, *body])

        return [sessions, search, read_tool(files), sql]

    def answer(self, case: BenchCase) -> ArmOutput:
        """Let the model query the case's event table, then answer."""
        return run_tools(self.model, case, self.tools(case))
