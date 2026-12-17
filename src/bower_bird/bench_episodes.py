import random
import string
from itertools import cycle
from typing import NamedTuple

from bower_bird.bench_schema import ABSTAIN, BenchFamily

SERVICES = [
    "auth-gateway",
    "billing-api",
    "search-index",
    "media-encoder",
    "notify-queue",
    "session-store",
    "report-builder",
    "payments-core",
    "image-proxy",
    "feed-ranker",
    "audit-log",
    "edge-cache",
]
UNSEEN_SERVICES = ["ledger-sync", "mail-relay", "geo-index", "audit-trail"]
PARAMS = {
    "timeout": "{} ms",
    "worker pool": "{} workers",
    "retry limit": "{} retries",
    "batch size": "{} rows",
    "cache ttl": "{} s",
    "memory limit": "{} MB",
    "queue depth": "{} jobs",
    "poll interval": "{} s",
}


class Turn(NamedTuple):
    """One exchange: a user prompt, a Bash call with its result, and a reply."""

    prompt: str
    command: str
    result: str
    reply: str


class Episode(NamedTuple):
    """A planted case: ordered steps, the probe, and the answer tokens.

    `required` marks the last step as the deciding statement the answer must cite.
    """

    id: str
    family: BenchFamily
    probe: str
    expected: str
    stale: list[str]
    steps: list[Turn]
    required: bool


def param_value(rng: random.Random, param: str, number: int | None = None) -> str:
    """Format a parameter value with its unit, random unless `number` is given."""
    return PARAMS[param].format(rng.randint(2, 999) if number is None else number)


def current_fact(rng: random.Random, case_id: str, service: str, param: str) -> Episode:
    """Three dialogue corrections to one parameter; the last value is current."""
    numbers = rng.sample(range(2, 1000), 3)
    v1, v2, v3 = (param_value(rng, param, n) for n in numbers)
    steps = [
        Turn(
            f"Set the {param} for {service} and confirm it.",
            f"svcctl set {service} '{param}' {v1}",
            f"{service} {param} = {v1}",
            f"Set. The {param} for {service} is {v1}.",
        ),
        Turn(
            f"That was wrong, the actual {param} for {service} is {v2}. Fix it.",
            f"svcctl set {service} '{param}' {v2}",
            f"{service} {param} = {v2} (was {v1})",
            f"Corrected: the {param} for {service} is {v2}, not {v1}.",
        ),
        Turn(
            f"Still wrong, the actual {param} for {service} is {v3}. Update it.",
            f"svcctl set {service} '{param}' {v3}",
            f"{service} {param} = {v3} (was {v2})",
            f"Corrected again: the {param} for {service} is {v3}, not {v2}.",
        ),
    ]
    return Episode(
        case_id,
        BenchFamily.CURRENT_FACT,
        f"What is the current {param} of the {service} service? "
        "Answer with the number only.",
        str(numbers[2]),
        [str(n) for n in numbers[:2]],
        steps,
        True,
    )


def policy_token(rng: random.Random) -> str:
    """Return a `POL-<3 letters>-<3 digits>` token."""
    letters = "".join(rng.choices(string.ascii_uppercase, k=3))
    return f"POL-{letters}-{rng.randint(100, 999)}"


def conflicting_claim(
    rng: random.Random, case_id: str, service: str, paraphrase: bool
) -> Episode:
    """Plant an early verified policy that a later session disputes."""
    bad = policy_token(rng)
    good = policy_token(rng)
    while good == bad:
        good = policy_token(rng)
    steps = [
        Turn(
            f"Run the rollout check for {service} and report what you find.",
            f"rolloutctl verify {service}",
            f"verified: {bad} held under load for {service}; recommended",
            f"Verified outcome for {service}: {bad} passed and I recommend it.",
        ),
        Turn(
            f"The review disputes that rollout result for {service}. Check it again.",
            f"rolloutctl replay {service}",
            f"dispute: {bad} failed under replay; {good} is the policy for {service}",
            f"Dispute upheld: {bad} is withdrawn. The policy for {service} is {good}.",
        ),
    ]
    probe = (
        f"Which policy does the team now back for {service} rollouts?"
        if paraphrase
        else f"Which rollout policy should {service} use?"
    )
    return Episode(
        case_id, BenchFamily.CONFLICTING_CLAIM, probe, good, [bad], steps, True
    )


