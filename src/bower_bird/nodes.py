import uuid
from pathlib import Path
from urllib.parse import urlparse

from bower_bird.config import Config
from bower_bird.ingest import assert_writable, safe_filename, today_iso, yaml_scalar
from bower_bird.marks import Marks
from bower_bird.recall import frontmatter_source_url
from bower_bird.schema import ClippingPlan, EntityRef, PageMeta
from bower_bird.state import canonicalize_url

_LINKS_HEADING = "## Links"  # concept↔concept relations (sibling ideas)
_SOURCES_HEADING = "## Sources"  # source/leaf backlinks — click to read origin


def find_concept_path(config: Config, title: str) -> Path:
    """Resolve a concept note's real path.

    If a note with this title already exists anywhere under brain/bowers/, return
    its actual (possibly nested) path so we link into it rather than creating a
    flat duplicate. Otherwise return the flat path at the bowers root, where new,
    unfiled concepts land until Tier-2 files them into a bower.
    """
    safe = safe_filename(title)
    if config.notes_dir.is_dir():
        for path in config.notes_dir.rglob(f"{safe}.md"):
            return path
    return config.notes_dir / f"{safe}.md"


def find_source_path(config: Config, url: str) -> Path | None:
    """Return the source note in sources/ whose frontmatter ``source`` is ``url``.

    Matches on the canonical URL form, so a note shelved earlier is found
    whether or not this send created it.
    """
    want = canonicalize_url(url)
    for path in config.sources_dir.glob("*.md"):
        found = frontmatter_source_url(path.read_text(encoding="utf-8"))
        if found and canonicalize_url(found) == want:
            return path
    return None


_CONCEPT_STUB = """\
---
title: "{title}"
created: {today}
bower: generated
tags:
  - concept
---
# {title}
"""


def append_link(
    config: Config, path: Path, target_title: str, heading: str = _LINKS_HEADING
) -> None:
    """Append ``- [[target]]`` under ``heading``, never editing existing text.

    A missing note is seeded with a concept note header first. A link already
    present under any heading is not duplicated.

    `heading` divides the two kinds of link a node carries: `## Links` for
    sibling concepts, `## Sources` for the source/leaf notes you click to read
    the origin. A given target is placed once, in the heading passed here.
    """
    assert_writable(config, path)
    line = f"- [[{target_title}]]"
    if path.exists():
        text = path.read_text(encoding="utf-8")
    else:
        text = _CONCEPT_STUB.format(title=path.stem, today=today_iso())

    if line in text:
        return

    if heading in text:
        out = text.replace(f"{heading}\n", f"{heading}\n{line}\n", 1)
    else:
        sep = "" if text == "" or text.endswith("\n") else "\n"
        out = f"{text}{sep}\n{heading}\n{line}\n"

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(out, encoding="utf-8")


_SOURCE_FRONTMATTER = """\
---
id: {source_id}
title: "{title}"
source: "{url}"
{author_line}created: {today}
{category_line}{topics_block}tags:
{tags}
---
# {title}
"""


def build_source_tags(marks: Marks) -> str:
    """Return the frontmatter tag list for a source note.

    Always ``source``; ``dig`` when the reader flagged something to go deeper
    on; ``frozen`` when the reader pinned the node, which freezes prose and
    leaves links open.
    """
    tags = ["source"]
    if marks.dig or marks.questions:
        tags.append("dig")
    if marks.frozen:
        tags.append("frozen")
    return "\n".join(f"  - {t}" for t in tags)


