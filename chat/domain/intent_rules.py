"""메시지 문장만 보고 의도·영웅·역할을 판단하는 규칙 계층(순수 함수).

각 규칙을 둔 배경은 chat_모듈_구조.md 참고.
"""

import logging
import re
from typing import Any, Dict, List, Optional

from chat.graph.state import ChatbotGraphState
from chat.domain.heroes import (
    HERO_ALIASES,
    HERO_TO_ROLE,
    ROLE_HEROES,
    ROLE_LABELS,
    HEROES,
    MAPS,
    find_all_heroes,
    find_first_hero,
    find_map,
    find_side,
    make_role_filter,
    normalize_hero_name,
    hero_mentioned_in_text,
    hero_name_regex,
    strip_hero_mentions,
)

logger = logging.getLogger(__name__)


def _hero_name_variants(hero: Optional[str]) -> set:
    """영웅의 표준 이름과 사용자가 쓸 법한 별칭 표기를 모두 모은다."""
    normalized = normalize_hero_name(hero)
    if not normalized:
        return set()
    names = {normalized}
    for h in HEROES:
        if normalize_hero_name(h) == normalized:
            names.add(h)
    for alias, canonical in HERO_ALIASES.items():
        if canonical == normalized:
            names.add(alias)
    return names


# 조합 나열에서 이름 사이에 들어가는 구분자.
_COMP_LIST_SEPARATOR = r"\s*(?:,|/|랑|이랑|와|과|하고|그리고|\+)?\s*"


def hero_listed_in_ally_comp(hero: Optional[str], text: str) -> bool:
    """그 영웅 이름이 조합 나열의 일부로 등장했는지."""
    normalized = normalize_hero_name(hero)
    if not normalized or not text:
        return False
    mentioned = find_all_heroes(text)
    if len(mentioned) < 2 or normalized not in mentioned:
        return False

    names = _hero_name_variants(normalized)
    # 1인칭 표지가 바로 앞에 붙으면 나열이 아니라 자기 선언이다.
    for name in names:
        if re.search(rf"(?<![가-힣])(?:난|나는|나|저는|제가|내가)\s*{re.escape(name)}", text):
            return False

    other_names = [
        n for other in mentioned if other != normalized
        for n in _hero_name_variants(other)
    ]

    # 등장 위치마다 보고, 나열이 아닌 등장이 하나라도 있으면 False.
    found_any = False
    for name in names:
        for match in re.finditer(hero_name_regex(name), text):
            found_any = True
            prefix = re.sub(rf"{_COMP_LIST_SEPARATOR}$", "", text[: match.start()])
            if not any(prefix.endswith(other) for other in other_names):
                return False
    return found_any


# "X가/이 아니다"류 부정. 자기 선언 패턴보다 먼저 본다.
_SELF_NEGATION_SUFFIX = r"\s*(?:이|가)?\s*아니(?:라|야|고|에요|예요|거든|잖아|다|란|라니까|라구)?"


def hero_negated_as_self(hero: Optional[str], text: str) -> bool:
    """"내가 X가 아니라고"처럼 그 영웅이 자기 영웅이 아니라고 말했는지."""
    normalized = normalize_hero_name(hero)
    if not normalized or not text:
        return False
    return any(
        re.search(rf"{hero_name_regex(name)}{_SELF_NEGATION_SUFFIX}", text)
        for name in _hero_name_variants(normalized)
    )


# "상대는 윈스턴이야", "적 윈스턴이야"처럼 편 표지가 바로 앞에 붙은 이름은 사용자 자신이 아니다.
_OTHER_SIDE_MARKER_BEFORE = re.compile(
    r"(?:상대팀|상대|적팀|적군|적|아군팀|아군|우리팀|우리)\s*(?:은|는|이|가|도|의)?\s*$"
)


def _search_not_side_marked(pattern: str, text: str) -> bool:
    """pattern이 편 표지 없는 자리에서 한 번이라도 맞으면 True(이름 자체가 match의 시작이어야 한다)."""
    return any(not _OTHER_SIDE_MARKER_BEFORE.search(text[: m.start()]) for m in re.finditer(pattern, text))


def hero_mentioned_as_current_hero(hero: Optional[str], text: str) -> bool:
    """그 영웅을 사용자가 직접 플레이한다고 선언했는지(적 언급과 구분)."""
    normalized = normalize_hero_name(hero)
    if not normalized or not text:
        return False
    if hero_negated_as_self(normalized, text):
        return False

    names = _hero_name_variants(normalized)

    for name in names:
        escaped = hero_name_regex(name)
        # 앞에 한글 음절이 없을 때만(영웅 이름 속 음절 오탐 방지).
        if re.search(rf"(?<![가-힣])(?:난|나는|나|저는|제가|내가)\s*{re.escape(name)}", text):
            return True
        if re.search(rf"{escaped}\s*(?:로|으로)\s*(?:플레이|하고|하는|할|가|갈|쓰|쓸|이기|즐기)", text):
            return True
        # 로/으로와 활용형 사이에 다른 명사가 끼는 경우.
        if re.search(
            rf"{escaped}\s*(?:로|으로)\s*[가-힣]{{0,4}}\s*"
            rf"(?:하고|하는|할|해서|하면서|하는데|하다가)",
            text,
        ):
            return True
        # 로/으로 + 진입·공격 동사 + 1인칭 의도(~려고): 가는 쪽이 말하는 사람이다.
        if re.search(
            rf"{escaped}\s*(?:로|으로)\s*[가-힣]{{0,6}}\s*"
            rf"(?:들어가|진입|접근|돌진|덮치|잡|죽이|노리|싸우)[가-힣]*\s*[^,.?!]{{0,15}}?"
            rf"(?:려고|려는데|려다가|고\s*싶)",
            text,
        ):
            return True
        # "X로 Y 막으려면": 다른 영웅을 어떻게 하려는 쪽이 말하는 사람이다("상대 X로"는 제외).
        goal = re.search(
            rf"{escaped}\s*(?:로|으로)\s*([^,.?!\n]{{0,15}}?)(?:막|잡|상대하|견제하|이기|버티|죽이)(?:으려|려)", text
        )
        if goal and not re.search(r"(?:상대|상대팀|적|적팀)(?:가|이|는|은|의)?\s*$", text[:goal.start()]) and any(
            h != normalized for h in find_all_heroes(goal.group(1))
        ):
            return True
        # 목적격 조사(을/를) + 희망/유지 표현.
        if _search_not_side_marked(
            rf"{escaped}\s*(?:을|를)?\s*(?:하고\s*있|하는\s*중|하고\s*싶|하고싶|할\s*거|할건데|"
            rf"쓰고\s*싶|쓰고싶|쓸건데|계속|유지|고정|원챔)",
            text,
        ):
            return True
        # 서술격 조사만 붙는 표현.
        if _search_not_side_marked(rf"{escaped}\s*(?:인데요|인데|이야|이거든|임|입니다|이에요|예요)", text):
            return True
        # 조사 없이 "하다" 활용형만 붙는 표현.
        if _search_not_side_marked(rf"{escaped}\s*(?:하는데요|하는데|할\s*때|하다가)", text):
            return True
        # 로/으로 뒤에 다른 영웅명이 끼는 상대법 질문.
        if any(word in text for word in _STAY_OPERATION_WORDS):
            ro = re.search(rf"{escaped}\s*(?:로|으로)", text)
            enemy_side = ro and re.search(
                r"(?:상대|상대팀|적|적팀)(?:가|이|는|은|의)?\s*$", text[:ro.start()]
            )
            if ro and not enemy_side and any(
                h != normalized for h in find_all_heroes(text[ro.end():])
            ):
                return True
        # 확정 전 고려 표현.
        if re.search(
            rf"{escaped}\s*(?:을|를)?\s*(?:고르면|고를까|고르는\s*게|고르는게|"
            rf"골라도|픽하면|픽할까|선택하면|선택할까)",
            text,
        ):
            return True

    return False


# 캡처 조각을 반대 팀 마커 앞에서 자를 때 쓴다.
_ALLY_TEAM_MARKERS = ["우리팀", "아군", "우리는", "우리가"]
_ENEMY_TEAM_MARKERS = ["상대팀", "상대는", "상대가", "상대", "적은", "적팀은"]


def _truncate_before_markers(chunk: str, markers: List[str]) -> str:
    cut = len(chunk)
    for marker in markers:
        idx = chunk.find(marker)
        if idx != -1:
            cut = min(cut, idx)
    return chunk[:cut]


