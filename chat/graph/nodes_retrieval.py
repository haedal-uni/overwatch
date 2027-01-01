"""그래프 중단 노드 — 잡담 응답, 검색 질의 생성, 문서 검색, 전략 판단."""

import json
import logging
import re
import time
from typing import Any, Dict, List

from chat.domain.answer_format import _format_stat_text
from chat.rag import components as chatbot_service
from chat.graph.state import ChatbotGraphState
from chat.domain.heroes import (
    ROLE_HEROES,
    ROLE_LABELS,
    hero_mentioned_in_text,
    normalize_hero_name,
)
from chat.domain.intent_rules import (
    asks_partner_for_self,
    is_combo_question,
    is_hero_enumeration_request,
    is_position_question,
    is_tank_pair,
    partner_open_roles,
    requested_pick_role,
    synergy_pair_ally,
    two_tanks_allowed,
)
from chat.domain.prompts import ally_team_prompt_text
from chat.rag.doc_sections import (
    continued_line_label,
    get_hero_combo_lines,
    get_hero_perk_section,
    get_hero_position,
    get_hero_target_profile,
    get_hero_teamplay,
    map_feature_section,
    skill_tag_section,
)
from chat.rag.matchup_tables import get_synergy_note, strip_tank_pair_synergy, top_synergy_rows
from chat.rag.vectorstore import header_path
from chat.rag.llm_utils import (
    call_llm_text,
    document_to_dict,
    retrieve_documents_batch,
    safe_json_loads,
)

logger = logging.getLogger(__name__)


OFF_TOPIC_ANSWER = (
    "저는 오버워치2 게임 코칭만 도와드릴 수 있어요. "
    "상대 영웅 대처법, 팀 조합, 맵 운영, 개인 플레이 개선처럼 "
    "오버워치2 게임 상황과 관련된 질문을 해주세요."
)


def off_topic_response_node(state: ChatbotGraphState) -> ChatbotGraphState:
    """오버워치2와 무관한 메시지에는 LLM을 호출하지 않고 고정 문구로 응답한다."""
    context_patch = {
        **state.get("context_patch", {}),
    }

    return {
        "answer": OFF_TOPIC_ANSWER,
        "recommendation_type": "off_topic",
        "recommended_heroes": [],
        "choice_buttons": [],
        "suggested_questions": [],
        # 고정 문구 응답에는 판단 근거 문구를 붙이지 않는다.
        "role_basis_note": "",
        "context_patch": context_patch,
        "result": {
            "answer": OFF_TOPIC_ANSWER,
            "intent": "off_topic",
            "recommendation_type": "off_topic",
            "recommended_heroes": [],
            "suggested_questions": [],
            "choice_buttons": [],
            "context_patch": context_patch,
            "has_stats": False,
        },
    }


def resolve_perk_hero(state: ChatbotGraphState) -> Any:
    """특전 질문이 다루는 영웅. 자기 영웅이 있으면 그 영웅, 아니면 주제 영웅."""
    focus_heroes = state.get("focus_heroes") or []
    return state.get("current_hero") or (focus_heroes[0] if focus_heroes else None)


# 단독으로 쓴 "궁"(+조사). 궁합·궁금처럼 뒤에 글자가 붙은 말은 제외한다.
_ULT_ABBREVIATION_RE = re.compile(r"(?<![가-힣])궁(으로|은|는|이|가|을|를|도|만|에|의)?(?![가-힣])")
_ULT_PARTICLE_FIX = {"은": "는", "이": "가", "을": "를", "으로": "로"}


def expand_ult_abbreviation(text: str) -> str:
    """검색어의 줄임말 "궁"을 문서 표기인 "궁극기"로 바꾼다."""
    return _ULT_ABBREVIATION_RE.sub(
        lambda m: "궁극기" + _ULT_PARTICLE_FIX.get(m.group(1) or "", m.group(1) or ""), text
    )


def inherited_query_hero(state: ChatbotGraphState) -> Any:
    """질문에 이름이 없는데 앞 턴에서 이어받은 영웅(자기 영웅, 없으면 하나뿐인 주제 영웅)."""
    focus_heroes = state.get("focus_heroes") or []
    hero = state.get("current_hero") or (focus_heroes[0] if len(focus_heroes) == 1 else None)
    if not hero or hero_mentioned_in_text(hero, state.get("message", "")):
        return None
    return hero


