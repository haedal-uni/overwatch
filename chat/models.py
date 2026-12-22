from django.utils import timezone
from django.db import models


class ChatLog(models.Model):
    ROLE_CHOICES = [
        ("USER", "사용자"),
        ("AI", "AI"),
        ("ERROR", "오류"),
    ]

    log_session_id = models.CharField("세션", max_length=100, null=True, blank=True, db_index=True)
    turn_id = models.CharField("턴", max_length=100, db_index=True)

    role = models.CharField("구분", max_length=10, choices=ROLE_CHOICES)
    message = models.TextField("메시지")

    intent = models.CharField("질문 의도", max_length=50, null=True, blank=True)
    current_hero = models.CharField("내 영웅", max_length=50, null=True, blank=True)
    target_enemy = models.CharField("상대 영웅", max_length=50, null=True, blank=True)

    # 브라우저가 만든 챗봇 기기 ID(없으면 빈 값). 한 사람이 언제 얼마나 썼는지 묶어 보는 데 쓴다.
    device_id = models.CharField("기기", max_length=64, blank=True, default="", db_index=True)

    metadata = models.JSONField("메타데이터", default=dict, blank=True)

    # 불만족 피드백(AI 답변 로그에만 채워진다).
    is_unsatisfied = models.BooleanField("불만족 여부", default=False, db_index=True)
    feedback_reason = models.TextField("불만족 사유", null=True, blank=True)

    # 관리자가 admin에서 직접 쓰는 처리 상태(완료 표시와 메모가 별개다).
    is_resolved = models.BooleanField("처리 완료", default=False, db_index=True)
    resolution_note = models.TextField("처리 메모", null=True, blank=True)

    # 관리자가 표시한 "처음 틀어진 단계". 자동 의심 검사(metadata.trace.checks)와 비교해 집계한다.
    FAIL_STAGE_CHOICES = [
        ("context", "문맥"),
        ("retrieval", "검색"),
        ("answer", "답변"),
        ("other", "기타"),
        ("ok", "문제없음"),
    ]
    fail_stage = models.CharField(
        "틀어진 단계", max_length=12, blank=True, default="", choices=FAIL_STAGE_CHOICES, db_index=True,
    )

    created_at = models.DateTimeField("시각", auto_now_add=True, db_index=True)

    class Meta:
        verbose_name = "채팅 로그"
        verbose_name_plural = "채팅 로그"
        # 기본 정렬이 없으면 페이지네이션 경고가 뜬다.
        ordering = ("-created_at",)
        indexes = [
            # 세션 조회가 이 조합으로 나간다.
            models.Index(
                fields=["log_session_id", "created_at"],
                name="chatlog_session_created_idx",
            ),
        ]

    def __str__(self):
        return f"[{self.role}] {self.message[:30]}"


class ErrorLogManager(models.Manager):
    def get_queryset(self):
        return super().get_queryset().filter(role="ERROR")


class ErrorChatLog(ChatLog):
    """ChatLog 중 role="ERROR"인 것만 보여주는 프록시 모델(관리자 페이지 "오류 로그" 메뉴)."""

    objects = ErrorLogManager()

    class Meta:
        proxy = True
        verbose_name = "오류 로그"
        verbose_name_plural = "오류 로그"


class UnsatisfiedAnswerManager(models.Manager):
    def get_queryset(self):
        return super().get_queryset().filter(role="AI", is_unsatisfied=True)


class UnsatisfiedChatLog(ChatLog):
    """사용자가 "만족스럽지 않다"고 표시한 AI 답변만 모아 보여주는 프록시 모델."""

    objects = UnsatisfiedAnswerManager()

    class Meta:
        proxy = True
        verbose_name = "불만족 답변"
        verbose_name_plural = "불만족 답변"


class UnknownScoreboardManager(models.Manager):
    def get_queryset(self):
        return super().get_queryset().filter(role="AI", intent="scoreboard_analysis", metadata__has_unknown=True)


class UnknownScoreboardLog(ChatLog):
    """영웅을 못 알아본 줄이 있는 스탯창 분석만 모아 보여주는 프록시 모델(관리자 확인용)."""

    objects = UnknownScoreboardManager()

    class Meta:
        proxy = True
        verbose_name = "영웅 미확인 스탯창"
        verbose_name_plural = "영웅 미확인 스탯창"


