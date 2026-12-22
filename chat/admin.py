import json
import logging
import os
import re
from collections import OrderedDict
from datetime import datetime, timedelta
from urllib.parse import urlencode

from django import forms
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.db.models import Count, Max, Min, Q, Value
from django.db.models.functions import Coalesce, NullIf, TruncDate
from django.http import FileResponse, Http404, HttpResponseRedirect, StreamingHttpResponse
from django.template.response import TemplateResponse
from django.urls import path, reverse
from django.utils import timezone
from django.utils.html import escape, format_html, format_html_join
from django.utils.safestring import mark_safe

from chat import site_push
from chat.domain.heroes import role_filter_label
from chat.graph.pipeline import ROLE_LABELS
from chat.vision.debug_images import (
    SCOREBOARD_DEBUG_TURN_ID_RE,
    delete_scoreboard_debug_dirs as _delete_scoreboard_debug_dirs,
    original_image_file,
    scoreboard_debug_root,
)
from chat.admin_pending import MarkSeenMixin, mark_seen, register_pending, register_pending_since, seen_since
from chat import admin_online  # noqa: F401  현재 접속자 화면 등록
from chat.models import PatchNote, ChatLog, ChatOpinion, ErrorChatLog, MatchStat, Notice, SitePush, SitePushDevice, SiteSetting, UnknownScoreboardLog, UnsatisfiedChatLog
from chat.site_settings import clear_cache as clear_site_settings_cache

logger = logging.getLogger(__name__)

# 관리자 홈: "최근 활동" 대신 챗봇 대시보드.
admin.site.index_template = "admin/chat/site_index.html"
admin.site.site_header = "오버워치 코치 관리"
admin.site.site_title = "오버워치 코치 관리"
admin.site.index_title = "대시보드"
# 위쪽 메뉴(base_site.html)가 있어 왼쪽 앱 목록은 끈다(목록 칸이 좁아졌다).
admin.site.enable_nav_sidebar = False

# 디버그 이미지 파일명 화이트리스트(경로 조작 방지).
# _save_debug_images의 파일명 규칙과 일치해야 한다.
SCOREBOARD_DEBUG_FILENAME_RE = re.compile(
    r"(?:ally|enemy)_row_\d+_(?:row|hero)_crop\.png|original\.png|coarse_crop\.png"
)
ROLE_BADGE_STYLES = {
    "USER": ("#e0e7ff", "#3730a3", "사용자"),
    "AI": ("#dcfce7", "#166534", "AI 응답"),
    "ERROR": ("#fee2e2", "#991b1b", "❌ 오류"),
}


def _is_table_line(line):
    stripped = line.strip()
    return stripped.startswith("|") and stripped.endswith("|")


def _render_markdown_table(lines):
    """마크다운 표 줄들을 HTML 표로 바꾼다(두 번째 줄은 구분선)."""
    def cells(line):
        return [c.strip() for c in line.strip().strip("|").split("|")]

    td = "padding:4px 10px; border:1px solid #e5e7eb; white-space:nowrap;"
    header = format_html_join("", '<th style="{} background:#f3f4f6; text-align:left;">{}</th>',
                              ((td, c) for c in cells(lines[0])))
    body_lines = [l for l in lines[1:] if not set(l.replace("|", "").strip()) <= set("-: ")]
    body = format_html_join(
        "", "<tr>{}</tr>",
        ((format_html_join("", '<td style="{}">{}</td>', ((td, c) for c in cells(l))),) for l in body_lines),
    )
    return format_html(
        '<div style="overflow-x:auto; white-space:normal;"><table style="border-collapse:collapse; '
        'font-size:13px; margin:4px 0 8px;"><thead><tr>{}</tr></thead><tbody>{}</tbody></table></div>',
        header, body,
    )


# 관리자 "대화 문맥" 표에 보여줄 세션 문맥 키와 이름(순서대로 표시).
CONTEXT_SUMMARY_FIELDS = (
    ("current_hero", "내 영웅"),
    ("current_hero_role", "내 역할"),
    ("focus_heroes", "주제 영웅"),
    ("ally_team", "아군 조합"),
    ("enemy_team", "상대 조합"),
    ("target_enemy", "대상 상대"),
    ("high_threat_enemy", "위협 상대"),
    ("compared_heroes", "비교 영웅"),
    ("map_name", "맵"),
    ("side", "공수"),
    ("role_filter", "역할 필터"),
    ("roster_size", "인원수(직접 밝힘)"),
    ("my_stats", "내 스탯"),
    ("my_team_stats", "우리팀 스탯"),
    ("enemy_stats", "상대 스탯"),
    ("last_intent", "직전 intent"),
    ("last_effective_message", "직전에 답한 질문"),
    ("pending_question", "되묻기 대기 질문"),
    ("pending_question_intent", "대기 질문 intent"),
    ("no_enemy_turn_count", "상대 미언급 턴 수"),
    ("answer_style", "답변 스타일"),
    ("ally_team_ts", "아군 조합 들은 시각"),
    ("current_hero_ts", "내 영웅 밝힌 시각"),
    ("last_message_ts", "마지막 메시지 시각"),
)

# 같은 표 아래에 붙는 이번 응답 정보.
RESPONSE_SUMMARY_FIELDS = (
    ("role_filter", "적용 역할 필터"),
    ("roster_size", "적용 인원수"),
    ("has_stats", "스탯 근거 사용"),
    ("recommendation_type", "추천 종류"),
    ("recommended_heroes", "추천 영웅"),
    ("choice_buttons", "붙은 버튼"),
    ("source", "응답 경로"),
)


def _is_blank(value):
    return value is None or value == "" or value == [] or value == {}


def _format_context_value(key, value):
    """문맥 값 하나를 사람이 읽기 쉬운 문자열로 바꾼다."""
    if _is_blank(value):
        return "-"
    if key.endswith("_ts") and isinstance(value, (int, float)):
        return datetime.fromtimestamp(value).strftime("%m-%d %H:%M:%S")
    if key == "role_filter":
        return role_filter_label(value)
    if key == "answer_style":
        return {"simple": "간단히", "detailed": "자세히", "command": "명령조"}.get(value, value)
    if key == "choice_buttons" and isinstance(value, list):
        return ", ".join(str(b.get("label", b)) if isinstance(b, dict) else str(b) for b in value)
    if isinstance(value, bool):
        return "예" if value else "아니오"
    if isinstance(value, dict):
        # 스탯 dict는 영웅 이름만 보여준다(수치는 JSON에서).
        return ", ".join(str(k) for k in value.keys())
    if isinstance(value, list):
        return ", ".join(str(v) for v in value)
    return str(value)


def render_message_with_tables(text):
    """메시지 속 마크다운 표만 HTML 표로 바꾸고 나머지 줄은 글자 그대로 둔다."""
    parts = []
    lines = text.split("\n")
    i = 0
    while i < len(lines):
        if _is_table_line(lines[i]) and i + 1 < len(lines) and _is_table_line(lines[i + 1]):
            start = i
            while i < len(lines) and _is_table_line(lines[i]):
                i += 1
            parts.append(_render_markdown_table(lines[start:i]))
        else:
            parts.append(format_html("{}\n", lines[i]))
            i += 1
    return format_html_join("", "{}", ((part,) for part in parts))