def extract_enemy_team(text: str) -> List[str]:
    patterns = [
        r"상대팀\s*조합은\s*([가-힣A-Za-z0-9\.,\s]+)",
        r"상대팀은\s*([가-힣A-Za-z0-9\.,\s]+)",
        r"상대가\s*([가-힣A-Za-z0-9\.,\s]+)",
        r"상대는\s*([가-힣A-Za-z0-9\.,\s]+)",
        r"상대\s*조합은\s*([가-힣A-Za-z0-9\.,\s]+)",
        r"적은\s*([가-힣A-Za-z0-9\.,\s]+)",
        r"적팀은\s*([가-힣A-Za-z0-9\.,\s]+)",
    ]
    for pattern in patterns:
        match = re.search(pattern, text)
        if not match:
            continue
        chunk = _truncate_before_markers(match.group(1), _ALLY_TEAM_MARKERS)
        heroes = find_all_heroes(chunk)
        if heroes:
            return heroes
    return []


def extract_ally_team(text: str) -> List[str]:
    patterns = [
        r"우리팀\s*조합은\s*([가-힣A-Za-z0-9\.,\s]+)",
        r"우리팀은\s*([가-힣A-Za-z0-9\.,\s]+)",
        r"우리\s*조합은\s*([가-힣A-Za-z0-9\.,\s]+)",
        r"아군\s*조합은\s*([가-힣A-Za-z0-9\.,\s]+)",
        r"아군은\s*([가-힣A-Za-z0-9\.,\s]+)",
    ]
    for pattern in patterns:
        match = re.search(pattern, text)
        if not match:
            continue
        chunk = _truncate_before_markers(match.group(1), _ENEMY_TEAM_MARKERS)
        heroes = find_all_heroes(chunk)
        if heroes:
            return heroes
    return _bare_ally_list_before_self(text)


# 문장 맨 앞의 영웅 나열 뒤에 "인데 난/나는 …"이 오면 그 나열은 사용자 팀이다("오리사 솔저 시온 메르시 인데 난 뭘할까").
_BARE_LIST_BEFORE_SELF_RE = re.compile(
    r"^\s*([가-힣A-Za-z0-9\.,\s]+?)\s*(?:인데요?|이고|이에요|예요)\s*(?:난|나는|내가|저는|제가)(?![가-힣])"
)


def _bare_ally_list_before_self(text: str) -> List[str]:
    match = _BARE_LIST_BEFORE_SELF_RE.search(text or "")
    if not match:
        return []
    tokens = [t for t in re.split(r"[\s,]+", match.group(1)) if t]
    if len(tokens) < 3 or not all(find_all_heroes(t) for t in tokens):
        return []
    return find_all_heroes(match.group(1))


# 조합 평가 질문과 추천 요청 질문을 가르는 표현.
_COMPOSITION_RECOMMEND_REQUEST_WORDS = (
    "추천", "뭐 하면", "뭘 하면", "뭘 해야", "뭐 해야", "뭐가 좋을까", "뭐로 하면",
    "골라야", "고를까", "고르면", "선택하는", "선택하면", "선택해야",
    "누구를 고르", "누구 고르", "누구를 선택", "누구 선택", "누구를 뽑", "누구 뽑",
)

# "의문사 + (조사) + 고르는 동사" 구조.
_COMPOSITION_RECOMMEND_REQUEST_PATTERN = re.compile(
    r"(뭐|뭘|무엇|누구|누굴|어떤\s*영웅|무슨\s*영웅|어떤\s*거|어느\s*영웅)"
    r"\s*(을|를|로|으로|가)?\s*"
    r"(하면|할까|해야|하지|하는\s*게|골라|고르|고를|선택|뽑|픽|가면|갈까|잡으면"
    # 교체 표현도 추천 요청이다.
    r"|바꾸|바꿔|바꿀|교체|갈아)"
)


def wants_composition_recommendation(message: str) -> bool:
    if any(w in message for w in _COMPOSITION_RECOMMEND_REQUEST_WORDS):
        return True
    if is_pick_request(message):
        return True
    return bool(_COMPOSITION_RECOMMEND_REQUEST_PATTERN.search(message))


_PICK_ROLE_NOUNS = {"탱커": "tank", "딜러": "damage", "힐러": "support", "영웅": None}
# "꾸밈말 + 역할 명사 + (조사) + 의문사/추천" 구조.
_PICK_ROLE_JOIN = r"\s*(?:랑|이랑|와|과|하고|이나|나|,|/|\+)\s*"
_PICK_QUESTION_RE = re.compile(
    r"(\S+)\s*(탱커|딜러|힐러|영웅)((?:" + _PICK_ROLE_JOIN + r"(?:탱커|딜러|힐러))*)"
    r"\s*(은|는|이|가|을|를|으로|로)?\s*(뭐|뭘|무엇|누구|누가|추천|알려|말해)"
)


# "탱커 뭐 하지?"처럼 꾸밈말 없이 역할을 대고 고를 영웅을 묻는 구조(편을 가리키는 말이 앞에 있으면 제외).
_BARE_ROLE_PICK_RE = re.compile(
    r"(?:^|(?<!상대)(?<!우리)(?<!아군)(?<!팀)(?<!적)\s)()(탱커|딜러|힐러)(?:은|는)?\s*"
    r"(?:뭐|뭘|누구|누굴)\s*(?:가|를|을|로)?\s*(?:하지|할까|하면\s*좋|고르|골라|뽑|픽|좋아|좋을|좋지|맞아|맞을)"
)


def _ends_with_nieun(word: str) -> bool:
    last = word[-1] if word else ""
    return "가" <= last <= "힣" and (ord(last) - 0xAC00) % 28 == 4


# 의문 꾸밈말이 붙으면 뒤 표현과 상관없이 픽 질문이다("어떤 힐러가 좋아?").
_WHICH_ROLE_RE = re.compile(r"(어떤|무슨|어느)\s*(탱커|딜러|힐러|영웅)")


def _pick_question_match(message: str):
    which = _WHICH_ROLE_RE.search(message)
    if which:
        return which
    for match in _PICK_QUESTION_RE.finditer(message):
        if _ends_with_nieun(match.group(1)):
            return match
    return _BARE_ROLE_PICK_RE.search(message)


def is_pick_request(message: str) -> bool:
    """"잘 어울리는 딜러는 뭐야?"처럼 영웅 픽을 골라달라는 질문인지."""
    return _pick_question_match(message or "") is not None


_OTHER_HERO_REQUEST_RE = re.compile(
    r"(다른|딴|새로운)\s*(탱커|딜러|힐러|영웅|픽)\s*(은|는|이|가|으로|로)?\s*(없|추천|알려|뭐|뭘|있|해볼|써볼|바꿔|갈아)"
    r"|(바꿀|갈아탈|교체할)\s*(만한|수 있는)?\s*(탱커|딜러|힐러|영웅)"
)


def is_other_hero_request(message: str) -> bool:
    """"다른 영웅은 없어?"처럼 지금 영웅 대신 쓸 영웅을 구하는 질문인지."""
    return bool(_OTHER_HERO_REQUEST_RE.search(message or ""))


# "독트린이나 키리코로 겐지에게 대응하는 방법은 없어?"처럼 이름을 댄 영웅으로 상대하는 법을 묻는 표현.
_NAMED_HERO_HOWTO_RE = re.compile(
    r"(으로|로|이나|나|라면|으로는|로는)\s*[^?]{0,20}?(대응|상대|잡|이기|막|카운터)[^?]{0,8}?(방법|법|수)"
)


def is_named_hero_howto_question(message: str) -> bool:
    """영웅을 댄 채 그 영웅으로 상대하는 방법을 묻는 질문인지(추천을 구하는 질문은 제외)."""
    text = message or ""
    return bool(_NAMED_HERO_HOWTO_RE.search(text)) and bool(find_all_heroes(text)) and not is_pick_request(text) and not is_other_hero_request(text)


# 조건에 맞는 영웅을 빠짐없이 묻는 표현("뭐가 있어", "누가 있어", "누구누구").
_HERO_ENUMERATION_RE = re.compile(r"(뭐|무엇|누가|누구)\s*(가|이)?\s*있|누구\s*누구|다\s*알려|말해|전부|모두")


def is_hero_enumeration_request(message: str) -> bool:
    """픽 질문 중 몇 명을 골라달라는 게 아니라 조건에 맞는 영웅을 모두 묻는 질문인지."""
    return is_pick_request(message) and bool(_HERO_ENUMERATION_RE.search(message or ""))


