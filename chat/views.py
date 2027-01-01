import json
import logging
import re
import time
import uuid
import traceback

from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.http import require_http_methods

from chat import batch as batch_service
from chat import sync as sync_service
from chat.match_stats import record_match, set_result, unknown_flags
from chat.graph.pipeline import (
    is_session_timed_out,
    role_filter_label,
    run_chatbot_graph,
    try_canned_shortcut,
)
from chat.domain.answer_format import ANSWER_STYLES
from chat.domain.heroes import resolve_hero_name
from chat.domain.records_summary import clean_records_summary
from chat.models import BatchJob, ChatLog, ChatOpinion, PatchPollVote
from chat.rag.death_tips import get_death_tip
from chat.rag.hero_guides import get_hero_guide
from chat.rag.matchup_tables import get_hero_matchup, get_matchup_roster
from chat.rag.wait_hints import build_wait_hints
from chat.vision.scoreboard import analyze_scoreboard_image, ScoreboardAnalysisError

logger = logging.getLogger(__name__)

MAX_IMAGE_BYTES = 8 * 1024 * 1024  # 8MB

# 입력 길이 상한.
MAX_MESSAGE_LENGTH = 500
# 프론트가 보내는 질문 출처 값 → 관리자 로그 표시 이름.
QUESTION_SOURCES = {
    "typed": "직접 입력",
    "voice": "음성 입력",
    "example": "예시 질문",
    "suggested": "추천 질문",
    "hero_ask": "영웅으로 묻기",
    "guide": "영웅 가이드",
    "death": "죽었어요",
    "card_battle": "카드 대결",
    "button": "답변 버튼",
}
STYLE_LABELS = {"simple": "간단히", "detailed": "자세히", "command": "명령조"}
MAX_FEEDBACK_REASON_LENGTH = 1000

# content_type은 클라이언트가 보내는 값이라 화이트리스트로 검증한다.
# 스탯창 한 장이 정하는 판 단위 세션 값(새 스탯창이 오면 함께 갈아끼운다).
SCOREBOARD_MATCH_KEYS = (
    "enemy_team", "ally_team", "ally_team_ts", "my_team_stats", "enemy_stats", "my_stats",
    "has_stats", "high_threat_enemy", "current_hero", "current_hero_ts", "compared_heroes",
    "focus_heroes", "target_enemy",
)

ALLOWED_IMAGE_TYPES = {
    "image/png",
    "image/jpeg",
    "image/webp",
}

def index(request):
    return render(request, "chat.html")


def _fingerprint(value):
    """값 원문 대신 비교만 가능한 지문(길이 + 끝 6글자)을 만든다."""
    if not value:
        return None
    return {"len": len(value), "tail": value[-6:]}


def csrf_failure_debug(request, reason=""):
    """CSRF 403의 쿠키/헤더 상태를 진단 로그로 남긴다(settings.CSRF_FAILURE_VIEW)."""
    csrf_cookie = request.COOKIES.get("csrftoken")
    csrf_header = request.META.get("HTTP_X_CSRFTOKEN")
    session_cookie_present = "sessionid" in request.COOKIES
    try:
        session_key = request.session.session_key
        session_is_empty = request.session.is_empty()
    except Exception:
        session_key, session_is_empty = None, None

    logger.warning(
        "[CSRF DIAG] reason=%r path=%s method=%s "
        "csrf_cookie_present=%s csrf_cookie=%s "
        "x_csrftoken_header_present=%s x_csrftoken_header=%s "
        "session_cookie_present=%s session_key=%s session_is_empty=%s "
        "content_type=%r referer=%r origin=%r user_agent=%r",
        reason, request.path, request.method,
        csrf_cookie is not None, _fingerprint(csrf_cookie),
        csrf_header is not None, _fingerprint(csrf_header),
        session_cookie_present, session_key, session_is_empty,
        request.META.get("CONTENT_TYPE"),
        request.META.get("HTTP_REFERER"),
        request.META.get("HTTP_ORIGIN"),
        (request.META.get("HTTP_USER_AGENT") or "")[:120],
    )

    from django.views.csrf import csrf_failure as django_csrf_failure
    return django_csrf_failure(request, reason=reason)

