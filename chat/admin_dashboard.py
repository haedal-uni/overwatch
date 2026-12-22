"""관리자 홈의 챗봇 분석 요약(질문 수·의도·불만족·오류·되묻기·응답 시간·스탯창 인식)."""

import math
from collections import Counter
from datetime import timedelta
from statistics import median

from django.core.cache import cache
from django.db.models import Count
from django.db.models.functions import TruncDate
from django.utils import timezone

from chat.models import ChatLog

INTENT_LABELS = {
    "counter": "카운터",
    "stay": "유지·상대법",
    "swap": "교체",
    "composition": "조합",
    "performance_improve": "운영·스탯 개선",
    "situation": "위기 상황",
    "map_strategy": "맵 운영",
    "general": "일반",
    "off_topic": "잡담",
    "scoreboard_analysis": "스탯창 분석",
    "death_tip": "죽었어요",
}
DAYS = 14
CACHE_SECONDS = 60

# 홈 대시보드에 붙이는 요약 칸. 함수는
# {"title", "cards": [{"value", "unit", "label"}], "link", "link_label"}을 돌려준다.
EXTRA_SECTIONS = []


def register_section(fn):
    EXTRA_SECTIONS.append(fn)
    return fn


def _pct(part, whole):
    return round(100 * part / whole, 1) if whole else 0


def _daily(qs, field="id", distinct=False):
    rows = qs.annotate(d=TruncDate("created_at")).values("d").annotate(n=Count(field, distinct=distinct))
    return {r["d"]: r["n"] for r in rows}


def _top(qs, field, n=8):
    rows = qs.exclude(**{f"{field}__isnull": True}).exclude(**{field: ""}).values(field).annotate(n=Count("id")).order_by("-n")[:n]
    total = max((r["n"] for r in rows), default=0)
    return [{"label": r[field], "n": r["n"], "w": _pct(r["n"], total)} for r in rows]


def _latency(values):
    ms = sorted(v for v in values if isinstance(v, (int, float)))
    if not ms:
        return None
    p90 = ms[min(len(ms) - 1, math.ceil(len(ms) * 0.9) - 1)]
    return {"n": len(ms), "median": round(median(ms) / 1000, 1), "p90": round(p90 / 1000, 1)}


def build_dashboard():
    today = timezone.now().date()
    since = lambda days: timezone.now() - timedelta(days=days)
    logs = ChatLog.objects.all()
    user = logs.filter(role="USER")
    ai = logs.filter(role="AI")
    err = logs.filter(role="ERROR")

    week_user = user.filter(created_at__gte=since(7))
    week_ai = ai.filter(created_at__gte=since(7))
    month_user = user.filter(created_at__gte=since(30))

    # 되물은 턴: 답이 원래 질문을 pending_question으로 남긴 턴.
    pending = list(week_ai.exclude(intent="scoreboard_analysis").values_list("metadata__context_patch__pending_question", flat=True))
    asked_back = sum(1 for p in pending if p)

    elapsed = list(week_ai.exclude(intent="scoreboard_analysis").values_list("metadata__elapsed_ms", flat=True))
    scoreboard_elapsed = list(week_ai.filter(intent="scoreboard_analysis").values_list("metadata__elapsed_ms", flat=True))

    # 스탯창 인식: 30일 동안 분석한 행 중 영웅을 못 알아본 행.
    rows_total = rows_unknown = 0
    for hero_rows in ai.filter(intent="scoreboard_analysis", created_at__gte=since(30)).values_list("metadata__admin_log__hero_rows", flat=True):
        for r in hero_rows or []:
            rows_total += 1
            rows_unknown += (r or {}).get("hero") in (None, "", "unknown")

    q_day = _daily(user.filter(created_at__gte=since(DAYS)))
    s_day = _daily(user.filter(created_at__gte=since(DAYS)), "log_session_id", distinct=True)
    ai_day = _daily(ai.filter(created_at__gte=since(DAYS)))
    bad_day = _daily(ai.filter(created_at__gte=since(DAYS), is_unsatisfied=True))
    err_day = _daily(err.filter(created_at__gte=since(DAYS)))
    peak = max(q_day.values(), default=0)
    daily = []
    for i in range(DAYS - 1, -1, -1):
        d = today - timedelta(days=i)
        q = q_day.get(d, 0)
        daily.append({
            "date": d,
            "questions": q,
            "sessions": s_day.get(d, 0),
            "h": _pct(q, peak),
            "bad": _pct(bad_day.get(d, 0), ai_day.get(d, 0)),
            "err": _pct(err_day.get(d, 0), q),
        })

    intents = Counter(i or "(없음)" for i in month_user.values_list("intent", flat=True))
    total_intents = sum(intents.values())
    intent_rows = [
        {"label": INTENT_LABELS.get(k, k), "code": k, "n": n, "pct": _pct(n, total_intents)}
        for k, n in intents.most_common()
    ]

    week_q = week_user.count()
    week_ai_n = week_ai.count()
    visits = lambda qs: qs.values("log_session_id").distinct().count()
    return {
        "visits_today": visits(user.filter(created_at__date=today)),
        "visits_week": visits(week_user),
        "visits_month": visits(month_user),
        "scoreboards_month": ai.filter(intent="scoreboard_analysis", created_at__gte=since(30)).count(),
        "today": user.filter(created_at__date=today).count(),
        "week": week_q,
        "week_sessions": week_user.values("log_session_id").distinct().count(),
        "bad_rate": _pct(week_ai.filter(is_unsatisfied=True).count(), week_ai_n),
        "err_rate": _pct(err.filter(created_at__gte=since(7)).count(), week_q),
        "ask_rate": _pct(asked_back, len(pending)),
        "latency": _latency(elapsed),
        "scoreboard_latency": _latency(scoreboard_elapsed),
        "unknown_rate": _pct(rows_unknown, rows_total),
        "unknown_rows": rows_unknown,
        "rows_total": rows_total,
        "daily": daily,
        "intents": intent_rows,
        "heroes": _top(month_user, "current_hero"),
        "enemies": _top(month_user, "target_enemy"),
    }


