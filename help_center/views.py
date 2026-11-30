"""Views for the in-app Help Center (Diataxis-organized Markdown docs)."""
import json
from datetime import date, timedelta
from pathlib import Path

import mimetypes

import markdown
from django.conf import settings
from django.contrib.admin.views.decorators import staff_member_required
from django.http import FileResponse, Http404
from django.shortcuts import render

from .utils.docs import SECTIONS, SECTION_TITLES, load_docs

_MD_EXTENSIONS = ["tables", "fenced_code", "sane_lists"]


def render_markdown(body):
    """Render doc Markdown to HTML, rewriting local image paths to /help/img/."""
    html = markdown.markdown(body, extensions=_MD_EXTENSIONS)
    return html.replace('src="img/', 'src="/help/img/')


def _index():
    return load_docs(Path(settings.HELP_DOCS_ROOT))


def _toc_items(index, active_section=None):
    sections = index.sectioned()
    return [
        {
            "key": name,
            "title": SECTION_TITLES[name],
            "docs": sections[name],
            "active": name == active_section,
        }
        for name in SECTIONS
    ]


def help_index(request):
    index = _index()
    search_items = [
        {"section": d.section, "slug": d.slug, "title": d.title, "summary": d.summary}
        for d in index.docs
    ]
    return render(
        request,
        "help_center/index.html",
        {
            "page_title": "Help",
            "toc_items": _toc_items(index),
            "search_json": json.dumps(search_items, separators=(",", ":")).replace(
                "</", "<\\/"
            ),
            "doc_count": len(index.docs),
        },
    )


def help_page(request, section, slug):
    if section not in SECTIONS:
        raise Http404
    index = _index()
    doc = index.by_slug(section, slug)
    if doc is None:
        raise Http404
    return render(
        request,
        "help_center/page.html",
        {
            "page_title": doc.title,
            "slug": doc.slug,
            "doc": doc,
            "html_body": render_markdown(doc.body),
            "toc_items": _toc_items(index, active_section=section),
        },
    )


def help_img(request, img_path):
    """Serve screenshots from docs/help/img/ with path-traversal protection."""
    img_dir = Path(settings.HELP_DOCS_ROOT) / "img"
    target = (img_dir / img_path).resolve()
    if not target.is_relative_to(img_dir.resolve()) or not target.is_file():
        raise Http404
    content_type = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
    return FileResponse(target.open("rb"), content_type=content_type)


@staff_member_required
def help_status(request):
    """Staff-only documentation status: freshness (stale detection) per doc."""
    index = _index()
    today = date.today()
    stale_before = today - timedelta(days=settings.HELP_STALE_DAYS)
    rows = []
    for doc in sorted(index.docs, key=lambda d: (d.updated, d.title)):
        rows.append(
            {
                "doc": doc,
                "stale": doc.updated < stale_before,
                "draft": doc.status == "draft",
                "days_old": (today - doc.updated).days,
            }
        )
    for err in index.errors:
        rows.append({"error": err, "stale": True, "draft": False, "days_old": None})
    return render(
        request,
        "help_center/status.html",
        {
            "page_title": "Documentation Status",
            "rows": rows,
            "total": len(index.docs),
            "stale_count": sum(1 for r in rows if r.get("stale") and r.get("doc")),
            "draft_count": sum(1 for r in rows if r.get("draft")),
            "stale_days": settings.HELP_STALE_DAYS,
        },
    )
