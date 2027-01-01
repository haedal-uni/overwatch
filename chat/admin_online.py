"""관리자 '현재 접속자' 화면: 서버 배포 전에 지금 쓰는 사람이 있는지 본다.

접속 기록은 config.middleware.OnlinePresenceMiddleware가 남긴다. 관리자 계정 활동은 기록하지 않는다."""
from datetime import timedelta

from django.http import Http404
from django.urls import reverse
from django.utils import timezone
from django.utils.html import format_html, format_html_join
from django.utils.http import urlencode

from chat.admin_dashboard import register_page, register_section

ONLINE_MINUTES = 10
SERVICE_NAMES = {"chat": "오버워치 챗봇"}


def _detail_links(ident):
    from chat.models import ChatLog

    found = ChatLog.objects.filter(device_id=ident)
    return [("이 기기의 질문·답변 전체 보기", reverse("admin:chat_chatlog_user_detail", args=[ident]))] if found.exists() else []


def _spent(seconds):
    if seconds < 60:
        return "1분 미만"
    minutes = seconds // 60
    return f"{minutes // 60}시간 {minutes % 60}분" if minutes >= 60 else f"{minutes}분"


def _device_link(service, ident, text):
    url = reverse("admin_page", args=["usage_device"]) + "?" + urlencode({"s": service, "id": ident})
    return format_html('<a href="{}">{}</a>', url, text)


def _short(visit):
    """기기 ID는 앞 8자리만 보인다."""
    return visit.ident[:8]


def online_rows(minutes=ONLINE_MINUTES):
    from chat.models import ServiceVisit

    since = timezone.now() - timedelta(minutes=minutes)
    rows = [
        {"service": SERVICE_NAMES.get(v.service, v.service), "ident": _short(v), "first": v.first_seen, "last": v.last_seen, "path": v.path}
        for v in ServiceVisit.objects.filter(last_seen__gte=since)
    ]
    rows.sort(key=lambda r: r["last"], reverse=True)
    return rows


def _ago(moment):
    if moment is None:
        return "-"
    seconds = max(0, int((timezone.now() - moment).total_seconds()))
    if seconds < 60:
        return "방금"
    if seconds < 3600:
        return f"{seconds // 60}분 전"
    return f"{seconds // 3600}시간 {seconds % 3600 // 60}분 전"


def _clock(moment):
    return moment.strftime("%H:%M:%S") if moment else "-"


def _counts(rows):
    names = list(SERVICE_NAMES.values()) + sorted({r["service"] for r in rows} - set(SERVICE_NAMES.values()))
    return [(n, sum(1 for r in rows if r["service"] == n)) for n in names]


def online_page(request):
    rows = online_rows()
    cards = [{"value": len(rows), "label": f"지금 접속 중 (최근 {ONLINE_MINUTES}분 안에 활동)", "warn": bool(rows)}]
    cards += [{"value": n, "label": name} for name, n in _counts(rows)]
    verdict = "지금 접속 중인 사람이 없어요. 배포해도 괜찮아요." if not rows else f"접속 중인 사람이 {len(rows)}명 있어요. 마지막 활동이 오래된 순서로 보고 배포 시점을 정해 주세요."
    return {"title": "현재 접속자", "blocks": [
        {"kind": "cards", "title": "접속 현황", "sub": verdict, "cards": cards},
        {"kind": "table", "title": "접속자 목록", "wide": True, "head": ["서비스", "아이디", "들어온 시각", "마지막 활동", "마지막으로 본 곳"],
         "rows": [[r["service"], r.get("ident") or "-", _clock(r["first"]), f"{_clock(r['last'])} ({_ago(r['last'])})", r["path"] or "-"] for r in rows]},
        {"kind": "note", "text": f"화면을 열어 두기만 하고 {ONLINE_MINUTES}분 넘게 아무것도 안 누르면 빠집니다. 관리자 계정은 세지 않고, 한 사람이 브라우저 두 개를 쓰면 둘로 보입니다. 브라우저가 만든 기기 ID(앞 8자리)로 구분하며 날짜별 전체 기록은 접속 기록 화면에서 봅니다. 이 기능을 배포한 뒤부터 기록됩니다."},
    ]}


register_page("online", "site", "현재 접속자", online_page)