class ChatLogDisplayMixin:
    """ChatLog와 그 프록시 모델 admin이 공통으로 쓰는 표시용 메서드 모음."""

    def has_add_permission(self, request):
        # 로그는 응답 파이프라인에서만 생성된다.
        return False

    @property
    def media(self):
        # 컬럼 헤더 드롭다운 필터(사이드바 필터를 재사용하는 프론트 레이어).
        return super().media + forms.Media(
            css={"all": ("chat/admin/column_filter.css",)},
            js=("chat/admin/column_filter.js",),
        )

    def has_change_permission(self, request, obj=None):
        # 로그는 읽기 전용이다(목록/상세 조회는 별도 권한이라 가능).
        return False

    def log_deletions(self, request, queryset):
        # 로그 삭제는 정리 작업이라 관리자 홈 "최근 활동"에 남기지 않는다.
        return []

    def history_view(self, request, object_id, extra_context=None):
        """기본 "히스토리" 버튼을 세션 대화 전체보기로 리다이렉트한다."""
        obj = self.get_object(request, object_id)
        if obj is not None and obj.log_session_id:
            url = reverse("admin:chat_chatlog_session_transcript", args=[obj.log_session_id])
            return HttpResponseRedirect(url)
        return super().history_view(request, object_id, extra_context)

    def _warn_if_debug_dir_cleanup_failed(self, request, failed_turn_ids):
        """디버그 폴더 삭제가 실패했으면(주로 파일 권한 문제) 관리자에게 알린다."""
        if not failed_turn_ids:
            return
        self.message_user(
            request,
            f"로그는 삭제됐지만 디스크의 스탯창 디버그 폴더 {len(failed_turn_ids)}개는 "
            f"권한 문제로 삭제하지 못했습니다(turn_id: {', '.join(failed_turn_ids)}). "
            "서버에서 logs/scoreboard_debug 폴더의 소유권/권한을 확인해주세요.",
            level="warning",
        )

    def delete_model(self, request, obj):
        """개별 로그 삭제 시 그 turn_id의 디버그 이미지 폴더도 함께 지운다."""
        turn_id = obj.turn_id
        super().delete_model(request, obj)
        failed = _delete_scoreboard_debug_dirs([turn_id])
        self._warn_if_debug_dir_cleanup_failed(request, failed)

    def delete_queryset(self, request, queryset):
        """일괄 삭제 시 지워지는 로그들의 디버그 이미지 폴더도 함께 지운다."""
        turn_ids = list(queryset.values_list("turn_id", flat=True).distinct())
        super().delete_queryset(request, queryset)
        failed = _delete_scoreboard_debug_dirs(turn_ids)
        self._warn_if_debug_dir_cleanup_failed(request, failed)

    @admin.action(description="선택한 로그가 속한 세션 전체 삭제(같은 log_session_id의 모든 USER/AI/ERROR 로그)")
    def delete_entire_session(self, request, queryset):
        """선택한 로그가 속한 세션 전체를 role 구분 없이 통째로 지운다."""
        session_ids = list(queryset.values_list("log_session_id", flat=True).distinct())
        if not session_ids:
            self.message_user(request, "선택한 로그에 세션 정보가 없습니다.", level="warning")
            return
        session_logs = ChatLog.objects.filter(log_session_id__in=session_ids)
        turn_ids = list(session_logs.values_list("turn_id", flat=True).distinct())
        deleted_count, _ = session_logs.delete()
        failed = _delete_scoreboard_debug_dirs(turn_ids)
        self.message_user(
            request,
            f"세션 {len(session_ids)}개, 로그 {deleted_count}건을 삭제했습니다.",
        )
        self._warn_if_debug_dir_cleanup_failed(request, failed)

    @admin.display(description="시각", ordering="created_at")
    def created_display(self, obj):
        return obj.created_at.strftime("%m/%d %H:%M") if obj.created_at else "-"

    @admin.display(description="구분", ordering="role")
    def role_badge(self, obj):
        bg, fg, label = ROLE_BADGE_STYLES.get(
            obj.role,
            ("#f3f4f6", "#374151", obj.role),
        )
        return format_html(
            '<span style="background:{}; color:{}; padding:3px 9px; '
            'border-radius:999px; font-size:12px; font-weight:700; '
            'white-space:nowrap; display:inline-block;">{}</span>',
            bg, fg, label,
        )

    @admin.display(description="세션", ordering="log_session_id")
    def log_session_link(self, obj):
        """같은 세션의 모든 로그를 대화하듯 순서대로 보여주는 전용 화면으로 연결한다."""
        if not obj.log_session_id:
            return "-"
        url = reverse("admin:chat_chatlog_session_transcript", args=[obj.log_session_id])
        return format_html('<a href="{}" style="font-weight:600;">{}</a>', url, obj.log_session_id[:8])

    @admin.display(description="사용자", ordering="device_id")
    def device_link(self, obj):
        """이 로그를 남긴 기기의 전체 기록(날짜별·방문별) 화면으로 연결한다."""
        if not obj.device_id:
            return format_html('<span style="color:#9ca3af;">기기 정보 없음</span>')
        url = reverse("admin:chat_chatlog_user_detail", args=[obj.device_id])
        return format_html('<a href="{}" style="font-weight:600;">{}</a>', url, obj.device_id[:8])

    @admin.display(description="이 턴의 대화")
    def turn_chat(self, obj):
        """이 질문과 답변만 따로 보여 주고, 같은 방문 전체·이 사람 전체 기록으로 가는 링크를 붙인다."""
        logs = list(ChatLog.objects.filter(turn_id=obj.turn_id).exclude(role="ERROR").order_by("created_at", "id")[:6])
        box = '<div style="margin:0 0 8px;"><div style="margin-bottom:3px;">{}</div><div style="max-height:260px;overflow:auto;">{}</div></div>'
        rows = format_html_join("", box, ((self.role_badge(l), self.message_box(l)) for l in logs)) if logs else mark_safe("-")
        links = []
        if obj.log_session_id:
            url = reverse("admin:chat_chatlog_session_transcript", args=[obj.log_session_id])
            links.append(format_html('<a href="{}?turn={}#t-{}">이 방문의 대화 전체 보기</a>', url, obj.turn_id, obj.turn_id))
        if obj.device_id:
            links.append(format_html('<a href="{}">이 사람의 전체 기록(날짜별)</a>', reverse("admin:chat_chatlog_user_detail", args=[obj.device_id])))
        tail = format_html_join(" · ", "{}", ((l,) for l in links)) if links else ""
        return format_html("{}<div>{}</div>", rows, tail)

    @admin.display(description="턴", ordering="turn_id")
    def turn_link(self, obj):
        if not obj.turn_id:
            return "-"
        url = (
            reverse("admin:chat_chatlog_changelist")
            + "?" + urlencode({"turn_id": obj.turn_id})
        )
        return format_html('<a href="{}" style="font-weight:600;">{}</a>', url, obj.turn_id[:8])

    @admin.display(description="메시지 미리보기")
    def message_preview(self, obj):
        # 행 높이가 늘어나지 않게 CSS로 한 줄 말줄임을 강제한다.
        text = (obj.message or "").replace("\n", " ").strip()
        truncated = text[:80] + ("…" if len(text) > 80 else "")
        color = "color:#b91c1c; font-weight:600;" if obj.role == "ERROR" else ""
        return format_html(
            '<span style="display:block; max-width:280px; white-space:nowrap; '
            'overflow:hidden; text-overflow:ellipsis; {}">{}</span>',
            color, truncated,
        )

    @admin.display(description="메시지")
    def message_box(self, obj):
        if not obj.message:
            return "-"
        bg = "#fff7ed" if obj.role == "ERROR" else "#f9fafb"
        border = "#fdba74" if obj.role == "ERROR" else "#e5e7eb"
        return format_html(
            '<div style="white-space:pre-wrap; word-break:break-word; '
            'background:{}; border:1px solid {}; padding:14px; '
            'border-radius:8px; line-height:1.6; font-size:14px;">{}</div>',
            bg, border, render_message_with_tables(obj.message),
        )

    @admin.display(description="메타데이터")
    def metadata_pretty(self, obj):
        if not obj.metadata:
            return "-"
        pretty = json.dumps(obj.metadata, ensure_ascii=False, indent=2)
        return format_html(
            '<pre style="white-space:pre-wrap; word-break:break-word; '
            'background:#0b1021; color:#d1d5db; padding:14px; '
            'border-radius:8px; max-height:600px; overflow:auto; '
            'font-size:12px; line-height:1.5;">{}</pre>',
            pretty,
        )

    @admin.display(description="단계별 기록")
    def trace_display(self, obj):
        """문맥·검색·답변 단계가 받고 낸 값과 자동 의심 검사 결과(챗봇 응답 로그에만 있다)."""
        trace = (obj.metadata or {}).get("trace")
        if not isinstance(trace, dict):
            source = (obj.metadata or {}).get("source")
            return "캐시 응답이라 단계 기록이 없어요." if source == "canned_response" else "단계 기록이 없어요(이 기능을 넣기 전 로그)."

        td = "padding:4px 10px; border:1px solid #e5e7eb; vertical-align:top; font-size:13px;"
        th = td + " background:#f3f4f6; text-align:left; white-space:nowrap;"

        def fmt(value):
            if isinstance(value, (list, tuple)):
                return ", ".join(str(v) for v in value) or "-"
            return "-" if value in (None, "", False) else str(value)

        def box(title, inner):
            return format_html(
                '<div style="margin:0 0 10px; padding:10px 12px; border:1px solid #d1d5db; border-radius:8px;">'
                '<div style="font-weight:700; margin-bottom:6px;">{}</div>{}</div>', title, inner,
            )

        def stage_checks(stage):
            rows = [c for c in trace.get("checks", []) if c.get("stage") == stage]
            return format_html_join(
                "", '<div style="margin-top:6px; color:{};">{} {}</div>',
                (("#b45309" if c.get("level") == "warn" else "#6b7280", "⚠" if c.get("level") == "warn" else "ℹ", c.get("text", ""))
                 for c in rows),
            )

        context = trace.get("context") or {}
        llm, final = context.get("llm") or {}, context.get("final") or {}
        changed = set(context.get("changed") or [])
        labels = (("intent", "질문 의도"), ("current_hero", "내 영웅"), ("target_enemy", "상대 영웅"),
                  ("enemy_team", "상대 조합"), ("ally_team", "아군 조합"))
        rows = format_html_join(
            "", '<tr><th style="{}">{}</th><td style="{}">{}</td><td style="{}">{}</td></tr>',
            ((th, label, td, fmt(llm.get(key)), td + (" background:#fef9c3;" if key in changed else ""), fmt(final.get(key)))
             for key, label in labels),
        )
        flags = fmt(context.get("flags"))
        context_html = box("① 문맥", format_html(
            '<table style="border-collapse:collapse;"><thead><tr><th style="{}">항목</th><th style="{}">LLM 원본</th>'
            '<th style="{}">규칙을 거친 최종</th></tr></thead><tbody>{}</tbody></table>'
            '<div style="margin-top:6px; color:#6b7280; font-size:12px;">켜진 판단: {}</div>{}',
            th, th, th, rows, flags, stage_checks("context"),
        ))

        retrieval = trace.get("retrieval") or {}
        used = set(retrieval.get("used_doc_ids") or [])
        doc_rows = format_html_join(
            "", '<tr><td style="{}">{}</td><td style="{}">{}</td><td style="{}">{}</td><td style="{}">{}</td></tr>',
            ((td, ("✓ " if d.get("id") in used else "") + str(d.get("id")), td, d.get("path") or "-",
              td, ("직접 꺼냄 · " if d.get("direct") else "") + str(d.get("query") or ""), td, d.get("len"))
             for d in retrieval.get("docs") or []),
        )
        retrieval_html = box(f"② 검색 (조각 {len(retrieval.get('docs') or [])}개)", format_html(
            '<div style="font-size:13px;">검색어: {}</div>'
            '<details style="margin-top:6px;"><summary>가져온 조각 보기 (✓ = 답변에 사용)</summary>'
            '<table style="border-collapse:collapse; margin-top:6px;"><thead><tr><th style="{}">번호</th>'
            '<th style="{}">제목 경로</th><th style="{}">어떤 검색어</th><th style="{}">길이</th></tr></thead>'
            '<tbody>{}</tbody></table></details>{}',
            fmt(retrieval.get("queries")), th, th, th, th, doc_rows, stage_checks("retrieval"),
        ))

        answer = trace.get("answer") or {}
        raw = answer.get("raw")
        raw_html = format_html(
            '<details style="margin-top:6px;"><summary>후처리 전 답변 보기</summary>'
            '<pre style="white-space:pre-wrap; margin:6px 0 0;">{}</pre></details>', raw,
        ) if raw else ""
        answer_html = box("③ 답변", format_html(
            '<div style="font-size:13px;">후처리 전 {}자 → 최종 {}자</div>{}{}',
            answer.get("raw_len", 0), answer.get("final_len", 0), raw_html, stage_checks("answer"),
        ))
        return format_html("{}{}{}", context_html, retrieval_html, answer_html)

    @admin.display(description="대화 문맥")
    def context_summary_display(self, obj):
        """세션 문맥(턴 전/후)과 응답 정보를 항목별 표로 보여준다."""
        metadata = obj.metadata or {}
        before = metadata.get("context_before")
        after = metadata.get("context_after")
        if not isinstance(before, dict) and not isinstance(after, dict):
            return "-"
        before = before if isinstance(before, dict) else {}
        has_after = isinstance(after, dict)
        after = after if has_after else {}

        td = "padding:5px 10px; border:1px solid #e5e7eb; vertical-align:top;"
        th = td + " background:#f3f4f6; text-align:left; white-space:nowrap;"
        changed_td = td + " background:#fef9c3;"

        rows = []
        for key, label in CONTEXT_SUMMARY_FIELDS:
            old, new = before.get(key), after.get(key)
            if _is_blank(old) and (not has_after or _is_blank(new)):
                continue
            cells = [format_html('<th style="{}">{}</th>', th, label),
                     format_html('<td style="{}">{}</td>', td, _format_context_value(key, old))]
            if has_after:
                style = changed_td if old != new else td
                cells.append(format_html('<td style="{}">{}</td>', style, _format_context_value(key, new)))
            rows.append(format_html_join("", "{}", ((c,) for c in cells)))

        header = format_html('<th style="{}">항목</th><th style="{}">턴 시작 전</th>', th, th)
        if has_after:
            header = format_html('{}<th style="{}">이번 턴 후</th>', header, th)
        if rows:
            body = format_html_join("", "<tr>{}</tr>", ((r,) for r in rows))
            context_table = format_html(
                '<table style="border-collapse:collapse; font-size:13px;"><thead><tr>{}</tr></thead>'
                '<tbody>{}</tbody></table>', header, body,
            )
        else:
            context_table = format_html('<div style="color:#6b7280;">{}</div>', "세션에 남은 문맥이 없습니다(새 대화).")

        response_rows = []
        for key, label in RESPONSE_SUMMARY_FIELDS:
            value = metadata.get(key)
            if _is_blank(value):
                continue
            response_rows.append((label, _format_context_value(key, value)))
        response_html = ""
        if response_rows:
            response_html = format_html(
                '<table style="border-collapse:collapse; font-size:13px; margin-top:10px;"><tbody>{}</tbody></table>',
                format_html_join("", '<tr><th style="' + th + '">{}</th><td style="' + td + '">{}</td></tr>', response_rows),
            )

        note = "노란 칸은 이번 턴에 바뀐 값입니다." if has_after else "사용자 로그에는 턴 시작 전 문맥만 남습니다(이후 값은 AI 응답 로그에서)."
        return format_html(
            '<div style="overflow-x:auto;">{}{}<div style="color:#6b7280; font-size:12px; margin-top:6px;">{}</div></div>',
            context_table, response_html, note,
        )

    @admin.display(description="상대 조합")
    def enemy_team_display(self, obj):
        """카운터 대상 1명(target_enemy)과 상대 조합 전체를 함께 보여준다."""
        metadata = obj.metadata or {}
        enemy_team = (
            metadata.get("context_patch", {}).get("enemy_team")
            or metadata.get("context_after", {}).get("enemy_team")
            or metadata.get("context_before", {}).get("enemy_team")
        )
        if not enemy_team:
            return "-"
        return ", ".join(enemy_team)

    @admin.display(description="상성 카드")
    def matchup_card_display(self, obj):
        """상성 카드(metadata.matchup_card)를 풀어서 보여준다."""
        metadata = obj.metadata or {}
        card = metadata.get("matchup_card")
        if not card:
            return "-"

        def render_list(heroes):
            if not heroes:
                return "-"
            items = format_html_join(
                "", "<li><strong>{}</strong> — {}</li>",
                ((h.get("hero", ""), h.get("note", "")) for h in heroes),
            )
            return format_html('<ul style="margin:4px 0 0 18px; padding:0;">{}</ul>', items)

        return format_html(
            '<div style="background:#f9fafb; border:1px solid #e5e7eb; padding:14px; '
            'border-radius:8px; font-size:14px; line-height:1.6;">'
            '<div style="margin-bottom:8px;"><strong>분석 대상:</strong> {} ({})</div>'
            '<div style="margin-bottom:8px;"><strong>상대하기 어려운 영웅</strong>{}</div>'
            '<div><strong>상대하기 쉬운 영웅</strong>{}</div>'
            '</div>',
            card.get("subject", ""),
            ROLE_LABELS.get(card.get("subject_role"), card.get("subject_role") or "-"),
            render_list(card.get("hard_heroes")),
            render_list(card.get("easy_heroes")),
        )

    @admin.display(description="추천 영웅 카드")
    def recommend_card_display(self, obj):
        """추천 영웅 카드(metadata.recommend_card)를 풀어서 보여준다."""
        metadata = obj.metadata or {}
        card = metadata.get("recommend_card")
        if not card:
            return "-"

        mode_label = {"swap": "교체 추천", "composition": "조합 추천"}.get(
            card.get("mode"), card.get("mode") or "-"
        )
        heroes = card.get("heroes")
        if not heroes:
            heroes_html = "-"
        else:
            items = format_html_join(
                "", "<li><strong>{}</strong> — {}</li>",
                ((h.get("hero", ""), h.get("note", "")) for h in heroes),
            )
            heroes_html = format_html('<ul style="margin:4px 0 0 18px; padding:0;">{}</ul>', items)

        return format_html(
            '<div style="background:#f9fafb; border:1px solid #e5e7eb; padding:14px; '
            'border-radius:8px; font-size:14px; line-height:1.6;">'
            '<div style="margin-bottom:8px;"><strong>카드 종류:</strong> {}</div>'
            '<div><strong>추천 영웅</strong>{}</div>'
            '</div>',
            mode_label,
            heroes_html,
        )

    @admin.display(description="예측 질문")
    def suggested_questions_display(self, obj):
        """답변에 딸린 예측 질문을 목록으로 보여준다."""
        metadata = obj.metadata or {}
        questions = metadata.get("suggested_questions")
        if not questions:
            return "-"
        items = format_html_join("", "<li>{}</li>", ((q,) for q in questions))
        return format_html('<ul style="margin:0 0 0 18px; padding:0;">{}</ul>', items)

    def _scoreboard_debug_image_url(self, turn_id, rel_path):
        """디버그 이미지 상대 경로를 관리자 전용 서빙 URL로 바꾼다."""
        if not rel_path or not turn_id:
            return None
        filename = rel_path.rsplit("/", 1)[-1]
        return reverse("admin:chat_chatlog_scoreboard_debug_image", args=[turn_id, filename])

    def _render_debug_thumb(self, turn_id, rel_path, alt):
        """crop 경로 하나를 클릭하면 원본 크기로 열리는 56x56 썸네일 <img>로 렌더링한다."""
        img_url = self._scoreboard_debug_image_url(turn_id, rel_path)
        if not img_url:
            return "(저장 안 됨)"
        return format_html(
            '<a href="{0}" target="_blank"><img src="{0}" alt="{1}" '
            'style="width:56px; height:56px; object-fit:cover; border:1px solid #374151; '
            'border-radius:4px;"></a>',
            img_url, alt,
        )

    @staticmethod
    def _format_box(box):
        if not box:
            return "-"
        return f"({box['x0']},{box['y0']})-({box['x1']},{box['y1']})"

    # readonly 필드 배경 때문에 상속 색상이 안 먹어 셀마다 직접 지정한다.
    SCOREBOARD_TD_STYLE = "padding:6px 8px; border-bottom:1px solid #374151; background:#111827; color:#e5e7eb; vertical-align:top;"
    SCOREBOARD_TH_STYLE = "padding:6px 8px; text-align:left; background:#1f2937; color:#f9fafb; font-weight:700; white-space:nowrap;"

    def _sb_td(self, content):
        return format_html('<td style="{}">{}</td>', self.SCOREBOARD_TD_STYLE, content)

    def _sb_th(self, text):
        return format_html('<th style="{}">{}</th>', self.SCOREBOARD_TH_STYLE, text)

    @admin.display(description="스탯창 분석 진단 정보 (관리자 전용)")
    def scoreboard_admin_log_display(self, obj, follow_link=True):
        """스탯창 분석 진단 정보(metadata.admin_log)를 관리자 전용으로 렌더링한다."""
        metadata = obj.metadata or {}
        log = metadata.get("admin_log")
        turn_id = obj.turn_id
        linked_note = None
        if not log and follow_link and metadata.get("scoreboard_turn_id"):
            # 질문과 함께 첨부한 스탯창은 분석 로그가 따로 저장된다 — 그쪽 진단 정보를 보여준다.
            linked = (
                ChatLog.objects.filter(
                    turn_id=metadata["scoreboard_turn_id"], intent="scoreboard_analysis",
                ).only("turn_id", "metadata", "message").first()
            )
            if linked:
                log = (linked.metadata or {}).get("admin_log")
                turn_id = linked.turn_id
                linked_note = format_html(
                    '<p style="margin:0 0 8px;color:#666;">이 질문과 함께 첨부한 스탯창의 분석 결과 '
                    '(분석 로그 <a href="{}">{}</a>)</p>'
                    '<div style="white-space:pre-wrap; background:#f9fafb; border:1px solid #e5e7eb; '
                    'padding:10px 14px; border-radius:8px; margin-bottom:10px; font-size:14px;">{}</div>',
                    reverse("admin:chat_chatlog_change", args=[linked.pk]) if linked.pk else "#",
                    turn_id,
                    render_message_with_tables(linked.message or ""),
                )
        if not log:
            return "-"

        def render_missing(rows):
            if not rows:
                return "없음"
            items = format_html_join(
                "", "<li>{} {}행({}): {}</li>",
                (
                    (
                        "우리팀" if r["team"] == "ally" else "상대팀", r["row_index"],
                        ROLE_LABELS.get(r["role"], r["role"]), ", ".join(r["fields"]),
                    )
                    for r in rows
                ),
            )
            return format_html('<ul style="margin:4px 0 0 18px; padding:0;">{}</ul>', items)

        def render_team_layout(team_key, team_label):
            # 후보 목록은 데이터에만 남기고 화면에는 표시하지 않는다.
            data = (log.get("team_layout") or {}).get(team_key) or {}
            pair_details = data.get("pair_details") or {}
            return format_html(
                '<div style="margin-bottom:10px;"><strong>{}</strong> — team_box: {} · '
                'header_height: {}px · player_area_box: {}<br>'
                '<span style="color:#9ca3af; font-size:11px;">'
                'selected_by: {} · selected_candidate: {} (점수 {}) · '
                'pair_score: {} · x_fallback: {} · y_fallback: {} · '
                'expected_row_height: {} · row_heights: {}<br>'
                'layout 검증: {} ({})<br>'
                '역할 순서(role_labels): {}<br>'
                'pair 세부 점수: {}'
                '</span>'
                '</div>',
                team_label, self._format_box(data.get("team_box")),
                data.get("header_height"), self._format_box(data.get("player_area_box")),
                data.get("selected_by") or "-",
                self._format_box(data.get("selected_candidate_box")), data.get("selected_candidate_score"),
                data.get("pair_score"),
                "예" if data.get("x_fallback_used") else "아니오",
                "예" if data.get("y_fallback_used") else "아니오",
                data.get("expected_row_height"), data.get("row_heights") or "-",
                "통과" if data.get("layout_validation_ok") else "실패",
                data.get("layout_validation_reason") or "-",
                ", ".join(data.get("role_labels") or []) or "-",
                pair_details or "-",
            )

        def fmt_matches(matches):
            if not matches:
                return "없음"
            return ", ".join(f"{m['hero']} {m['score']}" for m in matches)

        def render_hero_row(r):
            cells = [
                self._sb_td("우리팀" if r["team"] == "ally" else "상대팀"),
                self._sb_td(r["row_index"]),
                self._sb_td(ROLE_LABELS.get(r["role"], r["role"])),
                self._sb_td(self._render_debug_thumb(turn_id, r.get("row_crop_path"), "row crop")),
                self._sb_td(self._render_debug_thumb(turn_id, r.get("crop_path"), "hero crop")),
                self._sb_td(format_html("{} ({})", r["hero"], r["confidence_label"])),
                self._sb_td(fmt_matches(r.get("post_role_top_matches"))),
                self._sb_td(r.get("template_path") or "-"),
            ]
            row_html = format_html_join("", "{}", ((c,) for c in cells))
            return format_html("<tr>{}</tr>", row_html)

        hero_rows = log.get("hero_rows", [])
        if hero_rows:
            headers = [
                "팀", "행", "역할", "row crop", "hero crop",
                "인식 결과 (확신도)",
                "TOP3",
                "사용 템플릿",
            ]
            header_html = format_html_join("", "{}", ((self._sb_th(h),) for h in headers))
            rows_html = format_html_join("", "{}", ((render_hero_row(r),) for r in hero_rows))
            table_html = format_html(
                '<div style="overflow-x:auto;">'
                '<table style="width:100%; border-collapse:collapse; font-size:12px; margin-top:8px; '
                'background:#111827;">'
                '<thead><tr>{}</tr></thead><tbody>{}</tbody></table>'
                '</div>',
                header_html, rows_html,
            )
        else:
            table_html = "행별 인식 데이터가 없습니다."

        def render_pair_evaluations(evaluations):
            if not evaluations:
                return "평가된 쌍 없음(한쪽 색상에 유효 후보가 없었음)"
            items = format_html_join(
                "", "<li>파란 {} / 빨간 {} → {} (pair_score {}) · {}</li>",
                (
                    (
                        self._format_box(ev.get("blue_box")), self._format_box(ev.get("red_box")),
                        "통과" if ev.get("passes") else "탈락", ev.get("pair_score"),
                        ", ".join(ev.get("rejection_reasons") or []) or ev.get("details"),
                    )
                    for ev in evaluations
                ),
            )
            return format_html('<ul style="margin:4px 0 0 18px; padding:0;">{}</ul>', items)

        original_url = self._scoreboard_debug_image_url(turn_id, log.get("original_image_path"))
        original_html = (
            format_html(
                '<a href="{0}" target="_blank"><img src="{0}" alt="원본" '
                'style="max-width:360px; border:1px solid #374151; border-radius:6px;"></a>',
                original_url,
            )
            if original_url else "-"
        )

        coarse_url = self._scoreboard_debug_image_url(turn_id, log.get("coarse_crop_image_path"))
        coarse_thumb_html = (
            format_html(
                '<a href="{0}" target="_blank"><img src="{0}" alt="1단계 coarse crop" '
                'style="max-width:360px; border:1px solid #374151; border-radius:6px;"></a>',
                coarse_url,
            )
            if coarse_url else "(이미지 없음)"
        )
        if log.get("coarse_crop_is_noop"):
            # 표만 캡처한 이미지에서는 오인식이 아니라 정상적인 no-op이다.
            used_text = "예 (원본 이미지 전체 크기와 동일 — 실질적으로 아무것도 안 좁힌 no-op)"
        elif log.get("coarse_crop_used"):
            used_text = "예"
        else:
            used_text = "아니오(원본 이미지 그대로 사용)"
        coarse_html = format_html(
            '<div><strong>사용 여부:</strong> {} · <strong>좌표(원본 기준):</strong> {} · '
            '<strong>원본 크기:</strong> {} · <strong>폴백 사유:</strong> {}</div>'
            '<div style="margin-top:4px;">{}</div>',
            used_text,
            self._format_box(log.get("coarse_crop_box")),
            (
                f"{log['original_image_shape'][1]}×{log['original_image_shape'][0]}"
                if log.get("original_image_shape") else "-"
            ),
            log.get("coarse_crop_fallback_reason") or "-",
            coarse_thumb_html,
        )

        body = format_html(
            '<div style="background:#111827; color:#e5e7eb; border:1px solid #374151; '
            'padding:14px; border-radius:8px; font-size:13px; line-height:1.6;">'
            '<div><strong>우리팀 인식:</strong> {}명 중 {}명 · <strong>상대팀 인식:</strong> {}명 중 {}명</div>'
            '<div style="margin-top:6px;"><strong>본인 추정 행:</strong> {} · <strong>이유:</strong> {} · '
            '<strong>본인 영웅:</strong> {} · <strong>판별 실패:</strong> {}</div>'
            '<div style="margin-top:6px;"><strong>영웅 인식 방식:</strong> {}</div>'
            '<div style="margin-top:10px;"><strong>1단계 coarse crop(전체화면 캡처 대응):</strong>'
            '<div style="margin-top:4px;">{}</div></div>'
            '<div style="margin-top:10px;"><strong>팀 레이아웃(패널 검출/쌍 선택/검증):</strong>'
            '<div style="margin-top:4px;">{}</div><div style="margin-top:2px;">{}</div></div>'
            '<div style="margin-top:10px;"><strong>평가된 파란·빨간 후보 쌍:</strong>{}</div>'
            '<div style="margin-top:10px;"><strong>원본 이미지:</strong><br>{}</div>'
            '<div style="margin-top:10px;"><strong>행별 영웅 인식 상세:</strong>{}</div>'
            '<div style="margin-top:10px;"><strong>수치 누락 항목:</strong>{}</div>'
            '<div style="margin-top:10px;"><strong>개인 피드백 생성 여부:</strong> {} · '
            '<strong>상대 조합 분석 허용:</strong> {} · <strong>영웅 인식률 낮음:</strong> {}</div>'
            '</div>',
            log.get("ally_roster_size") or 5, log.get("ally_detected_count"),
            log.get("enemy_roster_size") or 5, log.get("enemy_detected_count"),
            log.get("self_row_index") or "확인 필요", log.get("self_reason") or "-",
            log.get("self_hero") or "-", "예" if log.get("self_determination_failed") else "아니오",
            log.get("hero_icon_method") or "-",
            coarse_html,
            render_team_layout("ally", "우리팀"), render_team_layout("enemy", "상대팀"),
            render_pair_evaluations(log.get("pair_evaluations", [])),
            original_html,
            table_html,
            render_missing(log.get("missing_stats", [])),
            "예" if log.get("self_feedback_eligible") else "아니오",
            "예" if log.get("enemy_composition_analysis_allowed") else "아니오",
            "예" if log.get("low_hero_recognition") else "아니오",
        )
        body = format_html("{}{}", body, self._render_score_breakdown(log))
        return format_html("{}{}", linked_note, body) if linked_note else body

    def _render_score_breakdown(self, log):
        """종합 점수 계산 내역(우리팀 내부 / 상대 같은 포지션 / 최종, 지표별 점수 × 비중)."""
        rows = log.get("score_breakdown") or []
        if not rows:
            return ""

        def fmt(value):
            return "-" if value is None else f"{value:.2f}"

        def metric_lines(metrics):
            return format_html_join(
                "<br>", "{}: 우리팀 {} / 상대 {} × {}%",
                (
                    (info.get("label") or key, fmt(info.get("team")), fmt(info.get("enemy")), info.get("weight"))
                    for key, info in metrics.items()
                ),
            )

        body = format_html_join(
            "", "<tr>{}{}{}{}{}{}{}</tr>",
            (
                (
                    self._sb_td(r["rank"]),
                    self._sb_td(format_html("{}{}", r["hero"], " (본인)" if r.get("is_me") else "")),
                    self._sb_td(r["type_label"]),
                    self._sb_td(fmt(r.get("team_score"))),
                    self._sb_td(fmt(r.get("enemy_score"))),
                    self._sb_td(fmt(r.get("final"))),
                    self._sb_td(metric_lines(r.get("metrics") or {})),
                )
                for r in rows
            ),
        )
        return format_html(
            '<div style="margin-top:10px;"><strong>종합 점수 계산:</strong> {} (지표 점수 50 = 비교 대상과 동등, '
            '"-"는 평가하지 않음/비교 대상 없음)'
            '<table style="margin-top:4px;border-collapse:collapse;"><tr>{}{}{}{}{}{}{}</tr>{}</table></div>',
            log.get("score_basis") or "-",
            self._sb_th("순위"), self._sb_th("영웅"), self._sb_th("세부 역할"), self._sb_th("우리팀 성능"),
            self._sb_th("상대팀 성능"), self._sb_th("최종 점수"), self._sb_th("지표별 점수 × 비중"),
            body,
        )

    @admin.display(description="연관 질문")
    def related_question(self, obj):
        """같은 turn_id의 USER 로그를 찾아 원래 질문을 보여준다."""
        if obj.role != "AI":
            return "-"
        user_log = (
            ChatLog.objects
            .filter(turn_id=obj.turn_id, role="USER")
            .order_by("created_at")
            .first()
        )
        if not user_log:
            return "-"
        return format_html(
            '<div style="white-space:pre-wrap; word-break:break-word; '
            'background:#eff6ff; border:1px solid #bfdbfe; padding:14px; '
            'border-radius:8px; line-height:1.6; font-size:14px;">{}</div>',
            user_log.message,
        )