# 지금 영웅으로 할 플레이를 묻는 intent. 다른 영웅을 고르는 검색어는 붙이지 않는다.
_OWN_PLAY_INTENTS = {"performance_improve", "stay", "situation", "map_strategy"}


def _synergy_pair_ally(state: ChatbotGraphState) -> Any:
    """내 영웅과 이번 메시지의 아군 한 명의 연계 질문이면 그 아군."""
    return synergy_pair_ally(
        state.get("message", ""), state.get("current_hero"), state.get("ally_team") or [],
        bool(state.get("enemy_named_this_turn")),
    )


def combo_question_hero(state: ChatbotGraphState) -> Any:
    """한 영웅의 스킬 연계·콤보를 묻는 질문이면 그 영웅(아군과의 연계 질문은 제외)."""
    message = state.get("message", "")
    if not is_combo_question(message) or _synergy_pair_ally(state):
        return None
    if asks_partner_for_self(message, state.get("current_hero")):
        return None
    hero = resolve_perk_hero(state)
    return normalize_hero_name(hero) if get_hero_combo_lines(hero) else None


def build_retrieval_queries_node(state: ChatbotGraphState) -> ChatbotGraphState:
    message = state.get("message", "")
    intent = state.get("intent") or "general"
    target_enemy = state.get("target_enemy")
    current_hero = state.get("current_hero")
    map_name = state.get("map_name")
    side = state.get("side")
    enemy_team = state.get("enemy_team", [])
    role_filter = state.get("role_filter")
    high_threat_enemy = state.get("high_threat_enemy")
    has_stats = state.get("has_stats", False)
    # 이번 턴에 적이 언급되지 않았으면 적 기반 쿼리를 만들지 않는다.
    enemy_named_this_turn = state.get("enemy_named_this_turn", False)

    side_text = "공격" if side == "attack" else "수비" if side == "defense" else ""
    # 조건에 맞는 영웅을 모두 묻는 질문은 자기 영웅 검색어가 다른 영웅 조각을 밀어낸다.
    hero_enumeration = is_hero_enumeration_request(message)
    if hero_enumeration:
        current_hero = None
    queries = [message]
    # 결과는 검색어 순서로 합쳐 앞 12개만 쓰므로, 영웅을 붙인 질문을 맨 앞에 둔다.
    inherited_hero = None if hero_enumeration else inherited_query_hero(state)
    if inherited_hero:
        queries.insert(0, f"{inherited_hero} {message}")

    if high_threat_enemy and enemy_named_this_turn:
        queries.append(f"{high_threat_enemy} 카운터 영웅 상대법 견제")
        queries.append(f"{high_threat_enemy} 약점 스킬 무력화")

    if target_enemy and target_enemy != high_threat_enemy and enemy_named_this_turn:
        queries.append(f"{target_enemy} 카운터 상대법 견제 방법")
        queries.append(f"{target_enemy} 약점 스킬 무력화")

    if current_hero:
        queries.append(f"{current_hero} 운영법 스킬 사용법 딜 넣는 법 생존법")

    if map_name:
        queries.append(f"{map_name} {side_text} 맵 운영법 포지션 영웅")
        if current_hero:
            queries.append(f"{map_name} {side_text} {current_hero} 포지션 운영")
        if target_enemy and enemy_named_this_turn:
            queries.append(f"{map_name} {side_text} {target_enemy} 대응법")

    if enemy_team and enemy_named_this_turn:
        queries.append(f"상대 조합 {' '.join(enemy_team)} 대응 영웅 추천")

    pair_ally = _synergy_pair_ally(state)
    if pair_ally and is_tank_pair(current_hero, pair_ally) and not two_tanks_allowed(state.get("roster_size_effective")):
        pair_ally = None
    if pair_ally:
        queries.insert(1, f"{current_hero} {pair_ally} 궁합 연계")

    combo_hero = combo_question_hero(state)
    if combo_hero:
        queries.insert(1, f"{combo_hero} 주요 연계 콤보")

    if (
        role_filter and role_filter != "all" and intent not in _OWN_PLAY_INTENTS
        and not state.get("role_neutral_question") and not pair_ally
    ):
        queries.append(f"{ROLE_LABELS.get(role_filter)} 역할 카운터 영웅 추천")

    ally_team = state.get("ally_team", [])
    if state.get("is_team_comp_question") and ally_team:
        queries.append(f"{' '.join(ally_team)} 조합 시너지 영웅 추천")
        if enemy_team and enemy_named_this_turn:
            queries.append(f"{' '.join(ally_team)} 조합으로 {' '.join(enemy_team)} 상대하기")

    if intent == "performance_improve":
        # 영웅 없는 일반 검색어는 아무 영웅의 조각이나 끌어오므로 만들지 않는다.
        focus_heroes = state.get("focus_heroes") or []
        play_hero = current_hero or (focus_heroes[0] if len(focus_heroes) == 1 else None)
        if play_hero:
            queries.append(f"{play_hero} 딜량 올리는 방법 포지션 타이밍 스킬")
            queries.append(f"{play_hero} 생존법 죽지 않는 운영")
            if has_stats:
                queries.append(f"{play_hero} 데스 줄이기 생존 운영")
    elif intent == "swap":
        if enemy_named_this_turn and enemy_team:
            queries.append(
                f"{map_name or ''} {side_text} 상대 {' '.join(enemy_team)} 상대로 "
                f"{current_hero or ''} 말고 추천 영웅"
            )
        else:
            queries.append(f"{map_name or ''} {side_text} {current_hero or ''} 말고 추천 영웅")
    elif intent == "counter" and enemy_named_this_turn:
        queries.append(f"{target_enemy or high_threat_enemy or ''} 카운터 픽 대응법")
    elif intent == "map_strategy":
        queries.append(f"{map_name or ''} {side_text} 거점 수비 포지션 운영")
    elif intent == "situation":
        # 압박 상황은 현재 영웅으로 버티는 법이 핵심이라 상대와 함께 엮는다.
        if enemy_named_this_turn and (target_enemy or high_threat_enemy):
            queries.append(f"{target_enemy or high_threat_enemy} 압박 대처법 운영 {current_hero or ''}")
        else:
            queries.append(f"{current_hero or ''} 위기 상황 대처법 생존 운영")

    # 특전 절은 문서에서 직접 꺼내고, 이 검색은 운영 맥락만 모은다.
    if state.get("is_perk_question"):
        perk_hero = resolve_perk_hero(state)
        if perk_hero:
            queries.append(f"{perk_hero} 특전 보조 특전 주요 특전")

    # 상대 프로필도 직접 꺼내므로 여기서는 조합 운영 맥락만 모은다.
    if state.get("is_target_priority_question"):
        enemies = " ".join(state.get("enemy_team") or [])
        queries.append(f"{enemies} 조합 상대 포커싱 우선순위 운영")

    queries = [expand_ult_abbreviation(q) for q in queries]
    unique_queries = [q.strip() for q in dict.fromkeys(queries) if q.strip()]
    logger.info("[RAG 검색 쿼리] %s", unique_queries)
    return {"retrieval_queries": unique_queries}