def ensure_log_session_id(request):
    """로그 묶음 ID. 화면을 열 때마다 브라우저가 만드는 방문 ID(UUID)를 그대로 쓰고, 없으면 세션 값을 쓴다."""
    visit_id = (request.headers.get("X-Visit-Id") or "").strip()
    try:
        return str(uuid.UUID(visit_id))
    except ValueError:
        pass
    if not request.session.get("log_session_id"):
        request.session["log_session_id"] = str(uuid.uuid4())
        request.session.modified = True

    return request.session["log_session_id"]


_DEVICE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")


def request_devices(request):
    """요청 헤더의 챗봇 기기 ID(형식이 맞을 때만)를 save_chat_log 인자로 돌려준다."""
    out = {}
    value = (request.headers.get("X-Device-Id") or "").strip()
    if _DEVICE_ID_RE.match(value):
        out["device_id"] = value
    return out


def save_error_log(request, exc, *, source=None, extra_metadata=None):
    """예외를 ERROR 로그로 남긴다. 여기서 난 실패는 삼킨다."""
    try:
        metadata = {"traceback": traceback.format_exc()}
        if source:
            metadata["source"] = source
        if extra_metadata:
            metadata.update(extra_metadata)

        save_chat_log(
            log_session_id=ensure_log_session_id(request),
            turn_id=str(uuid.uuid4()),
            role="ERROR",
            message=str(exc),
            metadata=metadata,
            **request_devices(request),
        )
    except Exception:
        logger.exception("ERROR 로그 저장 실패")


def save_chat_log(
    *,
    log_session_id,
    turn_id,
    role,
    message,
    intent=None,
    current_hero=None,
    target_enemy=None,
    metadata=None,
    device_id="",
):
    """USER / AI / ERROR 메시지를 ChatLog에 저장한다."""
    ChatLog.objects.create(
        log_session_id=log_session_id,
        turn_id=turn_id,
        role=role,
        message=message,
        intent=intent,
        current_hero=current_hero,
        target_enemy=target_enemy,
        metadata=metadata or {},
        device_id=device_id,
    )


