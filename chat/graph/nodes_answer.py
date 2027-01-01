"""그래프 끝단 노드 — 실제 사용자에게 나가는 답변/카드를 만든다.

출력 형식은 상성 카드 / 추천 영웅 카드 / 일반 텍스트 답변 세 가지이고,
프롬프트에 붙는 지시와 역할 고정 검사는 chat_모듈_구조.md 참고.
"""

import logging
import re
from typing import Any, Dict, List, Optional

from chat.domain.answer_format import (
    _format_stat_text,
    drop_echo_title,
    split_paragraph_sentences,
    drop_intro_announcement,
    fix_known_slips,
    drop_role_labels_for,
    drop_single_role_labels,
    enforce_ranking_order,
    is_short_style,
    extract_inline_suggested_questions,
    add_missing_skill_keys,
    fix_skill_keys,
    format_perk_answer,
    label_swap_reasons,
    replace_dying_word,
    recommended_heroes_in_answer,
    relabel_quick_actions_for_review,
    remove_from_recommendation_lines,
    sanitize_answer_for_user,
    shorten_polite_endings,
    tidy_simple_sections,
    unify_role_labels,
)
from chat.rag import components as chatbot_service
from chat.graph.state import ChatbotGraphState
from chat.domain.heroes import (
    HERO_TO_ROLE,
    HEROES,
    ROLE_HEROES,
    ROLE_LABELS,
    find_all_heroes,
    heroes_for_role_filter,
    make_role_filter,
    normalize_hero_name,
    parse_role_filter,
    role_filter_label,
)
from chat.domain.intent_rules import (
    is_performance_comparison_question,
    is_explanation_question,
    also_asks_swap,
    is_hero_enumeration_request,
    is_named_hero_howto_question,
    is_other_hero_request,
    is_pick_request,
    is_position_question,
    synergy_pair_ally,
    is_tank_pair,
    two_tanks_allowed,
    asks_partner_for_self,
    partner_open_roles,
    requested_pick_role,
    resolve_roster_size,
    roster_role_quota_text,
    roster_size_label,
)
from chat.rag.doc_sections import get_hero_playstyle, get_hero_teamplay, get_skill_keys, get_skill_tag_index, skill_key_reference
from chat.rag.llm_utils import call_llm_text, call_llm_text_creative, safe_json_loads
from chat.graph.compound_evidence import TACTICS_FACTS
from chat.graph.nodes_retrieval import combo_question_hero
from chat.rag.target_priorities import target_rule_line
from chat.domain.prompts import (
    SUGGESTED_QUESTIONS_INLINE_RULES,
    SUGGESTED_QUESTIONS_INLINE_SCHEMA_LINE,
    SUPPORT_DAMAGE_CONTRIBUTION_RULE,
    ally_team_prompt_text,
    stat_judgement_rules,
    stat_verdict_block,
)
from chat.domain.records_summary import records_prompt_block
from chat.domain.stat_verdicts import entries_from_stat_dicts, ranked_scores, team_context

logger = logging.getLogger(__name__)


def _turn_heroes(state: ChatbotGraphState, *extra_heroes) -> list:
    """이번 턴에 등장하는 영웅들(자기 영웅·주제·상대·아군·메시지 속)."""
    heroes = [
        *extra_heroes,
        state.get("current_hero"),
        *(state.get("focus_heroes") or []),
        state.get("target_enemy"),
        *(state.get("enemy_team") or []),
        *(state.get("ally_team") or []),
        *find_all_heroes(state.get("message", "") or ""),
    ]
    return [h for h in heroes if h]


def _skill_reference_text(state: ChatbotGraphState, *extra_heroes) -> str:
    """이번 턴에 등장하는 영웅들의 스킬 단축키 표(원본 문서 기준)."""
    reference = skill_key_reference(_turn_heroes(state, *extra_heroes))
    return (
        "아래 영웅의 스킬은 이 표에 있는 이름으로만 부르고, 단축키를 붙일 때는 표를 그대로 따라라(원본 문서 기준). "
        "표에 없는 스킬 이름을 지어내거나 다른 영웅의 스킬 이름을 섞지 마라.\n" + (reference or "(해당 영웅 없음)")
    )