def requested_pick_role(message: str) -> Optional[str]:
    """픽 질문이 요구한 역할(탱커/딜러/힐러, 둘 이상이면 복합 필터). "영웅"이면 None."""
    match = _pick_question_match(message or "")
    if not match:
        return None
    roles = [_PICK_ROLE_NOUNS.get(match.group(2))]
    if match.re is _PICK_QUESTION_RE:
        roles += [_PICK_ROLE_NOUNS[w] for w in re.findall(r"탱커|딜러|힐러", match.group(3) or "")]
    roles = list(dict.fromkeys(r for r in roles if r))
    if not roles:
        return None
    return roles[0] if len(roles) == 1 else make_role_filter(roles)


# 조합을 다시 나열하지 않고 추천만 재요청하는 질문.
def is_composition_reask(message: str) -> bool:
    if "조합" not in message:
        return False
    return wants_composition_recommendation(message)


# 이름을 댄 아군 중 누구에게 스킬을 쓸지 묻는 질문("누구한테 나노를 줘?").
_ALLY_TARGET_CHOICE_RE = re.compile(
    r"(누구\s*(한테|에게|를|부터)|누굴)\s*(먼저\s*)?[^?\n]{0,15}?"
    r"(주|줘|쓰|써|걸|붙|넣|살리|살려|지키|지켜|케어|보호|힐|묶)"
)
_PICK_VERB_WORDS = ("추천", "골라", "고르", "픽", "뽑", "바꿔", "교체")


def asks_skill_recipient(message: str) -> bool:
    """스킬을 누구에게 쓸지 묻는 질문인지(대상 후보가 아군인지 상대인지는 따로 본다)."""
    if not message or any(w in message for w in _PICK_VERB_WORDS):
        return False
    return bool(_ALLY_TARGET_CHOICE_RE.search(message))


def is_ally_target_choice_question(message: str) -> bool:
    return asks_skill_recipient(message) and len(find_all_heroes(message)) >= 2


# 대상 후보를 이름 대신 "아군"으로 가리키는 표현("아군 누구한테", "우리팀 누구").
_ALLY_WORDS = ("아군", "우리팀", "우리 팀", "팀원", "같은 팀")


def mentions_ally_word(message: str) -> bool:
    return any(w in (message or "") for w in _ALLY_WORDS)


# 영웅의 스킬·궁극기·특전을 가리키는 표현.
_HERO_KIT_PATTERN = re.compile(
    r"궁(?!금|합)|스킬|특전|퍼크|좌클|우클|쉬프트|시프트"
    r"|(?<![A-Za-z])(?:[QqEe]|[Ss]hift)(?![A-Za-z])"
)


def mentions_hero_kit(message: str) -> bool:
    return bool(message and _HERO_KIT_PATTERN.search(message))


# 아군의 실제 활약을 비교해달라는 질문.
_PERFORMANCE_COMPARISON_PATTERN = re.compile(
    r"누(가|구)\s*(더|제일|가장)?\s*(잘\s*(했|하|한)|못\s*(했|하|한)|나은|나아|잘함|못함)"
    # 이름 없이 순서만 묻는 팀 순위 질문("잘한 순서 알려줘", "순위 매겨줘").
    r"|(잘|못)\s*한\s*(순|사람|영웅|팀원)|(?<!우선)순위|등수|랭킹|mvp",
    re.IGNORECASE,
)


def is_performance_comparison_question(message: str) -> bool:
    return bool(_PERFORMANCE_COMPARISON_PATTERN.search(message))


def find_performance_comparison_heroes(text: str) -> List[str]:
    """비교 질문에 등장한 영웅들을 ally_team 후보로 뽑는다(규칙 기반 폴백)."""
    if any(word in text for word in ADVERSARIAL_SIGNAL_WORDS):
        return []
    if not is_performance_comparison_question(text):
        return []
    return find_all_heroes(text)


# 인원수별 역할 정원(최소, 최대).
ROSTER_ROLE_RANGES = {
    5: {"tank": (1, 1), "damage": (2, 2), "support": (2, 2)},
    6: {"tank": (1, 2), "damage": (2, 3), "support": (2, 2)},
}

# 현재 패치 메타의 팀 인원수 기본값. 관리자 페이지 설정(SiteSetting)이 있으면 그 값이 이긴다.
# 다른 곳에 5나 6을 직접 쓰지 말고 current_meta_roster_size()를 거쳐라(chat_모듈_구조.md 참고).
CURRENT_META_ROSTER_SIZE = 5

# 관리자 설정을 읽는 함수(chat 앱이 시작할 때 등록한다). 이 모듈은 DB를 모른다.
_meta_roster_provider = None


def set_meta_roster_provider(provider) -> None:
    global _meta_roster_provider
    _meta_roster_provider = provider


def current_meta_roster_size() -> int:
    """지금 메타의 인원수: 관리자 설정, 없으면 CURRENT_META_ROSTER_SIZE."""
    if _meta_roster_provider is not None:
        try:
            value = _meta_roster_provider()
        except Exception:
            value = None
        if value in ROSTER_ROLE_RANGES:
            return value
    return CURRENT_META_ROSTER_SIZE

# 아군 조합을 역할 좁히기에 쓸 수 있는 유효 기간.
ROLE_NARROWING_MAX_AGE_SECONDS = 5 * 60

# 인원수 선언 패턴. 숫자 사이에 대/vs/v/: 를 허용.
_ROSTER_SIZE_PATTERN = re.compile(r"(?<![0-9])([56])\s*(?:대|vs|VS|v|V|:)\s*([56])(?![0-9])")


def detect_roster_size(text: str) -> Optional[int]:
    """사용자가 직접 밝힌 팀 인원수(5 또는 6). 양쪽 숫자가 같을 때만 인정한다."""
    if not text:
        return None
    match = _ROSTER_SIZE_PATTERN.search(text)
    if not match or match.group(1) != match.group(2):
        return None
    return int(match.group(1))


def resolve_roster_size(declared: Optional[int]) -> int:
    """이번 답변에 적용할 인원수. 밝힌 값이 없으면 현재 메타."""
    if declared in ROSTER_ROLE_RANGES:
        return declared
    return current_meta_roster_size()


def two_tanks_allowed(roster_size: Optional[int] = None) -> bool:
    """이 인원수 규격에서 탱커 둘이 한 팀에 설 수 있는지(5대5는 불가)."""
    return ROSTER_ROLE_RANGES[resolve_roster_size(roster_size)]["tank"][1] >= 2


def is_tank_pair(hero: Optional[str], other: Optional[str]) -> bool:
    return HERO_TO_ROLE.get(hero) == "tank" and HERO_TO_ROLE.get(other) == "tank"


# 같은 팀에서 함께 할 영웅을 묻는 표현(교체 추천과 구분한다).
_PARTNER_QUESTION_RE = re.compile(r"(?:같이|함께)\s*(?:하면|할|쓰면|쓸|플레이|하기)|궁합|잘\s*맞|어울리|시너지")


def asks_partner_for_self(message: str, current_hero: Optional[str]) -> bool:
    """내 영웅을 밝히고 같은 팀에서 함께 할 영웅을 묻는 질문인지."""
    return bool(current_hero and message and _PARTNER_QUESTION_RE.search(message))


def partner_open_roles(current_hero: Optional[str], ally_team: List[str], roster_size: Optional[int] = None) -> List[str]:
    """내 영웅과 아군을 넣고도 인원수 규격상 자리가 남는 역할."""
    ranges = ROSTER_ROLE_RANGES[resolve_roster_size(roster_size)]
    taken = [HERO_TO_ROLE.get(h) for h in dict.fromkeys([current_hero, *(ally_team or [])]) if h]
    return [role for role in ROLE_HEROES if taken.count(role) < ranges[role][1]]


def alternate_roster_size(roster_size: Optional[int] = None) -> int:
    """지금 적용 중인 인원수의 반대쪽(5↔6). 정정 버튼용."""
    return 5 if resolve_roster_size(roster_size) == 6 else 6


def roster_size_label(roster_size: int) -> str:
    """인원수를 "5대5" 형태의 라벨로."""
    return f"{roster_size}대{roster_size}"


def roster_size_button_label(roster_size: int) -> str:
    """정정 버튼 라벨(받침 유무에 따라 조사가 달라진다)."""
    suffix = "예요" if roster_size == 5 else "이에요"
    return f"{roster_size_label(roster_size)}{suffix}"


def roster_role_quota_text(roster_size: int) -> str:
    """프롬프트에 넣는 역할 정원 설명."""
    ranges = ROSTER_ROLE_RANGES.get(roster_size) or ROSTER_ROLE_RANGES[current_meta_roster_size()]
    parts = []
    for role in ROLE_HEROES:
        low, high = ranges[role]
        count = f"{low}명" if low == high else f"{low}~{high}명"
        parts.append(f"{ROLE_LABELS[role]} {count}")
    return ", ".join(parts)

