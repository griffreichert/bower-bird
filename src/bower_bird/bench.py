import argparse
import re
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path

from bower_bird.bench_arms import DatedNotesArm, NoMemoryArm, RawGrepArm, RawLogArm
from bower_bird.bench_schema import ArmOutput, BenchCase, BenchResult, SourceRef
from bower_bird.config import Config

ARMS = {arm.name: arm for arm in (NoMemoryArm, RawGrepArm, RawLogArm, DatedNotesArm)}
TURN_TOLERANCE = 2


def normalize(text: str) -> str:
    """Lowercase and collapse punctuation and whitespace to single spaces."""
    return re.sub(r"[\W_]+", " ", text).strip().casefold()


def contains_token(line: str, token: str) -> bool:
    """Whether the normalized token appears whole in the normalized line."""
    return f" {normalize(token)} " in f" {normalize(line)} "


def final_line(text: str, label: str) -> str:
    """Return what follows the last `label:` line in the reply, else empty."""
    matches = re.findall(rf"^\W*{label}:[ \t]*(.*)$", text, re.MULTILINE | re.I)
    return matches[-1].strip() if matches else ""


def parse_sources(line: str) -> list[SourceRef]:
    """Parse `<session>:<turn>, ...`, dropping entries that are not that."""
    refs = []
    for part in line.split(","):
        session, _, turn = part.strip().strip("`").rpartition(":")
        if session and turn.isdigit() and int(turn) > 0:
            refs.append(SourceRef(session=session, turns=[int(turn)]))
    return refs


def cites(cited: list[SourceRef], required: SourceRef) -> bool:
    """Whether a cited line sits in the required transcript, near an accepted line."""
    return any(
        Path(ref.session).name == Path(required.session).name
        and any(abs(ref.turns[0] - t) <= TURN_TOLERANCE for t in required.turns)
        for ref in cited
    )


def grade(case: BenchCase, arm: str, model: str, output: ArmOutput) -> BenchResult:
    """Grade one arm output deterministically against the case."""
    answer = final_line(output.text, "ANSWER")
    cited = parse_sources(final_line(output.text, "SOURCES"))
    return BenchResult(
        case_id=case.id,
        arm=arm,
        family=case.family,
        model=model,
        answer=output.text,
        token_ok=contains_token(answer, case.expected_answer),
        stale_hit=any(contains_token(answer, s) for s in case.stale_answers),
        provenance_ok=all(cites(cited, r) for r in case.required_sources),
        cited_sources=cited,
        input_tokens=output.input_tokens,
        output_tokens=output.output_tokens,
    )


def format_table(results: list[BenchResult]) -> str:
    """Render score and provenance rate per model and arm, by family and overall."""
    families = sorted({r.family for r in results})
    columns = [*families, "overall"]
    cells = defaultdict(list)
    for r in results:
        cells[r.model, r.arm, r.family].append(r)
        cells[r.model, r.arm, "overall"].append(r)
    header = ["model", "arm", *(f"{c} score/prov" for c in columns)]
    rows = [header]
    for model, arm in dict.fromkeys((r.model, r.arm) for r in results):
        row = [model, arm]
        for column in columns:
            group = cells[model, arm, column]
            score = sum(r.score for r in group)
            prov = sum(r.provenance_ok for r in group)
            row.append(f"{score}/{len(group)}  {prov}/{len(group)}")
        rows.append(row)
    widths = [max(len(row[i]) for row in rows) for i in range(len(header))]
    return "\n".join(
        "  ".join(cell.ljust(width) for cell, width in zip(row, widths, strict=True))
        for row in rows
    )


def run(
    cases_dir: Path, arm_names: list[str], models: list[str], config: Config
) -> Path:
    """Run every case under every model and arm, write the JSONL, print the table."""
    cases = [
        BenchCase.model_validate_json(p.read_text())
        for p in sorted(cases_dir.glob("*.json"))
    ]
    arms = [
        (model, ARMS[name](model, config)) for model in models for name in arm_names
    ]
    results = [
        grade(case, arm.name, model, arm.answer(case))
        for case in cases
        for model, arm in arms
    ]
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    out = config.bench_data_path / "bench" / "results" / f"{stamp}.jsonl"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("".join(r.model_dump_json() + "\n" for r in results))
    print(format_table(results))
    return out


def main() -> int:
    """`python -m bower_bird.bench` entry point."""
    parser = argparse.ArgumentParser(prog="bench")
    parser.add_argument("--cases", type=Path, required=True)
    parser.add_argument("--arms", default=",".join(ARMS))
    parser.add_argument("--models", default=",".join(Config.llm.bench_models))
    args = parser.parse_args()
    out = run(args.cases, args.arms.split(","), args.models.split(","), Config())
    print(f"results: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