def generate_answer_node(state: ChatbotGraphState) -> ChatbotGraphState:
    if state.get("error"):
        return state

    try:
        _chatbot, _retriever, llm = chatbot_service.get_chatbot_components()

        skill_shortcut_text = _skill_reference_text(state)
        role_filter = state.get("role_filter") or "all"
        role_filter_explicit = state.get("role_filter_explicit", False)
        current_hero = state.get("current_hero")
        current_hero_role = state.get("current_hero_role")
        has_stats = state.get("has_stats", False)
        compared_heroes = state.get("compared_heroes") or []
        # 비교/순위 질문은 판단을 원하는 질문이라 운영 팁을 만들지 않는다.
        is_hero_comparison_question = len(compared_heroes) >= 2 or is_performance_comparison_question(
            state.get("message") or ""
        )
        # 뜻·이유·사실 여부를 묻는 질문은 할 일 목록을 만들지 않는다(합친 질문이면 이번에 물은 말만 본다).
        explanation_question = is_explanation_question((state.get("message") or "").split("이어서 묻는 말:")[-1])
        # 탱커가 한 명뿐인 규격에서 탱커끼리 연계를 물으면 "같이 설 수 없다"는 사실만 답한다.
        pair_ally = synergy_pair_ally(
            state.get("message", ""), current_hero, state.get("ally_team") or [],
            bool(state.get("enemy_named_this_turn")),
        )
        tank_pair_blocked = bool(
            pair_ally and is_tank_pair(current_hero, pair_ally) and not two_tanks_allowed(state.get("roster_size_effective"))
        )
        explanation_question = explanation_question or tank_pair_blocked
        # 간단히/자세히 토글.
        answer_style = state.get("answer_style") or "detailed"
        is_simple_style = is_short_style(answer_style)
        is_command_style = answer_style == "command"
        # "간단히"는 별도 LLM 호출 없이 이번 호출에서 추천 질문까지 함께 받는다.
        suggested_questions_schema_line = SUGGESTED_QUESTIONS_INLINE_SCHEMA_LINE if is_simple_style else ""
        suggested_questions_rules = SUGGESTED_QUESTIONS_INLINE_RULES if is_simple_style else ""
        # 이번 턴에 적이 언급되지 않았으면 확정된 상대로 다루지 않는다.
        enemy_named_this_turn = state.get("enemy_named_this_turn", False)
        # 이번 메시지에서 확인되지 않은 current_hero(역할 제한에 쓰지 않는다).
        current_hero_uncertain = state.get("current_hero_uncertain", False)

        # 명시 역할 필터가 최우선이다.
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
        # 영웅 픽을 골라달라는 질문은 "영웅 — 이유" 형식으로 답하고, 요구한 역할로 좁힌다.
        pick_request = is_pick_request(state.get("message") or "")
        pick_role = requested_pick_role(state.get("message") or "") if pick_request else None
        # 몇 명을 골라달라는 게 아니라 조건에 맞는 영웅을 모두 물었다.
        hero_enumeration = is_hero_enumeration_request(state.get("message") or "")
        # 스킬 성질로 영웅을 묻는 질문은 그 성질을 가진 영웅을 모두 답한다.
        skill_tag = state.get("llm_skill_tag")
        if skill_tag:
            pick_request = True
            hero_enumeration = True
        raw_message = (state.get("message") or "").split("이어서 묻는 말:")[-1]
        # 지금 영웅 대신 쓸 영웅을 구하는 질문은 그 영웅의 사용법·콤보 없이 추천만 답한다.
        other_hero_request = is_other_hero_request(raw_message) and not skill_tag
        if other_hero_request:
            pick_request = True
        if state.get("compound_swap_target"):
            pick_request = hero_enumeration = other_hero_request = False
            pick_role = None
        named_howto = is_named_hero_howto_question(raw_message) and not pick_request
        if pick_role and not role_filter_explicit and not current_hero_role:
            role_filter = pick_role
        # 내 영웅과 함께 할 영웅을 물으면 교체가 아니라 자리가 남는 역할에서 고른다.
        partner_roles = (
            partner_open_roles(current_hero, state.get("ally_team") or [], state.get("roster_size_effective"))
            if asks_partner_for_self(state.get("message") or "", current_hero) and not role_filter_explicit
            else []
        )
        if partner_roles and pick_role in partner_roles:
            partner_roles = [pick_role]

        if current_hero_uncertain:
            allowed_heroes_text = (
                "사용자가 지금 어떤 영웅을 플레이 중인지 이번 메시지만으로는 확실하지 않다. "
                "이전 대화에서 다른 영웅 얘기가 있었더라도, 이번 질문은 그 영웅과 무관한 "
                "일반적인 팀 조합/전략 질문일 수 있다. 특정 영웅을 계속 플레이 중이라고 "
                "단정해서 '현재의 OO보다는' 같은 식으로 말하지 말고, 역할 제한 없이 "
                "상황에 맞는 영웅이나 조합을 자유롭게 제안해라."
            )
            answer_allowed_hero_set: Optional[set] = None
        elif state.get("role_neutral_question") and not role_filter_explicit and not pick_role:
            allowed_heroes_text = (
                "이 질문은 사용자가 플레이할 영웅을 고르는 질문이 아니라 영웅·스킬에 대한 사실을 묻는 질문이다. "
                "역할과 무관하게 질문 조건에 맞는 영웅만 다루고, 조건과 상관없는 영웅을 추천하지 마라."
            )
            answer_allowed_hero_set = None
        elif partner_roles:
            roster = resolve_roster_size(state.get("roster_size_effective"))
            partner_heroes = [h for role in partner_roles for h in ROLE_HEROES[role] if h != current_hero]
            allowed_heroes_text = (
                f"사용자는 {current_hero}({ROLE_LABELS.get(current_hero_role)})를 플레이 중이고, 같은 팀에서 함께 할 영웅을 묻고 있다. "
                f"영웅 교체 추천이 아니다. 지금 {roster}대{roster} 규격에서 자리가 남는 "
                f"{'/'.join(ROLE_LABELS[r] for r in partner_roles)} 역할 영웅만 추천하고, 각 추천이 어느 역할인지 밝혀라:\n"
                f"{', '.join(partner_heroes)}"
            )
            answer_allowed_hero_set = (
                None if len(partner_roles) == len(ROLE_HEROES) else set(partner_heroes) | {current_hero}
            )
        elif parse_role_filter(role_filter):
            # 복합 필터면 두 역할 영웅이 함께 허용된다.
            filter_roles = parse_role_filter(role_filter)
            allowed_heroes_text = (
                f"영웅 교체 추천은 반드시 {role_filter_label(role_filter)} 역할만:\n"
                f"{', '.join(heroes_for_role_filter(role_filter))}"
            )
            if len(filter_roles) > 1:
                allowed_heroes_text += (
                    f"\n사용자는 아직 {role_filter_label(role_filter)} 중 무엇을 할지 정하지 않았다. "
                    f"두 역할 영웅을 골고루 섞어서 추천하고, 각 추천이 어느 역할인지 밝혀라."
                )
            answer_allowed_hero_set = set(heroes_for_role_filter(role_filter))
        elif current_hero_role and current_hero_role in ROLE_HEROES:
            allowed_heroes_text = (
                f"사용자는 현재 {ROLE_LABELS.get(current_hero_role)}({current_hero})를 플레이 중이다.\n"
                f"영웅 교체를 추천할 때는 반드시 같은 {ROLE_LABELS.get(current_hero_role)} 역할 영웅만 추천해라:\n"
                f"{', '.join(ROLE_HEROES[current_hero_role])}\n"
                f"힐러 교체, 탱커 교체 등 다른 역할 영웅 추천은 절대 하지 마라."
            )
            answer_allowed_hero_set = set(ROLE_HEROES[current_hero_role])
        elif role_filter == "all" and (
            role_filter_explicit
            or len(state.get("role_candidates") or []) >= len(ROLE_HEROES)
        ):
            # "전체"를 직접 골랐거나 후보가 세 역할 전부일 때만 해당한다.
            allowed_heroes_text = (
                "사용자의 역할이 아직 하나로 정해지지 않았다. 특정 역할로 제한하지 말고, "
                "탱커/딜러/힐러 각 역할에서 이 상황에 대응할 수 있는 영웅을 "
                "역할당 1~2명씩 골고루 골라 역할별로 균형 있게 제안해라. "
                "한 역할에만 치우친 추천은 하지 마라."
            )
            answer_allowed_hero_set = None
        else:
            allowed_heroes_text = "역할 제한 없음. 상황에 맞는 영웅을 자유롭게 추천해도 된다."
            answer_allowed_hero_set = None

        enemy_stats = state.get("enemy_stats") or {}
        my_stats = state.get("my_stats") or {}
        my_team_stats = state.get("my_team_stats") or {}

        # 이번 턴 조합이 스탯창 로스터의 부분집합이 아니면 스탯 컨텍스트를 뺀다.
        composition_ally_this_turn = {normalize_hero_name(h) for h in (state.get("ally_team") or [])}
        match_roster = {normalize_hero_name(h) for h in my_team_stats.keys()}
        composition_unrelated_to_match = bool(
            state.get("intent") == "composition"
            and not state.get("recommend_card_mode")
            and my_team_stats
            and composition_ally_this_turn
            and not composition_ally_this_turn.issubset(match_roster)
        )
        if composition_unrelated_to_match:
            enemy_stats = {}
            my_stats = {}
            my_team_stats = {}

        enemy_stat_text = _format_stat_text(enemy_stats, "상대팀")
        my_stat_text = _format_stat_text(my_stats, "나")
        team_stat_text = _format_stat_text(my_team_stats, "우리팀")
        stat_summary = "\n".join(filter(None, [enemy_stat_text, my_stat_text, team_stat_text]))

        stat_analysis_instruction = ""
        # 순위 답변의 순서는 코드가 계산한 종합 점수 순위로 고정한다(LLM이 킬 수로 다시 매기지 않게).
        score_ranking_heroes: List[str] = []
        if has_stats and not composition_unrelated_to_match:
            stat_entries = entries_from_stat_dicts(my_team_stats, enemy_stats, my_stats)
            score_ranking_heroes = [
                r["entry"]["hero"] for r in ranked_scores(stat_entries, team_context(stat_entries))
            ]
            # 판단 기준은 스탯창 카드와 공유한다(chat/domain/prompts.py).
            stat_analysis_instruction = """
스탯 분석 지시:
- 사용자가 입력한 스탯을 바탕으로 현재 상황을 구체적으로 짚어줘라.
- 내 스탯이 있으면: 딜량/킬/데스 수치를 언급하며 잘한 점과 개선할 점을 말해라.
- 상대 스탯이 있으면: 딜량/킬이 높은 상대를 먼저 언급하고 어떻게 대처할지 설명해라.
- 수치가 낮은 항목(예: 딜량 낮음, 데스 많음)의 원인과 해결책을 알려줘라.
""" + stat_judgement_rules() + "\n" + SUPPORT_DAMAGE_CONTRIBUTION_RULE + "\n" + stat_verdict_block(
                # 순위를 묻지 않은 질문에 순위 줄을 주면 LLM이 묻지도 않은 팀 순위를 늘어놓는다.
                stat_entries, include_ranking=is_hero_comparison_question,
            ) + """
- 사용자가 팀원 중 누가 잘했는지/못했는지 순위를 묻는다면 전략 조언으로
  화제를 돌리며 회피하지 말고, 위에 주어진 실제 스탯을 근거로 직접 답해라.
  순위만 나열하고 끝내지 말고, 각 순위마다 왜 그 순서인지 근거가 되는
  구체적 수치(킬/데스/딜량/힐량/경감량 등)를 함께 짚어라. 이때도 위 스킬/
  역할 판단 기준은 그대로 적용해라. 순위를 나열할 때는 "1위 ○○는 ...",
  "2위 ○○는 ..."처럼 순위마다 줄을 바꿔 한 문단씩 써라 — 여러 순위를
  한 문단에 이어 붙이지 마라.
- 위 스탯 판정에 종합 점수 순위가 있으면 순위는 그 순서를 그대로 따르고,
  아래 기준은 각 순위의 근거를 설명할 때 써라.""" + (
                f"\n- 순위를 답할 때 순서는 정확히 {', '.join(f'{i}위 {h}' for i, h in enumerate(score_ranking_heroes, 1))}"
                "다. 본문, 순위 앞 요약 문장, 추천 질문 어디에서도 이와 다른 순서를 쓰지 마라."
                if score_ranking_heroes and is_hero_comparison_question and len(compared_heroes) < 2 else (
                    "\n- 이번 질문은 팀원 순위를 묻지 않았다. \"1위 ○○\"처럼 팀원 순위를 나열하지 말고, "
                    "질문이 본인 스탯이면 본인 판정을 중심으로 답해라(다른 팀원은 비교 근거로만 짧게)."
                    if not is_hero_comparison_question else ""
                )
            ) + """
- 순위를 매길 때 킬/데스/도움 숫자만으로 판단하지 마라. 딜량/힐량/경감량도
  반드시 함께 비교해서 실제 기여도를 판단해라. 킬 수가 가장 많다고 자동으로
  최상위가 아니다 — 같은 역할군의 다른 딜러(아군이든 상대든)와 딜량을
  비교해서, 킬은 많아도 딜량 자체는 다른 딜러와 비슷하거나 낮다면 화력
  기여를 과대평가하지 마라. 반대로 킬 수는 비슷해도 딜량이나 힐량이 더
  높은 쪽이 있다면 그 기여를 킬 수만으로 저평가하지 마라. 힐러의 딜량을
  "힐러 항목이니까" 순위 판단에서 제외하지 마라 — 힐러가
  탱커/딜러급 딜량을 힐량 저하 없이 냈다면, 역할이 다르더라도 그 딜량을
  탱커/딜러의 딜량과 직접 맞대어 비교해 순위에 반영해라.
- 사용자가 팀 전체 순위나 팀원 전체 평가를 물었다면(본인 스탯 개선을
  물은 게 아니라면), 답변 전체가 그 팀 전체 순위/평가만 다뤄야 한다.
  "현재 [본인 영웅]의 스탯은 훌륭하며 ~하는 것이 좋습니다" 같은 본인 개인
  운영 문단을 별도로 추가하지 마라 — 사용자가 묻지 않았다. 순위 질문에는
  순위와 그 근거만 답하고 운영 팁이나 본인 얘기로 끝맺지 마라.
"""
            if len(compared_heroes) >= 2:
                # 특정 2명 비교는 "팀 전체 순위" 지시와 범위가 다르다.
                compared_list = ", ".join(compared_heroes)
                compared_roles = {
                    h: HERO_TO_ROLE.get(normalize_hero_name(h)) for h in compared_heroes
                }
                role_values = list(compared_roles.values())
                same_role = len(set(role_values)) == 1 and all(role_values)
                if same_role:
                    comparison_method = (
                        f"{compared_list}는 같은 역할이니 서로의 실제 스탯을 직접 비교해라."
                    )
                else:
                    # 역할이 다를 때의 비교 방법을 절차로 못박는다.
                    comparison_method = (
                        f"{compared_list}는 역할이 달라 곧바로 비교할 수 없다는 이유로 "
                        "회피하지 마라. 절차: 1) 각 영웅을 상대팀에서 같은 역할인 "
                        "영웅과 먼저 비교해라(예: 딜러는 상대 딜러와 딜량/킬을, 힐러는 "
                        "상대 힐러와 힐량/도움을 — 단, 힐러의 딜량이 "
                        "탱커/딜러에 준할 만큼 높다면 그 딜량도 반드시 함께 비교 근거에 "
                        "포함해라, 힐량/도움만 보고 딜량을 빼면 안 된다) — 상대와 비교해 "
                        "더 앞섰는지 판단해라. "
                        "2) 아군 중 같은 역할이 더 있다면 그 아군과도 비교해라. 비교 대상의 "
                        "역할이 서로 다르면(예: 탱커 vs 힐러), 딜량처럼 두 역할 모두에 있는 "
                        "공통 지표는 역할에 상관없이 직접 맞대어 비교해라. "
                        f"3) 두 비교 결과를 종합해 {compared_list} 중 누가 더 낫다고 "
                        "볼 수 있는지 결론을 내려라."
                    )
                stat_analysis_instruction += f"""
- 지금 사용자가 실제로 비교해달라고 한 대상은 정확히 {compared_list}뿐이다.
  위 순위/평가 지시보다 이 지시를 우선해라 — 팀 전체 순위를 매기거나 다른
  팀원, 상대팀 얘기로 범위를 넓히지 말고 "누가 더 낫다"는 명확한 결론을
  내려라. {comparison_method} 반드시 한쪽의 손을 들어주는 결론으로 답을
  끝내라 — "우열을 가리기 어렵다", "각자 역할을 충분히 수행했다", "판단
  하기보다는 ~가 중요하다"처럼 결론을 회피하는 문장으로 답을 마무리하지
  마라. 답변 전체에서 상대팀의 위협 요소(비교 근거로 쓴 상대 동일 역할
  영웅 제외)나 사용자 본인 영웅(current_hero)의 스킬 활용법 얘기를 아예
  꺼내지 마라 — {compared_list} 둘 다 사용자 본인이 아니라면 사용자 본인
  얘기는 답변에 전혀 나오면 안 된다. 운영 팁이나 "바로 적용할 것 3가지"
  없이 비교 결론과 그 근거만 답해라 — 사용자는 운영법이 아니라 판단을
  원했다.
"""

        # 이번 턴에 언급되지 않은 상대는 프롬프트에서도 "없음"으로 표시한다.
        display_target_enemy = state.get("target_enemy") if enemy_named_this_turn else None
        display_high_threat = state.get("high_threat_enemy") if enemy_named_this_turn else None
        display_enemy_team = state.get("enemy_team", []) if enemy_named_this_turn else []
        # 아군 조합은 운영법 질문에도 쓰이므로 함께 표시한다.
        display_ally_team = state.get("ally_team") or []

        enemy_naming_instruction = ""
        if not enemy_named_this_turn:
            enemy_naming_instruction = (
                "\n6. 이번 질문에서 사용자는 특정 상대 영웅 이름을 말하지 않았다. 검색된 문서에 "
                "영웅 이름이 등장하더라도 그것을 사용자가 실제로 마주한 상대인 것처럼 단정해서 "
                "'상대 ○○가', '○○를 상대할 때' 식으로 쓰지 마라. 상대를 지칭해야 한다면 "
                "'상대 탱커', '다이브해오는 적'처럼 일반적 표현만 사용해라."
            )

        swap_decision_instruction = ""
        if state.get("intent") == "swap":
            recommended = state.get("recommended_heroes", [])
            swap_decision_instruction = (
                "\n7. 사용자는 같은 역할 안에서의 영웅 교체(예: "
                f"{current_hero} → 다른 {ROLE_LABELS.get(current_hero_role, '')} 영웅) 여부를 묻고 있다.\n"
                "   운영 팁만 늘어놓고 끝내지 마라. 답변의 첫 문장에서 반드시 "
                "'바꾸는 게 낫다 / 유지하는 게 낫다 / 둘 다 가능하지만 ○○가 더 낫다' 식으로 "
                "명확한 결론을 먼저 제시한 뒤, 그 이유와 운영 팁을 이어서 설명해라.\n"
                f"   추천 영웅 후보({recommended})가 있다면 그 영웅으로 교체할 때의 장점과, "
                f"{current_hero}를 유지할 때의 장점을 비교해서 판단 근거를 명확히 제시해라."
            )

        if current_hero:
            current_hero_context_line = (
                f"현재 사용자 영웅: {current_hero} "
                f"(역할: {ROLE_LABELS.get(current_hero_role, '알 수 없음') if current_hero_role else '알 수 없음'})"
            )
        else:
            current_hero_context_line = "현재 사용자 영웅: 명확히 확인되지 않음"
            # 영웅 이름이 없는 후속 질문에서 LLM이 기준 영웅을 아는 통로다.
            focus_heroes_for_prompt = state.get("focus_heroes") or []
            if focus_heroes_for_prompt:
                current_hero_context_line += (
                    f"\n질문 주제 영웅: {', '.join(focus_heroes_for_prompt)} — 사용자가 "
                    "플레이 중이라고 밝힌 영웅은 아니지만, 이번 질문이 다루는 대상이다. "
                    "이 영웅을 기준으로 답해라."
                )

        selected_role_context_line = ""
        if role_filter_explicit and role_filter in ROLE_LABELS:
            selected_role_context_line = f"\n사용자가 선택한 기준 역할: {ROLE_LABELS.get(role_filter)}"

        if current_hero_uncertain:
            role_lock_block = f"""=== 영웅 정보 불확실 (주의) ===
사용자가 지금 어떤 영웅을 플레이 중인지 이번 메시지만으로는 확실하지 않다.
이전 대화에서는 {current_hero or "어떤 영웅"} 얘기가 있었지만, 이번 메시지에는 그 이름이
등장하지 않는다. 이번 질문은 그 영웅과 무관한 일반적인 팀 조합/전략 질문일 수 있다.

따라서:
- "현재의 {current_hero}보다는" 같은 식으로 특정 영웅을 계속 플레이 중이라고 단정하지 마라.
- 역할 제한 없이, 상황(상대 조합, 맵, 문제 상황)에 맞는 영웅이나 조합을 자유롭게 제안해라.
- 다만 오버워치는 역할 고정(Role Lock) 모드이므로, 영웅을 추천할 때는 어떤 역할의
  영웅인지 명확히 밝혀서 사용자가 본인 역할에 맞게 골라볼 수 있게 하라.
================================="""
        else:
            role_lock_block = f"""=== 최우선 규칙 (절대 위반 금지) ===
오버워치는 역할 고정(Role Lock) 모드를 운영한다.
딜러로 입장하면 그 판에서는 딜러 영웅만 선택 가능하다. 탱커·힐러로 변경 불가.
탱커·힐러도 동일하다. 역할을 넘나드는 교체는 게임 시스템상 불가능하다.

{current_hero_context_line}{selected_role_context_line}
{allowed_heroes_text}

따라서:
- 사용자가 힐을 못받는다고 해도 → 힐러 교체 제안 금지 (역할 고정으로 불가능)
- 사용자가 팀 딜이 부족하다고 해도 → 탱커·힐러 교체 제안 금지
- 어떤 상황·이유가 있어도 허용 목록 밖의 영웅 추천 금지
- "탱커나 힐러 교체를 원하시면 상대 조합을 알려주세요" 같은 우회적 안내도 절대 금지.
  다른 역할 교체 가능성 자체를 언급하지 마라. 사용자는 이번 판에서 다른 역할로 절대 갈 수 없다.
- 대신 현재 역할 안에서 해결책을 찾아라

주의: 위 규칙은 "다른 역할로의 교체"만 금지하는 것이다.
같은 역할 안에서의 교체(예: 딜러 {current_hero} → 다른 딜러)는 전혀 다른 문제이며,
사용자가 그런 질문을 했다면 절대 회피하지 말고 명확히 판단해서 답해야 한다.
======================================="""

        # 자기 영웅을 아는 상황 질문은 그 영웅으로 버티는 법이 먼저고, 교체 추천은 맨 끝에 붙인다.
        playing_hero = state.get("current_hero")
        # 대처법과 교체를 함께 물은 질문도 같은 순서(대처 → 맨 끝 교체 블록)로 답한다.
        swap_too = (
            not state.get("compound_swap_target")
            and state.get("intent") not in ("swap", "counter")
            and also_asks_swap((state.get("message") or "").split("이어서 묻는 말:")[-1])
        )
        swap_last = bool(playing_hero) and (state.get("intent") == "situation" or swap_too)
        swap_last_rule = (
            f"본문은 {playing_hero}로 이 상황을 버티는 방법으로 채워라. 다른 영웅 추천은 "
            "\"바로 할 것 3가지\" 뒤, 답변 맨 끝에만 \"영웅을 바꾼다면: 영웅1(역할), 영웅2(역할)\" "
            "한 줄과 그 아래 영웅마다 \"- 영웅: 이유\" 한 줄로 최대 2명까지 적어라(이유 줄에도 영웅 이름을 쓴다). 교체할 만한 영웅이 없으면 "
            f"이 블록은 빼라. \"바로 할 것 3가지\"도 {playing_hero} 기준 행동으로만 채워라."
        ) if swap_last else ""

        # "노릴 대상: " 줄은 문서의 처리 순서가 있을 때만 쓰고 그 순서의 1순위를 가리킨다(없으면 줄 자체를 쓰지 않는다).
        opponent_order = state.get("opponent_order") or []
        if opponent_order and current_hero and not current_hero_uncertain:
            order_text = ", ".join(f"{i}. {row['hero']}" for i, row in enumerate(opponent_order, start=1))
            target_line_rule = (
                f" \"노릴 대상: \" 줄을 쓴다면 아래 처리 순서(문서 기준)의 1순위 영웅 이름과 {current_hero}가 그 영웅을 잡는 방법만 적어라. "
                "순서에 없는 영웅이나 \"멀리 떨어진 적\"처럼 영웅을 정하지 않은 말은 쓰지 마라. "
                "처리 순서: " + order_text
            )
        else:
            target_line_rule = " 어떤 영웅을 먼저 노릴지 근거가 없으니 \"노릴 대상: \" 줄은 쓰지 마라."

        # "바로 할 것 3가지"의 주어: 사용자 역할을 알면 그 역할, 모르면 아군과의 연계.
        quick_actions_subject_rule = ""
        explicit_roles = parse_role_filter(role_filter) if role_filter_explicit else []
        if swap_last:
            pass
        elif current_hero and not current_hero_uncertain:
            quick_actions_subject_rule = (
                f" 이 목록은 사용자가 플레이하는 {current_hero} 입장에서 할 행동으로만 채워라."
            )
        elif len(explicit_roles) == 1:
            quick_actions_subject_rule = (
                f" 이 목록은 사용자가 맡은 {ROLE_LABELS[explicit_roles[0]]} 입장에서 할 행동으로만 채워라."
            )
        elif state.get("intent") == "performance_improve" and len(state.get("focus_heroes") or []) == 1:
            # 한 영웅의 플레이법을 물었으면 그 영웅으로 할 행동이다.
            quick_actions_subject_rule = (
                f" 이 목록은 {state['focus_heroes'][0]}를 플레이할 때 할 행동으로만 채워라"
                " — 아군과의 연계 형식으로 쓰지 마라."
            )
        elif display_ally_team:
            quick_actions_subject_rule = (
                f" 사용자가 어떤 영웅을 플레이하는지 모른다 — 질문에 나온 {', '.join(display_ally_team)}는 "
                "사용자 본인이 아니라 팀원일 수 있다. 이 목록을 한 영웅의 행동으로 쓰지 말고, "
                "그 아군과 추천 영웅이 함께 하는 연계 플레이로 적어라"
                "(형식: \"연계 이름: A가 ~하면 B는 ~\", 예: \"한 대상 집중: A가 적을 끊으면 "
                "B가 고립된 적을 함께 공격\")."
            )

        # 픽 질문은 "결론 1줄 → 영웅 — 이유 → (주의 1줄)"만 쓰고 "3가지"를 붙이지 않는다.
        pick_answer_rule = ""
        if pick_request and not swap_last:
            pick_answer_rule = (
                "이 질문은 영웅 픽을 골라달라는 질문이다. 답변 전체를 이 형식으로만 써라: "
                "첫 줄은 어떤 영웅이 왜 맞는지에 대한 결론 1문장(예: \"근접 싸움을 같이 해줄 딜러가 "
                "잘 맞음\" — \"~조합이 유리\", \"~의 강점과 운영 방식\" 같은 제목형 문장은 쓰지 마라), "
                "빈 줄, "
                + (f"참고 문서의 '{skill_tag}' 태그 스킬 목록이 조건에 맞는 영웅 전체다. 목록의 영웅을 한 명도 "
                   "빼지 말고 목록에 없는 영웅은 넣지 말고"
                   + (f"(질문이 정한 {role_filter_label(pick_role)} 영웅만)" if pick_role else "")
                   + ", 목록에 적힌 스킬 이름과 함께 "
                   if hero_enumeration and skill_tag else
                   "질문의 조건에 맞는 영웅을 참고 문서와 게임 지식에서 빠짐없이 찾아(인원 제한 없음) "
                   "조건을 만족하는 스킬 이름과 함께 "
                   "(그 영웅의 다른 스킬과 섞지 말고, 조건을 만족하는 스킬이 없는 영웅은 넣지 마라) "
                   if hero_enumeration else "추천 영웅 3명 안팎을 ")
                + "한 줄에 하나씩 \"영웅 — 이유\"로. 이유는 "
                + ("20자 안팎" if is_simple_style else "1~2문장")
                + "으로 그 영웅이 실제로 하는 플레이를 쓰고, 질문에 아군 영웅이 나오면 그 아군과 함께 "
                "하는 구체적인 합으로 써라(어느 영웅에나 해당하는 일반론 금지). 이유는 그 영웅의 기본 "
                "위치·운영 방식과 맞아야 한다 — 측면이나 후방으로 도는 영웅을 \"방패 뒤에서 함께\"처럼 "
                "설명하지 마라. 추천 전체에 공통인 구체적 약점이나 조건(예: \"상대가 멀리서 견제하면 "
                "불리\")이 있을 때만 빈 줄 뒤 \"⚠ \"로 시작하는 한 줄을 붙이고, \"상황에 따라 선택\" 같은 "
                "일반론이면 그 줄은 빼라. 질문에 없는 조합이나 상황(\"현재 조합\")을 전제하지 마라. "
                "\"추천 영웅:\" 머리줄과 도입 문단은 쓰지 말고, 여러 역할이 섞일 때만 "
                "이름 옆 괄호로 역할을 밝혀라."
                + ("" if hero_enumeration else _main_heroes_rule(state, "※").replace("\n※.", " ※", 1))
            )
        if pick_request and other_hero_request and current_hero:
            pick_answer_rule += (
                f" 사용자는 {current_hero}를 그만 쓰고 싶어 한다 — {current_hero}는 추천하지 말고 "
                f"{current_hero}의 사용법·콤보·운영 팁은 한 줄도 쓰지 마라. 이전에 추천한 영웅도 다시 고르지 마라."
            )
        # 이름을 댄 영웅으로 상대하는 법을 묻는 질문은 추천 블록 없이 영웅마다 대응법을 적는다.
        named_howto_rule = ""
        if named_howto and not swap_last:
            named_howto_rule = (
                "이 질문은 사용자가 이미 고른 영웅으로 상대하는 방법을 묻는다. \"추천 영웅:\" 머리줄은 쓰지 말고, "
                "상대가 까다롭다는 말을 영웅 추천처럼 쓰지 마라. 질문에 나온 영웅마다 한 줄씩 "
                "\"영웅: 그 영웅으로 상대를 어떻게 상대하는지(스킬 이름)\"으로 적어라(한 명도 빠뜨리지 마라)."
            )
        # 이름을 댄 아군 중 스킬 대상을 고르는 질문은 "기본 대상 → 바꿀 상황"으로 답한다.
        if state.get("is_ally_target_choice") and not swap_last and not state.get("ally_choice_candidates"):
            # 후보 이름 없이 "아군 누구한테"로 물었다. 역할로 우선순위를 답한다.
            situation = f"상대 {state.get('target_enemy')}이(가) 들어온 상황처럼 질문에 나온 상황 기준으로, " if state.get("target_enemy") else "질문에 나온 상황 기준으로, "
            pick_answer_rule = (
                "이 질문은 사용자가 자기 스킬을 아군 중 누구에게 쓸지 묻는다. 아군 이름은 말하지 않았으니 "
                f"{situation}받을 아군을 역할(탱커, 진입하는 딜러, 뒤에 있는 딜러, 힐러 등)로 답해라. 답변 전체를 이 형식으로만 써라: "
                "첫 줄은 \"기본은 OO\"처럼 가장 먼저 줄 역할 1개와 그 이유 1문장, 빈 줄, 그다음 우선순위 순서로 "
                "역할마다 한 줄씩 \"OO에게: ~할 때\"(2~4줄). 상대 영웅을 아군처럼 쓰지 마라. "
                "포지션·콤보·생존 같은 다른 운영 팁, \"추천 영웅\" 머리줄, 영웅 교체 추천은 쓰지 마라."
            )
        elif state.get("is_ally_target_choice") and not swap_last:
            choice_candidates = ", ".join(state.get("ally_choice_candidates") or display_ally_team) or "질문에 나온 영웅들"
            pick_answer_rule = (
                f"이 질문은 {choice_candidates} 중 누구에게 스킬을 쓸지 고르는 질문이다. 답변 전체를 "
                "이 형식으로만 써라: 첫 줄은 \"기본은 OO\"처럼 평소에 줄 대상 1명과 그 이유 1문장, "
                "빈 줄, 그다음 후보 영웅마다 한 줄씩 \"OO에게: ~할 때\" 형식으로 그 영웅을 고를 구체적 "
                f"상황(그 영웅의 스킬·궁극기 타이밍과 연결)을 적어라. {choice_candidates}를 한 명도 "
                "빠뜨리지 마라. 조합의 강점·운영 방식 설명, \"추천 영웅\" 머리줄, 다른 영웅 추천은 "
                "쓰지 마라 — 사용자는 조합 평가가 아니라 대상 선택을 물었다."
            )

        # 앞 답변의 표현을 묻거나 이의를 달면 앞 질문의 상황 그대로 그 부분만 답한다.
        if state.get("is_answer_followup") and state.get("previous_answer"):
            pick_answer_rule = (
                "사용자는 바로 앞 답변의 한 부분에 대해 뜻이나 이유를 묻거나 이의를 제기하고 있다. 앞 답변:\n"
                f"\"\"\"{state['previous_answer'][:1500]}\"\"\"\n"
                "맨 처음 질문이 다룬 상황과 시점, 입장을 그대로 유지해라 — 처음 질문이 스킬을 맞은 뒤나 당하는 과정을 "
                "물었다면 맞기 전에 피하는 법이나 스킬 시전자 입장의 운영으로 화제를 돌리지 마라(마지막 줄을 \"그러니 미리 대처해야 한다\"류 결론으로 맺지도 마라). 사용자가 이의를 제기했으면 첫 줄에 사용자 말이 "
                "맞는지 틀린지 먼저 답하고, 앞 답변이 틀렸거나 과장됐으면 그렇다고 인정한 뒤 바로잡아라. 앞 답변의 "
                "근거가 참고 문서에 있으면 문서가 무엇을 근거로 그렇게 봤는지 밝히되, 근거가 약하면 약하다고 써라. 앞 답변이 무슨 뜻이었는지 지어내서 변명하지 마라. "
                "사용자 질문에 이미 깔린 전제(누구나 아는 사실)를 되풀이하지 말고, 2~4줄로 그 부분만 답해라. "
                "운영 팁, 추천 영웅 블록은 쓰지 마라."
            )

        # 앞 목록에 영웅을 덧붙여 물으면 덧붙인 영웅만 답한다(목록을 다시 나열하지 않는다).
        added_heroes = (
            find_all_heroes((state.get("message") or "").split("이어서 묻는 말:")[-1])
            if state.get("is_hero_list_followup") else []
        )
        if added_heroes and state.get("previous_answer"):
            pick_answer_rule = (
                "사용자는 바로 앞 질문의 목록에 영웅을 덧붙여 묻고 있다. 앞 답변:\n"
                f"\"\"\"{state['previous_answer'][:1500]}\"\"\"\n"
                f"앞 질문의 상황 그대로 {', '.join(added_heroes)}만 한 줄씩 \"영웅 — 가능/불가, 어떤 스킬로, "
                "어떤 조건에서(예: 지상에서만, 공중에서는 불가)\"로 답해라. 앞 목록을 다시 나열하지 말고, "
                "덧붙이지 않은 다른 영웅 이야기나 운영 팁은 쓰지 마라."
            )

        # 우선 타겟 질문은 지금 영웅으로 누구를 노릴지 묻는다(교체 추천 블록을 만들지 않는다).
        target_priority_rule = (
            "추천 영웅 블록이나 다른 영웅으로 바꾸라는 이야기는 쓰지 마라 — 지금 영웅으로 상대 중 누구부터 노릴지 물었다."
            if state.get("is_target_priority_question") and state.get("target_priority") else ""
        )

        quick_actions_requested = False
        if is_simple_style:
            if pick_answer_rule:
                simple_recommend_rule = f"2. {pick_answer_rule}\n"
            elif named_howto_rule:
                simple_recommend_rule = f"2. {named_howto_rule}\n"
            elif target_priority_rule:
                simple_recommend_rule = f"2. {target_priority_rule}\n"
            elif swap_last:
                simple_recommend_rule = f"2. {swap_last_rule}\n"
            else:
                simple_recommend_rule = (
                    "2. 추천 영웅이 있으면 \"추천 영웅: 영웅1, 영웅2\" 한 줄 뒤 영웅마다 이름 줄과 "
                    "\"- \"로 시작하는 짧은 이유 1~2개를 적어라. 이 블록은 답변 전체에 한 번만 "
                    "만들어라 — 여러 역할을 함께 추천하더라도 블록을 역할마다 따로 만들지 말고 "
                    "한 블록에 모아 적고, 이름 옆 괄호로 역할을 밝혀라(예: 윈스턴(탱커)). "
                    "추천이 모두 같은 역할이면 괄호 없이 이름만 적어라. "
                    "없으면(운영 개선/유지 등) 이 블록 없이 서론 없이 바로 4번만 적어라.\n"
                )
            style_rules_1to5 = (
                "1. 게임 시작 전에 5초 안에 읽을 분량으로 써라. 할 일 줄 앞의 상황 판단은 한 줄(40자 안팎)만 쓰고, "
                "모든 줄은 한 줄에 45자 안팎으로 짧게 끊어라(이유를 길게 붙이지 마라). "
                "\"정리해 줄게\", \"알려드릴게요\" 같은 안내 문장, 은어·줄임말(추노, 순삭 등)은 쓰지 마라. "
                "문단 대신 핵심 아이디어당 한 줄, \\n으로 구분해라. "
                + (
                    "격식체 종결(~입니다 등) 대신 \"~하기 좋음\", \"~가능\" 같은 짧은 구로 끝내고, "
                    if is_command_style else
                    "줄마다 짧은 해요체 문장(~해요, ~좋아요)으로 끝내고 \"~하기 좋음\" 같은 명사형 끝맺음은 쓰지 말고, "
                )
                + "질문에 나온 영웅/상대를 되짚는 서두 없이 바로 본론부터 써라. 같은 섹션 안 항목은 빈 줄 없이 \\n으로만 "
                "구분하고, 빈 줄은 섹션 사이에만 써라.\n"
                + simple_recommend_rule
                + "3. 스킬은 단축키를 괄호로 붙여라(단축키는 '스킬 단축키 참고' 표 그대로)."
            )
            if explanation_question:
                style_rules_1to5 += (
                    "\n4. \"바로 할 것 3가지\"는 만들지 마라 — 할 일이 아니라 뜻·이유·사실 여부를 물었다."
                )
            elif is_hero_comparison_question:
                # 비교 질문은 "3가지"를 강제하지 않는다.
                style_rules_1to5 += (
                    "\n4. \"바로 할 것 3가지\"는 만들지 마라 — 사용자는 운영 팁이 "
                    "아니라 비교 결론을 원했다."
                )
            elif pick_answer_rule:
                style_rules_1to5 += (
                    "\n4. \"바로 할 것 3가지\"는 만들지 마라 — 운영법이 아니라 선택을 물었다."
                )
            else:
                quick_actions_requested = True
                style_rules_1to5 += (
                    f"\n4. {'본문 뒤에' if swap_last else '마지막에'} 빈 줄 하나를 두고, 지금 할 행동을 한 줄에 하나씩 "
                    "최대 5줄 적어라. 줄마다 다른 측면을 다루고 \"포지션: \", \"콤보: \", \"노릴 대상: \", "
                    "\"생존: \", \"궁극기: \"처럼 짧은 항목 이름을 앞에 붙여라(이 다섯 개는 예시다). "
                    "먼저 질문이 정확히 무엇을 묻는지 정하고, 줄마다 그것에 답하는 방법만 써라. 스킬 하나나 한 가지 행동(거리·타이밍·위치 등)을 묻는 좁은 질문이면 그 한 가지에 대한 줄만 2~3줄 쓰고, 묻지 않은 항목(콤보·노릴 대상·궁극기)은 쓰지 마라. 이미 앞 턴에 답한 내용을 되풀이하지 말고 줄 수를 억지로 채우지 마라. 제목 줄, 숫자 목록, \"- \"는 쓰지 마라 "
                    "— 다른 규칙에서 \"바로 할 것 3가지\"라고 부르는 것이 이 줄들이다."
                    + quick_actions_subject_rule
                    + target_line_rule
                )
            stay_preference_instruction = (
                "\"추천 영웅\" 블록과 \"운영 팁:\" 블록 없이 상황 판단 한 줄 뒤 4번의 할 일 줄만 적어라."
            )
            markdown_ban_text = (
                "answer에는 마크다운을 쓰지 마라. 단, 영웅별 이유·운영 팁·강점/약점 나열의 \"- \"만 허용한다. "
                "줄바꿈은 \\n으로."
            )
            markdown_forbidden_line = (
                "- 마크다운 문법(**, #, > 등). 단, 영웅별 이유·운영 팁·강점/약점 나열의 \"- \"만 예외로 허용."
            )
        else:
            style_rules_1to5 = (
                "1. 첫 문장은 이번 질문의 핵심에 바로 답해라. 질문이 예/아니오나 선택을 묻는 "
                "것이라면\n"
                "   운영 팁부터 늘어놓지 말고, 먼저 그 질문에 직접 답한 뒤 이유와 팁을 "
                "설명해라.\n"
                "2. 영웅 교체를 추천할 때는 위 허용 목록 안에서만 골라라.\n"
                + (
                    f"   {pick_answer_rule}\n" if pick_answer_rule else
                    f"   {named_howto_rule}\n" if named_howto_rule else
                    f"   {target_priority_rule}\n" if target_priority_rule else
                    f"   {swap_last_rule}\n" if swap_last else
                    "   추천 영웅 목록은 답변 전체에 한 번만 만들어라 — 여러 역할을 함께 "
                    "추천하더라도 역할마다 목록을 따로 만들지 말고 한 곳에 모아 적고,\n"
                    "   이름 옆 괄호로 역할을 밝혀라(예: 윈스턴(탱커)). 추천이 모두 같은 역할이면 "
                    "괄호 없이 이름만 적어라.\n"
                )
                + "3. 힐 부족·팀 문제처럼 현재 역할로 해결하기 어려운 상황이라면,\n"
                "   역할 변경 대신 \"현재 영웅으로 생존력을 높이는 법\" 또는 \"힐팩 활용\" 등 "
                "대안을 제시해라.\n"
                "4. 스킬명에 단축키를 같이 써라(단축키는 '스킬 단축키 참고' 표 그대로)."
            )
            if explanation_question:
                style_rules_1to5 += (
                    "\n5. \"바로 적용할 것 3가지\"는 만들지 마라 — 할 일이 아니라 뜻·이유·사실 여부를 물었다."
                )
            elif is_hero_comparison_question:
                style_rules_1to5 += (
                    "\n5. \"바로 적용할 것 3가지\"는 만들지 마라 — 사용자는 운영 팁이 "
                    "아니라 비교 결론을 원했다."
                )
            elif pick_answer_rule:
                style_rules_1to5 += (
                    "\n5. \"바로 적용할 것 3가지\"는 만들지 마라 — 운영법이 아니라 선택을 물었다."
                )
            else:
                style_rules_1to5 += (
                    "\n5. 본문 뒤에 \"바로 적용할 것 3가지\"를 적고, 2번의 교체 블록은 그 뒤에 둬라."
                    if swap_last else "\n5. 마지막에 \"바로 적용할 것 3가지\"를 적어라."
                    + quick_actions_subject_rule
                )
            stay_preference_instruction = (
                "첫 문장은 반드시 \"그 영웅을 유지해도 된다\" 또는 \"불리하지만 운영으로 풀 수 "
                "있다\"처럼\n"
                "   사용자의 선택을 존중하는 방향으로 답해라.\n"
                "   이후 그 영웅으로 상대 조합을 상대하는 구체적인 운영법을 제시해라."
            )
            markdown_ban_text = (
                "answer 안에서는 마크다운 문법(**볼드**, *   리스트, # 제목 등)을 쓰지 마라. "
                "줄바꿈은 \\n으로,\n"
                "목록은 \"1. \", \"2. \" 같은 일반 숫자/기호로만 표현해라. 마크다운 기호는 "
                "JSON 문자열 파싱을\n"
                "깨뜨릴 수 있으므로 절대 사용하지 마라."
            )
            markdown_forbidden_line = "- 마크다운 문법(**, *, #, - 등)"

        # 묻는 모양에 상관없이 지킬 답하기 규칙.
        style_rules_1to5 += (
            "\n※ 해도 되는지 묻는 말(\"들어가?\", \"써도 돼?\")에는 첫 줄에서 된다/안 된다와 그 조건을 먼저 말해라."
            "\n※ 스킬을 쓰는 쪽과 맞는 쪽을 바꾸지 마라. 기술을 다시 눌러 취소하는 것처럼 시전자의 조작은 그 영웅만 할 수 있고 "
            "맞은 쪽의 대처로 적지 마라."
            "\n※ 질문이 둘 이상이면 하나도 빠뜨리지 말고 모두 답해라."
        )
        # 대처법과 교체를 함께 물으면 대표 의도의 \"교체 금지\" 지시보다 이 지시가 앞선다.
        if swap_too and not swap_last:
            style_rules_1to5 += (
                "\n※ 이 질문은 바꿀 영웅도 함께 물었다. 앞 질문에 답한 뒤 답변 맨 끝에 \"영웅을 바꾼다면: 영웅1, 영웅2\" 한 줄과 "
                "영웅마다 \"- 영웅: 이유\" 한 줄을 반드시 적어라(최대 2명, 허용 영웅 안에서). 다른 영웅 추천을 막는 지시는 이 블록에는 적용하지 않는다."
            )

        # 답변 스타일 자체를 묻는 질문은 실제 규칙을 근거로 설명하게 한다(모델이 짐작으로 답하지 않게).
        raw_question = (state.get("message") or "").split("이어서 묻는 말:")[-1]
        if explanation_question and re.search(r"간단히|자세히|명령조", raw_question) and not find_all_heroes(raw_question):
            style_rules_1to5 += (
                "\n※ 이 질문은 이 챗봇의 답변 스타일을 묻는다. 아래 설명만 근거로 답하고 영웅 이름이나 게임 운영 이야기는 쓰지 마라: "
                "간단히는 인게임에서 빠르게 읽도록 짧은 줄을 해요체(~해요)로 쓰는 스타일이다. "
                "자세히는 복기용으로 문단으로 풀어 쓰고 마지막에 바로 적용할 것 3가지를 붙이는 스타일이다. "
                "명령조는 간단히와 같은 짧은 줄 형식이지만 줄 끝을 \"~하기\", \"~가능\" 같은 짧은 구로 끝맺는 스타일이다."
            )

        # 영웅 유지 안내는 stay일 때만 넣는다(우선 타겟 질문은 형식이 따로 있다).
        stay_intent_block = ""
        if state.get("compound_swap_target"):
            matchup_fact = TACTICS_FACTS.get((playing_hero, state["compound_swap_target"]), "")
            stay_intent_block = (
                f"\n6. 이번 답변은 {playing_hero}로 {state['compound_swap_target']}를 상대하는 "
                "방법만 맡는다. 스킬 사용 시점을 물으면 첫 문장에서 그 시점을 답해라. "
                "교체 후보와 여러 영웅의 스킬 목록은 본문에 쓰지 마라. "
                f"{matchup_fact}"
            )
        elif state.get("intent") == "stay" and not state.get("is_target_priority_question"):
            stay_intent_block = f"""
6. 사용자가 특정 영웅을 하고 싶다, 쓸 것이다, 고정으로 한다, 원챔이다, 해도 되냐고 말한 경우
   다른 영웅 추천을 먼저 하지 마라.
   {stay_preference_instruction}"""

        # performance_improve는 교체 의도가 아니라는 지시(비교 질문에는 넣지 않는다).
        performance_improve_instruction = ""
        if state.get("intent") == "performance_improve" and len(state.get("compared_heroes") or []) < 2 and not swap_too:
            performance_improve_instruction = """
9. 사용자는 지금 영웅을 계속 플레이하면서 스탯/실력/운영을 개선하고 싶어하는
   것이지, 다른 영웅으로 바꾸고 싶어하는 게 아니다. "추천 영웅" 블록을 만들거나
   다른 영웅으로 바꾸라고 제안하지 말고, 지금 영웅으로 무엇을 다르게 하면
   좋을지만 답해라. 단, 사용자가 본인이 아니라 팀원 전체나 다른 특정 팀원의
   활약/순위를 물었다면 이 지시를 따르지 말고 위 "스탯 분석 지시"의 순위
   관련 규칙을 따라라 — 그 팀원(들) 얘기만 답하고 본인 얘기는 꺼내지 마라."""

        # 맵 운영 질문은 추천을 직접 요청한 게 아니면 위치·타이밍 설명을 우선한다.
        map_strategy_instruction = ""
        if state.get("intent") == "map_strategy":
            map_strategy_instruction = """
10. 이 질문은 맵 운영에 대한 질문이다. 사용자가 영웅 추천이나 조합을 직접
    요청한 게 아니라면(예: 좋은 자리, 타이밍, 시야 확보를 묻는 질문), 영웅별
    추천 목록 형식으로 답하지 말고 질문에 직접 답하는 문단으로 설명해라.
    영웅 이름은 예시가 필요할 때만 짧게 언급해도 된다."""

        # 맵 이름 없이 맵 특징만 말한 질문은 특징 → 해당 맵들 → 조합 방식 → 영웅 순서로 답한다.
        if state.get("llm_map_feature"):
            map_strategy_instruction += """
11. 사용자가 맵 이름 없이 맵의 특징만 말하고 조합이나 영웅을 물었다. 아래 내용을 이 순서로 이어지는 문단으로 답해라.
    먼저 검색 결과의 "전장 구조 태그"에서 그 특징에 해당하는 분류와 그 분류의 맵 이름들을 알려준다(한 맵만 말하지 않는다).
    다음으로 그 특징에서 중요한 조합 방식을 검색 결과의 조합 태그·포지션 묶음 기준으로 설명한다.
    마지막으로 그 방식에 맞는 영웅을 역할별로 예로 든다. 문서에 없는 맵 이름은 쓰지 않는다.
    "(1)", "1." 같은 번호나 "전장 구조 및 관련 맵", "조합 방식", "추천 영웅 예시" 같은 소제목을 붙이지 마라. 위 순서는 지시일 뿐 답변의 구성 표기가 아니다."""

        # 카드 모드가 아닌 composition은 평가 질문이라 영웅 추천을 막는다.
        composition_evaluation_instruction = ""
        if state.get("intent") == "composition" and not state.get("recommend_card_mode"):
            comp_roster_size = resolve_roster_size(state.get("roster_size_effective"))
            # 아군 한 명은 조합이 아니라 정원 대비 빈자리를 따질 대상이 없다.
            roster_line = (
                f"\n    이번 판은 {roster_size_label(comp_roster_size)}이고 역할 정원은 "
                f"{roster_role_quota_text(comp_roster_size)}이다. 이 규격을 기준으로 "
                "조합이 균형 잡혔는지 판단하되, 규격에 맞으면 \"탱커 1명, 딜러 2명…\"이나 \"정석적인 "
                "규격\", \"완성된 조합\"처럼 인원 구성을 되짚는 문장은 쓰지 마라(사용자가 이미 안다). "
                "규격에서 벗어날 때만 그 점을 짧게 짚어라."
            ) if len(display_ally_team) >= 2 else (
                "\n    아군은 한 명만 정해졌다. 남은 자리 수나 \"추가로 필요한 역할\"을 사용자에게 "
                "설명하지 말고, 그 한 명과의 관계만 다뤄라."
            )
            # 정원이 찬 조합은 "내 자리"라는 개념이 없다.
            if state.get("roster_is_full"):
                roster_line += (
                    f"\n    아군 {comp_roster_size}명이 모두 정해진 완성된 조합이라 "
                    "사용자가 채울 빈자리가 없다. 사용자 개인이 무엇을 골라야 할지는 "
                    "다루지 말고, 팀 조합 전체가 어떤지를 평가해라."
                )
            composition_evaluation_instruction = f"""
11. 사용자는 이미 정한 아군 조합(위 "아군 조합")이 어떤지 평가해달라고 묻고
    있다(무엇을 더 뽑을지 추천해달라는 질문이 아니다). 그 조합의 강점/약점과
    함께 쓸 때의 운영 방식을 답변의 중심 내용으로 다뤄라. 부족한 역할이나
    약점이 있다면 "이런 부분이 아쉽다" 정도로 짧게만 짚고, 그걸 보완할 구체적인
    영웅을 여러 명 나열해서 추천하지는 마라 — 그건 이 답변이 할 일이 아니다.{roster_line}"""

        # 사용자가 자기 기록으로 플레이 스타일을 묻는 질문: 기록 요약만 근거로 답한다.
        records_instruction = ""
        if state.get("is_records_question"):
            records_summary = state.get("records_summary") or {}
            nl = chr(10)
            style_refs = nl.join(
                f"   [{h['hero']} 운용] " + (get_hero_playstyle(h["hero"]) or "문서 없음").replace(nl, " / ")
                for h in (records_summary.get("heroes") or [])[:2]
            )
            records_instruction = f"""
12. 사용자는 자신의 누적 기록(스탯창으로 분석한 판들)으로 자기 플레이 스타일을 묻고 있다. 아래 "내 기록 요약"만 근거로 답해라.
    영웅을 되묻지 말고, 일반론이나 영웅 소개를 쓰지 마라. 요약의 "판정" 줄을 그대로 근거로 삼고 없는 특징은 지어내지 마라.
    판 수가 적다고 적힌 영웅은 스타일을 단정하지 말고 "판 수가 적어 더 지켜봐야 한다"고 말해라. 승률은 판정에 적힌 것만 말해라.
    "허수 딜" 같은 단정 표현은 쓰지 말고 "피해량에 비해 처치가 적다"처럼 수치로 말해라.
    영웅별로 어떤 스타일인지, 그다음 전체적으로 장점·아쉬운 점을 말하고, 할 일은 그 약점에 맞는 행동으로 채워라.
    내 기록 요약:
{records_prompt_block(records_summary)}
{style_refs}"""

        # 두 스타일에 같은 형식을 적용하려고 style_rules 밖에 둔다.
        perk_instruction = ""
        if state.get("is_perk_question"):
            # 상황 정보가 있으면 단정하고, 없으면 조건만 제시한다.
            perk_situation_known = bool(
                has_stats
                or (state.get("enemy_team") and enemy_named_this_turn)
                or state.get("map_name")
            )
            if perk_situation_known:
                perk_choice_rule = (
                    "- 이번 대화에서 확인된 상황(스탯 / 상대 조합 / 맵)이 있으니 선택지만\n"
                    "  늘어놓고 끝내지 마라. 조합들을 모두 소개한 뒤 마지막에 \"추천 운용: "
                    "OO 운용\"\n  한 줄을 적고, 다음 줄에 왜 그 조합인지를 확인된 정보와 "
                    "직접 연결해 설명해라\n  (예: 데스가 많으니 포지션 전환과 이탈을 "
                    "강화하는 쪽). 나머지 조합은 위에 조건과\n  함께 그대로 남겨둔다."
                )
            else:
                perk_choice_rule = (
                    "- 상대 조합·맵·스탯처럼 판단 근거가 될 상황 정보가 이번 대화에 없다.\n"
                    "  어느 하나를 정답처럼 단정하지 말고 조합마다 \"언제 고르는지\"만 적어\n"
                    "  사용자가 상황을 보고 고르게 해라."
                )
            # 특전 답변은 항목이 많아 간단히에서 따로 더 줄인다.
            perk_brevity_rule = ""
            if is_simple_style:
                perk_brevity_rule = (
                    "\n- 도입부는 스탯을 짚는 한 줄 뒤에 짧은 진단 줄 1~2개만 붙여라"
                    "(목록 기호 없이 줄만 나눈다).\n  조합 설명 줄은 "
                    + (
                        "격식체(~입니다/~합니다) 대신 \"~보완\", \"~때 적합\"처럼 짧은 구로 끝내라."
                        "\n  추천 이유(\"*\" 줄) 하나만 문장으로 써도 된다."
                        if is_command_style else
                        "짧은 해요체 문장 하나로 끝내라."
                    )
                )
            perk_instruction = f"""

특전(퍼크) 답변 규칙:
- 특전은 보조 특전 칸에서 1개, 주요 특전 칸에서 1개를 고르는 것이다. 같은 칸의
  특전 두 개를 한 조합으로 묶지 마라 — 게임에서 불가능한 선택이다. 어떤 특전이
  보조이고 어떤 특전이 주요인지, 선택 방향이 좌클인지 우클인지는 검색된 문서의
  특전 데이터에 있는 그대로만 따르고, 문서에 없는 특전 이름이나 조합을 지어내지
  마라. 문서에 그 영웅의 특전 데이터가 없으면 추측하지 말고 확인이 필요하다고
  밝혀라.
- 특전은 같은 칸끼리만 서로 바꿀 수 있다. 보조 특전과 주요 특전을 "A 대신 B", "A보다 B"처럼
  서로 바꾸는 것으로 쓰지 마라(보조 특전 하나와 주요 특전 하나는 함께 고르는 것이다).
  "바로 할 것 3가지"에서 특전을 다시 고르거나 바꾸라고 하지 말고, 고른 특전으로 할 행동만 적어라.
- 문서에 운용 조합(기본 운용/안정 운용/공격 운용 등)이 있으면 그 조합들을 각각
  언제 고르는지 판단 기준과 함께 제시해라.
{perk_choice_rule}
- 조합 하나는 정확히 아래 형식으로 적어라(설명 줄은 두 칸 들여쓴 "- "로 시작).
- 기본 운용 : 나선 추진(보조 특전, 좌클) + 전속력(주요 특전, 좌클)
  - 맵과 상대 조합이 불확실할 때 가장 안정적인 선택입니다.
  - 나선 로켓(우클릭)의 명중률을 높여 킬 결정력을 보완합니다.
- 첫 줄에는 조합 이름과 특전 두 개까지만 적고 설명은 반드시 다음 줄부터 적어라.
  특전 이름과 설명을 " - "나 ":"로 같은 줄에 이어 붙이지 마라 — 설명 줄에는 그
  특전이 강화하는 기본 스킬 이름(예: 나선 로켓(우클릭))이 나오는데, 특전 이름과
  한 줄에 붙으면 특전을 두 개 고르는 것처럼 읽힌다.
- 같은 조합 안(제목 줄과 설명 줄들 사이, 설명 줄들끼리)에는 빈 줄을 넣지 말고
  줄을 붙여 써라. 빈 줄은 조합과 조합 사이에만 하나 넣는다.{perk_brevity_rule}"""

        # 포지션 질문은 스킬 사용법이 아니라 서는 곳과 움직임을 답해야 한다.
        position_instruction = ""
        if is_position_question(state.get("message", "")):
            position_hero = current_hero or ((state.get("focus_heroes") or [None])[0])
            position_instruction = f"""

포지션 질문 답변 규칙:
- 사용자는 {position_hero or "그 영웅"}로 플레이할 때 어디에 서고 어떻게 움직여야 하는지를 묻고 있다. 검색된 문서의
  "기본 위치"를 중심으로, 줄마다 서는 곳(본대·옆길·고지대·코너·후방 등)이나 움직이는 방법(언제 들어가고 언제
  빠지는지, 누구 곁에 있는지)을 적어라.
- 궁극기 충전, 스킬 연계, 처치 방법처럼 위치와 무관한 내용으로 줄을 채우지 마라. 스킬은 위치를 옮기거나
  자리를 지키는 데 쓰일 때만 언급해라.
- "바로 할 것 3가지"도 자리 잡기·이동에 관한 행동으로만 채워라."""

        # 아군 한 명과의 연계 질문은 문서의 궁합·협업 줄에 있는 연계만 쓴다.
        if tank_pair_blocked:
            position_instruction += f"""

연계 질문 답변 규칙:
- 지금은 {resolve_roster_size(state.get("roster_size_effective"))}대{resolve_roster_size(state.get("roster_size_effective"))} 규격이라 탱커는 팀에 한 명뿐이다. {current_hero}와 {pair_ally}는 둘 다 탱커라 같은 팀에 설 수 없다.
  첫 줄에 이 점을 짧게 말하고, 두 영웅의 연계법이나 궁합은 설명하지 마라. "바로 할 것 3가지"도 만들지 마라."""
        elif pair_ally:
            position_instruction += f"""

연계 질문 답변 규칙:
- 사용자는 {current_hero}로 플레이하면서 같은 팀 {pair_ally}와 어떻게 맞출지 묻고 있다. 검색 결과 맨 앞의
  "{current_hero} · {pair_ally} 궁합" 줄(두 영웅의 궁합 표와 협업 줄)을 근거로, {current_hero}가 할 행동을 적어라.
- 근거 문서에 없는 연계·타이밍·주의점을 지어내지 마라. 예를 들어 "A 직후 B를 쓰면 안 된다"는 문장은 문서에 그 내용이
  있을 때만 쓴다. 근거가 모자라면 줄 수를 줄여라.
- {pair_ally}의 스킬은 아래 스킬 표에 있는 이름으로만 부르고, 그 스킬이 실제로 하는 일과 맞게 써라.
- 문서 문장을 옮길 때 누가 누구에게 무엇을 하는지 바꾸지 마라. {pair_ally}의 성질을 말한 문장을 {current_hero}가 조심할
  행동으로 바꾸거나, 아군을 상대로 바꿔 읽지 마라. 뜻이 분명하지 않은 문장은 쓰지 말고 빼라.
- 한 줄에 두 영웅의 행동이 함께 나오면 "(아군 영웅)이 ~할 때 (내 영웅)은 ~"처럼 행동마다 주어를 밝혀라. 문서 문장에
  주어가 없으면 앞뒤 문장과 스킬 주인으로 누가 하는 행동인지 확인되는 경우에만 쓰고, 확인되지 않으면 빼라.
- 문서의 연계 별명(예: 윈풍참)은 처음 쓸 때 어떤 스킬을 어떻게 잇는 것인지 풀어 써라."""
        elif partner_roles:
            position_instruction += f"""

같이 할 영웅 질문 답변 규칙:
- 추천 영웅은 검색 결과 맨 앞의 "{current_hero} 궁합이 좋은 아군" 목록에서 골라라. 목록에 없는 영웅은 넣지 마라.
- 이유는 그 영웅 줄에 적힌 내용으로 쓰고, 줄에 없는 스킬 연계를 지어내지 마라. 스킬 이름은 그 스킬을 가진 영웅의 것으로만 써라
  (예: {current_hero}의 스킬을 추천 영웅이 쓰는 것처럼 쓰지 마라).
- 지난 패치·시즌 이야기("~이후", "~였다")는 옮기지 마라."""

        # 한 영웅의 연계 질문은 문서의 연계 줄에 적힌 순서·피해량만 쓴다.
        combo_hero = None if (pair_ally or partner_roles) else combo_question_hero(state)
        if combo_hero:
            position_instruction += f"""

연계 질문 답변 규칙:
- 검색 결과 맨 앞의 "{combo_hero} 연계" 줄들이 근거다. 연계마다 한 줄로 "연계 이름이나 목적: 스킬 순서(→로 잇기) — 피해량·쓰는 때"를 적어라.
- 스킬 순서와 피해량은 문서에 적힌 그대로 옮기고, 문서에 없는 연계·순서·수치를 지어내지 마라. 문서의 연계 별명은 어떤 스킬을 잇는 것인지 풀어 써라.
- 다른 영웅과 함께 하는 궁극기 연계는 사용자가 묻지 않았으면 한 줄 이내로만 덧붙여라.
- "바로 할 것 3가지"는 연계를 연습하거나 실전에서 쓰는 행동으로 채워라."""

        # 순서는 문서 판정으로 정해져 있고 LLM은 이유와 방법만 채운다.
        target_priority_instruction = ""
        target_priority_rows = state.get("target_priority") or []
        if state.get("is_target_priority_question") and target_priority_rows:
            ranked_lines = []
            for idx, row in enumerate(target_priority_rows, start=1):
                role_label = ROLE_LABELS.get(row["role"], "")
                if row["signed"] is None:
                    verdict = "상성 판정 없음"
                else:
                    verdict = f"유불리 {row['signed']:+.1f}"
                note = f" · {row['note']}" if row["note"] else ""
                tier_label = f"{row['tier_label']} · " if row.get("tier_label") else ""
                ranked_lines.append(f"{idx}. {row['hero']}({role_label}) — {tier_label}{verdict}{note}")
            ranked_text = "\n".join(ranked_lines)
            rule_line = target_rule_line(current_hero)
            rule_text = f"\n- 문서의 {current_hero} 처리 우선 원칙: {rule_line}" if rule_line else ""
            target_priority_instruction = f"""

우선 타겟 답변 규칙:
- 아래는 문서의 {current_hero} 처리 우선 원칙을 먼저, 같은 묶음 안에서는 상성 판정(유리한 상대 = 노리기
  쉬운 상대)을 따라 정렬한 상대 목록이다. **이 순서를 그대로 쓰고 임의로 바꾸지 마라.**{rule_text}
{ranked_text}
- 답변 본문은 이 순서 그대로 "1순위 OO: ..." 목록 하나로만 적어라. 상대 한 명당
  한 줄이고, 그 한 줄에 어디를 노려서 어떻게 잡는지를 적는다. 순위 이유를 따로 문단으로 설명하지 마라.
- "처리 우선: 최우선/우선"으로 표시된 상대는 그 줄 끝에 원칙이 말한 이유(예: 부활로 처치를 무효화한다)를 짧게 붙여라.
  "처리 우선: 피함"으로 표시된 상대는 "직접 노리지 말고 ~"처럼 어떻게 지나칠지를 적어라.
  "처리 우선: …", "유불리 +2.0" 같은 표시 자체는 답변에 옮기지 마라.
- 근거는 검색된 문서(각 상대의 기본 위치, 취약한 상대 판정/상황)에서만 가져와라.
  문서에 없는 스킬 이름이나 수치를 지어내지 마라.
- 한 줄의 이유는 그 줄 상대에 대한 것만 쓴다: 그 상대가 서는 곳, 그 상대가 약한 것, 위 목록에서 그 상대 옆에 적힌
  상성 설명, 그리고 {current_hero}의 스킬로 그 상대를 잡는 법. 다른 영웅에 대한 문장(그 상대가 노리는 영웅,
  다른 영웅의 약점)을 옮겨 오지 마라. 상대의 스킬은 피하거나 빠지기를 기다릴 대상으로만 쓰고, {current_hero}가 쓰는 것처럼 쓰지 마라.
- 목록 말고 다른 정리 문단("운영 팁", "정리" 등)을 새로 만들지 마라. 마무리는
  아래 답변 형식 규칙에 있는 것 하나만 쓴다.
- 상성 판정이 없는 상대는 목록 끝에 두고, 다른 상대와 같은 형식으로 어떻게 잡는지만
  적어라. "문서 근거 없음", "자료가 없다", "상성 정보가 없다"처럼 근거가 없다는
  사실은 사용자에게 필요 없는 정보라 답변에 쓰지 마라. 잡는 방법조차 검색된 문서에
  없으면 그 상대 줄은 빼라."""

        prompt = f"""
너는 오버워치 코칭 RAG 챗봇이다. 사용자에게 한국어로 답변해라.

{role_lock_block}

이번 사용자 질문: {state.get("message")}
{f"(참고: 직전 질문은 '{state.get('previous_user_message')}' 였고, 이번 질문은 그 후속이다. 이번 답변도 그 맥락—왜 교체를 고민하게 됐는지—을 이어받아 일관되게 답해라.)" if state.get("previous_user_message") and not current_hero_uncertain else ""}
스탯 입력 여부: {"있음" if has_stats else "없음"}

현재 컨텍스트:
- 카운터 대상: {display_target_enemy or "없음 (이번 질문에서 특정 상대를 언급하지 않음)"}
- 맵: {state.get("map_name")}
- 공격/수비: {state.get("side")}
- 상대 조합: {display_enemy_team}
- 아군 조합: {ally_team_prompt_text(display_ally_team)}
- 질문 의도: {state.get("intent")}
- 전략 판단: {state.get("recommendation_type") or "없음(직접 판단해라)"}
- 추천 영웅 후보: {state.get("recommended_heroes", [])}
- 판단 근거: {state.get("strategy_reason", "")}

스탯 정보:
{stat_summary or "없음"}
가장 위협적인 적: {display_high_threat or "없음"}

{stat_analysis_instruction}

스킬 단축키 참고:
{skill_shortcut_text}

검색된 문서:
{state.get("retrieval_text", "")}

아래 JSON 형식으로만 답해라. 다른 텍스트, 설명, 코드 펜스(```) 없이 JSON 객체 하나만 출력해라.
answer 값 안에 JSON을 다시 넣지 마라. answer는 사용자에게 보여줄 순수 텍스트만 담아라.
{markdown_ban_text}

{{
  "answer": "사용자에게 보여줄 최종 답변 (줄바꿈은 \\n으로 표현, 마크다운 금지)",
  "used_doc_ids": [1, 2]{suggested_questions_schema_line}
}}

답변 작성 규칙:
{style_rules_1to5}{enemy_naming_instruction}{swap_decision_instruction}{stay_intent_block}{performance_improve_instruction}{map_strategy_instruction}{composition_evaluation_instruction}{suggested_questions_rules}
{perk_instruction}{position_instruction}{records_instruction}
{target_priority_instruction}

절대 금지:
- 허용 목록 밖 역할의 영웅 추천 (역할 고정으로 게임 내 선택 불가)
- "[문서 1]", "(문서 1)" 같은 어떤 형태의 출처 표시도 금지
- "문서에 따르면", "~에서 언급했듯이" 같은 자료 인용 표현
{markdown_forbidden_line}
- 마우스·줌 감도, 키 설정, 그래픽 설정, 모니터·장비 같은 개인 환경 설정을 추천하지
  마라. 맞는 값이 사람마다 달라서, 검색된 문서에 수치가 있어도 쓰지 않는다. 사용자가
  직접 물었을 때만 특정 값을 정해 주지 말고 고르는 기준을 말해라.
- 사용자 질문을 고쳐 쓴 제목 줄("~와 ~ 안내", "~ 방법 정리")로 답변을 시작하지 마라.
- 한 문장이나 낱말 중간에서 줄을 바꾸지 마라. 줄바꿈은 문단 사이와 항목 사이에만 쓴다.
- 질문의 주어와 대상 방향을 바꾸지 마라. "상대 스킬을 어떻게 부수는지·막는지·피하는지" 물으면 그 스킬을 상대로
  내 영웅이 할 수 있는 행동을 답해라. 문서에 "상대 스킬이 내 스킬을 쉽게 부순다" 같은 상성 문장이 있어도
  그것을 질문에 대한 방법처럼 쓰지 마라.
- 사용자가 말하지 않은 상황을 단정적으로 지어내서 답변 서두에 전제로 깔지 마라.
  "이번 사용자 질문" 원문에 없는 상대의 의도나 행동을 사실처럼 서술하지 말고,
  사용자가 실제로 말한 내용과 위 컨텍스트에 있는 정보만 근거로 답해라.
"""

        raw_text = call_llm_text(llm, prompt)

        if isinstance(raw_text, list):
            raw_text = "\n".join(str(item) for item in raw_text)
        elif not isinstance(raw_text, str):
            raw_text = str(raw_text)

        parsed = safe_json_loads(raw_text, default={})

        if isinstance(parsed, dict) and parsed.get("answer"):
            raw_answer = parsed["answer"].replace("\\n", "\n")
            used_doc_ids = parsed.get("used_doc_ids", [])
        else:
            answer_match = re.search(
                r'"answer"\s*:\s*"((?:[^"\\]|\\.)*)"',
                raw_text, re.DOTALL
            )
            if answer_match:
                raw_answer = answer_match.group(1).replace("\\n", "\n").replace('\\"', '"')
                logger.info("[FALLBACK] answer 필드 정규식 추출 성공")
            else:
                # JSON이 잘린 경우 answer 값만 뽑는다.
                truncated_match = re.search(
                    r'"answer"\s*:\s*"((?:[^"\\]|\\.)*)\\?$',
                    raw_text, re.DOTALL
                )
                if truncated_match:
                    raw_answer = truncated_match.group(1).replace("\\n", "\n").replace('\\"', '"')
                    raw_answer = re.sub(r'\\+$', '', raw_answer).rstrip()
                    logger.warning("[FALLBACK] answer 필드가 중간에 잘림(max_output_tokens 의심), 잘린 내용으로 대체")
                else:
                    cleaned = re.sub(r'```(?:json)?\s*[\s\S]*?```', '', raw_text, flags=re.IGNORECASE)
                    cleaned = re.sub(r'\{[\s\S]*"answer"[\s\S]*\}', '', cleaned)
                    raw_answer = cleaned.strip() or raw_text
                    logger.warning("[FALLBACK] answer 필드 추출 실패, raw_text 정제본 사용")
            used_doc_ids = []

        if not isinstance(used_doc_ids, list):
            used_doc_ids = []
        used_doc_ids = [int(d) for d in used_doc_ids if str(d).isdigit()]

        # 특전 답변의 "- "는 형식의 일부라 스타일과 무관하게 보존한다.
        is_perk_answer = bool(state.get("is_perk_question"))
        answer = sanitize_answer_for_user(
            raw_answer, keep_dash_bullets=is_simple_style or is_perk_answer
        )
        if is_perk_answer:
            answer = format_perk_answer(answer)
        if is_command_style:
            answer = shorten_polite_endings(answer)
        if is_simple_style:
            answer = tidy_simple_sections(answer, quick_actions=quick_actions_requested)
        answer = label_swap_reasons(answer)
        if score_ranking_heroes and len(compared_heroes) < 2:
            answer = enforce_ranking_order(answer, score_ranking_heroes)
        if stat_analysis_instruction:
            # 판이 끝난 뒤 스탯을 보고 하는 조언이라 "바로 할 것"보다 다음 판 기준이 맞다.
            answer = relabel_quick_actions_for_review(answer)

        if answer_allowed_hero_set is not None:
            # 사용자가 언급한 영웅은 추천이 아니라 인용이다.
            user_mentioned_heroes = set(find_all_heroes(state.get("message", "")))

            enemy_context_heroes = set()

            target_enemy = state.get("target_enemy")
            if target_enemy:
                enemy_context_heroes.add(normalize_hero_name(target_enemy))

            high_threat_enemy = state.get("high_threat_enemy")
            if high_threat_enemy:
                enemy_context_heroes.add(normalize_hero_name(high_threat_enemy))

            for h in state.get("enemy_team", []) or []:
                normalized = normalize_hero_name(h)
                if normalized:
                    enemy_context_heroes.add(normalized)

            # enemy_stats는 enemy_team과 별도 경로로 남으므로 함께 본다.
            for h in (state.get("enemy_stats") or {}).keys():
                normalized = normalize_hero_name(h)
                if normalized:
                    enemy_context_heroes.add(normalized)

            # 실제 팀원 이름이 치환되지 않도록 my_team_stats도 함께 본다.
            ally_context_heroes = {
                normalize_hero_name(h) for h in (state.get("ally_team") or []) if h
            }
            for h in (state.get("my_team_stats") or {}).keys():
                normalized = normalize_hero_name(h)
                if normalized:
                    ally_context_heroes.add(normalized)

            # 역할 고정은 교체·추천을 막는 장치라, 추천 줄에 나온 영웅만 본다
            # ("라마트라 절멸 타이밍에 나노"처럼 예시로 든 이름은 치환하지 않는다).
            forbidden_in_answer = list(dict.fromkeys(
                h for h in recommended_heroes_in_answer(answer)
                if (
                    h not in answer_allowed_hero_set
                    and h not in user_mentioned_heroes
                    and h not in enemy_context_heroes
                    and h not in ally_context_heroes
                )
            ))

            if forbidden_in_answer:
                logger.warning(
                    "[ROLE VIOLATION] 답변에 허용 범위 밖 영웅 등장: %s (current_hero=%s role=%s, "
                    "user_mentioned=%s) — 추천 줄에서 제거",
                    forbidden_in_answer, current_hero, current_hero_role, user_mentioned_heroes,
                )
                role_label_kor = (
                    role_filter_label(role_filter)
                    if parse_role_filter(role_filter)
                    else ROLE_LABELS.get(current_hero_role, "현재 역할")
                )

                # 허용 역할 밖 영웅의 추천 줄·항목을 지운다.
                answer = remove_from_recommendation_lines(answer, forbidden_in_answer)

                if partner_roles:
                    roster = resolve_roster_size(state.get("roster_size_effective"))
                    notice = (
                        f"\n\n⚠ {roster}대{roster}에서는 같은 팀에 "
                        f"{'/'.join(ROLE_LABELS[r] for r in partner_roles)} 자리만 남아 그 역할 영웅만 추천했어요."
                    )
                else:
                    notice = (
                        f"\n\n⚠ 역할 고정 모드에서는 {role_label_kor} 역할만 선택 가능합니다. "
                        f"위 추천은 {role_label_kor} 영웅 기준으로 제한되었습니다."
                    )
                answer = answer + notice

        # 교체까지 물은 답의 교체 블록에는 상대 영웅을 남기지 않는다.
        if swap_too and "영웅을 바꾼다면" in answer:
            enemies = [h for h in dict.fromkeys([*(state.get("enemy_team") or []), state.get("target_enemy")]) if h]
            head, marker, tail = answer.partition("영웅을 바꾼다면")
            if enemies and find_all_heroes(tail):
                answer = head + remove_from_recommendation_lines(marker + tail, enemies)

        # 스킬 태그 목록 질문은 문서 태그 표에 없는 영웅 줄을 지운다(LLM이 비슷한 성질의 영웅을 덧붙인다).
        if skill_tag and hero_enumeration:
            tag_heroes = set(get_skill_tag_index().get(skill_tag, {}))
            off_tag = [h for h in recommended_heroes_in_answer(answer) if h not in tag_heroes]
            if tag_heroes and off_tag:
                logger.info("[SKILL TAG] '%s' 태그 표에 없는 영웅 줄 제거: %s", skill_tag, off_tag)
                answer = remove_from_recommendation_lines(answer, off_tag)

        retrieved_docs = state.get("retrieved_docs", [])
        used_docs = [doc for doc in retrieved_docs if int(doc.get("doc_id", -1)) in used_doc_ids]
        used_doc_metadata = []

        if used_docs:
            logger.info("========== AI 답변 참고 문서 ==========")
        for doc in used_docs:
            metadata = doc.get("metadata", {})
            preview = doc.get("content", "")[:300].replace("\n", " ")
            used_doc_metadata.append({
                "doc_id": doc.get("doc_id"),
                "query": doc.get("query"),
                "metadata": metadata,
                "preview": preview,
            })
            logger.info("[AI USED DOC %s] query=%s metadata=%s preview=%s",
                        doc.get("doc_id"), doc.get("query"), metadata, preview)
        if used_docs:
            logger.info("======================================")

        result = {"answer": answer, "used_doc_ids": used_doc_ids, "used_doc_metadata": used_doc_metadata}
        if is_simple_style:
            result["suggested_questions"] = extract_inline_suggested_questions(parsed)
        return result

    except Exception as exc:
        logger.exception("generate_answer_node 오류: %s", exc)
        return {"error": str(exc)}


