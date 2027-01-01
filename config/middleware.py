import time


class OnlinePresenceMiddleware:
    """챗봇 요청마다 누가(아이디) 언제 썼는지 남긴다(관리자 계정 제외).

    X-Device-Id 헤더의 기기 ID를 쓴다(화면을 불러오는 요청에는 이 값이 없어서 그 뒤의 API 요청부터 남는다).
    DB 쓰기는 같은 아이디에 30초에 한 번이고, 실패해도 요청은 그대로 처리한다."""

    WRITE_GAP = 30
    NEW_VISIT_GAP = 1800
    IDLE_GAP = 300  # 이보다 오래 조용했으면 이용 시간에 넣지 않는다
    KEEP_EVENT_DAYS = 60

    def __init__(self, get_response):
        self.get_response = get_response
        self._written = {}
        self._viewed = {}

    def _ident(self, request):
        return (request.headers.get("X-Device-Id") or "").strip()[:64]

    def __call__(self, request):
        response = self.get_response(request)
        service = "chat"
        if not request.path.startswith("/chat/") or request.method not in ("GET", "POST") or response.status_code >= 500:
            return response
        user = getattr(request, "user", None)
        if user is not None and user.is_authenticated and user.is_staff:
            return response
        ident = self._ident(request)
        if not ident:
            return response
        now = time.time()
        key = (service, ident)
        if response.status_code < 400:
            self._record_event(service, ident, request, now)
        if now - self._written.get(key, 0) >= self.WRITE_GAP:
            self._written[key] = now
            if len(self._written) > 5000:
                self._written = {k: v for k, v in self._written.items() if now - v < self.WRITE_GAP}
            self._record(service, ident, request.path[:120])
        return response

    def _record_event(self, service, ident, request, now):
        try:
            from django.utils import timezone

            from chat.activity import label_for
            from chat.models import ServiceEvent

            label = label_for(service, request.method, request.path)
            if not label:
                return
            if request.method == "GET":  # 같은 화면을 새로고침한 것은 1분에 한 번만 남긴다
                seen = (service, ident, label)
                if now - self._viewed.get(seen, 0) < 60:
                    return
                self._viewed[seen] = now
                if len(self._viewed) > 5000:
                    self._viewed = {k: v for k, v in self._viewed.items() if now - v < 60}
            ServiceEvent.objects.create(service=service, ident=ident, label=label, at=timezone.now())
        except Exception:
            pass

    def _record(self, service, ident, path):
        try:
            from datetime import timedelta

            from django.utils import timezone

            from chat.models import ServiceEvent, ServiceVisit

            stamp = timezone.now()
            row, created = ServiceVisit.objects.get_or_create(
                service=service, ident=ident, date=stamp.date(),
                defaults={"first_seen": stamp, "last_seen": stamp, "path": path},
            )
            if created:
                ServiceEvent.objects.filter(at__lt=stamp - timedelta(days=self.KEEP_EVENT_DAYS)).delete()
                return
            gap = (stamp - row.last_seen).total_seconds()
            if 0 < gap <= self.IDLE_GAP:
                row.seconds += round(gap)
            if stamp - row.last_seen > timedelta(seconds=self.NEW_VISIT_GAP):
                row.opens += 1
            row.last_seen = stamp
            row.path = path
            row.save(update_fields=["opens", "last_seen", "path", "seconds"])
        except Exception:
            pass
