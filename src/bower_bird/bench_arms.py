import re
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
        files = {
            session: (self.data_path / session).read_text().splitlines()
            for session in case.sessions
        }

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

        @beta_tool
        def read(session: str, start: int, end: int) -> str:
            """Read numbered lines from one session transcript.

            Parameters
            ----------
            session : str
                A session path exactly as grep printed it.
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

        runner = anthropic_client().beta.messages.tool_runner(
            model=self.model,
            max_tokens=llm.bench_max_tokens,
            max_iterations=llm.bench_max_turns,
            output_config={"effort": llm.effort},
            messages=[{"role": "user", "content": build_prompt(case)}],
            tools=[grep, read],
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