def _clean_matchup_hero_list(
    items: Any, exclude: Optional[Any], allowed_set: Optional[set]
) -> List[Dict[str, str]]:
    """카드의 hero/note 목록에서 영웅이 아니거나 제외 대상/역할 밖인 항목을 뺀다."""
    valid_heroes = {normalize_hero_name(h) for h in HEROES}
    if exclude is None:
        exclude_set: set = set()
    elif isinstance(exclude, str):
        exclude_set = {exclude}
    else:
        exclude_set = set(exclude)
    cleaned: List[Dict[str, str]] = []
    seen = set()
    for item in items or []:
        if not isinstance(item, dict):
            continue
        hero_name = normalize_hero_name(str(item.get("hero", "")).strip())
        if not hero_name or hero_name in exclude_set or hero_name in seen:
            continue
        if hero_name not in valid_heroes:
            continue
        if allowed_set is not None and hero_name not in allowed_set:
            continue
        note = str(item.get("note", "")).strip()
        cleaned.append({"hero": hero_name, "note": note})
        seen.add(hero_name)
    return cleaned


def generate_matchup_answer_node(state: ChatbotGraphState) -> ChatbotGraphState:
    """카운터 질문에 짧은 설명 + 상성 카드(어려운/쉬운 영웅 목록)로 답한다."""
    if state.get("error"):
        return state

    try:
        _chatbot, _retriever, llm = chatbot_service.get_chatbot_components()

        subject = state.get("matchup_subject")
        is_subject_enemy = state.get("matchup_subject_is_enemy", False)
        subject_role = HERO_TO_ROLE.get(subject) if subject else None
        subject_role_label = ROLE_LABELS.get(subject_role, "알 수 없음")

        answer_style = state.get("answer_style") or "detailed"
        is_simple_style = is_short_style(answer_style)

        role_filter = state.get("role_filter") or "all"
        role_filter_explicit = state.get("role_filter_explicit", False)
        current_hero_role = state.get("current_hero_role")
        # 명시 선택이 없으면 현재 영웅 역할을 우선한다.
        if (
            not role_filter_explicit
            and current_hero_role
            and current_hero_role in ROLE_HEROES
            and role_filter != current_hero_role
        ):
            role_filter = current_hero_role

        # hard_heroes만 역할 제한을 받는다(easy_heroes는 정보 제공용).
        if parse_role_filter(role_filter):
            hard_role_constraint = (
                f"hard_heroes는 반드시 {role_filter_label(role_filter)} 역할만: "
                f"{', '.join(heroes_for_role_filter(role_filter))}\n"
                "이 목록 밖의 영웅은 어떤 이유로도 넣지 마라."
            )
            if len(parse_role_filter(role_filter)) > 1:
                # 남은 자리가 두 역할 중 하나면 양쪽을 함께 제시한다.
                hard_role_constraint += (
                    f"\n{role_filter_label(role_filter)} 두 역할을 골고루 섞어서 넣어라."
                )
            hard_allowed_set: Optional[set] = {
                normalize_hero_name(h) for h in heroes_for_role_filter(role_filter)
            }
        elif role_filter == "all":
            hard_role_constraint = (
                "hard_heroes는 특정 역할로 제한하지 말고, 탱커/딜러/힐러 각 역할에서 "
                "최소 1명씩 골고루 포함해라. 한 역할에만 치우치지 마라."
            )
            hard_allowed_set = None
        else:
            hard_role_constraint = "hard_heroes 역할 제한 없음."
            hard_allowed_set = None

        intro_length_instruction = (
            "1~2문장으로 아주 짧게" if is_simple_style else "2~3문장으로 자연스럽게 풀어서"
        )
        subject_context = (
            f"{subject}는 상대팀이 사용 중인(또는 카운터하려는) 영웅이다."
            if is_subject_enemy
            else f"{subject}는 사용자가 현재 플레이 중인 영웅이다."
        )

        prompt = f"""
너는 오버워치2 코칭 RAG 챗봇의 상성표(매치업 카드) 생성 모듈이다.

분석 대상 영웅: {subject} (역할: {subject_role_label})
{subject_context}

사용자 질문: {state.get("message")}
질문 의도: {state.get("intent")}

역할 제한 규칙:
{hard_role_constraint}

검색된 문서:
{state.get("retrieval_text", "")}

스킬 단축키 참고:
{_skill_reference_text(state, subject)}

아래 JSON 형식으로만 답해라. 다른 텍스트, 설명, 코드 펜스(```) 없이 JSON 객체 하나만
출력해라. 마크다운 문법(**, *, #, - 등)을 쓰지 마라.

{{
  "intro": "채팅에 보여줄 짧은 설명 ({intro_length_instruction}, 마크다운 금지, 줄바꿈은 \\n으로)",
  "hard_heroes": [{{"hero": "영웅 이름", "note": "10자 내외 짧은 설명"}}],
  "easy_heroes": [{{"hero": "영웅 이름", "note": "10자 내외 짧은 설명"}}]{SUGGESTED_QUESTIONS_INLINE_SCHEMA_LINE if is_simple_style else ""}
}}

규칙:
1. hard_heroes: {subject}를 상대하기 어렵게 만드는(즉 {subject}의 카운터가 되는) 영웅을
   3~4명 골라라. note는 카운터 강도를 "카운터 강도 높음", "카운터 강도 중간",
   "카운터 강도 낮음" 중 하나로 표현해라.
2. easy_heroes: {subject}가 상대하기 쉬운(즉 {subject}에게 유리한) 영웅을 3~4명 골라라.
   이쪽은 추천 픽이 아니라 정보 제공용이므로 역할 제한 없이 자유롭게 골라도 된다.
   note는 왜 유리한지 짧게 표현해라(예: "압박하기 쉬움", "진입 성공 시 유리",
   "스킬이 빠지면 압박 가능").
3. hard_heroes/easy_heroes 어디에도 {subject} 자신은 넣지 마라.
4. intro는 {subject}의 특징과 왜 이런 상성이 생기는지 자연스러운 한국어 문장으로
   설명해라. 목록이나 영웅 이름을 나열하는 형태로 쓰지 마라 — 그건 카드가 이미 보여준다.
5. "[문서 1]" 같은 출처 표시나 "문서에 따르면" 같은 인용 표현은 절대 쓰지 마라.
{SUGGESTED_QUESTIONS_INLINE_RULES if is_simple_style else ""}
"""

        raw_text = call_llm_text(llm, prompt)
        if isinstance(raw_text, list):
            raw_text = "\n".join(str(item) for item in raw_text)
        elif not isinstance(raw_text, str):
            raw_text = str(raw_text)

        parsed = safe_json_loads(raw_text, default={})
        if not isinstance(parsed, dict):
            parsed = {}

        intro = sanitize_answer_for_user(str(parsed.get("intro") or ""), keep_dash_bullets=False)
        hard_heroes = _clean_matchup_hero_list(parsed.get("hard_heroes"), subject, hard_allowed_set)
        easy_heroes = _clean_matchup_hero_list(parsed.get("easy_heroes"), subject, None)

        if not intro and not hard_heroes and not easy_heroes:
            # 파싱 실패 시 카드 없이 안내 문구만 남긴다.
            logger.warning("[MATCHUP CARD] 파싱 실패, 안내 문구로 대체. raw=%s", raw_text)
            intro = "상성 정보를 불러오지 못했습니다. 다시 질문해 주세요."

        matchup_card = None
        if hard_heroes or easy_heroes:
            matchup_card = {
                "subject": subject,
                "subject_role": subject_role,
                "is_enemy": is_subject_enemy,
                "hard_heroes": hard_heroes,
                "easy_heroes": easy_heroes,
            }

        result = {
            "answer": intro,
            "matchup_card": matchup_card,
            "recommendation_type": "matchup_card",
            "recommended_heroes": [h["hero"] for h in hard_heroes],
        }
        if is_simple_style:
            result["suggested_questions"] = extract_inline_suggested_questions(parsed)
        return result

    except Exception as exc:
        logger.exception("generate_matchup_answer_node 오류: %s", exc)
        return {"error": str(exc)}


