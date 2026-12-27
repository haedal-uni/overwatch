import re
from datetime import datetime
from pathlib import Path

from django.apps import apps
from django.http import FileResponse, Http404
from django.shortcuts import render
from django.views.decorators.csrf import ensure_csrf_cookie


@ensure_csrf_cookie
def home(request):
    return render(request, "home.html", {"is_staff": request.user.is_staff, **_notices(), "patch_notes": _patch_notes(), "push_key": _push_key()})


def _push_key():
    if not apps.is_installed("chat"):
        return ""
    from chat.site_push import public_key

    return public_key()


def _notices():
    """관리자 "공지사항" 중 켜져 있고 기간 안인 것을 위쪽·아래쪽으로 나눠 준다(chat 앱이 없으면 비운다)."""
    if not apps.is_installed("chat"):
        return {"notices_top": [], "notices_bottom": [], "notices_popup": []}
    from django.db.models import Q
    from django.utils import timezone

    Notice = apps.get_model("chat", "Notice")
    now = timezone.now()
    try:
        rows = list(
            Notice.objects.filter(is_active=True)
            .filter(Q(starts_at__isnull=True) | Q(starts_at__lte=now))
            .filter(Q(ends_at__isnull=True) | Q(ends_at__gte=now))
        )
    except Exception:
        # 마이그레이션 전이라 표가 없어도 홈은 열린다.
        rows = []
    import hashlib

    return {
        "notices_top": [n for n in rows if n.position == "top"],
        "notices_bottom": [n for n in rows if n.position == "bottom"],
        # 팝업은 글이 바뀌면 다시 뜨도록 번호와 글 해시를 합쳐 키로 쓴다.
        "notices_popup": [{"key": f"{n.pk}:{hashlib.md5(n.message.encode()).hexdigest()[:8]}", "message": n.message} for n in reversed(rows) if n.position == "popup"],
    }


def transfer(request):
    return render(request, "transfer.html")


PWA_DIR = Path(__file__).resolve().parent / "pwa"
PWA_FILES = {
    "manifest.json": "application/manifest+json",
    "sw.js": "application/javascript",
    "inset.js": "application/javascript",
    "intro.js": "application/javascript",
    "device.js": "text/javascript",
    "icon-180.png": "image/png",
    "icon-192.png": "image/png",
    "icon-512.png": "image/png",
}


def pwa_file(request, name):
    # 아이콘 PNG는 저장소에 올리지 않아 파일이 없을 수 있다.
    if name not in PWA_FILES or not (PWA_DIR / name).is_file():
        raise Http404
    resp = FileResponse(open(PWA_DIR / name, "rb"), content_type=PWA_FILES[name])
    resp["Cache-Control"] = "no-cache"
    return resp


_COUNTDOWN_RE = re.compile(r"^\s*\[카운트다운:\s*(\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2})\]\s*(.*?)\s*$")


def _apply_countdowns(body):
    """본문의 `[카운트다운:2026-12-05 18:00] 주소` 줄을 서버 시각으로 처리한다.
    시각 전에는 주소를 내보내지 않고 남은 초만 담은 `[카운트다운:초]`로 바꾸고, 시각이 지나면 주소 링크만 남긴다.
    주소를 쓰지 않은 줄은 시각이 지나면 줄째 없어진다."""
    now = datetime.now()
    lines = []
    for line in body.split("\n"):
        m = _COUNTDOWN_RE.match(line)
        if not m:
            lines.append(line)
            continue
        try:
            target = datetime.strptime(f"{m.group(1)} {m.group(2)}", "%Y-%m-%d %H:%M")
        except ValueError:
            lines.append(line)
            continue
        if now < target:
            lines.append(f"[카운트다운:{int((target - now).total_seconds())}]")
        elif m.group(3):
            # `이름 주소 | 이름 주소`처럼 `|`로 나누면 주소를 여러 개 공개할 수 있다(이름은 생략 가능).
            links = []
            for part in m.group(3).split("|"):
                found = re.search(r"https?://\S+", part)
                if not found:
                    links.append(part.strip())
                    continue
                label = part[:found.start()].strip() or found.group(0)
                links.append(f"[{label}]({found.group(0)})")
            lines.append("\n\n".join(link for link in links if link))
    return "\n".join(lines)


def _patch_notes():
    """공개한 패치 노트(최근 40개). chat 앱이 없거나 표가 없으면 비운다."""
    if not apps.is_installed("chat"):
        return []
    try:
        PatchNote = apps.get_model("chat", "PatchNote")
        return [
            {"id": n.pk, "title": n.title, "body": _apply_countdowns(n.body), "date": n.published_at.strftime("%Y.%m.%d")}
            for n in PatchNote.objects.filter(is_published=True)[:40]
        ]
    except Exception:
        return []