def _service_block(service, name, today):
    """서비스 하나의 이용 현황: 기기 수, 다시 오는 비율, 한 번에 오래 쓰는지 쪼개서 쓰는지, 기기별 표."""
    from collections import Counter, defaultdict

    from chat.admin_dashboard import bars_block, rows_block
    from chat.models import ServiceVisit

    full = list(ServiceVisit.objects.filter(service=service).values_list("ident", "date", "opens", "first_seen", "last_seen", "seconds"))
    rows = [r[:5] for r in full]
    spent = defaultdict(int)
    for r in full:
        spent[r[0]] += r[5]
    timed = [r[5] for r in full if r[5]]
    if not rows:
        return [{"kind": "note", "text": f"{name}: 아직 기록이 없어요. 이 기능을 배포한 뒤부터 쌓입니다."}]
    by_dev = defaultdict(list)
    for ident, day, opens, first, last in rows:
        by_dev[ident].append((day, opens, first, last))
    devices = lambda days: len({i for i, d, *_ in rows if d > today - timedelta(days=days)})
    n_dev = len(by_dev)
    multi = sum(1 for v in by_dev.values() if len(v) >= 2)
    firsts = {i: min(d for d, *_ in v) for i, v in by_dev.items()}
    old = [i for i, f in firsts.items() if f <= today - timedelta(days=1)]
    back = sum(1 for i in old if any(d == firsts[i] + timedelta(days=1) for d, *_ in by_dev[i]))
    week_back = [i for i, f in firsts.items() if f <= today - timedelta(days=7)]
    back7 = sum(1 for i in week_back if any(firsts[i] < d <= firsts[i] + timedelta(days=7) for d, *_ in by_dev[i]))
    opens_all = [o for _, _, o, *_ in rows]
    span = [(l - f).total_seconds() / 60 for _, _, _, f, l in rows]
    buckets = Counter("1번만 들어옴(한 번에 쭉)" if o == 1 else "2~3번 나눠서" if o <= 3 else "4번 이상 자주 쪼개서" for o in opens_all)
    pct = lambda a, b: round(100 * a / b) if b else "-"
    labels = [f"{(today - timedelta(days=13 - i)).month}/{(today - timedelta(days=13 - i)).day}" for i in range(14)]
    per_day = Counter(d for _, d, *_ in rows)
    cards = [
        {"value": devices(1), "label": "오늘 온 기기"},
        {"value": devices(7), "label": "최근 7일 기기"},
        {"value": devices(30), "label": "최근 30일 기기"},
        {"value": n_dev, "label": "전체 기기"},
        {"value": pct(multi, n_dev), "unit": "%", "label": f"이틀 이상 온 기기 ({multi}/{n_dev})"},
        {"value": pct(back, len(old)), "unit": "%", "label": f"처음 온 다음 날 다시 옴 ({back}/{len(old)})"},
        {"value": pct(back7, len(week_back)), "unit": "%", "label": f"처음 온 뒤 7일 안에 다시 옴 ({back7}/{len(week_back)})"},
        {"value": round(len(rows) / n_dev, 1), "label": "기기당 이용한 날 수"},
        {"value": round(sum(opens_all) / len(rows), 1), "label": "이용한 날 평균 들어온 횟수"},
        {"value": round(sum(span) / len(span)), "unit": "분", "label": "하루 처음~마지막 활동 평균 간격"},
        {"value": _spent(sum(timed) // len(timed)) if timed else "-", "label": "이용한 날 평균 이용 시간"},
    ]
    out = [{"kind": "cards", "title": f"{name} 이용 현황", "sub": "기기 = 브라우저가 만든 ID. 관리자 활동은 뺐고 배포 뒤부터 쌓입니다.", "cards": cards},
           bars_block(f"{name} 최근 14일 방문 기기 수", labels, [per_day.get(today - timedelta(days=13 - i), 0) for i in range(14)]),
           rows_block(f"{name}: 한 번에 쓰는지 쪼개서 쓰는지", [(k, buckets.get(k, 0)) for k in ("1번만 들어옴(한 번에 쭉)", "2~3번 나눠서", "4번 이상 자주 쪼개서")], tone="alt", sub="기기·날짜 하나당 들어온 횟수(조금 쉬었다 오면 새로 센다)")]
    if service == "chat":
        from chat.models import ChatLog

        since = timezone.now() - timedelta(days=7)
        asked = len({s for s in ChatLog.objects.filter(role="USER", created_at__gte=since).values_list("log_session_id", flat=True)})
        opened = sum(o for _, d, o, *_ in rows if d > today - timedelta(days=7))
        out.append({"kind": "note", "text": f"최근 7일 채팅 화면을 연 횟수는 약 {opened}번이고, 그중 질문을 보낸 방문은 {asked}번입니다. 차이만큼은 들어와서 질문 없이 나간 방문으로 볼 수 있어요(어림값: 화면 연 횟수는 접속 간격으로 세고 질문한 방문은 채팅 로그로 센 값이라 정확히 같은 기준은 아닙니다)."})
    recent = sorted(by_dev.items(), key=lambda kv: max(l for *_, l in kv[1]), reverse=True)[:40]
    out.append({"kind": "table", "title": f"{name} 기기별 (최근 순 40개)", "wide": True,
                "sub": "기기를 누르면 날짜별 이용 시간과 한 활동이 나옵니다.",
                "head": ["기기", "처음 온 날", "마지막 활동", "이용한 날", "총 들어온 횟수", "이용한 날 평균 횟수", "총 이용 시간"],
                "rows": [[_device_link(service, i, i[:8]), min(d for d, *_ in v).strftime("%m-%d"), max(l for *_, l in v).strftime("%m-%d %H:%M"), len(v), sum(o for _, o, *_ in v), round(sum(o for _, o, *_ in v) / len(v), 1), _spent(spent[i]) if spent[i] else "-"] for i, v in recent]})
    return out


def usage_page(request):
    today = timezone.now().date()
    blocks = []
    for service, name in SERVICE_NAMES.items():
        blocks += _service_block(service, name, today)
    return {"title": "서비스 이용 현황", "blocks": blocks}


register_page("usage", "site", "서비스 이용 현황", usage_page)


def device_page(request):
    """기기 하나의 날짜별 이용 시간과 한 활동."""
    from collections import Counter, defaultdict

    from chat.models import ServiceEvent, ServiceVisit

    service, ident = request.GET.get("s", ""), request.GET.get("id", "")
    visits = list(ServiceVisit.objects.filter(service=service, ident=ident).order_by("-date"))
    if service not in SERVICE_NAMES or not visits:
        raise Http404
    events = list(ServiceEvent.objects.filter(service=service, ident=ident).order_by("-at", "-pk"))
    per_day = defaultdict(Counter)
    for e in events:
        per_day[e.at.date()][e.label] += 1
    did = lambda day: ", ".join(f"{label} {n}" for label, n in per_day[day].most_common()) or "-"
    total = sum(v.seconds for v in visits)
    name = ident[:8]
    blocks = [
        {"kind": "cards", "title": f"{SERVICE_NAMES[service]} · {name}", "cards": [
            {"value": len(visits), "unit": "일", "label": "이용한 날"},
            {"value": sum(v.opens for v in visits), "unit": "번", "label": "들어온 횟수"},
            {"value": _spent(total) if total else "-", "label": "총 이용 시간"},
            {"value": visits[-1].date.strftime("%m-%d"), "label": "처음 온 날"},
            {"value": visits[0].last_seen.strftime("%m-%d %H:%M"), "label": "마지막 활동"},
        ]},
        {"kind": "table", "title": "날짜별", "wide": True, "head": ["날짜", "들어온 횟수", "처음", "마지막", "이용 시간", "한 활동"],
         "rows": [[v.date.strftime("%m-%d"), v.opens, _clock(v.first_seen), _clock(v.last_seen), _spent(v.seconds) if v.seconds else "-", did(v.date)] for v in visits[:60]]},
        {"kind": "table", "title": "활동 순서 (최근 200개)", "wide": True, "head": ["시각", "활동"],
         "rows": [[e.at.strftime("%m-%d %H:%M:%S"), e.label] for e in events[:200]]},
        {"kind": "note", "text": "이용 시간은 요청 사이가 5분 이내인 구간만 더한 어림값입니다. 활동과 이용 시간은 이 기능을 배포한 뒤부터 쌓이고, 활동에는 입력한 내용이 들어가지 않습니다."},
    ]
    links = _detail_links(ident)
    if links:
        blocks.insert(1, {"kind": "note", "text": format_html_join(" · ", '<a href="{1}">{0}</a>', links)})
    return {"title": f"이용 기록 {name}", "blocks": blocks}


register_page("usage_device", "site", "이용 기록", device_page, hidden=True)


@register_section
def _home_summary():
    rows = online_rows()
    cards = [{"value": len(rows), "unit": "명", "label": "지금 접속 중", "warn": bool(rows)}]
    cards += [{"value": n, "unit": "명", "label": name} for name, n in _counts(rows)]
    return {"title": "지금 접속 중 (배포 전 확인)", "cards": cards, "link": reverse("admin_page", args=["online"]), "link_label": "접속자 목록 보기"}


from django.contrib import admin  # noqa: E402

from chat.models import ServiceVisit  # noqa: E402


@admin.register(ServiceVisit)
class ServiceVisitAdmin(admin.ModelAdmin):
    """챗봇 접속 기록(날짜·아이디별)."""

    list_display = ("date", "service_name", "who", "opens", "first_time", "last_time", "path")
    list_filter = ("service", "date")
    search_fields = ("ident",)
    date_hierarchy = "date"
    ordering = ("-date", "-last_seen")

    @admin.display(description="서비스", ordering="service")
    def service_name(self, obj):
        return SERVICE_NAMES.get(obj.service, obj.service)

    @admin.display(description="아이디", ordering="ident")
    def who(self, obj):
        return _short(obj)

    @admin.display(description="처음 들어온 시각", ordering="first_seen")
    def first_time(self, obj):
        return obj.first_seen.strftime("%H:%M:%S")

    @admin.display(description="마지막 활동", ordering="last_seen")
    def last_time(self, obj):
        return obj.last_seen.strftime("%H:%M:%S")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False