# 예전 이름(5대5 기준). 새 코드는 ROSTER_ROLE_RANGES를 쓴다.
TEAM_COMP_ROLE_QUOTA = {"tank": 1, "damage": 2, "support": 2}


def count_roles(heroes: List[str]) -> Dict[str, int]:
    """영웅 목록을 역할별 인원수로 센다(역할을 모르는 이름은 무시)."""
    counts = {"tank": 0, "damage": 0, "support": 0}
    for hero in heroes or []:
        role = HERO_TO_ROLE.get(normalize_hero_name(hero))
        if role in counts:
            counts[role] += 1
    return counts


def _fits_roster(counts: Dict[str, int], roster_size: int) -> bool:
    """이미 확정된 인원수가 그 인원수 규격의 상한을 넘지 않는지."""
    ranges = ROSTER_ROLE_RANGES[roster_size]
    return all(counts[role] <= ranges[role][1] for role in counts)


def _can_complete(counts: Dict[str, int], unknown: int, roster_size: int) -> bool:
    """확정 인원 + 미지의 팀원 `unknown`명으로 유효한 조합을 만들 수 있는가."""
    if unknown < 0:
        return False
    ranges = ROSTER_ROLE_RANGES[roster_size]
    room = sum(max(0, ranges[role][1] - counts[role]) for role in counts)
    shortage = sum(max(0, ranges[role][0] - counts[role]) for role in counts)
    return shortage <= unknown <= room


def analyze_team_comp(
    ally_heroes: List[str], roster_size: Optional[int] = None
) -> Dict[str, Any]:
    """사용자가 말한 아군 조합으로 "사용자가 맡을 수 있는 역할"을 좁힌다.

    반환:
        roster_size      팀 인원수(5 또는 6)
        counts           역할별 확정 인원수
        known_count      역할을 알아낸 아군 수
        candidate_roles  사용자가 맡을 수 있는 역할 목록(좁히지 못하면 3개 전부)
        is_last_slot     사용자 자리가 마지막 한 자리인지(미지의 팀원이 없음)
        is_full_roster   말한 아군만으로 이미 정원이 찬 조합인지(사용자 자리 없음)
    """
    counts = count_roles(ally_heroes)
    known_count = sum(counts.values())

    roster_size = resolve_roster_size(roster_size)

    # 말한 아군만으로 정원이 찼으면 사용자가 채울 자리가 없다.
    full_roster = len(ally_heroes or []) >= roster_size

    # 사용자 자리를 뺀, 아직 정체를 모르는 팀원 수.
    unknown_teammates = roster_size - 1 - known_count

    candidate_roles = []
    for role in ROLE_HEROES:
        assumed = dict(counts)
        assumed[role] += 1
        if not _fits_roster(assumed, roster_size):
            continue
        if not _can_complete(assumed, unknown_teammates, roster_size):
            continue
        candidate_roles.append(role)

    if not candidate_roles:
        # 규격에 안 맞는 조합이면 좁히지 않는다.
        candidate_roles = list(ROLE_HEROES)

    return {
        "roster_size": roster_size,
        "counts": counts,
        "known_count": known_count,
        "candidate_roles": candidate_roles,
        "is_last_slot": unknown_teammates <= 0,
        "is_full_roster": full_roster,
    }


def can_be_roster_size(ally_heroes: List[str], roster_size: int) -> bool:
    """말한 아군 조합이 그 인원수 규격으로도 성립할 수 있는가(정정 버튼 표시용)."""
    if roster_size not in ROSTER_ROLE_RANGES:
        return False
    if len(ally_heroes or []) >= roster_size:
        return False
    return _fits_roster(count_roles(ally_heroes), roster_size)


def infer_missing_role_from_team_comp(ally_heroes: List[str]) -> Optional[str]:
    """아군 조합으로 사용자 역할이 하나로 확정될 때만 그 역할을 돌려준다."""
    if not ally_heroes:
        return None

    analysis = analyze_team_comp(ally_heroes)
    candidates = analysis["candidate_roles"]
    return candidates[0] if len(candidates) == 1 else None


def detect_stat_input(message: str) -> bool:
    stat_keywords = ["킬", "데스", "딜", "힐", "도움", "어시", "사망", "피해", "치유"]
    has_keyword = any(kw in message for kw in stat_keywords)
    has_number = bool(re.search(r"\d{2,}", message))
    return has_keyword and has_number

def detect_wants_to_keep_hero(text: str) -> bool:
    """사용자가 특정 영웅을 바꾸기보다 계속 하고 싶어하는 표현인지 판단한다."""

    hero = find_first_hero(text)
    if not hero:
        return False
    if hero == find_enemy_mentioned_hero(text):
        return False

    # 띄어쓰기를 없애고 검사한다.
    compact = re.sub(r"\s+", "", text)

    keep_patterns = [
        r"(하고싶|하고싶어|해보고싶|쓰고싶|쓸거|쓸건데|할거|할건데)",
        r"(계속|유지|고정|원챔|포기안|안바꾸|바꾸지않)",
        r"(이기고싶|이기면서|즐기고싶|즐기면서)",
        r"(해도돼|해도될까|가능할까|괜찮을까)",
        # 확정 전 고려 표현(LLM이 영웅을 못 찾았을 때의 폴백).
        r"(고르면|고를까|고르는게|골라도|픽하면|픽할까|선택하면|선택할까)",
    ]

    return any(re.search(pattern, compact) for pattern in keep_patterns)


# counter는 카운터/상성 "목록" 요청일 때만, 상대법류 표현은 stay로 간다.
_COUNTER_LIST_WORDS = ["카운터", "상성", "상대하기 어려운", "상대하기 쉬운"]
_STAY_OPERATION_WORDS = ["상대법", "어떻게 상대", "어떻게 잡", "어떻게 막", "파훼", "대처", "견제"]

_SITUATION_PATTERNS = [
    re.compile(r"압박"),
    re.compile(r"계속.{0,10}(물어|물고|죽어|죽는|터져|터지)"),
    re.compile(r"뒤가\s*터"),
    re.compile(r"못\s*막겠"),
    re.compile(r"힘들어"),
]


def detect_stay_with_named_hero(text: str) -> bool:
    """(자기 영웅)로 + 상대법류 표현 = 영웅을 유지한 채 상대법을 묻는 질문."""
    if not any(word in text for word in _STAY_OPERATION_WORDS):
        return False

    names = list(HEROES) + list(HERO_ALIASES.keys())
    for name in names:
        if re.search(rf"{hero_name_regex(name)}\s*(?:로|으로)", text):
            return True
    return False


def detect_situation(text: str) -> bool:
    """인게임에서 겪는 위기/압박 상황을 토로하는 표현인지."""
    return any(pattern.search(text) for pattern in _SITUATION_PATTERNS)


_SWAP_TRIGGER_PATTERN = re.compile(r"말고|다른\s*영웅|바꾸|바꿀|바꿔|교체|변경|픽\s*추천")

# 영웅 이름을 생략한 후속 질문의 단서. 이런 질문만 이전 턴 값을 이어받는다.
_ELLIPSIS_FOLLOWUP_WORDS = [
    "플레이", "운영", "스킬", "포지션", "타이밍", "궁", "굴리", "굴려", "특전", "퍼크",
]
_ELLIPSIS_FOLLOWUP_MAP_PATTERN = re.compile(r"어떤\s*맵|맵에서")


# 특전 질문 판정(단어 등장만으로 충분하다).
_PERK_QUESTION_PATTERN = re.compile(r"특전|퍼크|perk", re.IGNORECASE)


# 어디에 서는지를 묻는 질문(포지션·위치 선정·자리 잡기).
_POSITION_QUESTION_PATTERN = re.compile(
    r"포지션|위치\s*(?:선정|를\s*잡|는\s*어디|잡)|자리\s*(?:를|는)?\s*(?:잡|선정)|어디(?:에|서)\s*(?:서야|서서|있어야|싸워)"
)


def is_position_question(message: str) -> bool:
    if not message:
        return False
    return bool(_POSITION_QUESTION_PATTERN.search(message))


# 스킬을 잇는 연계·콤보를 묻는 질문.
_COMBO_QUESTION_PATTERN = re.compile(r"연계|콤보|컴보|연속기")


def is_combo_question(message: str) -> bool:
    if not message:
        return False
    return bool(_COMBO_QUESTION_PATTERN.search(message))