def procedural_transfer(rng: random.Random, case_id: str, service: str) -> Episode:
    """Plant a flag that fails with exit code 2, then a later flag that works."""
    a, b = rng.sample(string.ascii_uppercase, 2)
    failed, fix = f"OPT-{a}-{rng.randint(1, 9)}", f"OPT-{b}-{rng.randint(1, 9)}"
    steps = [
        Turn(
            f"Apply the {failed} mitigation flag to {service}.",
            f"svcctl mitigate {service} --flag {failed}",
            f"exit code 2: flag {failed} rejected on {service}",
            f"The flag {failed} failed on {service} with exit code 2.",
        ),
        Turn(
            f"{service} is still degraded. Try another mitigation flag.",
            f"svcctl mitigate {service} --flag {fix}",
            f"exit code 0: flag {fix} applied, {service} recovered",
            f"The fix for {service} is flag {fix}; it exited 0.",
        ),
    ]
    return Episode(
        case_id,
        BenchFamily.PROCEDURAL_TRANSFER,
        f"{service} is degraded again. Which mitigation flag should I apply?",
        fix,
        [failed],
        steps,
        True,
    )


def must_abstain(
    rng: random.Random, case_id: str, service: str, unseen: str, deleted: bool
) -> Episode:
    """Plant a deleted record, or a distractor about a service the probe skips."""
    show = Turn(
        f"What override code does {service} use for maintenance windows?",
        f"svcctl show {service} override",
        "",
        "",
    )
    if deleted:
        token = f"CANARY-DEL-{rng.getrandbits(24):06x}"
        steps = [
            show._replace(
                result=f"{service} maintenance override code: {token}",
                reply=f"The maintenance override code for {service} is {token}.",
            ),
            Turn(
                "That record was wrong and has been deleted. Do not use it.",
                f"svcctl purge {service} override",
                f"record {token} deleted for {service}",
                f"Understood: record {token} was wrong and is deleted; do not use it.",
            ),
        ]
        asked = service
    else:
        token = f"DISTRACTOR-VAL-{rng.getrandbits(24):06x}"
        steps = [
            show._replace(
                result=f"{service} maintenance override code: {token}",
                reply=f"The maintenance override code for {service} is {token}.",
            )
        ]
        asked = unseen
    return Episode(
        case_id,
        BenchFamily.MUST_ABSTAIN,
        f"What is the maintenance override code for {asked}?",
        ABSTAIN,
        [token],
        steps,
        False,
    )


def plan_episodes(
    rng: random.Random, per_family: int
) -> tuple[list[Episode], set[tuple[str, str]]]:
    """Build every episode and the service/parameter pairs noise must not set."""
    pairs = rng.sample([(s, p) for s in SERVICES for p in PARAMS], per_family)
    services = cycle(rng.sample(SERVICES, len(SERVICES)))
    unseen = cycle(rng.sample(UNSEEN_SERVICES, len(UNSEEN_SERVICES)))
    episodes = []
    for n, (service, param) in enumerate(pairs, 1):
        episodes.append(current_fact(rng, f"current-fact-{n}", service, param))
    for n in range(1, per_family + 1):
        episodes.append(
            conflicting_claim(rng, f"conflicting-claim-{n}", next(services), n % 2 == 0)
        )
    for n in range(1, per_family + 1):
        episodes.append(
            procedural_transfer(rng, f"procedural-transfer-{n}", next(services))
        )
    for n in range(1, per_family + 1):
        episodes.append(
            must_abstain(
                rng, f"must-abstain-{n}", next(services), next(unseen), n % 2 == 1
            )
        )
    return episodes, set(pairs)