def _main_heroes_rule(state: ChatbotGraphState, number: str) -> str:
    """이 기기에서 자주 한 영웅이 있으면, 운용이 비슷한 영웅을 먼저 추천하게 하는 지시."""
    mains = state.get("main_heroes") or []
    if not mains:
        return ""
    names = ", ".join(f"{m['hero']}({m['count']}판)" for m in mains)
    styles = "\n".join(
        f"   [자주 한 영웅] {m['hero']}: " + (get_hero_playstyle(m["hero"]) or "문서 없음").replace("\n", " / ")
        for m in mains
    )
    return (
        f"\n{number}. 사용자가 스탯창으로 분석한 판에서 자주 한 영웅은 {names}이다(사용자가 직접 말한 것이 아니다). "
        "역할 제한 안에서 조합에 가장 맞는 영웅을 먼저 생각하고, 그 영웅의 운용이 자주 한 영웅과 다르면 "
        "자주 한 영웅과 운용(사거리·진입 방식·서는 위치)이 비슷하면서 조합에도 맞는 영웅을 맨 앞에 추천해라. "
        "이때 \"이 조합에는 X, Y가 잘 맞지만 주로 A, B를 하시니 운용이 비슷한 C를 추천해요\"처럼 이유를 밝히고, "
        "그 영웅의 이유에는 자주 한 영웅과 무엇이 비슷한지 적어라. 자주 한 영웅이 역할 제한 안에 있고 조합에도 맞으면 "
        "그 영웅을 맨 앞에 두고 그렇게 밝혀라. 운용이 비슷한지는 아래 줄(문서의 역할·운영 태그·기본 위치)로 판단하고, "
        "비슷한 후보가 조합에 맞지 않으면 억지로 넣지 말고 이 지시는 무시해라.\n" + styles
    )


