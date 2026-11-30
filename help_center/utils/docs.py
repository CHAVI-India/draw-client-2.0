"""Load help documentation from Markdown files with YAML frontmatter.

The content tree is ``docs/help/`` with one subdirectory per Diataxis section:
``tutorials``, ``how-to``, ``reference``, ``explanation``. Each ``*.md`` file
starts with a ``---`` frontmatter block (YAML mapping) containing:

    title:    required, non-empty
    summary:  required, non-empty one-line description
    updated:  required, ISO date (YYYY-MM-DD)
    status:   "current" (default) or "draft"
    audience: "all" (default), "physicists", or "admin-staff"
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path

import yaml

SECTIONS = ("tutorials", "how-to", "reference", "explanation")
SECTION_TITLES = {
    "tutorials": "Tutorials",
    "how-to": "How-to Guides",
    "reference": "Reference",
    "explanation": "Explanation",
}
_STATUSES = ("current", "draft")
_AUDIENCES = ("all", "physicists", "admin-staff")


@dataclass(frozen=True)
class Doc:
    section: str
    slug: str
    title: str
    summary: str
    updated: date
    status: str
    audience: str
    body: str
    path: Path


@dataclass(frozen=True)
class DocError:
    path: Path
    message: str


class DocsIndex:
    def __init__(self, docs, errors):
        self.docs = docs
        self.errors = errors

    def by_slug(self, section, slug):
        for doc in self.docs:
            if doc.section == section and doc.slug == slug:
                return doc
        return None

    def sectioned(self):
        return {
            name: sorted(
                (d for d in self.docs if d.section == name),
                key=lambda d: d.title.lower(),
            )
            for name in SECTIONS
        }


def _parse_frontmatter(text):
    """Split a Markdown file into (meta_dict, body). Raises ValueError on bad input."""
    if not text.startswith("---"):
        raise ValueError("file does not start with a frontmatter block")
    end = text.find("\n---", 3)
    if end == -1:
        raise ValueError("unterminated frontmatter block")
    raw = text[3:end].strip()
    body = text[end + 4:].lstrip("\n")
    meta = yaml.safe_load(raw) or {}
    if not isinstance(meta, dict):
        raise ValueError("frontmatter must be a YAML mapping")
    return meta, body


def _validate(doc: Doc) -> None:
    if not doc.title:
        raise ValueError("title must be non-empty")
    if not doc.summary:
        raise ValueError("summary must be non-empty")
    if doc.status not in _STATUSES:
        raise ValueError(f"status must be one of {_STATUSES}")
    if doc.audience not in _AUDIENCES:
        raise ValueError(f"audience must be one of {_AUDIENCES}")


def load_docs(root):
    root = Path(root)
    docs, errors = [], []
    for section in SECTIONS:
        section_dir = root / section
        if not section_dir.is_dir():
            continue
        for md_path in sorted(section_dir.glob("*.md")):
            try:
                meta, body = _parse_frontmatter(md_path.read_text(encoding="utf-8"))
                doc = Doc(
                    section=section,
                    slug=md_path.stem,
                    title=str(meta["title"]).strip(),
                    summary=str(meta["summary"]).strip(),
                    updated=date.fromisoformat(str(meta["updated"])),
                    status=str(meta.get("status", "current")).strip(),
                    audience=str(meta.get("audience", "all")).strip(),
                    body=body,
                    path=md_path,
                )
                _validate(doc)
                docs.append(doc)
            except (KeyError, ValueError, TypeError) as exc:
                errors.append(DocError(md_path, str(exc)))
    return DocsIndex(docs, errors)
