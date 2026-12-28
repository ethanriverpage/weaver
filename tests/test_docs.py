"""The docs stay whole: links resolve, every page is listed, and every setting is documented."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"
PAGES = [*DOCS.glob("*.md"), *(ROOT / n for n in ("README.md", "CONTRIBUTING.md", "SECURITY.md"))]


def anchors(page: Path) -> set[str]:
    """GitHub's heading anchors: lowercase, punctuation dropped, spaces to hyphens."""
    text = re.sub(r"```.*?```", "", page.read_text(), flags=re.S)
    return {re.sub(r"[^\w\- ]", "", h.strip().lower()).replace(" ", "-") for h in re.findall(r"^#+ (.+)$", text, re.M)}


def test_links_between_pages_resolve():
    # Exact names, because macOS would forgive a wrong case and GitHub doesn't.
    tracked = {p.relative_to(ROOT).as_posix() for d in (ROOT, DOCS, ROOT / "tests/fixtures", ROOT / "frontend/public") for p in d.iterdir()}
    broken = []
    for page in PAGES:
        for target in re.findall(r"\]\(([^)\s]+)\)", re.sub(r"```.*?```", "", page.read_text(), flags=re.S)):
            if re.match(r"[a-z]+:", target):
                continue
            name, _, anchor = target.partition("#")
            if wiki := re.fullmatch(r"\.\./\.\./wiki(?:/([\w-]+))?", name):  # the README links to the wiki, a copy of docs/
                name = f"docs/{wiki[1] or 'Home'}.md"
            linked = (page.parent / name).resolve() if name else page
            if linked.is_relative_to(ROOT) and linked.relative_to(ROOT).as_posix() in tracked and (not anchor or anchor in anchors(linked)):
                continue
            broken.append(f"{page.name}: {target}")
    assert broken == []


def test_screenshots_exist():
    used = set(re.findall(r'(?:src|srcset)="(docs/images/[^"]+)"', (ROOT / "README.md").read_text()))
    assert used and used == {p.relative_to(ROOT).as_posix() for p in (DOCS / "images").iterdir()}


def test_every_page_is_in_the_sidebar_and_home():
    names = {p.name for p in DOCS.glob("*.md")} - {"README.md", "_Sidebar.md", "Home.md"}
    for index in ("_Sidebar.md", "Home.md"):
        missing = names - set(re.findall(r"\]\(([^)#]+)", (DOCS / index).read_text()))
        assert missing == set(), f"not linked from docs/{index}"


def test_every_setting_is_documented():
    used = set(re.findall(r"WEAVER_[A-Z_]+", (ROOT / "app/core/config.py").read_text()))
    assert used - set(re.findall(r"WEAVER_[A-Z_]+", (DOCS / "Configuration.md").read_text())) == set()


def test_guides_named_in_the_app_exist():
    named = {m for path in (ROOT / "app").rglob("*.py") for m in re.findall(r"docs/[\w-]+\.md", path.read_text())}
    names = {f"docs/{p.name}" for p in DOCS.iterdir()}
    assert named and named <= names