def _build_all():
    data = build_dashboard()
    data["extra"] = [fn() for fn in EXTRA_SECTIONS]
    return data


def get_dashboard():
    return cache.get_or_set("chat.admin_dashboard", _build_all, CACHE_SECONDS)


# ── 통계 화면(관리자 메뉴 맨 위 항목). register_page로 붙이고, 화면은 블록 목록을 같은 템플릿으로 그린다. ──
# 블록: cards / bars / rows / table / note.
PAGES = {}


def register_page(slug, group, title, fn, hidden=False):
    """fn(request) -> {"title", "blocks": [...]}. group은 메뉴 묶음 키(chat·site)."""
    PAGES[slug] = {"slug": slug, "group": group, "title": title, "fn": fn, "hidden": hidden}


def bars_block(title, labels, values, sub="", wide=True):
    peak = max(values, default=0)
    return {"kind": "bars", "title": title, "sub": sub, "wide": wide,
            "items": [{"label": l, "n": v, "h": _pct(v, peak)} for l, v in zip(labels, values)]}


def rows_block(title, pairs, tone="", sub="", empty="아직 없어요."):
    """pairs: [(이름, 횟수)] — 막대 길이는 가장 큰 값 기준."""
    top = max((n for _, n in pairs), default=0)
    return {"kind": "rows", "title": title, "sub": sub, "tone": tone, "empty": empty,
            "rows": [{"label": l, "v": n, "w": _pct(n, top)} for l, n in pairs]}


def _meta_counter(qs, key):
    return Counter(v for v in qs.values_list(f"metadata__{key}", flat=True) if v)


def _scoreboard_blocks(now, labels, days, d):
    """스탯창 분석 통계. 채팅 질문 통계와 별개로, 분석한 판(MatchStat)과 분석 요청 수를 본다."""
    from chat.models import BatchJob, MatchStat

    since30 = now - timedelta(days=30)
    analyses = ChatLog.objects.filter(role="AI", intent="scoreboard_analysis")
    per_day = Counter(t.date() for t in analyses.filter(created_at__date__gte=days[0]).values_list("created_at", flat=True))
    stats30 = MatchStat.objects.filter(created_at__gte=since30)
    results = Counter(r for r in stats30.values_list("result", flat=True) if r)
    decided = results["win"] + results["loss"]
    ranks = [r for r in stats30.values_list("self_rank", flat=True) if r]
    heroes = Counter(h for h in stats30.values_list("self_hero", flat=True) if h)
    result_names = dict(MatchStat.RESULT_CHOICES)
    return [
        {"kind": "cards", "title": "스탯창 분석 (30일)", "sub": "채팅 질문이 아니라 스탯창 이미지를 분석한 기록입니다. 판 통계는 숫자를 읽은 판만 저장합니다.", "cards": [
            {"value": analyses.filter(created_at__gte=since30).count(), "label": "분석 요청 수"},
            {"value": stats30.count(), "label": "저장된 판"},
            {"value": BatchJob.objects.filter(created_at__gte=since30).count(), "label": "일괄 올리기 작업(최근 3일 보관분)"},
            {"value": round(100 * results["win"] / decided) if decided else "-", "unit": "%" if decided else "", "label": f"승률(승패 입력한 판 {decided}개 기준)"},
            {"value": round(sum(ranks) / len(ranks), 1) if ranks else "-", "label": "내 평균 순위"},
            {"value": d["unknown_rate"], "unit": "%", "label": "영웅 인식 실패율", "warn": d["unknown_rate"] >= 15},
            {"value": d["scoreboard_latency"]["median"] if d.get("scoreboard_latency") else "-", "unit": "초" if d.get("scoreboard_latency") else "", "label": "분석 응답 시간(7일 중앙값)"},
        ]},
        bars_block("최근 14일 스탯창 분석 수", labels, [per_day.get(x, 0) for x in days]),
        rows_block("승패 입력 (30일)", [(result_names.get(k, k), n) for k, n in results.most_common()], tone="alt", sub="사용자가 승패를 누른 판만"),
        rows_block("분석한 내 영웅 (30일)", heroes.most_common(8), tone="alt2", sub="스탯창에서 읽은 내 영웅(채팅 질문 기준과 다릅니다)"),
    ]


