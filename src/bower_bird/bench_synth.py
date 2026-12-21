import argparse
import json
import random
import shutil
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

from bower_bird.bench_episodes import (
    PARAMS,
    SERVICES,
    Episode,
    Turn,
    param_value,
    plan_episodes,
)
from bower_bird.bench_schema import BenchCase, SourceRef
from bower_bird.config import Config

ENVS = ["staging", "prod-east", "prod-west", "canary"]
BASE_TIME = datetime(2026, 1, 1, tzinfo=UTC)
SESSION_GAP = timedelta(hours=1)
RECORD_GAP = timedelta(seconds=10)
RECORDS_PER_TURN = 4
CWD = "/srv/fleet"


def zipf_choice(rng: random.Random, items: list):
    """Pick an item with weight 1/rank, so early items dominate."""
    return rng.choices(items, weights=[1 / (i + 1) for i in range(len(items))])[0]


def noise_turn(rng: random.Random, reserved: set[tuple[str, str]]) -> Turn:
    """Return a routine ops turn; config reads skip service/parameter pairs in `reserved`."""
    service = zipf_choice(rng, SERVICES)
    kind = rng.choice(["test", "deploy", "logs", "config"])
    free = [p for p in PARAMS if (service, p) not in reserved]
    if kind == "config" and not free:
        kind = "logs"
    match kind:
        case "test":
            passed, failed = rng.randint(20, 400), rng.choice([0, 0, 1, 2, 3])
            return Turn(
                f"Run the test suite for {service}.",
                f"make test SERVICE={service}",
                f"{passed} passed, {failed} failed in {rng.randint(3, 90)}s",
                f"Tests for {service}: {passed} passed, {failed} failed.",
            )
        case "deploy":
            env, build = rng.choice(ENVS), rng.randint(1000, 9999)
            return Turn(
                f"Deploy {service} to {env}.",
                f"deployctl push {service} --env {env}",
                f"deployed {service} build {build} to {env}",
                f"{service} build {build} is live in {env}.",
            )
        case "logs":
            warns, latency = rng.randint(0, 40), rng.randint(5, 900)
            return Turn(
                f"Tail the logs for {service}.",
                f"tail -n 50 /var/log/{service}.log",
                f"{warns} warnings in the last 50 lines, median latency {latency}ms",
                f"{service} logged {warns} warnings; median latency {latency}ms.",
            )
        case _:
            param = zipf_choice(rng, free)
            value = param_value(rng, param)
            return Turn(
                f"Show the {param} setting for {service}.",
                f"svcctl get {service} '{param}'",
                f"{service} {param} = {value}",
                f"The {param} for {service} reads {value}.",
            )


def place_steps(
    rng: random.Random, scale: int, episodes: list[Episode]
) -> list[list[tuple[Turn, str | None]]]:
    """Assign each step a session, strictly later per step when sessions allow.

    Returns the planted turns per session in chain order, each tagged with its
    case id when it is the deciding statement.
    """
    planted = [[] for _ in range(scale)]
    for episode in episodes:
        count = len(episode.steps)
        slots = (
            rng.sample(range(scale), count)
            if scale >= count
            else rng.choices(range(scale), k=count)
        )
        for j, slot in enumerate(sorted(slots)):
            deciding = episode.required and j == count - 1
            planted[slot].append((episode.steps[j], episode.id if deciding else None))
    return planted


def build_session(
    rng: random.Random,
    planted: list[tuple[Turn, str | None]],
    reserved: set[tuple[str, str]],
) -> list[tuple[Turn, str | None]]:
    """Pad planted turns with 3 to 8 noise turns, keeping the planted order."""
    turns = [(noise_turn(rng, reserved), None) for _ in range(rng.randint(3, 8))]
    positions = sorted(rng.randint(0, len(turns)) for _ in planted)
    for position, item in reversed(list(zip(positions, planted, strict=True))):
        turns.insert(position, item)
    return turns


def render_session(
    rng: random.Random, session_id: str, index: int, turns: list[Turn]
) -> list[str]:
    """Render turns as Claude Code style JSONL records, four per turn."""
    clock = BASE_TIME + index * SESSION_GAP
    parent = None
    lines = []

    def emit(kind: str, content) -> str:
        nonlocal clock, parent
        record_id = str(uuid.UUID(int=rng.getrandbits(128)))
        lines.append(
            json.dumps(
                {
                    "type": kind,
                    "message": {"role": kind, "content": content},
                    "timestamp": clock.isoformat().replace("+00:00", "Z"),
                    "sessionId": session_id,
                    "uuid": record_id,
                    "parentUuid": parent,
                    "cwd": CWD,
                },
                ensure_ascii=False,
            )
        )
        clock += RECORD_GAP
        parent = record_id
        return record_id

    for turn in turns:
        emit("user", turn.prompt)
        call_id = f"toolu_{rng.getrandbits(96):024x}"
        emit(
            "assistant",
            [
                {
                    "type": "tool_use",
                    "id": call_id,
                    "name": "Bash",
                    "input": {"command": turn.command},
                }
            ],
        )
        emit(
            "user",
            [{"type": "tool_result", "tool_use_id": call_id, "content": turn.result}],
        )
        emit("assistant", [{"type": "text", "text": turn.reply}])
    return lines


def generate(scale: int, seed: int, per_family: int, config: Config) -> Path:
    """Write `s<scale>` sessions and case files under the data repo, replacing any."""
    rng = random.Random(seed)
    session_ids = [str(uuid.UUID(int=rng.getrandbits(128))) for _ in range(scale)]
    episodes, reserved = plan_episodes(rng, per_family)
    planted = place_steps(rng, scale, episodes)
    root = config.bench_data_path / "bench" / "cases" / "synthetic" / f"s{scale}"
    shutil.rmtree(root, ignore_errors=True)
    (root / "sessions").mkdir(parents=True)
    paths = [
        f"bench/cases/synthetic/s{scale}/sessions/{sid}.jsonl" for sid in session_ids
    ]
    deciding = {}
    for i, sid in enumerate(session_ids):
        turns = build_session(rng, planted[i], reserved)
        for t, (_, tag) in enumerate(turns):
            if tag:
                deciding[tag] = SourceRef(
                    session=paths[i],
                    turns=[RECORDS_PER_TURN * t + 3, RECORDS_PER_TURN * t + 4],
                )
        lines = render_session(rng, sid, i, [turn for turn, _ in turns])
        (root / "sessions" / f"{sid}.jsonl").write_text("\n".join(lines) + "\n")
    for e in episodes:
        case = BenchCase(
            id=e.id,
            family=e.family,
            sessions=paths,
            notes=[],
            probe=e.probe,
            expected_answer=e.expected,
            stale_answers=e.stale,
            required_sources=[deciding[e.id]] if e.required else [],
        )
        (root / f"{e.id}.json").write_text(case.model_dump_json(indent=2) + "\n")
    return root


def main() -> int:
    """`python -m bower_bird.bench_synth` entry point."""
    parser = argparse.ArgumentParser(prog="bench_synth")
    parser.add_argument("--scale", type=int, required=True)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--cases-per-family", type=int, default=2)
    args = parser.parse_args()
    print(generate(args.scale, args.seed, args.cases_per_family, Config()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
