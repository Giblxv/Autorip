"""Keep repository-local links in Markdown documentation from going stale."""

from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1]

_INLINE_LINK = re.compile(
    r"!?\[[^\]]*\]\(\s*(?:<(?P<angle>[^>]+)>|(?P<bare>(?:\\.|[^)\s])+))"
)
_REFERENCE_DEFINITION = re.compile(
    r"(?m)^[ \t]{0,3}\[[^\]]+\]:[ \t]*"
    r"(?:<(?P<angle>[^>]+)>|(?P<bare>(?:\\.|[^\s])+))"
)
_INLINE_CODE = re.compile(r"(?<!`)(`+)(?!`).*?(?<!`)\1(?!`)", re.DOTALL)


def _mask(text: str, start: int, end: int) -> str:
    """Hide Markdown code while preserving newlines and source positions."""
    return "".join("\n" if char == "\n" else " " for char in text[start:end])


def _without_code(markdown: str) -> str:
    """Return Markdown with fenced and inline code masked out."""
    output: list[str] = []
    fence_char: str | None = None
    fence_size = 0

    for line in markdown.splitlines(keepends=True):
        content = line.rstrip("\r\n")
        if fence_char is None:
            opening = re.match(r"^ {0,3}(`{3,}|~{3,})(.*)$", content)
            if opening and not (opening.group(1).startswith("`") and "`" in opening.group(2)):
                marker = opening.group(1)
                fence_char, fence_size = marker[0], len(marker)
                output.append(_mask(line, 0, len(line)))
                continue
        else:
            closing = re.match(r"^ {0,3}([`~]+)[ \t]*$", content)
            if closing and closing.group(1)[0] == fence_char and len(closing.group(1)) >= fence_size:
                fence_char = None
                fence_size = 0
            output.append(_mask(line, 0, len(line)))
            continue

        output.append(line)

    visible = "".join(output)
    return _INLINE_CODE.sub(lambda match: _mask(visible, match.start(), match.end()), visible)


def _relative_destinations(markdown: str):
    """Yield (destination, line) pairs for local inline/reference links."""
    visible = _without_code(markdown)
    for pattern in (_INLINE_LINK, _REFERENCE_DEFINITION):
        for match in pattern.finditer(visible):
            destination = match.group("angle") or match.group("bare")
            if not destination:
                continue
            destination = re.sub(r"\\(.)", r"\1", destination)
            parsed = urlsplit(destination)
            if parsed.scheme or destination.startswith("//"):
                continue
            line = visible.count("\n", 0, match.start()) + 1
            yield destination, line


def _missing_local_links(root: Path, sources: list[Path]) -> list[str]:
    root = root.resolve()
    missing: list[str] = []

    for source in sources:
        markdown = source.read_text(encoding="utf-8")
        for destination, line in _relative_destinations(markdown):
            relative_path = unquote(urlsplit(destination).path)
            if not relative_path:
                continue  # A same-document fragment, such as #installation.

            target = (source.parent / relative_path).resolve()
            try:
                target.relative_to(root)
            except ValueError:
                missing.append(
                    f"{source.relative_to(root)}:{line}: "
                    f"local link escapes repository: {destination}"
                )
                continue

            if not target.exists():
                missing.append(f"{source.relative_to(root)}:{line}: {destination}")

    return missing


def _markdown_files() -> list[Path]:
    excluded = {".git", ".venv", "venv", "node_modules", "build", "dist"}
    return sorted(
        path
        for path in ROOT.rglob("*.md")
        if not excluded.intersection(path.relative_to(ROOT).parts)
    )


def test_markdown_destination_extraction_handles_common_syntax() -> None:
    markdown = r"""[guide](<docs/guide with spaces.md> "Guide")
![preview](assets/preview%20image.png)
[escaped](docs/with\ space.md)
[section](#setup)
[external](https://example.com/guide)
[reference]: ../README.md "Project"

`[inline example](missing.md)`
```markdown
[example](also-missing.md)
```
"""

    assert [destination for destination, _ in _relative_destinations(markdown)] == [
        "docs/guide with spaces.md",
        "assets/preview%20image.png",
        "docs/with space.md",
        "#setup",
        "../README.md",
    ]


def test_missing_local_link_reports_its_source_line(tmp_path: Path) -> None:
    source = tmp_path / "README.md"
    source.write_text(
        "# Guide\n[good](docs/guide.md)\n[broken](docs/missing.md)\n"
        "[external](https://example.com)\n",
        encoding="utf-8",
    )
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "guide.md").write_text("# Guide\n", encoding="utf-8")

    assert _missing_local_links(tmp_path, [source]) == ["README.md:3: docs/missing.md"]


def test_repository_markdown_links_resolve_to_existing_local_destinations() -> None:
    missing = _missing_local_links(ROOT, _markdown_files())
    assert not missing, "Broken repository-local Markdown links:\n" + "\n".join(missing)