def generate_recommend_card_node(state: ChatbotGraphState) -> ChatbotGraphState:
    """추천 영웅 카드(단일 목록 + 이유)로 답한다(모드는 recommend_card_mode)."""
    if state.get("error"):
        return state

    try:
        _chatbot, _retriever, llm = chatbot_service.get_chatbot_components()

        mode = state.get("recommend_card_mode")
        answer_style = state.get("answer_style") or "detailed"
        is_simple_style = is_short_style(answer_style)
        intro_length_instruction = (
            "결론 1문장만" if is_simple_style else "2~3문장으로 자연스럽게 풀어서"
        )

        role_filter = state.get("role_filter") or "all"
        role_filter_explicit = state.get("role_filter_explicit", False)
        current_hero = state.get("current_hero")
        current_hero_role = state.get("current_hero_role")
        # 명시 선택이 없으면 현재 영웅 역할을 우선한다.
        if (
            not role_filter_explicit
            and current_hero_role
            and current_hero_role in ROLE_HEROES
            and role_filter != current_hero_role
        ):
            role_filter = current_hero_role
        # 역할을 밝히지 않았으면 질문이 요구한 역할("어울리는 딜러는?")로 좁힌다.
        pick_role = requested_pick_role(state.get("message") or "")
        if not role_filter_explicit and not current_hero_role and pick_role:
            role_filter = pick_role
        # 내 영웅과 함께 할 영웅이면 내 역할이 아니라 자리가 남는 역할에서 고른다.
        if mode == "composition" and not role_filter_explicit and asks_partner_for_self(state.get("message") or "", current_hero):
            partner_roles = partner_open_roles(current_hero, state.get("ally_team") or [], state.get("roster_size_effective"))
            if pick_role in partner_roles:
                partner_roles = [pick_role]
            role_filter = make_role_filter(partner_roles) or role_filter

        if parse_role_filter(role_filter):
            role_constraint = (
                f"추천 영웅은 반드시 {role_filter_label(role_filter)} 역할만: "
                f"{', '.join(heroes_for_role_filter(role_filter))}\n"
                "이 목록 밖의 영웅은 어떤 이유로도 넣지 마라."
            )
            if len(parse_role_filter(role_filter)) > 1:
                # 남은 자리가 두 역할 중 하나면 양쪽을 함께 제시한다.
                role_constraint += (
                    f"\n사용자는 {role_filter_label(role_filter)} 중 무엇을 할지 아직 정하지 않았다. "
                    "두 역할 영웅을 골고루 섞어서 추천하고, 추천 이유에 어느 역할인지 밝혀라."
                )
            allowed_set: Optional[set] = {
                normalize_hero_name(h) for h in heroes_for_role_filter(role_filter)
            }
        elif role_filter == "all":
            role_constraint = (
                "추천 영웅은 특정 역할로 제한하지 말고, 탱커/딜러/힐러 각 역할에서 "
                "최소 1명씩 골고루 포함해라. 한 역할에만 치우치지 마라."
            )
            allowed_set = None
        else:
            role_constraint = "역할 제한 없음. 상황에 맞는 영웅을 자유롭게 추천해라."
            allowed_set = None

        exclude_heroes: set = set()
        if current_hero:
            exclude_heroes.add(current_hero)
        ally_team = state.get("ally_team") or []
        exclude_heroes.update(ally_team)

        enemy_team = state.get("enemy_team") or []
        target_enemy = state.get("target_enemy")
        enemy_named_this_turn = state.get("enemy_named_this_turn", False)
        display_enemy_team = enemy_team if enemy_named_this_turn else []
        display_target_enemy = target_enemy if enemy_named_this_turn else None

        if mode == "composition":
            ally_display = ", ".join(
                f"{h}({ROLE_LABELS.get(HERO_TO_ROLE.get(h), '?')})" for h in ally_team
            ) or "없음"
            # 인원수 규격을 프롬프트에 명시한다.
            roster_size = resolve_roster_size(state.get("roster_size_effective"))
            open_slots = max(1, roster_size - len(ally_team))
            if len(ally_team) == 1:
                # 아군 한 명과의 합을 묻는 질문은 나머지 조합을 모른다.
                context_block = f"""
사용자는 아군 {ally_team[0]}와 합이 잘 맞는 영웅을 묻고 있다. 나머지 아군 조합과
사용자가 어느 자리인지는 모른다 — 조합이나 빈자리를 가정하지 말고 {ally_team[0]}
한 명과 함께 할 때의 합만 근거로 삼아라.
상대 조합: {', '.join(display_enemy_team) if display_enemy_team else '없음'}"""
                # 영웅마다 실제로 서는 위치와 협업 대상을 문서에서 가져와 근거로 준다.
                if allowed_set:
                    teamplay_lines = [
                        f"[아군] {ally_team[0]}: {get_hero_teamplay(ally_team[0]) or '문서 없음'}"
                    ] + [
                        f"[후보] {hero}: {get_hero_teamplay(hero)}"
                        for hero in heroes_for_role_filter(role_filter)
                        if hero not in exclude_heroes and get_hero_teamplay(hero)
                    ]
                    context_block += (
                        "\n\n영웅별 기본 위치와 협업(원본 문서). 추천 영웅은 이 내용상 "
                        f"{ally_team[0]}와 같이 싸우는 방식이 맞는 영웅을 고르고, note도 여기 적힌 "
                        "위치·플레이와 맞게 써라:\n" + "\n".join(teamplay_lines)
                    )
            else:
                context_block = f"""
이번 판은 {roster_size_label(roster_size)}이다(한 팀 {roster_size}명, 역할 정원은
{roster_role_quota_text(roster_size)}).
아군 조합(이미 정해진 인원): {ally_display}
상대 조합: {', '.join(display_enemy_team) if display_enemy_team else '없음'}
사용자를 포함해 아직 {open_slots}자리가 비어 있다. 사용자는 아직 영웅을 고르지
않았고, 그중 자기 자리를 채울 영웅을 고르는 상황이다. 남은 역할은 이미 위 역할
제한에 반영돼 있다."""
            # 상대를 아는 턴에만 상대 분석 단계를 넣는다.
            if display_enemy_team or display_target_enemy:
                enemy_step = "1. 상대팀에서 가장 위협적인 영웅 1~2명을 찾고, 왜 위협적인지 설명해라."
            else:
                enemy_step = (
                    "1. 상대 조합은 확인되지 않았다. 상대 영웅을 추측하지 말고 아군 조합과 "
                    "사용자가 말한 상황만 근거로 삼아라."
                )
            ally_step = (
                f"2. {ally_team[0]}가 주로 무엇을 하고(위치·진입 방식·궁극기) 무엇이 부족한지 짚고, "
                f"{ally_team[0]}와 실제로 합을 맞출 수 있는 영웅을 찾아라."
                if len(ally_team) == 1 else
                "2. 아군 조합의 강점과 약점을 아군 영웅 이름을 짚어가며 판단해라."
            )
            task_instruction = f"""
분석 순서:
{enemy_step}
{ally_step}
3. 사용자 질문에 조건이 있으면(예: 자가 치유가 되는 영웅, 특정 아군과 맞는 영웅)
   그 조건을 만족하는 영웅만 후보로 남겨라.
4. 위 역할 제한 안에서, 그 조건과 아군 조합 시너지를 함께 만족하는 영웅을
   추천해라."""
        else:  # swap
            context_block = f"""
현재 영웅: {current_hero or '알 수 없음'}(역할: {ROLE_LABELS.get(current_hero_role, '알 수 없음')})
카운터 대상/상대 조합: {display_target_enemy or (', '.join(display_enemy_team) if display_enemy_team else '없음')}
사용자는 지금 영웅이 힘들어서 같은 역할 안에서 교체를 고민하고 있다."""
            task_instruction = """
분석 순서:
1. 왜 지금 영웅이 힘든지 사용자 질문과 상대 조합을 근거로 짧게 짚어라.
2. 위 역할 제한 안에서, 그 어려움을 해결할 수 있는 대안 영웅을 추천해라."""

        # 상대를 말하지 않은 턴에는 문서 속 영웅을 상대로 단정하지 못하게 막는다
        # (generate_answer_node의 enemy_naming_instruction과 같은 규칙).
        enemy_naming_rule = ""
        if not display_enemy_team and not display_target_enemy:
            enemy_naming_rule = (
                "\n7. 이번 질문에서 상대 조합은 확인되지 않았다. 검색된 문서에 영웅 이름이"
                " 나오더라도 사용자가 그 영웅을 마주했다고 단정하지 말고, intro와 note에"
                " 특정 상대 영웅 이름을 쓰지 마라(\"파라 대응에 유리\" 같은 표현 금지)."
                " 상대를 지칭해야 하면 \"상대 공중 영웅\", \"다이브해오는 적\"처럼"
                " 일반적 표현만 써라."
            )

        prompt = f"""
너는 오버워치2 코칭 RAG 챗봇의 "추천 영웅 카드" 생성 모듈이다.
{context_block}

사용자 질문: {state.get("message")}
질문 의도: {state.get("intent")}

역할 제한 규칙:
{role_constraint}
{task_instruction}

검색된 문서:
{state.get("retrieval_text", "")}

스킬 단축키 참고:
{_skill_reference_text(state)}

아래 JSON 형식으로만 답해라. 다른 텍스트, 설명, 코드 펜스(```) 없이 JSON 객체 하나만
출력해라. 마크다운 문법(**, *, #, - 등)을 쓰지 마라.

{{
  "intro": "채팅에 보여줄 짧은 설명 ({intro_length_instruction}, 마크다운 금지, 줄바꿈은 \\n으로)",
  "recommended_heroes": [{{"hero": "영웅 이름", "note": "20자 이내, 사용자 조건이나 아군 시너지와 연결한 이유"}}],
  "caution": "추천 전체에 공통으로 해당하는 주의 1문장(없으면 빈 문자열)"{SUGGESTED_QUESTIONS_INLINE_SCHEMA_LINE if is_simple_style else ""}
}}

규칙:
1. recommended_heroes는 위 역할 제한 목록 안에서 3~4명 골라라. 현재 영웅이나
   이미 정해진 아군 인원은 다시 추천하지 마라.
2. note는 20자 이내로 짧게 쓰되, 반드시 (a) 사용자가 질문에서 밝힌 조건이나
   (b) 아군 특정 영웅(이름을 밝혀서)과의 시너지 중 하나와 연결해라(예:
   "생체 자기장으로 자가 치유", "둠피스트 진입에 맞춰 후속 진입"). 조건·아군과
   무관한 일반적 장점만 적은 note는 쓰지 마라.
3. 검색된 문서에 없는 상성이나 수치는 지어내지 마라. 퍼센트, 승률, 티어
   통계는 절대 언급하지 마라. 확실하지 않으면 추측하지 말고 "문서 기준으로는
   확인되지 않는다"고 답해라.
4. intro는 자연스러운 한국어 문장으로 설명해라. 영웅 이름을 나열하는 형태로
   쓰지 마라 — 그건 카드가 이미 보여준다. intro 첫 문장은 어떤 영웅이 왜 맞는지에
   대한 결론이어야 한다(예: "근접 싸움을 같이 해줄 딜러가 잘 맞아요"). "~조합이
   유리", "~의 강점과 운영 방식"처럼 제목 역할만 하는 문장이나 "상황에 맞게 선택해
   보자"처럼 정보 없는 권유 문장은 쓰지 마라.
   아군 특정 영웅과의 합을 묻는 질문이면, note는 그 영웅과 아군이 실제로 함께 하는
   플레이(누가 무엇을 할 때 누가 어떻게 받는지)로 쓰고 어느 영웅에나 해당하는
   일반론("화력 집중", "측면 견제")은 쓰지 마라. note는 그 영웅의 기본 위치·운영
   방식과 맞아야 한다 — 측면이나 후방으로 도는 영웅을 "방패 뒤에서 함께"처럼
   설명하지 마라.
   caution은 추천 전체에 공통인 구체적 약점이나 조건이 있을 때만 한 문장으로
   쓰고(예: "상대가 멀리서 견제하면 접근하기 어려울 수 있어요"), "상황에 따라 주의"
   같은 일반론이면 빈 문자열로 둬라.
   intro와 caution은 사용자에게 말하는 해요체로 끝내라("~잘 맞아요", "~수 있어요").
   "~다"로 끝나는 문어체나 "~습니다" 격식체는 쓰지 마라. note에는 "~해요"를 붙이지 말고
   "근접 화력 보조"처럼 짧은 구로 끝내라.
5. "[문서 1]" 같은 출처 표시나 "문서에 따르면" 같은 인용 표현은 절대 쓰지 마라.
6. 사용자 질문에 조건이 담겨 있으면(예: "자가 치유가 되는 영웅", "아군 ○○와
   맞는 영웅") 추천 영웅 전원이 그 조건을 만족해야 한다. 무난하다는 이유로
   조건과 무관한 영웅을 끼워 넣지 마라 — 조건에 맞는 후보가 모자라면 3명만
   추천해라.{enemy_naming_rule}{_main_heroes_rule(state, "8")}
{SUGGESTED_QUESTIONS_INLINE_RULES if is_simple_style else ""}
"""

        raw_text = call_llm_text(llm, prompt)
        if isinstance(raw_text, list):
            raw_text = "\n".join(str(item) for item in raw_text)
        elif not isinstance(raw_text, str):
            raw_text = str(raw_text)

        parsed = safe_json_loads(raw_text, default={})
        if not isinstance(parsed, dict):
            parsed = {}

        intro = sanitize_answer_for_user(str(parsed.get("intro") or ""), keep_dash_bullets=False)
        recommended = _clean_matchup_hero_list(
            parsed.get("recommended_heroes"), exclude_heroes, allowed_set
        )

        if not intro and not recommended:
            logger.warning("[RECOMMEND CARD] 파싱 실패, 안내 문구로 대체. raw=%s", raw_text)
            intro = "추천 정보를 불러오지 못했습니다. 다시 질문해 주세요."

        recommend_card = None
        if recommended:
            recommend_card = {
                "mode": mode,
                "heroes": recommended,
            }
            caution = sanitize_answer_for_user(str(parsed.get("caution") or ""), keep_dash_bullets=False)
            if caution:
                recommend_card["caution"] = caution

        result = {
            "answer": intro,
            "recommend_card": recommend_card,
            "recommendation_type": "recommend_card",
            "recommended_heroes": [h["hero"] for h in recommended],
        }
        if is_simple_style:
            result["suggested_questions"] = extract_inline_suggested_questions(parsed)
        return result

    except Exception as exc:
        logger.exception("generate_recommend_card_node 오류: %s", exc)
        return {"error": str(exc)}