@require_http_methods(["POST"])
def chat_api(request):
    # 응답 시간(관리자 분석용, AI 로그 metadata의 elapsed_ms).
    started = time.monotonic()
    try:
        data = json.loads(request.body or b"{}")

        message = data.get("message", "").strip()
        role_filter = data.get("role_filter")
        # 되묻기에 고른 영웅(버튼 클릭이라 message=''와 함께 온다).
        focus_hero = (data.get("focus_hero") or "").strip() or None
        # 인원수 버튼. 5/6만 유효하고 그 외 값은 무시한다.
        try:
            roster_size = int(data.get("roster_size"))
        except (TypeError, ValueError):
            roster_size = None
        if roster_size not in (5, 6):
            roster_size = None
        reset = bool(data.get("reset", False))
        # 이 기기에서 자주 한 영웅(내 기록에서 센 값). 등록된 영웅 이름만 받는다.
        main_heroes = []
        for item in (data.get("main_heroes") or [])[:3]:
            if not isinstance(item, dict):
                continue
            hero = resolve_hero_name(str(item.get("hero") or ""))
            try:
                count = int(item.get("count") or 0)
            except (TypeError, ValueError):
                count = 0
            if hero and count > 0 and all(m["hero"] != hero for m in main_heroes):
                main_heroes.append({"hero": hero, "count": count})
        # 브라우저 "내 기록"을 요약한 숫자(내 플레이 스타일을 묻는 질문에만 쓴다).
        records_summary = clean_records_summary(data.get("records_summary"))
        # 질문과 함께 첨부한 스탯창의 분석 로그 turn_id(관리자 페이지 연결용).
        scoreboard_turn_id = (data.get("scoreboard_turn_id") or "").strip()[:64] or None

        # 알 수 없는 값이면 None으로 넘겨 세션 값을 쓰게 한다.
        answer_style = data.get("answer_style")
        if answer_style not in ANSWER_STYLES:
            answer_style = None

        if reset:
            request.session.pop("coach_context", None)
            request.session.modified = True
            return JsonResponse({"ok": True})

        if not message and not role_filter and not focus_hero and not roster_size:
            return JsonResponse(
                {"error": "질문을 입력해주세요."},
                status=400,
            )

        if len(message) > MAX_MESSAGE_LENGTH:
            return JsonResponse(
                {"error": f"질문이 너무 깁니다. {MAX_MESSAGE_LENGTH}자 이내로 입력해주세요."},
                status=400,
            )

        log_session_id = ensure_log_session_id(request)
        turn_id = str(uuid.uuid4())

        conversation_context = request.session.get("coach_context", {})

        # 캐시 응답도 검사를 거치도록 캐시/그래프로 갈라지기 전에 한 번 본다
        # (그래프 안의 검사도 그대로 남아 있다).
        if is_session_timed_out(conversation_context):
            logger.info(
                "[SESSION TIMEOUT] 마지막 메시지로부터 %.0f초 경과 — 컨텍스트 초기화 (새 게임으로 간주)",
                time.time() - conversation_context.get("last_message_ts", 0),
            )
            conversation_context = {}

        context_before = dict(conversation_context)

        # 웰컴 화면 버튼은 그래프 실행 없이 캐시 답변을 돌려준다.
        canned = try_canned_shortcut(message, role_filter, conversation_context, answer_style)
        if canned["context_updates"]:
            conversation_context.update(canned["context_updates"])

        graph_message = message
        if canned["resume_message"] is not None:
            graph_message = canned["resume_message"]

        is_canned = canned["result"] is not None
        if is_canned:
            result = canned["result"]
        else:
            result = run_chatbot_graph(
                message=graph_message,
                conversation_context=conversation_context,
                role_filter=role_filter,
                answer_style=answer_style,
                focus_hero_pick=focus_hero,
                roster_size=roster_size,
                main_heroes=main_heroes,
                records_summary=records_summary,
            )

        # 단계별 기록은 관리자 로그에만 남기고 사용자 응답에는 넣지 않는다.
        trace = result.pop("trace", None)

        context_patch = result.get("context_patch", {})
        conversation_context.update(context_patch)

        request.session["coach_context"] = conversation_context
        request.session.modified = True

        answer = result.get("answer", "")
        graph_error = result.get("error")

        current_hero = context_patch.get("current_hero") or conversation_context.get("current_hero")
        target_enemy = context_patch.get("target_enemy") or conversation_context.get("target_enemy")
        intent = result.get("intent")

        # 버튼 클릭 턴은 누른 버튼과 복원된 원래 질문을 함께 로그에 남긴다.
        if message:
            user_log_message = message
        elif focus_hero:
            original_question = result.get("message") or ""
            user_log_message = (
                f"[영웅 선택: {focus_hero}] {original_question}".strip()
                if original_question
                else f"[영웅 선택: {focus_hero}]"
            )
        elif roster_size and not role_filter:
            original_question = result.get("message") or ""
            user_log_message = (
                f"[인원수 선택: {roster_size}대{roster_size}] {original_question}".strip()
                if original_question
                else f"[인원수 선택: {roster_size}대{roster_size}]"
            )
        else:
            # 복합 역할 필터가 올 수 있어 라벨 변환 함수를 쓴다.
            role_label = role_filter_label(role_filter)
            original_question = result.get("message") or ""
            user_log_message = (
                f"[역할 선택: {role_label}] {original_question}".strip()
                if original_question
                else f"[역할 선택: {role_label}]"
            )

        if scoreboard_turn_id:
            user_log_message = f"[스탯창 첨부] {user_log_message}"
        # 관리자 로그에서 질문 출처와 답변 스타일을 바로 보이게 앞에 붙인다.
        raw_source = str(data.get("question_source") or "") if message else ""
        base_source = QUESTION_SOURCES.get(raw_source.removesuffix("_edited"))
        question_source = (f"{base_source} 수정" if raw_source.endswith("_edited") else base_source) if base_source else None
        style_used = result.get("answer_style") or answer_style
        tags = [t for t in (question_source, STYLE_LABELS.get(style_used)) if t]
        if tags:
            user_log_message = f"[{' · '.join(tags)}] {user_log_message}"

        save_chat_log(
            **request_devices(request),
            log_session_id=log_session_id,
            turn_id=turn_id,
            role="USER",
            message=user_log_message,
            intent=intent,
            current_hero=current_hero,
            target_enemy=target_enemy,
            metadata={
                "role_filter": role_filter,
                "roster_size": roster_size,
                "question_source": raw_source or None,
                "answer_style": style_used,
                "context_before": context_before,
                **({"scoreboard_turn_id": scoreboard_turn_id} if scoreboard_turn_id else {}),
            },
        )

        if graph_error:
            # 그래프 내부 오류는 예외가 아니라 state["error"]로 온다.
            save_chat_log(
                **request_devices(request),
                log_session_id=log_session_id,
                turn_id=turn_id,
                role="ERROR",
                message=str(graph_error),
                intent=intent,
                current_hero=current_hero,
                target_enemy=target_enemy,
                metadata={
                    "context_before": context_before,
                    "context_after": conversation_context,
                    "context_patch": context_patch,
                    "source": "graph_error",
                },
            )
        else:
            save_chat_log(
                **request_devices(request),
                log_session_id=log_session_id,
                turn_id=turn_id,
                role="AI",
                message=answer,
                intent=intent,
                current_hero=current_hero,
                target_enemy=target_enemy,
                metadata={
                    "context_before": context_before,
                    "context_after": conversation_context,
                    "context_patch": context_patch,
                    "recommendation_type": result.get("recommendation_type"),
                    "recommended_heroes": result.get("recommended_heroes", []),
                    "suggested_questions": result.get("suggested_questions", []),
                    "choice_buttons": result.get("choice_buttons", []),
                    "has_stats": result.get("has_stats", False),
                    "answer_style": result.get("answer_style"),
                    "matchup_card": result.get("matchup_card"),
                    "recommend_card": result.get("recommend_card"),
                    "elapsed_ms": round((time.monotonic() - started) * 1000),
                    **({"trace": trace} if trace else {}),
                    **({"source": "canned_response"} if is_canned else {}),
                    **({"scoreboard_turn_id": scoreboard_turn_id} if scoreboard_turn_id else {}),
                },
            )

        # 피드백을 어느 답변에 달지 알 수 있게 turn_id를 함께 내려준다.
        result["turn_id"] = turn_id

        return JsonResponse(result)

    except Exception as e:
        logger.exception("chat_api 오류: %s", e)

        save_error_log(request, e, source="chat_api")

        # 원본 예외 메시지는 노출하지 않고 ERROR 로그에만 남긴다.
        return JsonResponse(
            {"error": "요청을 처리하는 중 오류가 발생했습니다."},
            status=500,
        )


