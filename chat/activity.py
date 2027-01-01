"""접속 기록의 '무엇을 했는지' 이름 붙이기. 주소와 요청 방식만 보고 정하며 입력한 내용은 담지 않는다."""
import re

# (서비스, 방식, 주소 정규식, 이름). 여기에 없는 요청(주기적 확인·정적 파일 등)은 남기지 않는다.
RULES = [
    ("chat", "POST", r"/chat/api/", "질문"),
    ("chat", "POST", r"/chat/api/scoreboard/", "스탯창 분석"),
    ("chat", "POST", r"/chat/api/scoreboard/batch/", "스탯창 일괄 올리기"),
    ("chat", "POST", r"/chat/api/death/", "죽었어요 버튼"),
    ("chat", "POST", r"/chat/api/match-result/", "승패 기록"),
    ("chat", "POST", r"/chat/api/feedback/", "답변 불만족 보내기"),
    ("chat", "POST", r"/chat/api/opinion/", "의견 보내기"),
    ("chat", "POST", r"/chat/api/sync/(code|link)/", "PC·폰 연결"),
    ("chat", "GET", r"/chat/api/matchups/", "영웅 가이드·상성표 보기"),
]
_COMPILED = [(service, method, re.compile(pattern), label) for service, method, pattern, label in RULES]


def label_for(service, method, path):
    for s, m, pattern, label in _COMPILED:
        if s == service and m == method and pattern.fullmatch(path):
            return label
    return ""