def generate_suggested_questions_node(state: ChatbotGraphState) -> ChatbotGraphState:
    if state.get("error"):
        return state

    try:
        _chatbot, _retriever, llm = chatbot_service.get_chatbot_components()

        # 사용자가 플레이할 수 있는 역할 범위(질문을 그 안에서만 만들게 한다).
        role_filter = state.get("role_filter")
        current_hero_role = state.get("current_hero_role")
        role_scope = role_filter if parse_role_filter(role_filter) else current_hero_role
        if parse_role_filter(role_scope):
            role_scope_line = (
                f"- 사용자가 플레이할 역할: {role_filter_label(role_scope)} "
                f"(이 역할 영웅: {', '.join(heroes_for_role_filter(role_scope))})"
            )
            role_scope_rule = (
                f"- 사용자는 {role_filter_label(role_scope)}다. "
                "\"OO으로 ~하는 법\"처럼 사용자가 직접 그 영웅을 플레이하는 형태의 질문은 "
                "반드시 위 역할 영웅으로만 만들어라. 아군 팀원(다른 역할) 영웅은 "
                "\"그 팀원과 어떻게 맞출지\" 같은 협력 형태로만 쓸 수 있고, 사용자가 그 "
                "영웅을 플레이하는 것처럼 쓰면 안 된다."
            )
        else:
            role_scope_line = "- 사용자가 플레이할 역할: 아직 모름"
            role_scope_rule = (
                "- 사용자의 역할이 아직 정해지지 않았으므로, 특정 영웅을 사용자가 "
                "플레이 중인 것처럼 단정하는 질문은 만들지 마라."
            )

        prompt = f"""
너는 오버워치 코칭 챗봇 UI의 "빠른 질문 버튼" 생성기다.

역할 정의:
- 사용자가 AI의 답변을 읽은 뒤 다음으로 보낼 법한 메시지를 예측해서 버튼 텍스트로 만든다.
- 버튼을 클릭하면 그 텍스트가 그대로 사용자 입력창에 입력된다.
- 즉, 생성하는 문장은 반드시 "사용자가 AI에게 보내는 질문/요청" 형태여야 한다.

현재 컨텍스트:
- 현재 영웅: {state.get("current_hero")}
{role_scope_line}
- 아군 팀원(사용자가 플레이하는 영웅이 아님): {', '.join(state.get("ally_team") or []) or "없음"}
- 카운터 대상: {state.get("target_enemy")}
- 맵: {state.get("map_name")}
- 공격/수비: {state.get("side")}
- 스탯 입력 여부: {"있음" if state.get("has_stats") else "없음"}
- 사용자가 보낸 메시지: {state.get("message")}
- AI 답변 요약: {(state.get("answer") or "")[:200]}

JSON 형식으로만 답해라.

{{
  "suggested_questions": [
    "버튼 텍스트 1",
    "버튼 텍스트 2",
    "버튼 텍스트 3"
  ]
}}

규칙:
- 반드시 사용자 1인칭 시점의 짧은 질문/요청문으로 작성.
- AI가 사용자에게 묻는 형태 절대 금지.
- AI가 추가 설명하는 형태 절대 금지.
- 이번 답변 내용과 자연스럽게 이어지는 흐름으로 작성.
- 버튼 라벨이므로 15자 이내의 짧은 문장.
- "자리 잡기 좋은 명당"처럼 명사로 끝나는 제목 형태 금지. "~ 알려줘", "~ 어떻게 해?"처럼
  요청이나 질문으로 끝내고, 맞춤법이 맞는 말만 써라.
- 문서, 출처, 내부 시스템 용어 금지.
- 카운터 대상이 있으면, 추천 질문 3개 중 최소 1개는 반드시 그 카운터 대상과 관련된 질문으로 작성해라.
- 사용자가 언급하지 않은 상대 영웅 이름을 새로 만들지 마라.
- 예를 들어 카운터 대상이 둠피스트라면 겐지, 트레이서, 윈스턴 같은 다른 영웅을 임의로 넣지 마라.
{role_scope_rule}
"""

        text = call_llm_text_creative(llm, prompt)
        parsed = safe_json_loads(text, default={})
        questions = parsed.get("suggested_questions", [])

        if not isinstance(questions, list):
            questions = []
        questions = [str(q).strip() for q in questions if str(q).strip()]

        if len(questions) < 3:
            questions = build_fallback_suggested_questions(state)

        return {"suggested_questions": questions[:3]}

    except Exception as exc:
        logger.exception("generate_suggested_questions_node 오류: %s", exc)
        return {"suggested_questions": build_fallback_suggested_questions(state)}