@require_http_methods(["GET"])
def chat_matchups(request):
    """영웅 가이드(상성표) 모달이 쓰는 읽기 전용 데이터.

    `?hero=`가 있으면 그 영웅의 상성표와 가이드를, 없으면 역할별 영웅 목록만 돌려준다.
    """
    hero = (request.GET.get("hero") or "").strip()

    if not hero:
        return JsonResponse({"roles": get_matchup_roster()})

    data = get_hero_matchup(hero)
    if not data:
        return JsonResponse({"error": "상성 정보를 찾을 수 없는 영웅입니다."}, status=404)

    # 중립은 우선 타겟 정렬에만 쓰고 화면에는 안 띄운다.
    return JsonResponse({
        "hero": {k: v for k, v in data.items() if k != "even"},
        "guide": get_hero_guide(data["hero"]),
    })


@require_http_methods(["GET"])
def chat_wait_hints(request):
    """답변 대기 중 카드의 자료. 화면을 열 때 한 번 받는다."""
    return JsonResponse(build_wait_hints())


@require_http_methods(["GET", "POST"])
def chat_death(request):
    """'죽었어요' 버튼.

    GET은 세션이 아는 내 영웅·상대 조합(버튼 창에 먼저 보여 줄 것), POST는 {hero, killer}의 두 줄 답.
    그래프를 타지 않고, 상성표에 그 짝이 없으면 found=False를 돌려 화면이 평소 채팅으로 묻게 한다.
    """
    context = request.session.get("coach_context", {})
    if is_session_timed_out(context):
        context = {}

    if request.method == "GET":
        return JsonResponse({
            "hero": context.get("current_hero"),
            "enemies": list(context.get("enemy_team") or [])[:6],
        })

    try:
        data = json.loads(request.body or b"{}")
    except json.JSONDecodeError:
        return JsonResponse({"error": "요청 형식이 올바르지 않습니다."}, status=400)
    hero = str(data.get("hero") or "").strip()[:30]
    killer = str(data.get("killer") or "").strip()[:30]
    if not hero or not killer:
        return JsonResponse({"error": "내 영웅과 상대 영웅을 골라 주세요."}, status=400)

    tip = get_death_tip(hero, killer)
    log_session_id = ensure_log_session_id(request)
    turn_id = str(uuid.uuid4())
    try:
        save_chat_log(
            **request_devices(request),
            log_session_id=log_session_id, turn_id=turn_id, role="USER",
            message=f"[죽었어요] {hero} → {killer}에게 처치", intent="death_tip",
            current_hero=hero, target_enemy=killer,
        )
        save_chat_log(
            **request_devices(request),
            log_session_id=log_session_id, turn_id=turn_id, role="AI",
            message=f"{tip['do']}\n{tip['why']}" if tip else "(상성표에 없는 짝 — 채팅으로 넘김)",
            intent="death_tip", current_hero=hero, target_enemy=killer,
            metadata={"death_tip": tip} if tip else {},
        )
    except Exception:
        logger.exception("죽었어요 로그 저장 실패")

    if not tip:
        return JsonResponse({"found": False, "turn_id": turn_id})
    return JsonResponse({"found": True, "turn_id": turn_id, **tip})