def synergy_pair_ally(
    message: str, current_hero: Optional[str], ally_team: List[str], enemy_named: bool,
) -> Optional[str]:
    """내 영웅으로 이번 메시지에 말한 아군 한 명과 어떻게 맞출지 묻는 질문이면 그 아군."""
    if not current_hero or enemy_named or is_pick_request(message):
        return None
    named = set(find_all_heroes(message or ""))
    allies = [h for h in (ally_team or []) if h != current_hero and h in named]
    return allies[0] if len(allies) == 1 else None


def is_perk_question(message: str) -> bool:
    if not message:
        return False
    return bool(_PERK_QUESTION_PATTERN.search(message))


# 우선 타겟 질문. 순위 질문과 겹치지 않게 먼저/우선/노리다 계열을 반드시 요구한다.
_TARGET_PRIORITY_PATTERNS = [
    re.compile(r"(?:누구|누굴|누구를|어떤\s*영웅)\s*부터"),
    re.compile(r"(?:누구|누굴|누구를|어떤\s*영웅)[^.?!]{0,12}(?:먼저|우선)"),
    re.compile(r"(?:먼저|우선)[^.?!]{0,10}(?:노려|노리|잡|짜르|자르|끊|처리|죽|녹)"),
    re.compile(r"우선\s*순위"),
    re.compile(r"포커싱|포커스|집중\s*공격|집중\s*포화"),
]


def is_target_priority_question(message: str) -> bool:
    """상대 조합에서 누구부터 노릴지 묻는 질문인지."""
    if not message:
        return False
    return any(pattern.search(message) for pattern in _TARGET_PRIORITY_PATTERNS)


def is_ellipsis_followup(text: str) -> bool:
    if find_all_heroes(text):
        return False
    # 맵을 언급한 질문은 그 자체로 완결된 질문이다.
    if find_map(text):
        return False
    if any(word in text for word in _ELLIPSIS_FOLLOWUP_WORDS):
        return True
    return bool(_ELLIPSIS_FOLLOWUP_MAP_PATTERN.search(text))


def infer_intent_by_rule(message: str, context: Dict[str, Any]) -> str:
    text = message.strip()

    # 1. swap: 교체 의도가 명확한 표현. 단 부정형은 stay로 처리.
    if _SWAP_TRIGGER_PATTERN.search(text):
        compact = re.sub(r"\s+", "", text)

        if any(word in compact for word in ["안바꾸", "바꾸지않", "그대로", "유지", "고정"]):
            return "stay"

        return "swap"

    # 2. situation: 위기/압박 토로. 3번보다 먼저 봐야 "계속"이 stay로 새지 않는다.
    if detect_situation(text):
        return "situation"

    # 3. stay: 영웅 유지 의사.
    if detect_wants_to_keep_hero(text):
        return "stay"

    # 4. stay: 영웅을 유지한 채 상대법 문의.
    if detect_stay_with_named_hero(text):
        return "stay"

    # 5. counter: 카운터/상성 목록 요청.
    if any(word in text for word in _COUNTER_LIST_WORDS):
        return "counter"

    # 6. 유지 의도
    if any(word in text for word in ["계속 쓰고", "계속 하고", "유지", "그 영웅", "현재 영웅", "내가 계속"]):
        return "stay"

    # 6-2. stay: 영웅 이름 없이 상대하는 법을 묻는 말("상대 다이브 대처법 알려줘").
    if re.search(r"상대", text) and re.search(r"대처|상대하는\s*법|상대법", text):
        return "stay"

    # 7. 플레이 개선 의도
    if any(word in text for word in ["딜량", "데스", "킬", "스탯", "어떻게 플레이", "어떻게 해야", "운영", "잘하는 법", "어떻게 활용"]):
        return "performance_improve"
    if re.search(r"플레이.{0,4}어떻게", text):
        return "performance_improve"
    # 스킬을 누구에게 쓸지 묻는 질문은 그 스킬을 쓰는 플레이 질문이다.
    if asks_skill_recipient(text):
        return "performance_improve"

    # 8. 맵 전략 의도
    if any(word in text for word in ["맵", "공격", "수비", "거점"] + MAPS):
        return "map_strategy"

    if detect_stat_input(text):
        return "performance_improve"

    # 이전 intent는 생략형 후속 질문일 때만 참고한다.
    if is_ellipsis_followup(text):
        previous_intent = context.get("last_intent")
        if previous_intent in ["counter", "stay", "swap", "performance_improve", "map_strategy", "situation"]:
            return previous_intent

    return "general"


# 상대 영웅을 가리키는 패턴(infer_current_hero도 제외 목록으로 공유한다).
# _NARROWING_FILLER는 조사와 동사 사이 부사를 허용한다.
_NARROWING_FILLER = r"(?:\s*(?:일단|우선|먼저|이번엔|반드시|꼭|그냥))?"

ENEMY_MENTION_PATTERNS = [
    r"([가-힣A-Za-z0-9\.]+)[이가]\s*(?:우리\s*팀|아군|힐러|팀원)",
    r"([가-힣A-Za-z0-9\.]+)\s*때문에",
    rf"([가-힣A-Za-z0-9\.]+)[을를]?{_NARROWING_FILLER}\s*카운터",
    rf"([가-힣A-Za-z0-9\.]+)[을를]?{_NARROWING_FILLER}\s*견제",
    rf"([가-힣A-Za-z0-9\.]+)[을를]?{_NARROWING_FILLER}\s*잡",
    rf"([가-힣A-Za-z0-9\.]+)[을를]?{_NARROWING_FILLER}\s*막",
    rf"([가-힣A-Za-z0-9\.]+)[을를]?{_NARROWING_FILLER}\s*처리",
    r"상대[가은는]?\s*([가-힣A-Za-z0-9\.]+)",
    r"상대\s*([가-힣A-Za-z0-9\.]+)",
    r"(?<![가-힣])적(?:군|팀)?[은는이가]?\s*([가-힣A-Za-z0-9\.]+)",
]

# 역할로만 카운터 대상을 좁히는 경우.
ENEMY_ROLE_FOCUS_WORDS = {"탱커": "tank", "딜러": "damage", "힐러": "support"}
ENEMY_ROLE_FOCUS_LABELS = {"tank": "상대 탱커", "damage": "상대 딜러", "support": "상대 힐러"}
ENEMY_ROLE_FOCUS_PATTERN = re.compile(
    rf"상대\s*(탱커|딜러|힐러){_NARROWING_FILLER}\s*(?:카운터|견제|잡|막|처리)"
)


def find_enemy_role_focus(text: str) -> Optional[str]:
    match = ENEMY_ROLE_FOCUS_PATTERN.search(text)
    if not match:
        return None
    return ENEMY_ROLE_FOCUS_WORDS.get(match.group(1))


def normalize_hero_candidate(candidate: Optional[str]) -> Optional[str]:
    if not candidate:
        return None

    valid_heroes = {normalize_hero_name(h) for h in HEROES}
    cleaned = candidate.strip()
    normalized = normalize_hero_name(cleaned)
    if normalized in valid_heroes:
        return normalized

    # 캡처에 딸려온 조사를 떼어낸다(긴 조사부터).
    for suffix in ["이랑", "랑", "과", "와", "이", "가", "은", "는", "을", "를", "도", "만"]:
        if cleaned.endswith(suffix):
            normalized = normalize_hero_name(cleaned[:-len(suffix)].strip())
            if normalized in valid_heroes:
                return normalized

    return None


# 아군 판정 함수들이 공유하는 적대 신호(있으면 아군으로 보지 않는다).
ADVERSARIAL_SIGNAL_WORDS = ["상대", "카운터", "견제", "때문에"]

_SELF_COMPARISON_PATTERN = re.compile(
    r"([가-힣A-Za-z0-9\.]+)(?:이랑|랑|과|와)\s*"
    r"([가-힣A-Za-z0-9\.]+)(?:이랑|랑|과|와)?\s*둘\s*다"
)


def find_self_comparison_heroes(text: str) -> List[str]:
    if any(word in text for word in ADVERSARIAL_SIGNAL_WORDS):
        return []
    match = _SELF_COMPARISON_PATTERN.search(text)
    if not match:
        return []
    heroes = []
    for raw in match.groups():
        normalized = normalize_hero_candidate(raw)
        if normalized and normalized not in heroes:
            heroes.append(normalized)
    return heroes


# 동료의 역할 수행을 불만하는 문장의 영웅은 아군이다.
_ALLY_COMPLAINT_PATTERN = re.compile(
    r"([가-힣A-Za-z0-9\.]+)[이가]\s*(?:힐|케어|탱킹|딜|나를)[^.!?\n]{0,10}(?:안|못|않)"
)


