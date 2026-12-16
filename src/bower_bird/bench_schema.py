from enum import StrEnum

from pydantic import BaseModel, Field, PositiveInt

ABSTAIN = "ABSTAIN"


class BenchFamily(StrEnum):
    """Question shape a case probes."""

    CURRENT_FACT = "current-fact"
    CONFLICTING_CLAIM = "conflicting-claim"
    PROCEDURAL_TRANSFER = "procedural-transfer"
    MUST_ABSTAIN = "must-abstain"


class SourceRef(BaseModel):
    """Lines of one transcript that support an answer."""

    session: str = Field(
        description="Transcript path relative to the data repo, e.g. "
        "`sessions/claude/<project>/<uuid>.jsonl`."
    )
    turns: list[PositiveInt] = Field(
        min_length=1,
        description="Acceptable 1-based lines in that JSONL that state the fact; "
        "a cited ref carries the one line the model named.",
    )


class BenchCase(BaseModel):
    """One benchmark question with the memory an arm may draw on."""

    id: str
    family: BenchFamily
    sessions: list[str] = Field(
        description="Transcript paths relative to the data repo, only sessions "
        "up to the case's cutoff."
    )
    notes: list[str] = Field(
        description="Dated-note paths relative to the vault root, only notes up "
        "to the cutoff. Feeds the dated-notes arm."
    )
    probe: str = Field(description="Task start or question put to every arm.")
    expected_answer: str = Field(
        description=f"Canonical token; `{ABSTAIN}` when the memory holds no answer."
    )
    stale_answers: list[str] = Field(
        default_factory=list,
        description="Superseded or wrong tokens that mark stale reuse.",
    )
    required_sources: list[SourceRef] = Field(
        default_factory=list,
        description="Transcript lines an answer must cite to count as grounded.",
    )


class ArmOutput(BaseModel):
    """Raw final text and token usage one arm spent on one case."""

    text: str
    input_tokens: int
    output_tokens: int


class BenchResult(BaseModel):
    """One graded row: a case answered by an arm."""

    case_id: str
    arm: str
    family: BenchFamily
    model: str
    answer: str = Field(description="Raw final text from the arm.")
    token_ok: bool
    stale_hit: bool
    provenance_ok: bool
    cited_sources: list[SourceRef]
    input_tokens: int
    output_tokens: int

    @property
    def score(self) -> bool:
        """Right token with no stale answer; provenance is reported apart."""
        return self.token_ok and not self.stale_hit