@require_http_methods(["POST"])
def chat_feedback(request):
    """turn_id로 해당 ChatLog(role="AI")를 찾아 불만족 사유를 저장한다."""
    try:
        data = json.loads(request.body or b"{}")

        turn_id = (data.get("turn_id") or "").strip()
        reason = (data.get("reason") or "").strip()

        if not turn_id or not reason:
            return JsonResponse(
                {"error": "피드백 내용을 입력해주세요."},
                status=400,
            )

        if len(reason) > MAX_FEEDBACK_REASON_LENGTH:
            return JsonResponse(
                {"error": f"피드백은 {MAX_FEEDBACK_REASON_LENGTH}자 이내로 입력해주세요."},
                status=400,
            )

        logs = list(ChatLog.objects.filter(turn_id=turn_id, role="AI"))
        for log in logs:
            log.is_unsatisfied = True
            log.feedback_reason = reason
            log.save(update_fields=["is_unsatisfied", "feedback_reason"])
        updated = len(logs)

        if not updated:
            return JsonResponse(
                {"error": "해당 답변을 찾을 수 없습니다."},
                status=404,
            )

        return JsonResponse({"ok": True})

    except Exception as e:
        logger.exception("chat_feedback 오류: %s", e)
        return JsonResponse({"error": "피드백 저장 중 오류가 발생했습니다."}, status=500)


