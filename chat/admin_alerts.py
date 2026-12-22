"""관리자 기기 알림: 사용자가 의견을 보내거나 오류·불만족 답변이 생기면 관리자 기기에 알린다."""
from django.db.models.signals import post_save

from chat import site_push


def _once(kind, label, url, cooldown):
    def handler(sender, instance, created=False, **kwargs):
        if created:
            site_push.notify_staff(kind, label(instance), url, cooldown)

    return handler


def _short(text, n=40):
    return (text or "").replace("\n", " ").strip()[:n]


def _chat_log(sender, instance, created=False, update_fields=None, **kwargs):
    if created and instance.role == "ERROR":
        site_push.notify_staff("chat-error", "새 챗봇 오류가 있어요", "/admin/chat/errorchatlog/", 600)
    elif update_fields and "is_unsatisfied" in update_fields and instance.is_unsatisfied:
        site_push.notify_staff("chat-unsatisfied", "챗봇 답변 불만족 표시: " + _short(instance.feedback_reason), "/admin/chat/unsatisfiedchatlog/", 60)


def connect():
    post_save.connect(_chat_log, sender="chat.ChatLog", dispatch_uid="staff-alert-chatlog")
    post_save.connect(
        _once("chat-opinion", lambda o: "챗봇 의견: " + _short(o.message), "/admin/chat/chatopinion/", 30),
        sender="chat.ChatOpinion", weak=False, dispatch_uid="staff-alert-chat-opinion",
    )