def label_continued_chunk(content: str, metadata: Dict[str, Any]) -> str:
    """스킬 설명 중간에서 시작하는 조각에 그 스킬 이름을 붙인다(이름 없이 넘기면 LLM이 다른 스킬로 짐작한다)."""
    path = header_path(metadata)
    body = content[len(path) + 1:] if path and content.startswith(path + "\n") else content
    label = continued_line_label(body)
    if not label:
        return content
    marked = f"({label} 설명의 이어지는 부분)\n{body}"
    return f"{path}\n{marked}" if path else marked


def retrieve_docs_node(state: ChatbotGraphState) -> ChatbotGraphState:
    if state.get("error"):
        return state

    t0 = time.time()
    try:
        _chatbot, retriever, _llm = chatbot_service.get_chatbot_components()

        queries = state.get("retrieval_queries", []) or []

        # 검색어를 한 번에 임베딩한다(스레드 병렬 검색보다 빠르고 결과는 같다).
        results_by_query = retrieve_documents_batch(retriever, queries)

        all_docs: List[Dict[str, Any]] = []
        seen_contents: set = set()

        for query, docs in zip(queries, results_by_query):
            for doc in docs:
                doc_dict = document_to_dict(doc)
                content = doc_dict.get("content", "").strip()
                if not content:
                    continue
                content_key = content[:500]
                if content_key in seen_contents:
                    continue
                seen_contents.add(content_key)
                doc_dict["content"] = label_continued_chunk(content, doc_dict.get("metadata") or {})
                doc_dict["query"] = query
                all_docs.append(doc_dict)

        # 특전 절은 검색으로 영웅을 구분하지 못해 이름으로 직접 꺼낸다.
        if state.get("is_perk_question"):
            perk_hero = resolve_perk_hero(state)
            perk_section = get_hero_perk_section(perk_hero)
            if perk_section:
                all_docs.insert(0, {
                    "content": f"## {perk_hero}\n{perk_section}",
                    "metadata": {"H2": perk_hero, "H3": "특전 데이터"},
                    "query": f"{perk_hero} 특전 데이터(원문 직접 조회)",
                })
                logger.info("[PERK SECTION] %s 특전 절을 검색 결과 맨 앞에 추가", perk_hero)
            else:
                logger.info("[PERK SECTION] %s의 특전 절이 문서에 없음", perk_hero)

        # 포지션 질문은 검색이 "기본 위치" 줄을 놓칠 때가 있어 직접 꺼낸다.
        if is_position_question(state.get("message", "")):
            position_hero = resolve_perk_hero(state)
            position = get_hero_position(position_hero)
            if position:
                all_docs.insert(0, {
                    "content": f"## {normalize_hero_name(position_hero)}\n{position}",
                    "metadata": {"H2": normalize_hero_name(position_hero), "H3": "기본 위치"},
                    "query": f"{position_hero} 기본 위치(원문 직접 조회)",
                })
                logger.info("[POSITION] %s 기본 위치를 검색 결과 맨 앞에 추가", position_hero)

        # 연계 설명은 영웅 절 곳곳에 흩어져 있어 검색이 다 모으지 못한다.
        combo_hero = combo_question_hero(state)
        if combo_hero:
            all_docs.insert(0, {
                "content": f"## {combo_hero} 연계\n{get_hero_combo_lines(combo_hero)}",
                "metadata": {"H2": combo_hero, "H3": "연계"},
                "query": f"{combo_hero} 연계(원문 직접 조회)",
            })
            logger.info("[COMBO] %s 연계 줄을 검색 결과 맨 앞에 추가", combo_hero)

        # 탱커가 한 명뿐인 규격이면 탱커끼리 궁합 줄은 근거에서 뺀다.
        tank_pair_ok = two_tanks_allowed(state.get("roster_size_effective"))
        if not tank_pair_ok:
            for doc in all_docs:
                doc["content"] = strip_tank_pair_synergy(doc["content"])

        # 아군 한 명과의 연계 질문은 두 영웅의 궁합 표 줄과 협업 줄을 직접 꺼낸다.
        pair_ally = _synergy_pair_ally(state)
        if pair_ally and not tank_pair_ok and is_tank_pair(state.get("current_hero"), pair_ally):
            pair_ally = None
        if pair_ally:
            me = state.get("current_hero")
            parts = [get_synergy_note(me, pair_ally)] + [
                f"{hero} {line}" for hero in (me, pair_ally) for line in (get_hero_teamplay(hero) or "").splitlines()
            ]
            text = "\n".join(p for p in parts if p)
            if text:
                all_docs.insert(0, {
                    "content": f"## {me} · {pair_ally} 궁합\n{text}",
                    "metadata": {"H2": f"{me} · {pair_ally}", "H3": "궁합"},
                    "query": f"{me} {pair_ally} 궁합(원문 직접 조회)",
                })
                logger.info("[SYNERGY PAIR] %s · %s 궁합·협업 줄을 검색 결과 맨 앞에 추가", me, pair_ally)

        # 아군을 정하지 않고 내 영웅과 같이 할 영웅을 물으면, 그 영웅 궁합 표에서 자리가 남는 역할의 좋은 줄을 꺼낸다.
        elif asks_partner_for_self(state.get("message", ""), state.get("current_hero")):
            me = state.get("current_hero")
            roles = partner_open_roles(me, state.get("ally_team") or [], state.get("roster_size_effective"))
            pick_role = requested_pick_role(state.get("message", ""))
            if pick_role in roles:
                roles = [pick_role]
            text = top_synergy_rows(me, roles)
            if text:
                all_docs.insert(0, {
                    "content": f"## {me} 궁합이 좋은 아군\n{text}",
                    "metadata": {"H2": me, "H3": "궁합이 좋은 아군"},
                    "query": f"{me} 궁합 표(원문 직접 조회)",
                })
                logger.info("[PARTNER SYNERGY] %s 궁합 표 %s 역할 줄을 검색 결과 맨 앞에 추가", me, roles)

        # 상대별 프로필은 검색으로 다 안 걸려서 직접 꺼낸다.
        if state.get("is_target_priority_question"):
            for enemy in reversed(state.get("enemy_team") or []):
                profile = get_hero_target_profile(enemy)
                if not profile:
                    continue
                all_docs.insert(0, {
                    "content": f"## {normalize_hero_name(enemy)}\n{profile}",
                    "metadata": {"H2": normalize_hero_name(enemy), "H3": "상대 프로필"},
                    "query": f"{enemy} 기본 위치·취약한 상대(원문 직접 조회)",
                })
            logger.info("[TARGET PRIORITY] 상대 %s 프로필을 검색 결과 앞에 추가", state.get("enemy_team"))

        # 스킬 성질로 영웅을 찾는 질문은 검색으로 다 모이지 않아 문서 태그 표를 직접 넣는다.
        tag_section = skill_tag_section(state.get("llm_skill_tag"))
        if tag_section:
            all_docs.insert(0, {
                "content": tag_section,
                "metadata": {"H3": f"스킬 태그 {state['llm_skill_tag']}"},
                "query": f"{state['llm_skill_tag']} 태그(원문 직접 조회)",
            })
            logger.info("[SKILL TAG] '%s' 태그 스킬 목록을 검색 결과 맨 앞에 추가", state["llm_skill_tag"])

        # 맵 특징만 말한 질문은 검색이 한 맵의 조각으로 채워져 구조·조합 정보가 빠지므로 문서 원문을 직접 넣는다.
        if state.get("llm_map_feature"):
            feature_section = map_feature_section()
            if feature_section:
                all_docs.insert(0, {
                    "content": feature_section,
                    "metadata": {"H3": "전장 구조 태그·조합 태그·포지션 묶음"},
                    "query": "맵 특징 질문(원문 직접 조회)",
                })
                logger.info("[MAP FEATURE] 전장 구조 태그·조합 태그·포지션 묶음을 검색 결과 맨 앞에 추가")

        all_docs = all_docs[:12]
        numbered_docs = [{**doc, "doc_id": idx} for idx, doc in enumerate(all_docs, start=1)]

        retrieval_text = "\n\n".join(
            f"[문서 {doc['doc_id']}]\n"
            f"검색어: {doc.get('query')}\n"
            f"metadata: {json.dumps(doc.get('metadata', {}), ensure_ascii=False)}\n"
            f"내용:\n{doc.get('content')}"
            for doc in numbered_docs
        )

        logger.info(
            "[TIMING] retrieve_docs_node: %.2fs (queries=%d)",
            time.time() - t0, len(queries),
        )
        return {"retrieved_docs": numbered_docs, "retrieval_text": retrieval_text}

    except Exception as exc:
        logger.exception("retrieve_docs_node 오류: %s", exc)
        return {"error": str(exc)}