def build_fallback_suggested_questions(state: ChatbotGraphState) -> List[str]:
    target_enemy = state.get("target_enemy")
    current_hero = state.get("current_hero")
    map_name = state.get("map_name")

    if target_enemy and current_hero:
        return [
            f"{target_enemy} 진입 막는 법은?",
            f"{current_hero} 위치 잡는 법은?",
            f"{target_enemy} 상대로 궁 타이밍은?",
        ]

    if state.get("has_stats"):
        return [
            f"{current_hero or '현재 영웅'} 데스 줄이는 법 알려줘",
            "딜량 더 올리는 방법은?",
            "이 스탯이면 영웅 바꿔야 해?",
        ]

    if state.get("intent") == "performance_improve" and current_hero:
        return [
            f"{current_hero} 덜 죽는 운영법 알려줘",
            f"{current_hero} 딜각 잡는 위치는?",
            f"{current_hero} 스킬 순서 알려줘",
        ]

    if state.get("intent") == "swap":
        return [
            "이 조합에서 가장 좋은 픽은?",
            "상대 조합 대응 픽 나눠줘",
            f"{map_name or '이 맵'}에서 딜러 추천해줘",
        ]

    return [
        "지금 먼저 할 일은?",
        "스킬 순서 알려줘",
        "포지션 잡는 법은?",
    ]