class ChatOpinion(models.Model):
    """챗봇 화면의 "의견 보내기"로 받은 글(답변 불만족과 별개로, 챗봇 전반에 대한 의견)."""

    message = models.TextField("의견", max_length=1000)
    user_agent = models.CharField("브라우저", max_length=200, blank=True, default="")
    is_resolved = models.BooleanField("반영함", default=False, db_index=True)
    resolution_note = models.TextField("처리 메모", blank=True, default="")
    created_at = models.DateTimeField("받은 시각", auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "챗봇 의견"
        verbose_name_plural = "챗봇 의견"

    def __str__(self):
        return self.message[:30]


class SiteSetting(models.Model):
    """관리자 페이지에서 바꾸는 운영 설정(한 줄만 둔다)."""

    ROSTER_CHOICES = [(5, "5대5"), (6, "6대6")]

    meta_roster_size = models.PositiveSmallIntegerField(
        "현재 메타 인원수", choices=ROSTER_CHOICES, default=5,
        help_text="챗봇이 조합·역할을 판단할 때 기본으로 쓰는 규격. 사용자가 직접 5대5/6대6을 밝히면 그 값이 우선한다.",
    )
    batch_gap_seconds = models.PositiveSmallIntegerField(
        "스탯창 분석 간격(초)", default=8,
        help_text="스탯창 일괄 올리기에서 이미지 한 장을 분석한 뒤 다음 장까지 쉬는 시간. 8초면 분당 최대 약 7장입니다.",
    )
    batch_quota_wait_seconds = models.PositiveSmallIntegerField(
        "한도 오류 시 쉬는 시간(초)", default=60,
        help_text="Gemini 한도 오류가 났을 때 다시 시도하기 전에 쉬는 시간.",
    )
    batch_max_images = models.PositiveSmallIntegerField(
        "한 번에 올릴 수 있는 스탯창 수", default=30,
        help_text="스탯창 일괄 올리기 한 번에 받을 최대 이미지 수.",
    )
    updated_at = models.DateTimeField("수정 시각", auto_now=True)

    class Meta:
        verbose_name = "챗봇 설정"
        verbose_name_plural = "챗봇 설정"

    def __str__(self):
        return "챗봇 설정"

    def save(self, *args, **kwargs):
        self.pk = 1
        super().save(*args, **kwargs)


class Notice(models.Model):
    """홈 화면(`/`)에 띄우는 공지사항."""

    POSITION_CHOICES = [("popup", "팝업(확인 누르면 닫힘, 한 번 본 사람은 안 뜸)"), ("top", "위쪽"), ("bottom", "아래쪽")]

    message = models.TextField("공지 내용", max_length=500)
    position = models.CharField("보이는 곳", max_length=10, choices=POSITION_CHOICES, default="popup")
    is_active = models.BooleanField("켜짐", default=True)
    starts_at = models.DateTimeField("시작", null=True, blank=True, help_text="비우면 바로 보인다.")
    ends_at = models.DateTimeField("끝", null=True, blank=True, help_text="비우면 끄기 전까지 보인다.")
    created_at = models.DateTimeField("만든 시각", auto_now_add=True)

    class Meta:
        verbose_name = "공지사항"
        verbose_name_plural = "공지사항"
        ordering = ["-created_at"]

    def __str__(self):
        return self.message[:40]



class MatchStat(models.Model):
    """스탯창 분석에서 읽은 판 수치(익명 통계용). 닉네임·이미지·세션·IP는 저장하지 않는다."""

    RESULT_CHOICES = [("win", "승리"), ("loss", "패배"), ("draw", "무승부")]

    created_at = models.DateTimeField("저장 시각", auto_now_add=True)
    stat_key = models.CharField("판 식별값", max_length=64, unique=True)
    turn_id = models.CharField("분석 로그 턴", max_length=64, blank=True, default="", db_index=True)
    ally = models.JSONField("우리팀 줄", default=list)
    enemy = models.JSONField("상대팀 줄", default=list)
    self_hero = models.CharField("내 영웅", max_length=40, blank=True, default="")
    self_rank = models.PositiveSmallIntegerField("내 순위", null=True, blank=True)
    result = models.CharField("승패", max_length=8, choices=RESULT_CHOICES, blank=True, default="")

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "판 통계"
        verbose_name_plural = "판 통계"

    def __str__(self):
        return f"{self.created_at:%Y-%m-%d %H:%M} {self.self_hero or '-'}"


class BatchJob(models.Model):
    """스탯창 일괄 올리기 한 번. id가 곧 조회 열쇠라 추측할 수 없는 값(uuid)이다."""

    id = models.UUIDField("작업", primary_key=True, editable=False)
    result = models.CharField("승패", max_length=8, choices=MatchStat.RESULT_CHOICES)
    device_id = models.CharField("기기", max_length=64, blank=True, default="")
    created_at = models.DateTimeField("올린 시각", auto_now_add=True, db_index=True)

    class Meta:
        verbose_name = "일괄 올리기"
        verbose_name_plural = "일괄 올리기"

    def __str__(self):
        return f"일괄 {str(self.id)[:8]}"


class BatchImage(models.Model):
    """일괄 올리기의 이미지 한 장. 분석이 끝나면 임시 파일은 지운다(영웅 못 알아본 판의 원본은 분석이 따로 남긴다)."""

    STATUS_CHOICES = [("pending", "대기"), ("processing", "분석 중"), ("done", "완료"), ("failed", "실패")]

    job = models.ForeignKey(BatchJob, on_delete=models.CASCADE, related_name="images")
    idx = models.PositiveSmallIntegerField("순번")
    status = models.CharField("상태", max_length=12, choices=STATUS_CHOICES, default="pending", db_index=True)
    path = models.CharField("임시 파일", max_length=300, blank=True, default="")
    mime_type = models.CharField("형식", max_length=40, default="image/png")
    attempts = models.PositiveSmallIntegerField("시도", default=0)
    turn_id = models.CharField("분석 턴", max_length=64, blank=True, default="")
    match = models.JSONField("판 요약", null=True, blank=True)
    error = models.CharField("실패 이유", max_length=200, blank=True, default="")
    updated_at = models.DateTimeField("바뀐 시각", auto_now=True)

    class Meta:
        ordering = ["job_id", "idx"]
        unique_together = [("job", "idx")]
        verbose_name = "일괄 올리기 이미지"
        verbose_name_plural = "일괄 올리기 이미지"


class SyncGroup(models.Model):
    """PC·폰을 6자리 코드로 묶은 한 사람의 기록 묶음(로그인 없음). 3개월 동안 어느 기기도 오지 않으면 통째로 지운다."""

    # 내 기록(스탯창 판 요약, 최근 100판)과 저장한 대화(최대 2개, 마지막으로 바꾼 쪽이 이긴다).
    records = models.JSONField("내 기록", default=list)
    saved_chats = models.JSONField("저장한 대화", default=list)
    saved_chats_ts = models.BigIntegerField("저장한 대화 바꾼 시각(ms)", default=0)
    created_at = models.DateTimeField("만든 시각", auto_now_add=True)
    last_seen = models.DateTimeField("마지막 사용", auto_now=True, db_index=True)

    class Meta:
        verbose_name = "기기 연결"
        verbose_name_plural = "기기 연결"

    def __str__(self):
        return f"연결 {self.pk}"


class SyncDevice(models.Model):
    """연결 묶음에 속한 기기. device_id는 브라우저가 만든 무작위 값이다."""

    device_id = models.CharField("기기 ID", max_length=64, unique=True)
    group = models.ForeignKey(SyncGroup, on_delete=models.CASCADE, related_name="devices")
    label = models.CharField("기기 종류", max_length=40, blank=True)
    last_seen = models.DateTimeField("마지막 사용", auto_now=True)

    class Meta:
        verbose_name = "연결된 기기"
        verbose_name_plural = "연결된 기기"

    def __str__(self):
        return f"{self.label or '기기'} {self.device_id[:8]}"


class SyncCode(models.Model):
    """다른 기기를 묶을 때 쓰는 6자리 숫자(10분, 한 번만)."""

    code = models.CharField("코드", max_length=6, db_index=True)
    group = models.ForeignKey(SyncGroup, on_delete=models.CASCADE, related_name="codes")
    expires_at = models.DateTimeField("만료")
    used = models.BooleanField("사용함", default=False)


class AdminSeen(models.Model):
    """관리자가 상세 화면을 한 번이라도 연 의견·로그(미확인과 미반영을 구분한다)."""

    kind = models.CharField("종류", max_length=40)
    obj_id = models.PositiveIntegerField("번호")
    seen_at = models.DateTimeField("확인한 시각", auto_now_add=True)
    todo = models.BooleanField("반영 예정", default=False, help_text="열어 보고 나중에 반영하려고 표시한 것. 표시하지 않은 확인한 것은 개수에 세지 않는다.")

    class Meta:
        verbose_name = "확인 기록"
        verbose_name_plural = "확인 기록"
        constraints = [models.UniqueConstraint(fields=["kind", "obj_id"], name="admin_seen_unique")]


class PatchNote(models.Model):
    """홈 화면 오른쪽 위 "패치 노트"에 쌓이는 업데이트 글."""

    title = models.CharField("제목", max_length=80)
    body = models.TextField("내용", help_text="줄바꿈 그대로 보인다. 길게 써도 된다.")
    is_published = models.BooleanField("공개", default=True)
    published_at = models.DateTimeField("올린 날", default=timezone.now)

    class Meta:
        verbose_name = "패치 노트"
        verbose_name_plural = "패치 노트"
        ordering = ["-published_at", "-id"]

    def __str__(self):
        return self.title


class PatchPollVote(models.Model):
    """패치 노트 본문의 `[투표:키] 선택1 | 선택2` 한 줄에 기기마다 한 번 하는 투표."""

    poll_key = models.CharField("투표 키", max_length=40, db_index=True)
    option = models.PositiveSmallIntegerField("고른 선택지 번호")
    device_id = models.CharField("기기", max_length=64)
    created_at = models.DateTimeField("투표한 때", auto_now_add=True)

    class Meta:
        verbose_name = "패치 노트 투표"
        verbose_name_plural = "패치 노트 투표"
        constraints = [models.UniqueConstraint(fields=["poll_key", "device_id"], name="uniq_patch_poll_device")]


class SitePushDevice(models.Model):
    """홈 화면 알림을 켠 브라우저. 구독 정보만 두고 누구인지는 저장하지 않는다."""

    endpoint_hash = models.CharField(max_length=64, unique=True)
    endpoint = models.TextField()
    p256dh = models.CharField(max_length=120)
    auth = models.CharField(max_length=40)
    device_id = models.CharField("기기 ID", max_length=64, blank=True, default="", db_index=True)  # 브라우저가 만든 무작위 값(챗봇 이용 기록과 맞춰 보는 데만 쓴다)
    is_staff = models.BooleanField("관리자 기기", default=False)  # 관리자로 로그인한 브라우저에서 켠 기기. 의견·오류 알림을 받는다.
    created_at = models.DateTimeField("켠 시각", auto_now_add=True)

    class Meta:
        verbose_name = "알림 켠 기기"
        verbose_name_plural = "알림 켠 기기"


class SitePush(models.Model):
    """관리자가 써서 직접 보내는 홈 화면 알림."""

    URL_CHOICES = [("/", "홈"), ("/chat/", "오버워치 챗봇")]
    AUDIENCE_CHOICES = [("all", "알림을 켠 모든 기기"), ("chat", "오버워치 챗봇"), ("staff", "관리자 기기(시험용)")]
    SCOPE_CHOICES = [("used", "한 번이라도 쓴 기기"), ("recent", "최근 7일 안에 쓴 기기"), ("never", "한 번도 안 쓴 기기")]

    message = models.CharField("알림 문장", max_length=80)
    url = models.CharField("누르면 열 화면", max_length=20, choices=URL_CHOICES, default="/")
    audience = models.CharField("보낼 대상", max_length=10, choices=AUDIENCE_CHOICES, default="all", help_text="'모든 기기'가 아니면 아래 조건으로 기기를 거릅니다. 기기 ID를 모르는 기기(홈을 다시 열기 전의 옛 기기)는 거르는 조건에서 빠집니다.")
    scope = models.CharField("이용 조건", max_length=10, choices=SCOPE_CHOICES, default="used")
    created_at = models.DateTimeField("만든 시각", auto_now_add=True)
    sent_at = models.DateTimeField("보낸 시각", null=True, blank=True)
    sent_count = models.PositiveIntegerField("보낸 기기", default=0)
    failed_count = models.PositiveIntegerField("실패", default=0)

    class Meta:
        verbose_name = "알림 보내기"
        verbose_name_plural = "알림 보내기"
        ordering = ["-created_at"]

    def __str__(self):
        return self.message


class ServiceVisit(models.Model):
    """기기 하나가 하루에 챗봇을 쓴 기록. 브라우저가 만든 기기 ID로 구분하고 관리자 계정의 활동은 남기지 않는다."""

    service = models.CharField("서비스", max_length=16)
    ident = models.CharField("아이디", max_length=64)
    date = models.DateField("날짜")
    opens = models.PositiveIntegerField("들어온 횟수", default=1)
    first_seen = models.DateTimeField("처음 들어온 시각")
    last_seen = models.DateTimeField("마지막 활동")
    path = models.CharField("마지막 주소", max_length=120, blank=True, default="")
    seconds = models.PositiveIntegerField("이용 시간(초)", default=0)

    class Meta:
        unique_together = [("service", "ident", "date")]
        indexes = [models.Index(fields=["last_seen"])]
        verbose_name = "접속 기록"
        verbose_name_plural = "접속 기록"


class ServiceEvent(models.Model):
    """접속한 사람이 무엇을 했는지(화면 보기·저장 등)의 이름과 시각. 입력한 내용은 담지 않고 60일 뒤 지운다."""

    service = models.CharField("서비스", max_length=16)
    ident = models.CharField("아이디", max_length=64)
    label = models.CharField("활동", max_length=60)
    at = models.DateTimeField("시각")

    class Meta:
        indexes = [models.Index(fields=["service", "ident", "at"], name="chat_svc_event_who")]
        verbose_name = "이용 활동"
        verbose_name_plural = "이용 활동"