def _stage_blocks():
    """관리자가 표시한 "틀어진 단계"와 자동 의심 검사가 얼마나 겹쳤는지(전체 기간)."""
    from chat.trace import FAIL_STAGES, STAGE_LABELS, stage_stats

    marked_qs = ChatLog.objects.filter(role="AI", is_unsatisfied=True).exclude(fail_stage="")
    counts = Counter(marked_qs.values_list("fail_stage", flat=True))
    pairs = [(STAGE_LABELS[k], counts[k]) for k, _ in FAIL_STAGES if counts[k]]
    if not pairs:
        return [{"kind": "note", "text": "불만족 답변 상세에서 '틀어진 단계'를 표시하면 단계별 건수와 자동 의심 적중률이 여기에 나옵니다."}]
    stats = stage_stats((m.get("trace"), stage) for m, stage in marked_qs.values_list("metadata", "fail_stage"))
    pct = lambda v: "-" if v is None else f"{v}%"
    return [
        rows_block("틀어진 단계 (내가 표시한 불만족 답변)", pairs, tone="alt2", sub="처음 틀어진 곳이 어디였는지"),
        {"kind": "table", "title": "자동 의심 검사는 맞았나", "wide": True,
         "head": ["단계", "내가 표시", "자동이 의심", "둘 다", "내가 표시한 것 중 자동이 잡은 비율", "자동 의심 중 내가 맞다고 한 비율"],
         "rows": [[r["label"], r["marked"], r["warned"], r["both"], pct(r["recall"]), pct(r["precision"])] for r in stats]},
    ]