@require_http_methods(["POST"])
def chat_scoreboard_ocr(request):
    """스탯창 스크린샷을 분석해 표+코치 피드백 마크다운(report)을 반환한다.

    진단 정보(admin_log)는 ChatLog.metadata에만 남기고 응답에는 넣지 않는다.
    """
    started = time.monotonic()
    try:
        image_file = request.FILES.get("image")

        if not image_file:
            return JsonResponse({"error": "이미지 파일이 없습니다."}, status=400)

        if image_file.size > MAX_IMAGE_BYTES:
            return JsonResponse({"error": "이미지 파일이 너무 큽니다."}, status=400)

        mime_type = image_file.content_type or "image/png"
        if mime_type not in ALLOWED_IMAGE_TYPES:
            return JsonResponse(
                {"error": "지원하지 않는 이미지 형식입니다."},
                status=400,
            )

        # 디버그 이미지 폴더 이름이 turn_id라 ChatLog도 같은 값을 쓴다.
        turn_id = str(uuid.uuid4())

        # 질문과 함께 올린 이미지는 표만 만들고, 답은 이어지는 채팅 요청이 한다.
        with_feedback = request.POST.get("with_feedback", "1") != "0"

        image_bytes = image_file.read()
        result = analyze_scoreboard_image(
            image_bytes, mime_type=mime_type, turn_id=turn_id, with_feedback=with_feedback,
        )
        admin_log = result.get("admin_log", {})

        save_chat_log(
            **request_devices(request),
            log_session_id=ensure_log_session_id(request),
            turn_id=turn_id,
            role="AI",
            message=result["report"],
            intent="scoreboard_analysis",
            current_hero=admin_log.get("self_hero"),
            metadata={
                "source": "chat_scoreboard_analysis",
                "admin_log": admin_log,
                **unknown_flags(admin_log),
                "elapsed_ms": round((time.monotonic() - started) * 1000),
            },
        )

        # 인식된 팀 조합을 세션에 남겨 후속 질문이 이어받게 한다.
        hero_rows = admin_log.get("hero_rows", [])
        enemy_team = [
            r["hero"] for r in sorted(hero_rows, key=lambda r: r["row_index"])
            if r.get("team") == "enemy" and r.get("hero") and r["hero"] != "unknown"
        ]
        ally_team = [
            r["hero"] for r in sorted(hero_rows, key=lambda r: r["row_index"])
            if r.get("team") == "ally" and r.get("hero") and r["hero"] != "unknown"
        ]
        # 실제 수치도 함께 남긴다(my_stats는 본인 영웅 추론의 최우선 근거다).
        my_team_stats = result.get("my_team_stats") or {}
        enemy_team_stats = result.get("enemy_team_stats") or {}
        my_stats = result.get("my_stats") or {}
        if enemy_team or ally_team or my_team_stats or enemy_team_stats or my_stats:
            conversation_context = request.session.get("coach_context", {})
            # 새 스탯창은 새 판이다. 앞 판(또는 채팅)에서 남은 값이 이번 스탯창 값과 섞이지 않게
            # 판 단위 값을 먼저 비운다 — 본인 행 영웅을 인식 못 했을 때 옛 current_hero가 남으면 안 된다.
            for key in SCOREBOARD_MATCH_KEYS:
                conversation_context.pop(key, None)
            if enemy_team:
                conversation_context["enemy_team"] = enemy_team
            if ally_team:
                conversation_context["ally_team"] = ally_team
            if my_team_stats:
                conversation_context["my_team_stats"] = my_team_stats
            if enemy_team_stats:
                conversation_context["enemy_stats"] = enemy_team_stats
            if my_stats:
                conversation_context["my_stats"] = my_stats
            # 세션 타임아웃 기준 시각도 갱신해야 방금 넣은 값이 살아남는다.
            conversation_context["last_message_ts"] = time.time()
            request.session["coach_context"] = conversation_context
            request.session.modified = True

        match = result.get("match")
        if match:
            key = record_match(match, turn_id)
            if key:
                match["stat_key"] = key
        return JsonResponse({"report": result["report"], "turn_id": turn_id, "match": match})

    except ScoreboardAnalysisError as e:
        logger.warning("chat_scoreboard_ocr 분석 실패: %s", e)
        return JsonResponse({"error": "이미지를 분석할 수 없습니다. 스탯창 화면 캡처인지 확인해주세요."}, status=400)

    except Exception as e:
        logger.exception("chat_scoreboard_ocr 오류: %s", e)

        # traceback은 ErrorChatLog에만 남긴다.
        save_error_log(request, e, source="chat_scoreboard_ocr")

        return JsonResponse({"error": "이미지 분석 중 오류가 발생했습니다."}, status=500)