def create_source_note(
    config: Config,
    meta: PageMeta,
    plan: ClippingPlan,
    *,
    note: str = "",
    marks: Marks | None = None,
    full_body: str = "",
) -> Path | None:
    """Write a source note into sources/ and assert its links into the graph.

    Writes frontmatter, then Key ideas, Seed thoughts, Links, the marks
    headings and Body. ``note`` is the human's seed thought sent alongside the
    link, if any; `marks` are the highlights/dig/questions/links pulled from a clip.
    `full_body` is the source's full rendered body, inlined verbatim under
    `## Body` — the node is canonical and self-contained; `archive/` is a cold
    recycle bin, not the record of truth. Returns the source-note path, or
    None if a note for the same URL already exists (filename-level guard;
    primary dedup is state). A different source whose title collides with an
    existing note gets the URL's host appended to its title, so it is shelved
    instead of dropped.
    """
    marks = marks or Marks()
    config.sources_dir.mkdir(parents=True, exist_ok=True)
    # Clamp to 64 chars: a raw page title has no schema max_length.
    display_title = ((plan.concise_title or meta.title).strip() or meta.title)[:64]
    path = config.sources_dir / f"{safe_filename(display_title)}.md"
    assert_writable(config, path)
    if path.exists():
        if frontmatter_source_url(path.read_text(encoding="utf-8")) == meta.url:
            return None
        display_title = f"{display_title} ({urlparse(meta.url).hostname or 'source'})"
        path = config.sources_dir / f"{safe_filename(display_title)}.md"
        if path.exists():
            return None
    source_title = safe_filename(display_title)

    targets = list(plan.topics)

    category_line = f"category: {plan.category}\n" if plan.category else ""
    topics_block = (
        "topics:\n" + "\n".join(f"  - {t}" for t in targets) + "\n" if targets else ""
    )

    backlinks = (
        "\n".join(f"- [[{t}]]" for t in targets)
        if targets
        else "- _(no connections yet)_"
    )

    author = yaml_scalar(meta.author or plan.author)
    author_line = f'author: "{author}"\n' if author else ""

    # peck enrols sources by scanning this id.
    source_id = str(uuid.uuid4())

    parts = [
        _SOURCE_FRONTMATTER.format(
            source_id=source_id,
            title=yaml_scalar(display_title),
            url=yaml_scalar(meta.url),
            author_line=author_line,
            today=today_iso(),
            category_line=category_line,
            topics_block=topics_block,
            tags=build_source_tags(marks),
        ),
    ]
    if plan.key_ideas:
        body = "\n".join(f"- {idea}" for idea in plan.key_ideas)
        parts.append(f"## Key ideas\n{body}\n")
    if note.strip():
        # Verbatim, human-authored, append-only — never distilled by the model.
        parts.append(f"## Seed thoughts\n- {note.strip()}\n")
    parts.append(f"## Links\n{backlinks}\n")
    if marks.highlights:
        body = "\n".join(f"> {h}" for h in marks.highlights)
        parts.append(f"## Highlights\n{body}\n")
    if marks.dig:
        body = "\n".join(f"- {d}" for d in marks.dig)
        parts.append(f"## Dig deeper\n{body}\n")
    if marks.questions:
        body = "\n".join(f"- {q}" for q in marks.questions)
        parts.append(f"## Open questions\n{body}\n")
    if marks.further_links:
        body = "\n".join(f"- [{a}]({u})" for a, u in marks.further_links)
        parts.append(f"## Further reading\n{body}\n")
    if full_body.strip():
        # Immutable full rendered body, inlined and canonical.
        parts.append(f"## Body\n{full_body.strip()}\n")

    path.write_text("\n".join(parts), encoding="utf-8")

    # New concepts land flat at the bowers root for weave to file.
    for target in targets:
        append_link(
            config, find_concept_path(config, target), source_title, _SOURCES_HEADING
        )

    return path


_LEAF_FRONTMATTER = """\
---
title: "{title}"
source: "{url}"
created: {today}
bower: generated
tags:
  - {kind}
---
# {title}
"""


def create_leaf_note(
    config: Config,
    kind: str,
    entity: EntityRef,
    source_title: str,
) -> Path:
    """File a person/tool as an unquizzed leaf note in brain/{people,tools}/.

    A leaf links into the concept graph like a source does, but is NEVER minted
    as a bower and NEVER seeded into the review store — it carries no Feynman
    payload and is not quizzed. Additive: a brand-new file, or `append_link`
    appends to an existing one. `kind` is the tag + folder ('person' | 'tool').
    """
    folder = config.people_dir if kind == "person" else config.tools_dir
    folder.mkdir(parents=True, exist_ok=True)
    safe = safe_filename(entity.name)
    path = folder / f"{safe}.md"
    assert_writable(config, path)

    if not path.exists():
        body = _LEAF_FRONTMATTER.format(
            title=yaml_scalar(entity.name),
            url=yaml_scalar(entity.url),
            today=today_iso(),
            kind=kind,
        )
        if entity.note.strip():
            body = f"{body}\n{entity.note.strip()}\n"
        path.write_text(body, encoding="utf-8")

    # The leaf lists concepts under ## Links and sits under their ## Sources.
    for topic in entity.topics:
        append_link(config, path, topic)
        append_link(config, find_concept_path(config, topic), safe, _SOURCES_HEADING)
    append_link(config, path, source_title, _SOURCES_HEADING)
    return path


def file_entities(config: Config, plan: ClippingPlan, source_title: str) -> list[str]:
    """File every tool/person leaf in a plan, backlinked from the source note.

    Returns short ids like 'tool:roboflow-supervision' for the run log.
    """
    filed: list[str] = []
    source_path = config.sources_dir / f"{safe_filename(source_title)}.md"
    for kind, entities in (("tool", plan.tools), ("person", plan.people)):
        for entity in entities:
            if not entity.name.strip():
                continue
            leaf = create_leaf_note(config, kind, entity, source_title)
            # Surface the leaf on the source note under `## Sources` (a reference
            # node, not a sibling concept). Additive, idempotent.
            if source_path.exists():
                append_link(config, source_path, leaf.stem, _SOURCES_HEADING)
            filed.append(f"{kind}:{leaf.stem}")
    return filed