def chat_stats_page(request):
    """채팅 자체 통계. 스탯창 분석이 아니라 챗봇 대화(사용자 질문) 기준이다."""
    from chat.views import QUESTION_SOURCES, STYLE_LABELS

    d = get_dashboard()
    now = timezone.now()
    since30 = now - timedelta(days=30)
    user30 = ChatLog.objects.filter(role="USER", created_at__gte=since30)
    ai30 = ChatLog.objects.filter(role="AI", created_at__gte=since30)
    stamps = list(user30.values_list("created_at", "log_session_id", "intent"))

    hours = Counter(t.hour for t, _, _ in stamps)
    weekdays = Counter(t.weekday() for t, _, _ in stamps)
    per_visit = Counter(s for _, s, _ in stamps)
    buckets = [("1개", lambda n: n == 1), ("2~3개", lambda n: 2 <= n <= 3), ("4~6개", lambda n: 4 <= n <= 6), ("7개 이상", lambda n: n >= 7)]
    visit_rows = [(label, sum(1 for n in per_visit.values() if fn(n))) for label, fn in buckets]
    avg_per_visit = round(sum(per_visit.values()) / len(per_visit), 1) if per_visit else 0

    sources = _meta_counter(user30, "question_source")
    styles = _meta_counter(user30, "answer_style")

    bad, total = Counter(), Counter()
    slow = {}
    for intent, is_bad, ms in ai30.exclude(intent="scoreboard_analysis").values_list("intent", "is_unsatisfied", "metadata__elapsed_ms"):
        name = INTENT_LABELS.get(intent or "", intent or "(없음)")
        total[name] += 1
        bad[name] += bool(is_bad)
        if isinstance(ms, (int, float)):
            slow.setdefault(name, []).append(ms)
    bad_pairs = sorted(((k, round(100 * bad[k] / total[k], 1)) for k in total if total[k] >= 5), key=lambda kv: -kv[1])[:8]
    slow_pairs = sorted(((k, round(sum(v) / len(v) / 1000, 1)) for k, v in slow.items() if len(v) >= 5), key=lambda kv: -kv[1])[:8]

    day_names = ["월", "화", "수", "목", "금", "토", "일"]
    blocks = [
        {"kind": "cards", "title": "챗봇 한눈에 보기", "sub": "질문 수는 사용자 메시지(버튼 선택 포함) 기준이고 1분마다 새로 계산합니다. 방문은 채팅 화면을 한 번 연 것입니다.", "cards": [
            {"value": d["visits_today"], "label": "오늘 방문"},
            {"value": d["visits_week"], "label": "최근 7일 방문"},
            {"value": d["visits_month"], "label": "최근 30일 방문"},
            {"value": d["today"], "label": "오늘 질문"},
            {"value": d["week"], "label": "최근 7일 질문"},
            {"value": avg_per_visit, "label": "방문당 평균 질문(30일)"},
            {"value": d["scoreboards_month"], "label": "30일 스탯창 분석"},
            {"value": d["bad_rate"], "unit": "%", "label": "7일 불만족 답변", "warn": d["bad_rate"] >= 10},
            {"value": d["err_rate"], "unit": "%", "label": "7일 오류", "warn": d["err_rate"] >= 5},
            {"value": d["ask_rate"], "unit": "%", "label": "7일 되물은 답변"},
            {"value": d["latency"]["median"] if d["latency"] else "-", "unit": "초" if d["latency"] else "", "label": "7일 응답 시간(중앙값)" + (f" · 느린 10% {d['latency']['p90']}초" if d["latency"] else "")},
            {"value": d["unknown_rate"], "unit": "%", "label": f"30일 스탯창 영웅 인식 실패 ({d['unknown_rows']}/{d['rows_total']}행)", "warn": d["unknown_rate"] >= 15},
        ]},
        bars_block("최근 14일 질문 수", [f"{r['date'].month}/{r['date'].day}" for r in d["daily"]], [r["questions"] for r in d["daily"]]),
        {"kind": "table", "title": "날짜별", "wide": True, "head": ["날짜", "질문", "방문", "불만족", "오류"],
         "rows": [[f"{r['date'].month}월 {r['date'].day}일", r["questions"], r["sessions"], f"{r['bad']}%", f"{r['err']}%"] for r in reversed(d["daily"]) if r["questions"]]},
        rows_block("질문 의도 (30일)", [(r["label"], r["n"]) for r in d["intents"]], sub="잡담·스탯창 분석 포함"),
        rows_block("자주 나온 내 영웅 (30일)", [(r["label"], r["n"]) for r in d["heroes"]], tone="alt", sub="질문 시점에 챗봇이 알고 있던 내 영웅(채팅 기준)"),
        rows_block("자주 나온 상대 영웅 (30일)", [(r["label"], r["n"]) for r in d["enemies"]], tone="alt2", sub="질문 시점에 챗봇이 알고 있던 상대 영웅(채팅 기준)"),
        bars_block("시간대별 질문 (30일)", [f"{h}시" for h in range(24)], [hours.get(h, 0) for h in range(24)], wide=False),
        bars_block("요일별 질문 (30일)", day_names, [weekdays.get(i, 0) for i in range(7)], wide=False),
        rows_block("방문당 질문 수 (30일)", visit_rows, tone="alt", sub="방문 = 채팅 화면을 한 번 연 것. 몇 번 묻고 나가는지"),
        rows_block("질문을 보낸 방법 (30일)", [(QUESTION_SOURCES.get(k, k), n) for k, n in sources.most_common()], tone="alt2", sub="직접 입력·예시 질문·영웅으로 묻기 등"),
        rows_block("답변 스타일 (30일)", [(STYLE_LABELS.get(k, k), n) for k, n in styles.most_common()], sub="간단히·자세히·명령조"),
        rows_block("불만족이 많은 질문 의도 (30일, %)", bad_pairs, tone="alt2", sub="답변 5개 이상인 의도만"),
        *_stage_blocks(),
        rows_block("답변이 느린 질문 의도 (30일, 평균 초)", slow_pairs, sub="답변 5개 이상인 의도만"),
    ]
    blocks += _scoreboard_blocks(now, labels=[f"{r['date'].month}/{r['date'].day}" for r in d["daily"]], days=[r["date"] for r in d["daily"]], d=d)
    if d.get("scoreboard_latency"):
        blocks.append({"kind": "note", "text": f"스탯창 분석 응답 시간(7일): 중앙값 {d['scoreboard_latency']['median']}초, 느린 10% {d['scoreboard_latency']['p90']}초."})
    return {"title": "채팅 통계", "blocks": blocks}


register_page("chat", "chat", "채팅 통계", chat_stats_page)