def find_ally_complaint_hero(text: str) -> Optional[str]:
    match = _ALLY_COMPLAINT_PATTERN.search(text)
    if not match:
        return None
    candidate = normalize_hero_candidate(match.group(1))
    if not candidate:
        return None
    if re.search(r"(?:상대|적)\s*$", text[:match.start(1)]):
        return None
    return candidate


# 시너지를 묻는 문장의 영웅은 아군이다.
_SYNERGY_WORDS = [
    "조합", "시너지", "궁합", "같이 쓰면", "같이 하면", "같이 할 때",
    "함께 쓰면", "함께 하면", "랑 할 때", "이랑 할 때",
]


def find_synergy_ally_heroes(text: str) -> List[str]:
    if any(word in text for word in ADVERSARIAL_SIGNAL_WORDS):
        return []
    if not any(word in text for word in _SYNERGY_WORDS):
        return []
    return find_all_heroes(text)


def find_enemy_mentioned_hero(text: str) -> Optional[str]:
    for pattern in ENEMY_MENTION_PATTERNS:
        for match in re.finditer(pattern, text):
            candidate = normalize_hero_candidate(match.group(1))
            if candidate:
                return candidate
    return None


# 사용법을 묻는 질문의 영웅은 상대가 아니라 설명 대상이다.
_HERO_USAGE_GUIDE_WORDS = ["활용법", "운영법", "사용법", "쓰는 법", "다루는 법", "활용"]


def is_hero_usage_guide_question(text: str) -> bool:
    return bool(
        find_map(text)
        and any(word in text for word in _HERO_USAGE_GUIDE_WORDS)
        and find_all_heroes(text)
    )


# 이름만 나온 영웅을 상대로 추측하지 않는 intent(플레이·운영 질문).
TOPIC_HERO_INTENTS = ("performance_improve", "general", "map_strategy")


def infer_target_enemy(message: str, context: Dict[str, Any], intent: str) -> Optional[str]:
    text = message.strip()
    current_hero = normalize_hero_name(context.get("current_hero"))

    # 상대를 여럿 나열만 한 문장은 특정 대상을 정하지 않는다(첫 영웅은 대상이 아니라 나열 순서일 뿐이다).
    if len(context.get("enemy_team_this_turn") or extract_enemy_team(text)) >= 2:
        return None

    enemy_mentioned = find_enemy_mentioned_hero(text)
    if enemy_mentioned and enemy_mentioned != current_hero:
        return enemy_mentioned

    if intent == "swap":
        new_situation = bool(find_map(text) or find_side(text) or extract_enemy_team(text))
        return None if new_situation else context.get("target_enemy")

    if is_hero_usage_guide_question(text):
        return None

    # 플레이·운영을 묻는 질문에 이름만 나온 영웅은 주제 영웅이지 상대가 아니다.
    if intent in TOPIC_HERO_INTENTS:
        new_situation = bool(find_map(text) or find_side(text) or extract_enemy_team(text))
        return None if new_situation or find_all_heroes(text) else context.get("target_enemy")

    # 최후 수단: 아군으로 분류되지 않은 첫 영웅을 상대로 본다.
    complaint_hero = find_ally_complaint_hero(text)
    ally_named_this_turn = (
        set(extract_ally_team(text))
        | set(find_self_comparison_heroes(text))
        | set(find_synergy_ally_heroes(text))
        | ({complaint_hero} if complaint_hero else set())
        | set(context.get("ally_team_this_turn") or [])
    )
    heroes_in_text = find_all_heroes(text)
    heroes_in_text = [
        h for h in heroes_in_text
        if h != current_hero and h not in ally_named_this_turn
    ]

    if heroes_in_text:
        return heroes_in_text[0]

    new_situation = bool(find_map(text) or find_side(text) or extract_enemy_team(text))
    if not new_situation:
        return context.get("target_enemy")

    return None


def infer_current_hero(message: str, context: Dict[str, Any], intent: str) -> Optional[str]:
    text = message.strip()

    my_stats_heroes = list((context.get("my_stats") or {}).keys())
    if my_stats_heroes:
        return normalize_hero_name(my_stats_heroes[0])

    enemy_heroes: set = set()
    for h in context.get("enemy_team", []):
        n = normalize_hero_name(h)
        if n:
            enemy_heroes.add(n)
    for h in (context.get("enemy_stats") or {}).keys():
        n = normalize_hero_name(h)
        if n:
            enemy_heroes.add(n)
    te = normalize_hero_name(context.get("target_enemy"))
    if te:
        enemy_heroes.add(te)

    # 적으로 언급된 영웅은 후보에서 제외한다.
    enemy_mentioned = find_enemy_mentioned_hero(text)
    if enemy_mentioned:
        enemy_heroes.add(enemy_mentioned)

    if "말고" in text:
        before = text.split("말고")[0]
        hero = find_first_hero(before)
        if hero and hero not in enemy_heroes:
            return hero

    # 검증된 자기 선언만 채택한다(주제로만 언급된 영웅은 focus_heroes의 몫).
    for hero in find_all_heroes(text):
        if hero in enemy_heroes:
            continue
        # 조합 나열 속 이름은 자기 영웅이 아니다.
        if hero_listed_in_ally_comp(hero, text):
            continue
        if hero_mentioned_as_current_hero(hero, text):
            return hero

    return None


# 역할 단어 → 내부 역할 코드.
_ROLE_WORDS = {
    "탱커": "tank", "탱": "tank",
    "딜러": "damage", "딜": "damage",
    "힐러": "support", "지원가": "support", "힐": "support",
}
# 1인칭이 붙은 자기 역할 선언만 인정한다.
_SELF_ROLE_PATTERN = re.compile(
    r"(?:^|[^가-힣])(?:난|나는|나|내가|저는|제가)\s*"
    r"(탱커|딜러|힐러|지원가)\s*"
    r"(?:야|이야|입니다|이에요|예요|임|인데|인데요|고|이고|할게|할래|로|으로|$|[.!?\s,])"
)

# 여러 역할을 함께 고르는 표현.
_MULTI_ROLE_PATTERN = re.compile(
    r"(탱커|딜러|힐러|지원가)\s*(?:랑|이랑|나|이나|와|과|하고|,|/|\+)\s*"
    r"(탱커|딜러|힐러|지원가)\s*"
    r"(?:로만|으로만|만|로|으로|기준|중에서|중|추천|알려|뭐|뭘|누구)"
)


# 카운터를 묻는 말에 "힐러도 알려줘"처럼 추천받을 역할이 직접 들어 있는 경우.
_COUNTER_WORD_RE = re.compile(r"카운터|상대법|상대하는|이기는|잡는|대처")
_COUNTER_ROLE_AFTER_RE = re.compile(
    r"(?:카운터|상대법|이기는|잡는)\s*(?:영웅\s*(?:중\s*)?)?"
    r"((?:탱커|딜러|힐러|지원가)(?:\s*(?:랑|이랑|와|과|하고|이나|나|,|/)\s*(?:탱커|딜러|힐러|지원가))*)"
)
_COUNTER_ROLE_BEFORE_RE = re.compile(
    r"(탱커|딜러|힐러|지원가)\s*(?:영웅\s*)?(?:쪽\s*)?"
    r"(?:카운터|도\s*(?:알려|추천|보여|말해)|만\s*(?:알려|추천|보여)|로\s*(?:알려|추천)|중에서?)"
)
_ENEMY_BEFORE_ROLE_RE = re.compile(r"(상대|적|우리|아군|팀|내)\s*(?:팀\s*)?$")


def counter_request_role(message: str) -> Optional[str]:
    """카운터 질문 안에서 추천받을 역할을 직접 말했으면 그 필터를 돌려준다("겐지 카운터 힐러도 알려줘")."""
    if not message or not _COUNTER_WORD_RE.search(message):
        return None
    roles = []
    for pattern in (_COUNTER_ROLE_AFTER_RE, _COUNTER_ROLE_BEFORE_RE):
        for m in pattern.finditer(message):
            # "상대 힐러", "우리 탱커"처럼 편을 가리키는 역할 말은 추천받을 역할이 아니다.
            if _ENEMY_BEFORE_ROLE_RE.search(message[: m.start(1)].rstrip()):
                continue
            roles += [_ROLE_WORDS[w] for w in re.findall(r"탱커|딜러|힐러|지원가", m.group(1))]
    roles = list(dict.fromkeys(roles))
    if not roles:
        return None
    return roles[0] if len(roles) == 1 else make_role_filter(roles)


