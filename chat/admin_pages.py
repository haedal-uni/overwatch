"""관리자 통계 화면 하나를 그리는 뷰. 화면 내용은 chat.admin_dashboard.register_page로 등록한다."""
from django.contrib import admin
from django.http import Http404
from django.template.response import TemplateResponse

from chat.admin_dashboard import PAGES


def _sections(blocks):
    """cards·note는 그대로, 그 밖의 블록은 이어진 것끼리 한 격자(grid)로 묶는다."""
    out = []
    for b in blocks:
        if b["kind"] in ("cards", "note"):
            out.append(b)
        elif out and out[-1]["kind"] == "grid":
            out[-1]["boxes"].append(b)
        else:
            out.append({"kind": "grid", "boxes": [b]})
    return out


def admin_page(request, slug):
    page = PAGES.get(slug)
    if not page:
        raise Http404
    data = page["fn"](request)
    tabs = [{"name": t["name"], "sections": _sections(t["blocks"])} for t in data.get("tabs", [])]
    context = dict(admin.site.each_context(request), title=data["title"], sections=_sections(data["blocks"]), tabs=tabs, page_slug=slug)
    return TemplateResponse(request, "admin/chat/page.html", context)