MAX_OPINION_LENGTH = 1000
MAX_OPINIONS_PER_DAY = 10


@require_http_methods(["POST"])
def chat_opinion(request):
    """챗봇 화면의 "의견 보내기"로 보낸 글을 저장한다(답변 불만족과 별개)."""
    try:
        data = json.loads(request.body or b"{}")
    except ValueError:
        return JsonResponse({"error": "잘못된 요청입니다."}, status=400)
    message = str(data.get("message") or "").strip()
    if len(message) < 2:
        return JsonResponse({"error": "의견을 적어 주세요."}, status=400)
    if len(message) > MAX_OPINION_LENGTH:
        return JsonResponse({"error": f"의견은 {MAX_OPINION_LENGTH}자까지 보낼 수 있어요."}, status=400)
    # 세션당 하루 10개까지(도배 방지).
    today = time.strftime("%Y-%m-%d")
    sent = request.session.get("opinion_sent") or {}
    if sent.get("day") != today:
        sent = {"day": today, "n": 0}
    if sent["n"] >= MAX_OPINIONS_PER_DAY:
        return JsonResponse({"error": "오늘은 더 보낼 수 없어요. 내일 다시 보내 주세요."}, status=429)
    ChatOpinion.objects.create(
        message=message,
        user_agent=(request.META.get("HTTP_USER_AGENT") or "")[:200],
    )
    sent["n"] += 1
    request.session["opinion_sent"] = sent
    return JsonResponse({"ok": True})


@require_http_methods(["GET", "POST"])
def chat_patch_poll(request):
    """패치 노트 안의 투표: GET은 결과와 내 표, POST는 기기당 한 번 투표."""
    from django.db import IntegrityError, transaction

    from chat import patch_polls

    if request.method == "POST":
        try:
            data = json.loads(request.body or b"{}")
        except ValueError:
            return JsonResponse({"error": "잘못된 요청입니다."}, status=400)
    else:
        data = request.GET
    key = str(data.get("key") or "")[:40]
    device = str(data.get("device") or "")
    options = patch_polls.definitions().get(key)
    if not options:
        return JsonResponse({"error": "없는 투표예요."}, status=404)
    if not patch_polls.DEVICE_RE.match(device):
        return JsonResponse({"error": "기기를 확인할 수 없어요."}, status=400)
    if request.method == "POST":
        option = data.get("option")
        if isinstance(option, bool) or not isinstance(option, int) or not 0 <= option < len(options):
            return JsonResponse({"error": "선택지를 확인해 주세요."}, status=400)
        try:
            with transaction.atomic():
                PatchPollVote.objects.get_or_create(poll_key=key, device_id=device, defaults={"option": option})
        except IntegrityError:
            pass
    return JsonResponse(patch_polls.summary(key, options, device))