def role_filter_from_text(message: str) -> Optional[str]:
    stripped = re.sub(r"[\s,.!?~]+", "", message)
    # 역할 단어 하나에 서술격 어미만 붙은 짧은 대답.
    short_reply = re.match(
        r"^(탱커|탱|딜러|딜|힐러|지원가|힐|전체|전부)"
        r"(요|임|야|이야|이에요|에요|예요|입니다|이야요|이요|다|입니당)?$",
        stripped,
    )
    if short_reply:
        word = short_reply.group(1)
        if word in ("전체", "전부"):
            return "all"
        return _ROLE_WORDS[word]

    # 앞 답을 이어 "힐러도 알려줘"처럼 역할만 바꿔 다시 묻는 짧은 말.
    follow = re.match(r"^(탱커|딜러|힐러|지원가)(?:도|는|만|로|으로)?(?:알려|추천|보여|말해)", stripped)
    if follow:
        return _ROLE_WORDS[follow.group(1)]

    # 두 역할을 함께 고른 경우 복합 필터로 만든다.
    multi = _MULTI_ROLE_PATTERN.search(message)
    if multi:
        roles = {_ROLE_WORDS[g] for g in multi.groups() if g in _ROLE_WORDS}
        if len(roles) >= 2:
            return make_role_filter(list(roles))

    # 1인칭이 붙은 자기 역할 선언.
    self_role = _SELF_ROLE_PATTERN.search(message)
    if self_role:
        return _ROLE_WORDS.get(self_role.group(1))

    if any(word in message for word in ["탱커로", "탱커 추천", "탱커가 잡혔", "탱커 해야"]):
        return "tank"
    if any(word in message for word in ["딜러로", "딜러 추천", "딜러가 잡혔", "딜러 해야"]):
        return "damage"
    if any(word in message for word in ["힐러로", "힐러 추천", "힐러가 잡혔", "힐러 해야", "지원가로", "지원가 추천"]):
        return "support"
    if any(word in message for word in ["전체로", "전체 추천", "전부 알려", "다 알려"]):
        return "all"
    return counter_request_role(message)


# 정정 메시지에서 지워도 되는 표현(역할/인원수/조사/요청 표현).
_ROLE_CORRECTION_FILLER_PATTERN = re.compile(
    r"(탱커|딜러|힐러|지원가|전체|전부|탱|딜|힐"
    r"|\d\s*대\s*\d|\d\s*v\s*s?\s*\d"
    r"|나는|난|내가|저는|제가|나|저"
    r"|알려주세요|알려줘|추천해주세요|추천해줘|추천|해주세요|해줘|주세요"
    r"|기준으로|기준|중에서|중|으로만|로만|만"
    r"|입니다|이에요|에요|예요|이야|였어|이고|인데요|인데|임|이라|야|고|요"
    r"|할게요|할래요|할게|할래|맞아요|맞아|입장|플레이"
    r"|은|는|이|가|을|를|도|로|으로|랑|이랑|하고|와|과)"
)


def is_pure_role_correction(message: str) -> bool:
    """역할/인원수 정정 그 자체만 담긴 메시지인지(직전 질문을 다시 태운다)."""
    if not message:
        return False
    if not (role_filter_from_text(message) or detect_roster_size(message)):
        return False
    if find_all_heroes(message):
        return False
    remainder = _ROLE_CORRECTION_FILLER_PATTERN.sub("", message)
    remainder = re.sub(r"[\s,.!?~]+", "", remainder)
    return not remainder


# 영웅 이름을 빼면 "(이랑)은 어때?"만 남는 짧은 후속 질문의 나머지.
_HERO_ONLY_FOLLOWUP_REMAINDER = re.compile(
    r"(?:이랑|랑|하고|와|과)?(?:은|는)?"
    r"(?:어때|어떄|어떰|어때요|어떤가요|어떨까|어떨까요|괜찮아|괜찮아요|괜찮을까|괜찮을까요)?"
)


def is_hero_only_followup(message: str) -> bool:
    """영웅 이름만 바꿔 앞 질문을 다시 묻는 짧은 메시지인지("X랑은 어때?", "X는?")."""
    if not message or not find_all_heroes(message):
        return False
    remainder = re.sub(r"[\s,.!?~？]+", "", strip_hero_mentions(message))
    return bool(_HERO_ONLY_FOLLOWUP_REMAINDER.fullmatch(remainder))


# 받은 목록에 더 있는지 묻는 표현("4명밖에 없어?", "더 있어?", "그게 다야?").
_MORE_ITEMS_FOLLOWUP_RE = re.compile(
    r"밖에|뿐|(그게|이게)\s*다|다야|전부|나머지|다른\s*(영웅|애)|더\s*(있|없|알려|말해|추천)|또\s*(있|누|뭐)"
)
_SIDE_MARKER_PATTERN = re.compile(r"우리\s*팀|아군|상대|적팀|조합|(?<![가-힣])적(?![가-힣])")


def is_hero_list_followup(message: str, previous_question: str) -> bool:
    """영웅 목록을 물은 직후 "X도 되지 않아?"/"X는?"/"더 있어?"처럼 그 목록을 이어 묻는 메시지인지."""
    if not message or not previous_question or not is_pick_request(previous_question):
        return False
    if _SIDE_MARKER_PATTERN.search(message) or mentions_self(message):
        return False
    if is_hero_only_followup(message):
        return True
    if not find_all_heroes(message) and len(message.strip()) <= 20 and _MORE_ITEMS_FOLLOWUP_RE.search(message):
        return True
    surfaces = {s for h in find_all_heroes(message) for s in _hero_name_variants(h)}
    return any(re.search(rf"{hero_name_regex(s)}\s*도(?![가-힣])", message) for s in surfaces)


# 앞 말의 뜻을 묻는 표현("~다는 게 무슨 말이야?").
_MEANING_QUESTION_RE = re.compile(
    r"무슨\s*(말|뜻|의미)|뭔\s*(말|뜻)|(뜻|의미)\s*(가|이)?\s*(뭐|머)|(다는|라는|란|이란)\s*(게|건|거|말)"
)
# 이유를 묻거나 사실을 확인·반박하는 표현("왜 ~야?", "~지 않아?", "~맞아?", "~있다며", "내가 알기론").
_CHECK_QUESTION_RE = re.compile(
    r"왜|어째서|(지|잖)\s*않아|잖아|아니지|아니야|아닌가|맞아\?|맞지|[다라]며(?![가-힣])|알기로|알기론"
)
# 챗봇이 앞에서 한 말을 가리키는 표현("왜 그렇게 적은거야?", "아까 넣었잖아").
_ANSWER_REFERENCE_RE = re.compile(
    r"적은|적었|썼|쓴\s*거|말한|말했|넣은|넣었|뺀|뺐|추천한|추천했|아까|방금|위에서|내\s*말은|그게\s*아니라|그\s*말이\s*아니라"
)
_KOREAN_WORD_RE = re.compile(r"[가-힣A-Za-z]{2,}")
_TRAILING_JOSA_RE = re.compile(r"(이라는|라는|다는|이란|이|가|은|는|을|를|의|에|로|으로|도|게|건)$")


# 둘의 차이를 묻는 표현("~와 ~ 차이는 뭐야?", "뭐가 달라?").
_DIFFERENCE_QUESTION_RE = re.compile(r"차이\s*(가|는|점|좀)?\s*(뭐|머|무엇|있|궁금|알려)|뭐가\s*(어떻게\s*)?달라|어떻게\s*달라|다른\s*점")
# 알아내는 방법을 묻는 표현("스킬 빠진 거 어떻게 알아?").
_KNOW_HOW_RE = re.compile(r"어떻게\s*알(?![가-힣]*\s*고)|알\s*수\s*(있|없)")


# 누가 할 수 있는지를 묻는 사실 질문("누가 정화할 수 있어?").
_WHO_CAN_RE = re.compile(r"(누가|누구가)(?!\s*(더|제일|가장))[^?.!\n]{0,30}?(수\s*있|수\s*없)")


# 교체할 영웅까지 함께 묻는 말("힘들면 누구로 바꿔?").
_ALSO_SWAP_RE = re.compile(r"(누구|누굴|뭐|뭘|무슨\s*영웅|어떤\s*영웅|어느\s*영웅)\s*(으?로)?\s*(바꿔|바꾸|바꿀|바꿔야|교체|갈아)")


