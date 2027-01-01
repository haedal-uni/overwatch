"""노드 사이를 흐르는 상태(state) 정의. 각 노드는 자기가 바꾼 키만 반환한다."""

from typing import Any, Dict, List, Optional, TypedDict


class ChatbotGraphState(TypedDict, total=False):
    message: str
    conversation_context: Dict[str, Any]
    context_patch: Dict[str, Any]
    role_filter: Optional[str]
    role_filter_explicit: bool
    intent: Optional[str]
    target_enemy: Optional[str]
    current_hero: Optional[str]
    current_hero_role: Optional[str]
    map_name: Optional[str]
    side: Optional[str]
    enemy_team: List[str]
    llm_intent: Optional[str]
    llm_current_hero: Optional[str]
    llm_current_hero_role: Optional[str]
    llm_target_enemy: Optional[str]
    llm_enemy_team: List[str]
    llm_current_hero_confirmed: bool
    swap_guard_triggered: bool
    enemy_stats: Optional[Dict[str, Any]]
    my_stats: Optional[Dict[str, Any]]
    my_team_stats: Optional[Dict[str, Any]]
    high_threat_enemy: Optional[str]
    has_stats: bool
    can_swap_hero: Optional[bool]
    wants_to_stay: Optional[bool]
    game_state: Dict[str, Any]
    retrieval_queries: List[str]
    retrieved_docs: List[Dict[str, Any]]
    retrieval_text: str
    used_doc_ids: List[int]
    used_doc_metadata: List[Dict[str, Any]]
    recommendation_type: Optional[str]
    recommended_heroes: List[str]
    strategy_reason: str
    answer: str
    suggested_questions: List[str]
    choice_buttons: List[Dict[str, str]]
    result: Dict[str, Any]
    error: Optional[str]
    need_clarification: bool
    clarification_question: Optional[str]
    previous_user_message: Optional[str]
    enemy_named_this_turn: bool
    target_enemy_narrowed: bool
    enemy_role_focus: Optional[str]
    current_hero_uncertain: bool
    answer_style: Optional[str]
    matchup_subject: Optional[str]
    matchup_subject_is_enemy: bool
    matchup_card: Optional[Dict[str, Any]]
    recommend_card_mode: Optional[str]
    compound_swap_target: Optional[str]
    recommend_card: Optional[Dict[str, Any]]
    is_perk_question: bool
    # 우선 타겟 질문인지와, 문서 판정으로 정렬한 상대 목록.
    is_target_priority_question: bool
    target_priority: List[Dict[str, Any]]
    # 우선 타겟 질문이 아니어도 내 영웅과 상대 조합을 알면 같은 기준으로 정렬한 상대 목록("노릴 대상" 줄의 근거).
    opponent_order: List[Dict[str, Any]]
    ally_team: List[str]
    llm_ally_team: List[str]
    # 아군 조합으로 좁힌 역할 후보와, 그 조합이 최근 것인지.
    role_candidates: List[str]
    role_candidates_fresh: bool
    # roster_size는 사용자가 직접 밝힌 인원수, effective는 이번 답변에 적용한 값,
    # is_full은 아군만으로 정원이 찼는지.
    roster_size: Optional[int]
    roster_size_effective: int
    # 이 기기에서 스탯창으로 분석한 판 중 자주 한 영웅([{"hero", "count"}], 많은 순, 최대 3명).
    main_heroes: List[Dict[str, Any]]
    # 브라우저 "내 기록" 요약(숫자)과, 이번 질문이 그 기록으로 내 플레이 스타일을 묻는 질문인지.
    records_summary: Dict[str, Any]
    is_records_question: bool
    roster_is_full: bool
    # 되묻지 않고 답할 때 답변 끝에 붙이는 판단 근거 한 줄.
    role_basis_note: str
    compared_heroes: List[str]
    is_team_comp_question: bool
    is_ally_target_choice: bool
    ally_choice_candidates: List[str]
    # 주제 영웅의 스킬·궁극기·특전을 묻는 질문인지.
    is_hero_kit_question: bool
    # 앞 목록 질문에 영웅을 덧붙여 묻는 후속 질문인지.
    is_hero_list_followup: bool
    # 앞 답변에 나온 표현의 뜻·이유를 묻는 후속 질문인지와 그 답변.
    is_answer_followup: bool
    previous_answer: str
    # 사용자 역할과 무관한 질문인지(영웅 목록·사실 질문 — 역할을 좁히거나 고정하지 않는다).
    role_neutral_question: bool
    # 질문이 묻는 스킬 성질(원본 문서의 스킬 태그, 문맥 파악 LLM이 고른다).
    llm_skill_tag: Optional[str]
    llm_map_feature: Optional[bool]
    focus_heroes: List[str]
    focus_hero_pick: Optional[str]
    needs_focus_hero_clarify: bool
    previous_focus_heroes: List[str]
    hero_side_unclear: List[str]