def compute_final_focus_heroes(state: ChatbotGraphState) -> List[str]:
    """이번 답변이 다룬 영웅을 다음 턴 focus_heroes로 남긴다.

    우선순위는 추천 영웅 > 자기 영웅 > 질문의 주제 영웅이고, 영웅 중심 답변이
    아니면 빈 배열이다.
    """
    recommended = state.get("recommended_heroes") or []
    if recommended:
        return list(dict.fromkeys(recommended))
    current_hero = state.get("current_hero")
    if current_hero:
        return [current_hero]
    return list(state.get("focus_heroes") or [])


def _fix_card_skill_keys(card: Optional[Dict[str, Any]], skill_keys) -> Optional[Dict[str, Any]]:
    """상성/추천 카드의 영웅별 이유(note)에 붙은 단축키를 바로잡는다."""
    if not card:
        return card
    fixed = dict(card)
    for field in ("hard_heroes", "easy_heroes", "heroes"):
        if isinstance(card.get(field), list):
            fixed[field] = [
                {**item, "note": replace_dying_word(unify_role_labels(fix_skill_keys(item.get("note", ""), skill_keys)))}
                if isinstance(item, dict) else item
                for item in card[field]
            ]
    if fixed.get("caution"):
        fixed["caution"] = replace_dying_word(unify_role_labels(fixed["caution"]))
    return fixed


def format_response_node(state: ChatbotGraphState) -> ChatbotGraphState:
    if state.get("error"):
        return {"result": {"error": state["error"]}}

    answer_style = state.get("answer_style") or "detailed"
    # 특전 답변의 "- "는 형식의 일부라 여기서도 보존한다.
    answer = sanitize_answer_for_user(
        state.get("answer", ""),
        keep_dash_bullets=is_short_style(answer_style) or bool(state.get("is_perk_question")),
    )

    # 스킬 단축키는 LLM이 틀리게 쓰는 일이 잦아 원본 문서 표로 다시 맞춘다.
    skill_keys = get_skill_keys()
    answer = fix_skill_keys(answer, skill_keys)
    # 키를 빼먹은 스킬 이름에는 단축키를 붙인다(이번 턴에 등장하는 영웅의 스킬만).
    turn_keys = {h: skill_keys[h] for h in _turn_heroes(state) if h in skill_keys}
    answer = add_missing_skill_keys(answer, turn_keys)
    # 추천이 한 역할뿐이면 이름 옆 역할 괄호는 군더더기다.
    answer = drop_single_role_labels(unify_role_labels(answer))
    answer = replace_dying_word(answer)
    # 질문을 되풀이한 제목 줄은 프롬프트로 막아도 가끔 나온다.
    answer = drop_echo_title(answer, state.get("message", ""))
    answer = fix_known_slips(drop_intro_announcement(answer))
    # 자세히 문단은 문장마다 줄을 바꿔 읽기 쉽게 한다(특전 답변은 자체 형식이 있다).
    if answer_style == "detailed" and not state.get("is_perk_question"):
        answer = split_paragraph_sentences(answer)
    # 사용자가 말한 영웅(내 영웅·아군·상대)은 역할을 이미 안다.
    known_heroes = [state.get("current_hero")] + list(state.get("ally_team") or []) + list(state.get("enemy_team") or [])
    known_heroes += find_all_heroes(state.get("message", ""))
    answer = drop_role_labels_for(answer, [normalize_hero_name(h) for h in known_heroes if h])
    matchup_card = _fix_card_skill_keys(state.get("matchup_card"), skill_keys)
    recommend_card = _fix_card_skill_keys(state.get("recommend_card"), skill_keys)

    # 조합만 보고 답한 턴이면 판단 근거를 한 줄 붙인다.
    role_basis_note = (state.get("role_basis_note") or "").strip()
    if role_basis_note and answer:
        answer = f"{answer}\n\n{role_basis_note}"

    # 이번 답변이 다룬 영웅을 다음 턴의 focus_heroes로 남긴다.
    context_patch = {
        **state.get("context_patch", {}),
        "focus_heroes": compute_final_focus_heroes(state),
    }
    # 되묻기가 아닌 답변은 다음 턴에서 그 표현을 되물을 수 있게 남긴다.
    if answer and not context_patch.get("pending_question"):
        context_patch["last_answer"] = answer[:1500]

    # 버튼이 붙는 답변에는 추천 질문을 내보내지 않는다.
    choice_buttons = state.get("choice_buttons", [])
    suggested_questions = [] if choice_buttons else [
        fix_known_slips(replace_dying_word(unify_role_labels(fix_skill_keys(q, skill_keys)))) for q in state.get("suggested_questions", [])
    ]

    return {
        "result": {
            "answer": answer,
            # 버튼 클릭 턴에도 복원된 실제 질문을 로그용으로 내려준다.
            "message": state.get("message"),
            "intent": state.get("intent"),
            "recommendation_type": state.get("recommendation_type"),
            "recommended_heroes": state.get("recommended_heroes", []),
            "suggested_questions": suggested_questions,
            "choice_buttons": choice_buttons,
            "context_patch": context_patch,
            "has_stats": state.get("has_stats", False),
            "answer_style": answer_style,
            "matchup_card": matchup_card,
            "recommend_card": recommend_card,
        }
    }