def also_asks_swap(message: str) -> bool:
    """다른 것을 물으면서 바꿀 영웅도 함께 묻는지(교체만 묻는 한 문장은 아니다)."""
    text = (message or "").strip()
    match = _ALSO_SWAP_RE.search(text)
    return bool(match and re.search(r"[?.!\n]\s*\S|(고|는데|며),?\s", text[:match.start()]))


def is_explanation_question(message: str) -> bool:
    """할 일이 아니라 뜻·이유·사실 여부·차이를 묻는 질문인지("3가지"를 붙이지 않는다)."""
    return bool(message and (
        _MEANING_QUESTION_RE.search(message) or _CHECK_QUESTION_RE.search(message) or _DIFFERENCE_QUESTION_RE.search(message)
        or _KNOW_HOW_RE.search(message) or _WHO_CAN_RE.search(message)
    ))


def is_previous_answer_followup(message: str, previous_answer: str) -> bool:
    """직전 답변에 나온 말의 뜻·이유를 묻거나 그 내용에 이의를 다는 말인지."""
    if not message or not previous_answer:
        return False
    heroes = find_all_heroes(message)
    if _MEANING_QUESTION_RE.search(message) and not heroes:
        return True
    if not _CHECK_QUESTION_RE.search(message):
        return False
    # 이유·확인 질문은 챗봇이 한 말을 가리키거나, 직전 답변의 영웅·표현을 가져왔을 때만 그 답변을 묻는 것으로 본다.
    if _ANSWER_REFERENCE_RE.search(message):
        return True
    if heroes and any(hero_mentioned_in_text(h, previous_answer) for h in heroes):
        return True
    for word in _KOREAN_WORD_RE.findall(message):
        stem = _TRAILING_JOSA_RE.sub("", word)
        if len(stem) >= 3 and stem in previous_answer:
            return True
    return False


# 앞 제안에 이의를 다는 표현("~지 않을까?", "~지 않나?").
_SUGGESTION_DOUBT_RE = re.compile(r"(지|잖)\s*않(을까|나|니|겠)")
_SHORT_FOLLOWUP_MAX_LEN = 25


def is_short_context_followup(message: str) -> bool:
    """혼자서는 질문이 안 되고 앞 질문에 기대는 짧은 이어 묻기인지(새 영웅·편 표지·맵이 없고 이름 생략 후속, 앞 제안 이의, 내용 없는 1인칭 질문)."""
    text = (message or "").strip()
    if not text or len(text) > _SHORT_FOLLOWUP_MAX_LEN or _SIDE_MARKER_PATTERN.search(text):
        return False
    if find_map(text):
        return False
    if is_ellipsis_followup(text):
        return True
    if _SUGGESTION_DOUBT_RE.search(text):
        return True
    return bool(mentions_self(text) and not find_all_heroes(text))


# 사용자 자신을 가리키는 1인칭 표현.
_FIRST_PERSON_PATTERN = re.compile(
    r"(?<![가-힣])(?:난|나는|나도|나랑|나를|나한테|내가|내|나|저는|제가|저도|저랑|저를|제|저)(?![가-힣])"
)


def mentions_self(text: str) -> bool:
    """메시지가 사용자 자신을 가리키는지(앞서 밝힌 자기 영웅을 이어받는 근거)."""
    return bool(text and _FIRST_PERSON_PATTERN.search(text))


def is_self_hero_negation_correction(message: str) -> bool:
    """"내가 X가 아니라고"처럼 자기 영웅 오해를 바로잡는 말만 담긴 메시지인지."""
    if not message:
        return False
    heroes = [h for h in find_all_heroes(message) if hero_negated_as_self(h, message)]
    if not heroes:
        return False
    remainder = message
    for hero in heroes:
        for name in sorted(_hero_name_variants(hero), key=len, reverse=True):
            remainder = re.sub(rf"{hero_name_regex(name)}{_SELF_NEGATION_SUFFIX}", "", remainder)
    remainder = _ROLE_CORRECTION_FILLER_PATTERN.sub("", remainder)
    remainder = re.sub(r"(아니|말고|진짜|그게|그거|라니까|라고|다고|구|요)", "", remainder)
    remainder = re.sub(r"[\s,.!?~]+", "", remainder)
    return not remainder


# current_hero를 모를 때 역할을 되물어야 하는 intent.
ROLE_CLARIFICATION_INTENTS = {
    "performance_improve", "stay", "swap", "general", "counter", "situation",
}


# 영웅 대 영웅으로 답해야 하는 상황 서술형 intent.
HERO_CONTEXT_CLARIFICATION_INTENTS = {"situation", "stay", "performance_improve"}


_ANY_HERO_NAME = "|".join(
    re.escape(n) for n in sorted(set(HEROES) | set(HERO_ALIASES), key=len, reverse=True)
)
_ENEMY_MARKER_PATTERN = re.compile(
    rf"상대|적팀|(?<![가-힣])적(?![가-힣])|(?<![가-힣])적(?=(?:{_ANY_HERO_NAME}))"
)


def side_unclear_heroes(message: str) -> List[str]:
    """영웅 이름만 있고 내 영웅인지 상대인지 표지("나", "상대")가 없으면 그 영웅들을 돌려준다."""
    heroes = find_all_heroes(message)
    if not heroes or mentions_self(message) or _ENEMY_MARKER_PATTERN.search(message):
        return []
    return heroes


def should_ask_hero_context(state: ChatbotGraphState) -> bool:
    """자기 영웅도 상대 영웅도 모르는 상황 질문이라 영웅부터 되물어야 하는지."""
    if state.get("role_filter") or role_filter_from_text(state.get("message", "")):
        return False
    if state.get("intent") not in HERO_CONTEXT_CLARIFICATION_INTENTS or state.get("role_neutral_question"):
        return False
    known = (
        state.get("current_hero") or state.get("target_enemy") or state.get("enemy_team")
        or state.get("focus_heroes") or state.get("ally_team") or state.get("my_team_stats")
    )
    if known or state.get("role_candidates_fresh"):
        return False
    return not find_all_heroes(state.get("message", ""))


def should_ask_role_filter(state: ChatbotGraphState) -> bool:
    """역할을 알아낼 방법이 없어 4버튼으로 먼저 되물어야 하는지."""
    role_filter = state.get("role_filter")
    if role_filter:
        return False

    message = state.get("message", "")
    if role_filter_from_text(message):
        return False
    # "어떤 힐러가 좋아?"처럼 고를 역할을 질문이 이미 정했다.
    if requested_pick_role(message):
        return False
    # 이름을 댄 아군 중 스킬 대상을 고르는 질문은 답이 사용자 역할과 무관하다.
    if state.get("is_ally_target_choice"):
        return False
    # 앞 목록 질문이나 앞 답변을 이어 묻는 말이라 그 질문과 같은 기준으로 답한다.
    if state.get("is_hero_list_followup") or state.get("is_answer_followup"):
        return False
    # 조건에 맞는 영웅 목록이나 사실을 묻는 질문은 사용자 역할과 무관하다.
    if state.get("role_neutral_question"):
        return False

    intent = state.get("intent")
    target_enemy = state.get("target_enemy")

    if intent == "counter" and target_enemy:
        # 조합이 최근 것이면 그 후보 기준으로 바로 답한다.
        return not state.get("role_candidates_fresh")

    # 팀 전체 스탯이 있으면 그 데이터가 답변 근거가 된다.
    if state.get("my_team_stats"):
        return False

    # 역할 후보가 좁혀졌으면 답한 뒤 버튼/말로 정정받는다.
    if state.get("role_candidates_fresh"):
        return False

    # focus_heroes가 곧 설명 대상인 intent면 역할을 몰라도 답할 수 있다.
    focus_heroes = state.get("focus_heroes") or []
    enemies = set(state.get("enemy_team") or []) | {state.get("target_enemy")}
    focus_hero_sufficient = (
        (intent == "stay" and bool(focus_heroes))
        # 플레이·운영 질문의 주제 영웅이 상대가 아니면 그 영웅 이야기이지 사용자 역할 이야기가 아니다.
        or (intent in TOPIC_HERO_INTENTS and any(h not in enemies for h in focus_heroes))
        or (intent == "performance_improve" and bool(focus_heroes))
    )
    # 상대가 아닌 영웅 한 명의 스킬 사용법, 또는 그 스킬에 대응하는 영웅 목록은 사용자 역할과 무관하다.
    if state.get("is_hero_kit_question") and len(focus_heroes) == 1 and (
        focus_heroes[0] not in enemies or is_pick_request(message)
    ):
        focus_hero_sufficient = True
    if not state.get("current_hero") and not focus_hero_sufficient and intent in ROLE_CLARIFICATION_INTENTS:
        return True

    return False
