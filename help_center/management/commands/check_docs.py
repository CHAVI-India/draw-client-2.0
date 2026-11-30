"""Validate the help documentation tree (frontmatter, image links, internal links).

Exit 0 when clean; CommandError (non-zero) otherwise. CI-friendly: pure stdout.
"""
import re

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from pathlib import Path

from help_center.utils.docs import SECTIONS, load_docs

IMAGE_REF = re.compile(r"!\[[^\]]*\]\((img/[^)\s]+)\)")
HELP_LINK = re.compile(r"\]\((/help/([a-z-]+)/([a-z0-9-]+)/)\)")


class Command(BaseCommand):
    help = "Validate docs/help frontmatter, image references, and internal links."

    def handle(self, *args, **options):
        root = Path(settings.HELP_DOCS_ROOT)
        index = load_docs(root)
        problems = []

        for err in index.errors:
            problems.append(f"frontmatter: {err.path.name}: {err.message}")

        slugs = {(d.section, d.slug) for d in index.docs}

        for doc in index.docs:
            for ref in IMAGE_REF.findall(doc.body):
                # refs are relative to the docs root, e.g. "img/foo.png"
                if not (root / ref).is_file():
                    problems.append(f"image: {doc.section}/{doc.slug}: missing {ref}")
            for url, section, slug in HELP_LINK.findall(doc.body):
                if (section, slug) not in slugs and section in SECTIONS:
                    problems.append(f"link: {doc.section}/{doc.slug}: unknown target {url}")

        if problems:
            for p in problems:
                self.stdout.write(self.style.ERROR(f"- {p}"))
            raise CommandError(f"{len(problems)} problem(s) found in {root}")

        self.stdout.write(
            self.style.SUCCESS(f"OK: {len(index.docs)} docs, 0 problems ({root})")
        )
