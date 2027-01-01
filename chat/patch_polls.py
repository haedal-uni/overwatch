"""패치 노트 본문의 투표 줄을 읽고 결과를 센다. 줄 모양: `[투표:키] 선택1 | 선택2`(선택지 2~4개)."""
import re

from django.db.models import Count

from chat.models import PatchNote, PatchPollVote

POLL_LINE = re.compile(r"^\s*\[투표:([A-Za-z0-9_-]{1,40})\]\s*(.+?)\s*$", re.M)
DEVICE_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")


def parse_polls(text):
    """본문에서 {키: [선택지…]}를 읽는다. 선택지가 2~4개가 아니면 투표로 보지 않는다."""
    found = {}
    for key, rest in POLL_LINE.findall(text or ""):
        options = [o.strip()[:40] for o in rest.split("|") if o.strip()]
        if 2 <= len(options) <= 4 and key not in found:
            found[key] = options
    return found


def definitions():
    """공개한 패치 노트에 실제로 있는 투표만 받는다(없는 키로 표를 쌓지 못하게)."""
    found = {}
    for body in PatchNote.objects.filter(is_published=True).values_list("body", flat=True):
        for key, options in parse_polls(body).items():
            found.setdefault(key, options)
    return found


def summary(key, options, device=""):
    counts = {r["option"]: r["n"] for r in PatchPollVote.objects.filter(poll_key=key).values("option").annotate(n=Count("id"))}
    mine = PatchPollVote.objects.filter(poll_key=key, device_id=device).values_list("option", flat=True).first() if device else None
    rows = [{"label": label, "count": counts.get(i, 0)} for i, label in enumerate(options)]
    return {"ok": True, "options": rows, "total": sum(r["count"] for r in rows), "mine": mine}