def judge_strategy_node(state: ChatbotGraphState) -> ChatbotGraphState:
    if state.get("error"):
        return state

    try:
        _chatbot, _retriever, llm = chatbot_service.get_chatbot_components()

        intent = state.get("intent") or "general"
        role_filter = state.get("role_filter") or "all"
        role_filter_explicit = state.get("role_filter_explicit", False)
        current_hero = state.get("current_hero")
        current_hero_role = state.get("current_hero_role")
        target_enemy = state.get("target_enemy")
        high_threat_enemy = state.get("high_threat_enemy")
        map_name = state.get("map_name")
        side = state.get("side")
        enemy_team = state.get("enemy_team", [])
        has_stats = state.get("has_stats", False)
        # 이번 턴에 적이 언급되지 않았으면 확정된 상대로 넘기지 않는다.
        enemy_named_this_turn = state.get("enemy_named_this_turn", False)
        # 이번 메시지에서 확인되지 않은 current_hero(역할 제한에 쓰지 않는다).
        current_hero_uncertain = state.get("current_hero_uncertain", False)

        # 이번 턴에 명시된 역할 필터가 최우선이다.
        if (
            not role_filter_explicit
            and current_hero_role
            and current_hero_role in ROLE_HEROES
            and role_filter != current_hero_role
        ):
            if role_filter in ROLE_HEROES:
                logger.info(
                    "[ROLE FILTER OVERRIDE] role_filter='%s'가 current_hero_role='%s'와 달라 "
                    "current_hero_role을 우선함 (current_hero=%s)",
                    role_filter, current_hero_role, current_hero,
                )
            role_filter = current_hero_role
        role_label = ROLE_LABELS.get(role_filter, "전체")

        enemy_stats = state.get("enemy_stats") or {}
        my_stats = state.get("my_stats") or {}
        my_team_stats = state.get("my_team_stats") or {}

        enemy_stat_text = _format_stat_text(enemy_stats, "상대팀")
        my_stat_text = _format_stat_text(my_stats, "나")
        team_stat_text = _format_stat_text(my_team_stats, "우리팀")
        stat_summary = "\n".join(filter(None, [enemy_stat_text, my_stat_text, team_stat_text]))

        if current_hero_uncertain:
            # 영웅이 불확실하면 역할로 영웅 풀을 제한하지 않는다.
            role_constraint = (
                "사용자가 지금 어떤 영웅을 플레이 중인지 이번 메시지만으로는 확실하지 않다. "
                "이전 대화에서 다른 영웅 얘기가 있었더라도, 이번 질문은 그 영웅과 무관한 "
                "일반적인 팀 조합/전략 질문일 수 있다. 특정 영웅을 계속 플레이 중이라고 "
                "단정하지 말고, 상황에 맞는 영웅이나 조합을 역할 제한 없이 자유롭게 제안해라."
            )
        elif role_filter in ROLE_HEROES:
            role_constraint = (
                f"추천 영웅은 반드시 {role_label} 역할만: {', '.join(ROLE_HEROES[role_filter])}\n"
                f"이 목록 밖의 영웅은 어떤 이유로도 추천 불가."
            )
        elif current_hero_role and current_hero_role in ROLE_HEROES:
            role_constraint = (
                f"사용자는 {ROLE_LABELS.get(current_hero_role)} 역할({current_hero})을 플레이 중이다.\n"
                f"추천 영웅은 반드시 같은 {ROLE_LABELS.get(current_hero_role)} 역할만:\n"
                f"{', '.join(ROLE_HEROES[current_hero_role])}\n"
                f"팀 문제·힐 부족·어떤 이유가 있어도 이 목록 밖의 영웅은 절대 추천 불가."
            )
        elif role_filter == "all" and role_filter_explicit:
            # "전체"를 직접 골랐을 때만 이 분기를 탄다.
            role_constraint = (
                "사용자가 '전체' 역할을 선택했다. 특정 역할로 제한하지 말고, "
                "탱커/딜러/힐러 각 역할에서 이 상황에 대응할 수 있는 영웅을 "
                "최소 1명씩 골고루 골라 역할별로 균형 있게 추천해라. "
                "한 역할에만 치우친 추천은 하지 마라."
            )
        else:
            role_constraint = "역할 제한 없음. 상황에 맞는 영웅을 자유롭게 고려해라."

        if current_hero_uncertain:
            allowed_hero_set = None
        elif role_filter in ROLE_HEROES:
            allowed_hero_set = set(ROLE_HEROES[role_filter])
        elif current_hero_role and current_hero_role in ROLE_HEROES:
            allowed_hero_set = set(ROLE_HEROES[current_hero_role])
        else:
            allowed_hero_set = None

        side_text = "공격" if side == "attack" else "수비" if side == "defense" else "알 수 없음"

        # 이번 턴에 언급되지 않은 상대 정보는 LLM에게 "없음"으로 보여준다.
        display_target_enemy = target_enemy if enemy_named_this_turn else None
        display_high_threat = high_threat_enemy if enemy_named_this_turn else None
        display_enemy_team = enemy_team if enemy_named_this_turn else []

        prompt = f"""
너는 오버워치2 코칭 RAG 챗봇의 전략 판단 모듈이다.
아래 상황을 보고 이번 질문에 대한 전략적 판단을 내려서 JSON으로만 답해라.

=== 절대 규칙 ===
{role_constraint}
=================

사용자 질문: {state.get("message")}
질문 의도(intent): {intent}
스탯 입력 여부: {"있음" if has_stats else "없음"}

현재 영웅: {f"{current_hero} (이전 대화 기준 — 이번 질문에서 다시 언급되지 않아 지금도 이 영웅인지 불확실함)" if current_hero_uncertain else f"{current_hero or '없음'} (역할: {ROLE_LABELS.get(current_hero_role, '알 수 없음') if current_hero_role else '알 수 없음'})"}
카운터 대상: {display_target_enemy or "없음 (이번 질문에서 특정 상대를 언급하지 않음)"}
가장 위협적인 적: {display_high_threat or "없음"}
맵: {map_name or "없음"} / 공격-수비: {side_text}
상대 조합: {', '.join(display_enemy_team) if display_enemy_team else "없음"}
아군 조합: {ally_team_prompt_text(state.get("ally_team"))}

스탯 정보:
{stat_summary or "없음"}

참고 문서:
{state.get("retrieval_text", "")}

아래 JSON 형식으로만 답해라.

{{
  "recommendation_type": "counter_pick | hero_swap | stay_and_adapt | map_strategy | performance_tips | stat_analysis | general 중 하나",
  "recommended_heroes": ["영웅1", "영웅2"],
  "strategy_reason": "이런 영웅/방향을 추천하는 이유를 1~2문장으로"
}}

규칙:
1. recommended_heroes는 위 절대 규칙의 목록 안에서만 골라라.
2. intent가 "stay" 또는 "performance_improve"이면 recommended_heroes는 빈 배열,
   recommendation_type은 각각 "stay_and_adapt", "performance_tips"로 해라.
3. 스탯이 있고 intent가 "performance_improve"이면 recommendation_type을 "stat_analysis"로 해도 된다.
4. intent가 "map_strategy"이면 recommendation_type을 "map_strategy"로 해라.
5. intent가 "swap"이면 recommendation_type을 "hero_swap"으로 하고, recommended_heroes를
   빈 배열로 두지 마라. 사용자가 같은 역할 안에서 교체를 고민하고 있으므로, 상황에 맞는
   같은 역할의 다른 영웅을 최소 1명 이상 골라 추천하고, strategy_reason에 "교체가 나은지
   유지가 나은지"에 대한 명확한 판단과 근거를 적어라. 정보가 부족해도 일반적인 운영
   지식을 바탕으로 판단을 내려라.
6. 그 외에 정보가 부족하면 recommended_heroes를 빈 배열, recommendation_type을 "general"로 해라.
7. recommended_heroes에는 한국어 영웅 이름만 적어라.
8. "카운터 대상"이 "없음"으로 표시된 경우, 참고 문서에 등장하는 영웅 이름을 사용자가 실제로
   마주한 상대인 것처럼 strategy_reason에 단정해서 쓰지 마라. 문서는 일반 자료일 뿐이다.
"""

        text = call_llm_text(llm, prompt)
        parsed = safe_json_loads(text, default={})

        if not isinstance(parsed, dict):
            parsed = {}

        recommended_heroes = parsed.get("recommended_heroes", [])
        if not isinstance(recommended_heroes, list):
            recommended_heroes = []
        recommended_heroes = [str(h).strip() for h in recommended_heroes if str(h).strip()]

        if allowed_hero_set is not None:
            filtered = [h for h in recommended_heroes if h in allowed_hero_set]
            if len(filtered) < len(recommended_heroes):
                logger.warning(
                    "[ROLE FILTER] LLM이 허용 범위 밖 영웅을 추천함 — 제거: %s",
                    set(recommended_heroes) - allowed_hero_set,
                )
            recommended_heroes = filtered

        recommendation_type = parsed.get("recommendation_type") or intent
        strategy_reason = parsed.get("strategy_reason", "")

        return {
            "recommendation_type": recommendation_type,
            "recommended_heroes": recommended_heroes,
            "strategy_reason": strategy_reason,
        }

    except Exception as exc:
        logger.exception("judge_strategy_node 오류: %s", exc)
        return {
            "recommendation_type": state.get("intent") or "general",
            "recommended_heroes": [],
            "strategy_reason": "",
            "error": str(exc),
        }
