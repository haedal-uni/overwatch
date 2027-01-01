"""홈 화면(OW 코치 앱) 알림: 기기 등록과 발송. 계정·IP 없이 브라우저가 준 구독 정보만 둔다.

키는 .env의 VAPID_PUBLIC_KEY·VAPID_PRIVATE_KEY·VAPID_SUBJECT를 쓴다."""
import base64
import hashlib
import json
import logging
import os
import re
import threading
from datetime import timedelta
from urllib.parse import urlsplit

import requests
from django.core.cache import cache
from django.http import JsonResponse
from django.views.decorators.http import require_POST
from django.utils import timezone
from pywebpush import WebPushException, webpush

from chat.models import SitePushDevice

logger = logging.getLogger(__name__)
# 브라우저 회사의 알림 중계 서버만 받는다(임의 주소로 서버가 요청을 보내지 않게).
RELAY_HOSTS = {"fcm.googleapis.com", "updates.push.services.mozilla.com", "push.services.mozilla.com"}
RELAY_SUFFIXES = (".push.apple.com", ".notify.windows.com")
MAX_DEVICES = 5000
SEND_TTL = 60 * 60 * 24
DEVICE_RE = re.compile(r"[A-Za-z0-9_-]{8,64}")


def public_key():
    """세 값이 모두 있어야 알림을 켤 수 있다."""
    if os.environ.get("VAPID_PRIVATE_KEY") and os.environ.get("VAPID_SUBJECT"):
        return os.environ.get("VAPID_PUBLIC_KEY", "").strip()
    return ""


def relay_endpoint(value):
    if not isinstance(value, str) or len(value) > 2048 or not value.isascii():
        return False
    try:
        parts = urlsplit(value)
        host = parts.hostname or ""
        return (parts.scheme == "https" and parts.netloc == host and bool(parts.path.strip("/"))
                and (host in RELAY_HOSTS or host.endswith(RELAY_SUFFIXES)))
    except ValueError:
        return False


def _key(value, size):
    raw = base64.urlsafe_b64decode(value.rstrip("=") + "=" * (-len(value.rstrip("=")) % 4))
    if len(raw) != size:
        raise ValueError
    return value


@require_POST
def push_device(request):
    try:
        if len(request.body) > 4096:
            raise ValueError
        data = json.loads(request.body)
        endpoint = data["endpoint"]
        if not relay_endpoint(endpoint):
            raise ValueError
        identity = hashlib.sha256(endpoint.encode()).hexdigest()
        if data["action"] == "disable":
            SitePushDevice.objects.filter(endpoint_hash=identity).delete()
            return JsonResponse({"enabled": False})
        if data["action"] != "enable":
            raise ValueError
        if not public_key():
            return JsonResponse({"error": "아직 알림을 켤 수 없어요."}, status=503)
        keys = {"p256dh": _key(data["keys"]["p256dh"], 65), "auth": _key(data["keys"]["auth"], 16)}
        if not SitePushDevice.objects.filter(endpoint_hash=identity).exists():
            # 한 곳에서 가짜 기기를 쌓지 못하게 접속 주소별로 잠깐 센다(주소는 저장하지 않는다).
            counter = "site-push:" + request.META.get("REMOTE_ADDR", "")
            cache.add(counter, 0, 3600)
            if cache.incr(counter) > 30 or SitePushDevice.objects.count() >= MAX_DEVICES:
                return JsonResponse({"error": "잠시 뒤에 다시 해 주세요."}, status=429)
        device = str(data.get("device") or "")
        defaults = {"endpoint": endpoint, **keys, "device_id": device if DEVICE_RE.fullmatch(device) else ""}
        if getattr(request.user, "is_staff", False):
            defaults["is_staff"] = True  # 관리자로 로그인한 브라우저에서 켠 기기(한 번 표시되면 알림을 끄고 다시 켤 때까지 유지)
        SitePushDevice.objects.update_or_create(endpoint_hash=identity, defaults=defaults)
        return JsonResponse({"enabled": True})
    except (ValueError, KeyError, TypeError, AttributeError):
        return JsonResponse({"error": "알림 정보를 확인할 수 없어요."}, status=400)


def _send(device, payload):
    try:
        response = webpush(
            subscription_info={"endpoint": device.endpoint, "keys": {"p256dh": device.p256dh, "auth": device.auth}},
            data=payload, vapid_private_key=os.environ["VAPID_PRIVATE_KEY"],
            vapid_claims={"sub": os.environ["VAPID_SUBJECT"]}, timeout=5, ttl=SEND_TTL,
        )
        return response.status_code
    except WebPushException as exc:
        return exc.response.status_code if exc.response is not None else 0
    except requests.RequestException:
        return 0


def used_device_ids(recent=False):
    """챗봇을 쓴 기기 ID 집합."""
    from chat.models import ChatLog

    rows = ChatLog.objects.exclude(device_id="")
    if recent:
        rows = rows.filter(created_at__gte=timezone.now() - timedelta(days=7))
    return set(rows.values_list("device_id", flat=True).distinct())


def devices_for(audience="all", scope="used"):
    """보낼 기기 목록. 대상이 챗봇이면 기기 ID로 이용 기록과 맞춰 거르고, ID를 모르는 기기는 거르는 조건에서 뺀다."""
    devices = SitePushDevice.objects.all()
    if audience == "staff":
        return devices.filter(is_staff=True)
    if audience == "all":
        return devices
    known = devices.exclude(device_id="")
    if scope == "never":
        return known.exclude(device_id__in=used_device_ids())
    return known.filter(device_id__in=used_device_ids(recent=scope == "recent"))


def broadcast(message, url, devices=None):
    """대상 기기(기본은 등록한 모든 기기)에 보낸다. (보낸 수, 실패 수)를 돌려주고 없어진 기기는 지운다."""
    payload = json.dumps({"title": message, "url": url}, ensure_ascii=False)
    sent = failed = 0
    for device in (SitePushDevice.objects.all() if devices is None else devices).iterator():
        status = _send(device, payload)
        if 200 <= status < 300:
            sent += 1
        elif status in (404, 410):
            device.delete()
        else:
            failed += 1
            logger.warning("site push relay returned status %s for device %s", status, device.pk)
    return sent, failed


def notify_staff(kind, message, url, cooldown=60):
    """관리자 기기에만 알린다. 같은 종류는 cooldown초에 한 번만 보내 오류가 쏟아져도 알림이 폭주하지 않게 한다. 요청을 늦추지 않으려고 따로 보낸다."""
    if not public_key() or not cache.add(f"staff-push:{kind}", 1, cooldown):
        return

    def work():
        try:
            devices = SitePushDevice.objects.filter(is_staff=True)
            if devices.exists():
                broadcast(message[:80], url, devices)
        except Exception:  # 알림 실패가 사용자 요청에 영향을 주면 안 된다
            logger.exception("staff push failed")

    threading.Thread(target=work, daemon=True).start()