@require_http_methods(["POST"])
def chat_batch_create(request):
    """스탯창 이미지 여러 장을 한 번에 받아 두고(승패는 모두 같은 값) 서버가 한 장씩 분석한다."""
    result = request.POST.get("result", "")
    if result not in ("win", "loss", "draw"):
        return JsonResponse({"error": "이긴 판인지 진 판인지 먼저 골라 주세요."}, status=400)
    uploads = request.FILES.getlist("images")
    if not uploads:
        return JsonResponse({"error": "이미지 파일이 없습니다."}, status=400)
    if len(uploads) > batch_service.max_images():
        return JsonResponse({"error": f"한 번에 {batch_service.max_images()}장까지 올릴 수 있어요."}, status=400)
    files = []
    for f in uploads:
        mime = f.content_type or "image/png"
        if f.size > MAX_IMAGE_BYTES or mime not in ALLOWED_IMAGE_TYPES:
            return JsonResponse({"error": "이미지 형식이나 크기를 확인해 주세요. (png·jpg·webp, 8MB 이하)"}, status=400)
        files.append((f.read(), mime))
    if batch_service.pending_total() + len(files) > batch_service.MAX_PENDING_TOTAL:
        return JsonResponse({"error": "지금 분석 대기가 많아요. 잠시 뒤에 다시 올려 주세요."}, status=429)
    job = batch_service.create_job(result, files, request_devices(request))
    return JsonResponse({"job_id": str(job.id), "total": len(files)})


@require_http_methods(["GET"])
def chat_batch_status(request, job_id):
    """일괄 올리기 진행 상황과 끝난 판의 요약."""
    job = BatchJob.objects.filter(pk=job_id).first()
    if job is None:
        return JsonResponse({"error": "작업을 찾을 수 없어요."}, status=404)
    if job.images.filter(status__in=["pending", "processing"]).exists():
        batch_service.ensure_worker()
    return JsonResponse(batch_service.job_status(job))


@require_http_methods(["POST"])
def chat_match_result(request):
    """사용자가 고른 승패를 그 판 통계에 남긴다."""
    try:
        data = json.loads(request.body or "{}")
    except ValueError:
        return JsonResponse({"error": "잘못된 요청입니다."}, status=400)
    return JsonResponse({"ok": set_result(str(data.get("stat_key") or ""), data.get("result"))})


# ── PC·폰 기록 동기화 ──
MAX_SYNC_BODY_BYTES = 1_000_000


def _sync_request(request):
    """동기화 요청 본문과 기기 ID. 기기 ID가 없거나 본문이 너무 크면 (None, None)."""
    if len(request.body or b"") > MAX_SYNC_BODY_BYTES:
        return None, None
    try:
        data = json.loads(request.body or b"{}")
    except ValueError:
        return None, None
    device = str(data.get("device") or "").strip()[:64]
    if len(device) < 16:
        return None, None
    return data, device


@require_http_methods(["POST"])
def chat_sync(request):
    """이 기기의 기록을 연결 묶음에 합치고 묶음 전체 값을 돌려준다."""
    data, device = _sync_request(request)
    if data is None:
        return JsonResponse({"error": "잘못된 요청입니다."}, status=400)
    return JsonResponse(sync_service.sync(device, data))


@require_http_methods(["POST"])
def chat_sync_code(request):
    """다른 기기를 붙일 6자리 코드(10분)를 만든다."""
    data, device = _sync_request(request)
    if data is None:
        return JsonResponse({"error": "잘못된 요청입니다."}, status=400)
    code = sync_service.make_code(device, request.META.get("HTTP_USER_AGENT", ""))
    return JsonResponse({"code": code, "minutes": sync_service.CODE_MINUTES})


@require_http_methods(["POST"])
def chat_sync_link(request):
    """6자리 코드로 이 기기를 그 묶음에 붙인다."""
    data, device = _sync_request(request)
    if data is None:
        return JsonResponse({"error": "잘못된 요청입니다."}, status=400)
    result = sync_service.link(device, str(data.get("code") or ""), request.META.get("HTTP_USER_AGENT", ""))
    return JsonResponse(result, status=200 if result.get("ok") else 400)


@require_http_methods(["POST"])
def chat_sync_unlink(request):
    """이 기기의 연결을 끊는다(wipe면 서버의 묶음 기록까지 지운다)."""
    data, device = _sync_request(request)
    if data is None:
        return JsonResponse({"error": "잘못된 요청입니다."}, status=400)
    sync_service.unlink(device, wipe=bool(data.get("wipe")))
    return JsonResponse({"ok": True})