@admin.register(ChatLog)
class ChatLogAdmin(ChatLogDisplayMixin, admin.ModelAdmin):
    # 명시하지 않으면 delete_selected만 노출되므로 둘 다 등록한다.
    actions = ["delete_selected", "delete_entire_session"]

    list_display = (
        "created_display",
        "role_badge",
        "device_link",
        "log_session_link",
        "turn_link",
        "intent",
        "current_hero",
        "target_enemy",
        "enemy_team_display",
        "message_preview",
        "is_unsatisfied",
    )

    list_filter = (
        "role",
        "intent",
        "current_hero",
        "target_enemy",
        "is_unsatisfied",
        "created_at",
    )

    search_fields = (
        "device_id",
        "log_session_id",
        "turn_id",
        "message",
        "intent",
        "current_hero",
        "target_enemy",
        "feedback_reason",
    )

    date_hierarchy = "created_at"
    ordering = ("-created_at",)
    list_per_page = 50

    readonly_fields = (
        "created_at",
        "role_badge",
        "log_session_id",
        "turn_id",
        "device_link",
        "turn_chat",
        "role",
        "intent",
        "current_hero",
        "target_enemy",
        "enemy_team_display",
        "context_summary_display",
        "trace_display",
        "message_box",
        "matchup_card_display",
        "recommend_card_display",
        "suggested_questions_display",
        "scoreboard_admin_log_display",
        "metadata_pretty",
        "related_question",
        "is_unsatisfied",
        "feedback_reason",
        "fail_stage",
    )

    fieldsets = (
        ("기본 정보", {
            "fields": ("created_at", "role_badge", "device_link", "log_session_id", "turn_id", "turn_chat"),
        }),
        ("분석 정보", {
            "fields": ("intent", "current_hero", "target_enemy", "enemy_team_display", "context_summary_display"),
        }),
        ("메시지", {
            "fields": ("related_question", "message_box", "matchup_card_display", "recommend_card_display", "suggested_questions_display"),
        }),
        ("단계별 기록 (문맥 · 검색 · 답변)", {
            "fields": ("trace_display",),
            "classes": ("collapse",),
        }),
        ("스탯창 분석 진단 정보 (관리자 전용)", {
            "fields": ("scoreboard_admin_log_display",),
            "classes": ("collapse",),
        }),
        ("사용자 피드백", {
            "fields": ("is_unsatisfied", "feedback_reason", "fail_stage"),
        }),
        ("상세 컨텍스트 / 메타데이터", {
            "fields": ("metadata_pretty",),
            "classes": ("collapse",),
        }),
    )

    def get_urls(self):
        custom_urls = [
            path("users/", self.admin_site.admin_view(self.users_view), name="chat_chatlog_users"),
            path("download-all/", self.admin_site.admin_view(self.all_download_view), name="chat_chatlog_download_all"),
            path("users/<str:device_id>/", self.admin_site.admin_view(self.user_detail_view), name="chat_chatlog_user_detail"),
            path(
                "users/<str:device_id>/download/",
                self.admin_site.admin_view(self.user_download_view),
                name="chat_chatlog_user_download",
            ),
            path(
                "session/<str:log_session_id>/transcript/",
                self.admin_site.admin_view(self.session_transcript_view),
                name="chat_chatlog_session_transcript",
            ),
            path(
                "session/<str:log_session_id>/delete/",
                self.admin_site.admin_view(self.session_delete_view),
                name="chat_chatlog_session_delete",
            ),
            path(
                "scoreboard-debug/<str:turn_id>/<str:filename>/",
                self.admin_site.admin_view(self.scoreboard_debug_image_view),
                name="chat_chatlog_scoreboard_debug_image",
            ),
        ]
        return custom_urls + super().get_urls()

    # ── 사용자(기기)별 보기: 누가 언제 얼마나 챗봇을 썼는지 한눈에 본다.
    def users_view(self, request):
        period = request.GET.get("p", "30")
        days = {"1": 1, "7": 7, "30": 30}.get(period)
        since = datetime.now() - timedelta(days=days) if days else None
        qs = ChatLog.objects.exclude(device_id="")
        if since:
            qs = qs.filter(created_at__gte=since)
        q = (request.GET.get("q") or "").strip()
        if q:
            qs = qs.filter(device_id__startswith=q)
        # 한 사람 = 같은 브라우저(기기 ID).
        users = list(
            qs.filter(role="USER").values("device_id").annotate(
                first=Min("created_at"), last=Max("created_at"), questions=Count("id"),
                visits=Count("log_session_id", distinct=True), active_days=Count(TruncDate("created_at"), distinct=True),
            ).order_by("-last")[:300]
        )
        for u in users:
            u["url"] = reverse("admin:chat_chatlog_user_detail", args=[u["device_id"]])
        legacy = ChatLog.objects.filter(device_id="", role="USER")
        if since:
            legacy = legacy.filter(created_at__gte=since)
        context = {
            **self.admin_site.each_context(request),
            "title": "사용자별 대화 기록", "users": users, "period": period, "q": q,
            "legacy_count": legacy.count(), "opts": self.model._meta,
        }
        return TemplateResponse(request, "admin/chat/chat_users.html", context)

    @staticmethod
    def _user_logs(device_id):
        return ChatLog.objects.filter(device_id=device_id).order_by("created_at", "id")

    def user_detail_view(self, request, device_id):
        logs = list(self._user_logs(device_id))
        if not logs:
            raise Http404
        visits = OrderedDict()
        for l in logs:
            v = visits.setdefault(l.log_session_id or l.turn_id, {"sid": l.log_session_id, "start": l.created_at, "end": l.created_at, "q": 0, "first": "", "heroes": set()})
            v["end"] = l.created_at
            if l.role == "USER":
                v["q"] += 1
                if not v["first"]:
                    v["first"] = (l.message or "")[:80]
                if l.current_hero:
                    v["heroes"].add(l.current_hero)
        by_day = OrderedDict()
        for v in sorted(visits.values(), key=lambda x: x["start"], reverse=True):
            v["minutes"] = max(0, int((v["end"] - v["start"]).total_seconds() // 60))
            v["heroes"] = ", ".join(sorted(v["heroes"])[:3])
            v["url"] = reverse("admin:chat_chatlog_session_transcript", args=[v["sid"]]) if v["sid"] else ""
            by_day.setdefault(v["start"].date(), []).append(v)
        day_rows = [{"date": d, "visits": vs, "questions": sum(x["q"] for x in vs)} for d, vs in by_day.items()]
        today = datetime.now().date()
        count_by = {r["date"]: r["questions"] for r in day_rows}
        strip = [{"date": today - timedelta(days=i), "n": count_by.get(today - timedelta(days=i), 0)} for i in range(13, -1, -1)]
        top = max([x["n"] for x in strip] + [1])
        for x in strip:
            x["h"] = int(4 + 40 * x["n"] / top) if x["n"] else 3
        context = {
            **self.admin_site.each_context(request),
            "title": f"사용자 기록 {device_id[:8]}", "device_id": device_id,
            "can_download": self.has_view_or_change_permission(request),
            "first": logs[0].created_at, "last": logs[-1].created_at,
            "active_days": len(by_day), "visit_count": len(visits),
            "question_count": sum(1 for l in logs if l.role == "USER"),
            "day_rows": day_rows, "strip": strip, "opts": self.model._meta,
        }
        return TemplateResponse(request, "admin/chat/chat_user_detail.html", context)

    def user_download_view(self, request, device_id):
        if not self.has_view_or_change_permission(request):
            raise PermissionDenied
        logs = self._user_logs(device_id).exclude(intent="scoreboard_analysis").values(
            "created_at", "log_session_id", "turn_id", "role", "message",
            "intent", "current_hero", "target_enemy", "is_unsatisfied", "feedback_reason",
        )
        if not logs.exists():
            raise Http404

        def rows():
            for log in logs.iterator():
                log["created_at"] = log["created_at"].isoformat()
                yield json.dumps(log, ensure_ascii=False) + "\n"

        return StreamingHttpResponse(
            rows(),
            content_type="application/x-ndjson; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="chat-history.jsonl"'},
        )

    def all_download_view(self, request):
        """모든 사용자의 대화(질문·답변·오류)를 시간순으로 한 줄씩 내려받는다. 스탯창 분석 보고서는 뺀다."""
        if not self.has_view_or_change_permission(request):
            raise PermissionDenied
        # 기기 ID 칸은 체크한 경우에만 넣는다(?cols=device_id).
        optional = [c for c in request.GET.getlist("cols") if c == "device_id"]
        logs = ChatLog.objects.exclude(intent="scoreboard_analysis").order_by("created_at", "id").values(
            "created_at", *optional, "log_session_id", "turn_id", "role", "message",
            "intent", "current_hero", "target_enemy", "is_unsatisfied", "feedback_reason",
        )

        def rows():
            for log in logs.iterator():
                log["created_at"] = log["created_at"].isoformat()
                yield json.dumps(log, ensure_ascii=False) + "\n"

        return StreamingHttpResponse(
            rows(),
            content_type="application/x-ndjson; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="chat-history-all.jsonl"'},
        )

    def session_delete_view(self, request, log_session_id):
        """"이 세션 전체 삭제" 버튼이 POST하는 곳(GET으로는 실행되지 않는다)."""
        if request.method != "POST":
            raise Http404
        if not self.has_delete_permission(request):
            from django.core.exceptions import PermissionDenied
            raise PermissionDenied
        session_logs = ChatLog.objects.filter(log_session_id=log_session_id)
        turn_ids = list(session_logs.values_list("turn_id", flat=True).distinct())
        deleted_count, _ = session_logs.delete()
        failed = _delete_scoreboard_debug_dirs(turn_ids)
        self.message_user(request, f"세션 {log_session_id}의 로그 {deleted_count}건을 삭제했습니다.")
        self._warn_if_debug_dir_cleanup_failed(request, failed)
        return HttpResponseRedirect(reverse("admin:chat_chatlog_changelist"))

    def scoreboard_debug_image_view(self, request, turn_id, filename):
        """디버그 이미지를 관리자에게만 서빙한다.

        turn_id/filename을 화이트리스트로 검증하고 최종 경로가 디버그 루트를
        벗어나지 않는지도 확인한다.
        """
        if not SCOREBOARD_DEBUG_TURN_ID_RE.fullmatch(turn_id) or not SCOREBOARD_DEBUG_FILENAME_RE.fullmatch(filename):
            raise Http404

        debug_root = scoreboard_debug_root()
        file_path = os.path.normpath(os.path.join(debug_root, turn_id, filename))
        if os.path.commonpath([debug_root, file_path]) != debug_root or not os.path.isfile(file_path):
            raise Http404

        return FileResponse(open(file_path, "rb"), content_type="image/png")

    def session_transcript_view(self, request, log_session_id):
        """같은 세션의 로그를 표가 아니라 시간순 대화 형태로 보여준다."""
        logs = list(
            ChatLog.objects.filter(log_session_id=log_session_id).order_by("created_at", "id")
        )
        transcript_messages = [
            {
                "obj": log,
                "role_badge": self.role_badge(log),
                "message_box": self.message_box(log),
                "matchup_card": self.matchup_card_display(log),
                "recommend_card": self.recommend_card_display(log),
                "suggested_questions": self.suggested_questions_display(log),
                # 대화 보기에는 분석 로그가 바로 위에 있어 연결된 진단 정보를 반복하지 않는다.
                "scoreboard_admin_log": self.scoreboard_admin_log_display(log, follow_link=False),
            }
            for log in logs
        ]
        first = logs[0] if logs else None
        last = logs[-1] if logs else None
        device_id = next((l.device_id for l in logs if l.device_id), "")
        context = {
            **self.admin_site.each_context(request),
            "title": f"대화 전체 보기 — {log_session_id}",
            "log_session_id": log_session_id,
            "highlight_turn": request.GET.get("turn", ""),
            "device_id": device_id,
            "user_url": reverse("admin:chat_chatlog_user_detail", args=[device_id]) if device_id else "",
            "visit_start": first.created_at if first else None,
            "visit_end": last.created_at if last else None,
            "visit_minutes": int((last.created_at - first.created_at).total_seconds() // 60) if first else 0,
            "transcript_messages": transcript_messages,
            "opts": self.model._meta,
        }
        return TemplateResponse(request, "admin/chat/chatlog_session_transcript.html", context)


@admin.register(ErrorChatLog)
class ErrorChatLogAdmin(ChatLogDisplayMixin, admin.ModelAdmin):
    """role="ERROR" 로그(파이썬 예외든 그래프 내부 오류든)만 모아 보여준다."""

    actions = ["delete_selected", "delete_entire_session"]

    def changelist_view(self, request, extra_context=None):
        mark_seen(request, "error_log")
        return super().changelist_view(request, extra_context)

    list_display = (
        "created_display",
        "log_session_link",
        "turn_link",
        "intent",
        "current_hero",
        "target_enemy",
        "enemy_team_display",
        "message_preview",
    )
    list_filter = ("intent", "created_at")
    search_fields = ("log_session_id", "turn_id", "message")
    date_hierarchy = "created_at"
    ordering = ("-created_at",)
    list_per_page = 50

    readonly_fields = (
        "created_at",
        "log_session_id",
        "turn_id",
        "intent",
        "current_hero",
        "target_enemy",
        "enemy_team_display",
        "context_summary_display",
        "message_box",
        "metadata_pretty",
    )

    fieldsets = (
        ("기본 정보", {
            "fields": ("created_at", "log_session_id", "turn_id"),
        }),
        ("분석 정보", {
            "fields": ("intent", "current_hero", "target_enemy", "enemy_team_display", "context_summary_display"),
        }),
        ("오류 내용", {
            "fields": ("message_box",),
        }),
        ("상세 컨텍스트 / 메타데이터", {
            "fields": ("metadata_pretty",),
            "classes": ("collapse",),
        }),
    )


@admin.register(UnsatisfiedChatLog)
class UnsatisfiedChatLogAdmin(MarkSeenMixin, ChatLogDisplayMixin, admin.ModelAdmin):
    seen_kind = "unsatisfied"
    """사용자가 불만족으로 표시한 AI 답변만 모아 보여준다."""

    actions = ["delete_selected", "delete_entire_session"]

    list_display = (
        "created_display",
        "log_session_link",
        "turn_link",
        "intent",
        "current_hero",
        "target_enemy",
        "enemy_team_display",
        "message_preview",
        "feedback_reason_preview",
        "process_state",
        "is_resolved",
    )
    # 상세 화면을 열지 않고 목록에서 처리 완료를 체크한 뒤 아래 "저장"으로 한꺼번에 저장한다.
    list_editable = ("is_resolved",)
    list_filter = ("intent", "current_hero", "fail_stage", "is_resolved", "created_at")
    search_fields = ("log_session_id", "turn_id", "message", "feedback_reason", "resolution_note")
    date_hierarchy = "created_at"
    ordering = ("-created_at",)
    list_per_page = 50
    radio_fields = {"fail_stage": admin.HORIZONTAL}

    # is_resolved/resolution_note/fail_stage만 편집 가능한 예외(다른 로그는 읽기 전용).
    def has_change_permission(self, request, obj=None):
        return True

    def log_change(self, request, obj, message):
        # 바뀐 필드 없이 저장만 누른 경우는 "최근 활동"에 남기지 않는다.
        if not message:
            return None
        return super().log_change(request, obj, message)

    readonly_fields = (
        "created_at",
        "log_session_id",
        "turn_id",
        "intent",
        "current_hero",
        "target_enemy",
        "enemy_team_display",
        "context_summary_display",
        "trace_display",
        "related_question",
        "message_box",
        "matchup_card_display",
        "recommend_card_display",
        "suggested_questions_display",
        "scoreboard_admin_log_display",
        "feedback_reason",
        "metadata_pretty",
    )

    fieldsets = (
        ("기본 정보", {
            "fields": ("created_at", "log_session_id", "turn_id", "intent", "current_hero", "target_enemy", "enemy_team_display", "context_summary_display"),
        }),
        ("질문 / AI 답변", {
            "fields": ("related_question", "message_box", "matchup_card_display", "recommend_card_display", "suggested_questions_display", "scoreboard_admin_log_display"),
        }),
        ("단계별 기록 (⚠ = 자동 의심, 맞는지는 직접 판단)", {
            "fields": ("trace_display", "fail_stage"),
            "description": "아래에서 처음 틀어진 단계를 직접 표시하세요. 표시한 값은 채팅 통계의 자동 의심 적중률에 쓰입니다.",
        }),
        ("불만족 이유", {
            "fields": ("feedback_reason",),
        }),
        ("처리 상태 (관리자 메모)", {
            "fields": ("is_resolved", "resolution_note"),
            "description": "처리 완료 여부는 체크만으로 표시할 수 있고, 메모는 처리 완료와 별개로 자유롭게 남기고 나중에 다시 고칠 수 있습니다.",
        }),
        ("상세 컨텍스트 / 메타데이터", {
            "fields": ("metadata_pretty",),
            "classes": ("collapse",),
        }),
    )

    @admin.display(description="불만족 이유")
    def feedback_reason_preview(self, obj):
        text = (obj.feedback_reason or "").replace("\n", " ").strip()
        truncated = text[:60] + ("…" if len(text) > 60 else "")
        return format_html(
            '<span style="display:block; max-width:220px; white-space:nowrap; '
            'overflow:hidden; text-overflow:ellipsis;">{}</span>',
            truncated,
        )


@admin.register(UnknownScoreboardLog)
class UnknownScoreboardLogAdmin(MarkSeenMixin, ChatLogDisplayMixin, admin.ModelAdmin):
    seen_kind = "unknown_scoreboard"
    """영웅을 못 알아본 줄이 있는 스탯창 분석만 모아 보여준다(원본·크롭은 상세의 진단 정보에서 본다)."""

    actions = ["retry_recognition", "delete_selected", "delete_entire_session"]

    list_display = ("created_display", "log_session_link", "turn_link", "current_hero", "unknown_places", "retry_button", "process_state", "is_resolved")
    # 확인을 마친 줄은 목록에서 체크해 "저장"으로 한꺼번에 표시한다.
    list_editable = ("is_resolved",)
    list_filter = ("is_resolved", "created_at")
    search_fields = ("log_session_id", "turn_id", "message")
    date_hierarchy = "created_at"
    ordering = ("-created_at",)
    list_per_page = 50

    def has_change_permission(self, request, obj=None):
        return True

    def log_change(self, request, obj, message):
        if not message:
            return None
        return super().log_change(request, obj, message)

    readonly_fields = (
        "created_at", "log_session_id", "turn_id", "current_hero", "unknown_places", "retry_button",
        "message_box", "scoreboard_admin_log_display", "metadata_pretty",
    )
    fieldsets = (
        ("기본 정보", {"fields": ("created_at", "log_session_id", "turn_id", "current_hero", "unknown_places", "retry_button")}),
        ("분석 결과 / 진단 정보 (행별 크롭·원본 이미지)", {"fields": ("message_box", "scoreboard_admin_log_display")}),
        ("확인 상태", {
            "fields": ("is_resolved", "resolution_note"),
            "description": "영웅 템플릿을 추가했거나 확인을 마쳤으면 체크해 두세요.",
        }),
        ("상세 컨텍스트 / 메타데이터", {"fields": ("metadata_pretty",), "classes": ("collapse",)}),
    )

    @admin.action(description="원본으로 다시 인식 (모두 알아보면 원본만 삭제)")
    def retry_recognition(self, request, queryset):
        for obj in list(queryset):
            self._retry_one(request, obj)

    def _retry_one(self, request, obj):
        from chat.vision.scoreboard import recognize_heroes

        name = f"{obj.created_at:%m/%d %H:%M}"
        path = original_image_file(obj.turn_id)
        if not path:
            self.message_user(request, f"{name}: 저장된 원본이 없어요(원본 저장을 넣기 전의 로그이거나 이미 지웠어요).", messages.WARNING)
            return
        try:
            with open(path, "rb") as fh:
                rows = recognize_heroes(fh.read())
        except Exception as exc:  # noqa: BLE001
            self.message_user(request, f"{name}: 다시 인식하지 못했어요 ({exc})", messages.ERROR)
            return
        heroes = " / ".join(
            f"{label} " + ", ".join(r["hero"] for r in rows if r["team"] == team)
            for team, label in (("ally", "아군"), ("enemy", "상대"))
        )
        left = sum(r["hero"] == "unknown" for r in rows)
        if left:
            self.message_user(request, f"{name}: 아직 {left}자리를 못 알아봐요. 원본은 남겨 뒀어요. {heroes}", messages.WARNING)
            return
        meta = dict(obj.metadata or {})
        admin_log = dict(meta.get("admin_log") or {})
        admin_log["original_image_path"] = None
        meta.update(admin_log=admin_log, has_unknown=False, unknown_count=0, retry_result=heroes)
        ChatLog.objects.filter(pk=obj.pk).update(metadata=meta, is_resolved=True)
        try:
            os.remove(path)
        except OSError:
            self.message_user(request, f"{name}: 통과했지만 권한 문제로 원본을 지우지 못했어요. {heroes}", messages.WARNING)
        else:
            self.message_user(request, f"{name}: 통과, 원본을 지웠어요(crop은 남겨 뒀어요). {heroes}", messages.SUCCESS)

    def get_urls(self):
        return [
            path("<int:pk>/retry/", self.admin_site.admin_view(self.retry_view), name="chat_unknownscoreboardlog_retry"),
        ] + super().get_urls()

    def retry_view(self, request, pk):
        obj = self.get_queryset(request).filter(pk=pk).first()
        if obj is None:
            raise Http404
        self._retry_one(request, obj)
        return HttpResponseRedirect(request.META.get("HTTP_REFERER") or reverse("admin:chat_unknownscoreboardlog_changelist"))

    @admin.display(description="다시 인식")
    def retry_button(self, obj):
        return format_html('<a class="button" href="{}">원본으로 다시 인식</a>', reverse("admin:chat_unknownscoreboardlog_retry", args=[obj.pk]))

    @admin.display(description="못 알아본 자리 (1순위 후보 · 점수)")
    def unknown_places(self, obj):
        rows = [r for r in ((obj.metadata or {}).get("admin_log") or {}).get("hero_rows") or [] if r.get("hero") == "unknown"]
        lines = []
        for r in rows:
            team = "아군" if r.get("team") == "ally" else "상대"
            top = (r.get("top_matches") or [None])[0]
            if isinstance(top, dict):
                cand = f"{top.get('hero') or top.get('name') or '?'} {top.get('score', '')}"
            elif isinstance(top, (list, tuple)) and top:
                cand = " ".join(str(x) for x in top[:2])
            else:
                cand = f"{r.get('rank1_hero') or '-'} {r.get('best_score', '')}"
            lines.append(f"{team} {int(r.get('row_index', 0)) + 1}행({r.get('role') or '-'}): {cand}")
        return format_html_join(mark_safe("<br>"), "{}", ((line,) for line in lines)) if lines else "-"


@admin.register(ChatOpinion)
class ChatOpinionAdmin(MarkSeenMixin, admin.ModelAdmin):
    seen_kind = "chat_opinion"
    """챗봇의 "의견 보내기"로 받은 글. 반영 여부와 처리 메모만 고친다."""

    list_display = ("created_at", "message_preview", "process_state", "is_resolved")
    list_editable = ("is_resolved",)
    list_filter = ("is_resolved", "created_at")
    search_fields = ("message", "resolution_note")
    date_hierarchy = "created_at"
    list_per_page = 50
    readonly_fields = ("created_at", "message", "user_agent")
    fields = ("created_at", "message", "user_agent", "is_resolved", "resolution_note")

    def has_add_permission(self, request):
        return False

    @admin.display(description="의견")
    def message_preview(self, obj):
        text = (obj.message or "").replace("\n", " ").strip()
        return text[:80] + ("…" if len(text) > 80 else "")

    @admin.display(description="상태")
    def status_badge(self, obj):
        if obj.is_resolved:
            return format_html('<span style="color:#15803d;font-weight:700;">✔ 반영함</span>')
        return format_html('<span style="color:#c2410c;font-weight:700;">● 미반영</span>')


@admin.register(SiteSetting)
class SiteSettingAdmin(admin.ModelAdmin):
    """설정은 한 줄뿐이라 목록 대신 바로 수정 화면을 연다."""

    fieldsets = (
        ("챗봇 답변", {"fields": ("meta_roster_size",)}),
        ("스탯창 분석(일괄 올리기)", {"fields": ("batch_gap_seconds", "batch_quota_wait_seconds", "batch_max_images")}),
        (None, {"fields": ("updated_at",)}),
    )
    readonly_fields = ("updated_at",)

    def has_add_permission(self, request):
        return not SiteSetting.objects.exists()

    def has_delete_permission(self, request, obj=None):
        return False

    def changelist_view(self, request, extra_context=None):
        obj, _ = SiteSetting.objects.get_or_create(pk=1)
        return HttpResponseRedirect(reverse("admin:chat_sitesetting_change", args=[obj.pk]))

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        clear_site_settings_cache()


class PatchNoteForm(forms.ModelForm):
    class Meta:
        model = PatchNote
        fields = "__all__"
        help_texts = {"body": "마크다운으로 쓴다: ## 큰 제목 / ### 작은 제목 / **굵게** / *기울임* / `코드` / [글자](주소) / - 목록(들여쓰면 하위 목록, 들여쓴 줄은 바로 위 항목에 이어지는 줄) / 1. 번호 목록 / > 인용 / | 표 | / --- 구분선 / ![설명](/static/chat/patch/파일이름.jpg) 그림 한 줄 / [투표:키] 선택1 | 선택2 투표 한 줄(선택지 2~4개, 기기당 한 번, 키는 영문·숫자·-_ 40자까지, 공개한 글에 있는 투표만 받는다). 줄바꿈은 쓴 그대로 보이고, 빈 줄을 더 넣으면 그만큼 간격이 커진다(<br> 한 줄도 간격 하나)."}


@admin.register(PatchNote)
class PatchNoteAdmin(admin.ModelAdmin):
    form = PatchNoteForm
    """홈 화면 "패치 노트"에 보이는 업데이트 글. 공개한 글이 올린 날 순서로 쌓인다."""

    list_display = ("title", "published_at", "is_published")
    list_filter = ("is_published",)
    list_editable = ("is_published",)
    fields = ("title", "body", "published_at", "is_published", "poll_results")
    readonly_fields = ("poll_results",)

    @admin.display(description="투표 결과")
    def poll_results(self, obj):
        from django.db.models import Count
        from django.utils.html import format_html, format_html_join

        from chat.models import PatchPollVote
        from chat.patch_polls import parse_polls

        polls = parse_polls(obj.body) if obj and obj.pk else {}
        if not polls:
            return "이 글에는 투표가 없어요."
        blocks = []
        for key, options in polls.items():
            counts = {r["option"]: r["n"] for r in PatchPollVote.objects.filter(poll_key=key).values("option").annotate(n=Count("id"))}
            total = sum(counts.values())
            rows = format_html_join("", "<li>{} : <b>{}표</b> ({}%)</li>", [(label, counts.get(i, 0), round(counts.get(i, 0) * 100 / total) if total else 0) for i, label in enumerate(options)])
            blocks.append(format_html("<div><b>{}</b> 총 {}표<ul>{}</ul></div>", key, total, rows))
        return format_html_join("", "{}", [(b,) for b in blocks])


@admin.register(SitePush)
class SitePushAdmin(admin.ModelAdmin):
    """문장을 저장한 뒤 목록에서 "선택한 알림 보내기"를 해야 나간다. 한 번 보낸 알림은 다시 보내지 않는다."""

    list_display = ("message", "url", "target", "sent_at", "sent_count", "failed_count", "created_at")
    fields = ("message", "url", "audience", "scope")
    actions = ["send_selected"]

    @admin.display(description="보낼 대상")
    def target(self, obj):
        if obj.audience in ("all", "staff"):
            return obj.get_audience_display()
        return f"{obj.get_audience_display()} · {obj.get_scope_display()}"

    def changelist_view(self, request, extra_context=None):
        if request.method == "GET":
            total = SitePushDevice.objects.count()
            unknown = SitePushDevice.objects.filter(device_id="").count()
            self.message_user(request, f"알림을 켠 기기 {total}대(기기 ID를 아직 모르는 기기 {unknown}대는 대상을 거르면 빠집니다 — 사용자가 홈을 다시 열면 채워져요, 관리자 기기 {SitePushDevice.objects.filter(is_staff=True).count()}대). 문장과 대상을 저장한 뒤 목록에서 골라 보내세요.", messages.INFO)
        return super().changelist_view(request, extra_context)

    @admin.action(description="선택한 알림 보내기")
    def send_selected(self, request, queryset):
        if not site_push.public_key():
            self.message_user(request, "서버 .env에 푸시 키(VAPID_*)가 없어 보낼 수 없습니다.", messages.ERROR)
            return
        for push in queryset:
            # 두 번 눌러도 한 번만 나가게 보낸 시각을 먼저 차지한다.
            if not SitePush.objects.filter(pk=push.pk, sent_at__isnull=True).update(sent_at=timezone.now()):
                self.message_user(request, f"이미 보낸 알림입니다: {push.message}", messages.WARNING)
                continue
            sent, failed = site_push.broadcast(push.message, push.url, site_push.devices_for(push.audience, push.scope))
            SitePush.objects.filter(pk=push.pk).update(sent_count=sent, failed_count=failed)
            self.message_user(request, f"{push.message} ({push.get_audience_display()}) — {sent}대에 보냈고 {failed}대는 실패했습니다.")


@admin.register(Notice)
class NoticeAdmin(admin.ModelAdmin):
    """홈 화면 공지. 켜져 있고 기간 안인 것이 위쪽·아래쪽에 보인다."""

    list_display = ("message", "position", "is_active", "starts_at", "ends_at", "created_at")
    list_filter = ("is_active", "position")
    list_editable = ("is_active",)
    fields = ("message", "position", "is_active", "starts_at", "ends_at")


class MatchResultFilter(admin.SimpleListFilter):
    title = "승패"
    parameter_name = "res"

    def lookups(self, request, model_admin):
        return [("win", "승리"), ("loss", "패배"), ("draw", "무승부"), ("none", "미입력")]

    def queryset(self, request, queryset):
        v = self.value()
        if v == "none":
            return queryset.filter(result="")
        return queryset.filter(result=v) if v in ("win", "loss", "draw") else queryset


@admin.register(MatchStat)
class MatchStatAdmin(admin.ModelAdmin):
    """익명으로 모은 판 수치. 읽기 전용이고 지우기만 된다. 목록 위에 승률·영웅별·순위별 요약이 붙는다."""

    list_display = ("created_at", "self_hero", "self_rank", "result_badge")
    list_filter = (MatchResultFilter, "self_hero", "created_at")
    readonly_fields = ("created_at", "analysis_log_link", "stat_key", "self_hero", "self_rank", "result", "detail_tables", "raw_rows")
    fieldsets = (
        (None, {"fields": ("created_at", "analysis_log_link", "self_hero", "self_rank", "result", "detail_tables")}),
        ("원본 값", {"fields": ("stat_key", "raw_rows"), "classes": ("collapse",)}),
    )

    @admin.display(description="승패")
    def result_badge(self, obj):
        label, color = {"win": ("승리", "#15803d"), "loss": ("패배", "#b91c1c"), "draw": ("무승부", "#6b7280")}.get(obj.result, ("미입력", "#9ca3af"))
        return format_html('<b style="color:{}">{}</b>', color, label)

    @admin.display(description="저장된 줄 (JSON)")
    def raw_rows(self, obj):
        return format_html("<pre>{}</pre>", json.dumps({"ally": obj.ally, "enemy": obj.enemy}, ensure_ascii=False, indent=2))

    @staticmethod
    def _team_table(title, rows):
        head = "".join(f"<th>{h}</th>" for h in ("영웅", "처치", "도움", "데스", "피해량", "치유량", "경감량"))
        body = ""
        for p in rows or []:
            cells = [escape(p.get("hero") or "(못 알아봄)")] + [
                "-" if p.get(k) is None else f"{int(p[k]):,}" for k in ("kills", "assists", "deaths", "damage", "healing", "mitigation")
            ]
            body += "<tr>" + "".join(f"<td>{c}</td>" for c in cells) + "</tr>"
        return f'<h3 style="margin:14px 0 6px">{title}</h3><table class="ms-detail"><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>'

    @admin.display(description="양 팀 스탯과 순위 계산")
    def detail_tables(self, obj):
        from chat.domain import stat_verdicts as sv

        def rows(team):
            out = []
            for p in team or []:
                out.append({
                    "hero": p.get("hero") or "unknown", "role_code": p.get("role"),
                    "kda": {"kill": p.get("kills"), "death": p.get("deaths"), "assist": p.get("assists")},
                    "damage": p.get("damage"), "healing": p.get("healing"), "mitigation": p.get("mitigation"),
                    "is_me": bool(obj.self_hero) and p.get("hero") == obj.self_hero,
                })
            return out

        html = self._team_table("우리팀", obj.ally) + self._team_table("상대팀", obj.enemy)
        try:
            report = sv.score_report_rows(sv.entries_from_scoreboard_rows(rows(obj.ally), rows(obj.enemy)))
        except Exception:
            report = []
        if not report:
            return mark_safe(html + "<p>순위를 다시 계산할 수 없어요(영웅을 못 알아본 줄이 많음).</p>")
        mine = next((r["rank"] for r in report if r["is_me"]), None)
        note = ""
        if obj.self_rank is not None and mine is not None:
            note = f"저장된 내 순위 {obj.self_rank}위 / 지금 코드로 다시 계산한 순위 {mine}위" + (" (같음)" if mine == obj.self_rank else " (다름)")
        metric_keys = [m for m in sv.METRICS if any(m in r["metrics"] for r in report)]
        head = "".join(f"<th>{h}</th>" for h in ("순위", "영웅", "유형", "팀 안 점수", "상대 비교 점수", "최종 점수")) + "".join(
            f"<th>{sv.METRIC_LABELS[m]}</th>" for m in metric_keys
        )

        def n(v):
            return "-" if v is None else f"{v:.0f}"

        body = ""
        for r in report:
            cells = [str(r["rank"]), escape(r["hero"]) + (" ◀ 나" if r["is_me"] else ""), escape(r["type_label"]), n(r["team_score"]), n(r["enemy_score"]), f"<b>{r['final']:.1f}</b>"]
            for m in metric_keys:
                info = r["metrics"].get(m)
                if not info:
                    cells.append("")
                    continue
                shown = [v for v in (info["team"], info["enemy"]) if v is not None]
                avg = f"{sum(shown) / len(shown):.0f}" if shown else "-"
                cells.append(
                    f"<b>{avg}점</b><br><small>비중 {info['weight']:g}%<br>팀 {n(info['team'])} · 상대 {n(info['enemy'])}</small>"
                )
            body += "<tr>" + "".join(f"<td>{c}</td>" for c in cells) + "</tr>"
        html += f'<h3 style="margin:14px 0 6px">우리팀 순위 계산</h3><p>{escape(note)}</p>'
        html += (
            "<p style='font-size:12.5px;line-height:1.6'>"
            "점수는 0~100이고 <b>50이면 비교 대상과 같은 수준</b>, 높을수록 낫습니다(데스는 적을수록 높음).<br>"
            "<b>팀</b> = 우리팀의 같은 포지션과 비교한 점수, <b>상대</b> = 상대팀의 같은 포지션과 비교한 점수, 칸의 큰 숫자는 둘의 평균입니다. 같은 포지션이 없으면 '-'.<br>"
            "<b>비중</b>은 그 영웅 유형이 이 지표를 얼마나 중요하게 보는지(합 100%)이고, 최종 점수 = 팀 안 점수 50% + 상대 비교 점수 50%, 각 점수는 지표 점수를 비중대로 더한 값입니다."
            "</p>"
        )
        html += f'<table class="ms-detail"><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>'
        html += f"<p style='opacity:.7;font-size:12px'>{escape(sv.score_basis_label(sv.entries_from_scoreboard_rows(rows(obj.ally), rows(obj.enemy))))}. 영웅을 못 알아본 줄은 순위 계산에서 빠집니다.</p>"
        return mark_safe(html)

    class Media:
        css = {"all": ("chat/admin/matchstat.css",)}

    SAMPLE = 3000

    def history_view(self, request, object_id, extra_context=None):
        """기본 변경 기록(관리자 사이트로 추가한 적이 없어 늘 비어 있다) 대신 이 판을 분석한 스탯창 로그로 보낸다."""
        stat = self.get_object(request, object_id)
        log = ChatLog.objects.filter(turn_id=stat.turn_id, role="AI").first() if stat and stat.turn_id else None
        if log:
            return HttpResponseRedirect(reverse("admin:chat_chatlog_change", args=[log.pk]))
        self.message_user(request, "이 판은 분석 로그와 연결된 기록이 없어요(연결 기능을 넣기 전에 쌓인 판이거나 로그를 지웠어요).", messages.WARNING)
        return HttpResponseRedirect(reverse("admin:chat_matchstat_change", args=[object_id]))

    @admin.display(description="스탯창 분석 로그")
    def analysis_log_link(self, obj):
        log = ChatLog.objects.filter(turn_id=obj.turn_id, role="AI").first() if obj.turn_id else None
        if not log:
            return "연결된 분석 로그가 없어요"
        return format_html('<a href="{}">분석 원본 로그 보기 (크롭·진단 정보)</a>', reverse("admin:chat_chatlog_change", args=[log.pk]))

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def changelist_view(self, request, extra_context=None):
        extra = dict(extra_context or {})
        extra["stats"] = self._summary()
        return super().changelist_view(request, extra)

    def _summary(self):
        from collections import defaultdict

        qs = MatchStat.objects.all()
        total = qs.count()
        if not total:
            return None
        counts = {r: qs.filter(result=r).count() for r in ("win", "loss", "draw")}
        known = sum(counts.values())
        decided = counts["win"] + counts["loss"]

        def bucket(rows, key):
            data = defaultdict(lambda: [0, 0, 0])
            for hero_or_rank, result in rows:
                b = data[hero_or_rank]
                b[0] += 1
                if result in ("win", "loss", "draw"):
                    b[1] += 1
                if result == "win":
                    b[2] += 1
            out = []
            for k, (n, kn, w) in data.items():
                out.append({"label": key(k), "n": n, "known": kn, "rate": round(100 * w / kn, 1) if kn else None, "_k": k})
            return out

        heroes = bucket(qs.exclude(self_hero="").values_list("self_hero", "result"), lambda k: k)
        heroes.sort(key=lambda r: -r["n"])

        sums = {"win": [0, 0, 0], "loss": [0, 0, 0]}
        for ally, enemy, result in qs.filter(result__in=("win", "loss")).values_list("ally", "enemy", "result")[: self.SAMPLE]:
            a = sum(int(p.get("deaths") or 0) for p in ally or [])
            e = sum(int(p.get("deaths") or 0) for p in enemy or [])
            s = sums[result]
            s[0] += 1
            s[1] += a
            s[2] += e

        def avg(result, idx):
            n = sums[result][0]
            return round(sums[result][idx] / n, 1) if n else "-"

        deaths = {"win_ally": avg("win", 1), "loss_ally": avg("loss", 1), "win_enemy": avg("win", 2), "loss_enemy": avg("loss", 2)} if sums["win"][0] or sums["loss"][0] else None
        return {
            "total": total, "with_result": known, "wins": counts["win"], "losses": counts["loss"], "draws": counts["draw"],
            "win_rate": round(100 * counts["win"] / decided, 1) if decided else None,
            "heroes": heroes[:15], "deaths": deaths, "sample": self.SAMPLE,
        }


@register_pending("admin:chat_unsatisfiedchatlog_changelist", "unsatisfied")
def _pending_unsatisfied():
    return UnsatisfiedChatLog.objects.filter(is_resolved=False)


@register_pending("admin:chat_unknownscoreboardlog_changelist", "unknown_scoreboard")
def _pending_unknown():
    return UnknownScoreboardLog.objects.filter(is_resolved=False)


@register_pending("admin:chat_chatopinion_changelist", "chat_opinion")
def _pending_opinion():
    return ChatOpinion.objects.filter(is_resolved=False)


@register_pending_since("admin:chat_errorchatlog_changelist")
def _new_errors(request):
    return ErrorChatLog.objects.filter(created_at__gt=seen_since(request, "error_log")).count()
