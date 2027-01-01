from django import template

from django.urls import reverse

from chat.admin_dashboard import PAGES
from chat.admin_pending import pending_counts

register = template.Library()

# 위쪽 메뉴 묶음: (키, 이름)
NAV_GROUPS = [
    ("chat", "채팅"),
    ("site", "사이트·계정"),
]
SITE_CHAT_MODELS = {"Notice", "PatchNote", "ServiceVisit"}  # 홈 화면용이라 채팅 묶음이 아니라 사이트 묶음


def group_of(app_label, object_name):
    if app_label == "chat" and object_name not in SITE_CHAT_MODELS:
        return "chat"
    return "site"


@register.simple_tag(takes_context=True)
def admin_nav_groups(context):
    """available_apps의 모델을 위쪽 메뉴 묶음으로 나눈다. 모델마다 처리할 개수(새 글·미반영)와 지금 보는 화면 여부를 붙인다."""
    request = context.get("request")
    pend = pending_counts(request) if request else {}
    path = request.path if request else ""
    buckets = {key: [] for key, _ in NAV_GROUPS}
    for app in context.get("available_apps") or []:
        for model in app.get("models", []):
            url = model.get("admin_url")
            if not url:
                continue
            key = group_of(app.get("app_label", ""), model.get("object_name", ""))
            info = pend.get(url) or {}
            item = {
                "name": model["name"], "url": url, "on": url in path,
                "unseen": info.get("unseen") or 0, "open": info.get("open") or 0,
            }
            buckets[key].append(item)
    pages = {key: [] for key, _ in NAV_GROUPS}
    for page in PAGES.values():
        if page["hidden"]:
            continue
        if page["group"] in pages:
            url = reverse("admin_page", args=[page["slug"]])
            pages[page["group"]].append({"name": page["title"], "url": url, "on": path == url, "unseen": 0, "open": 0})
    groups = []
    for key, title in NAV_GROUPS:
        items = pages[key] + buckets[key]
        if not items:
            continue
        groups.append({
            "key": key, "title": title, "items": items, "on": any(i["on"] for i in items),
            "unseen": sum(i["unseen"] for i in items), "open": sum(i["open"] for i in items),
        })
    return groups
