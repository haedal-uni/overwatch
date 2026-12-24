"""Opt-in evaluation of separate tactics and grounded swap recommendations."""

import re

from chat.domain.heroes import ROLE_HEROES, find_all_heroes, parse_role_filter
from chat.domain.intent_rules import also_asks_swap
from chat.graph.compound_evidence import SWAP_REASONS
from chat.graph.nodes_answer import generate_answer_node
from chat.graph.nodes_context import merge_context_node
from chat.rag.matchup_tables import rank_opponents


_TACTICS = re.compile(
    r"어떻게\s*(?:할|상대|버텨|막|대처)|언제\s*써|유지할\s*때\s*운영|"
    r"(?:대처법|운영법)\s*(?:도|이랑|과|랑)|어느\s*타이밍"
)
_SWAP = re.compile(
    r"교체\s*후보|대체할\s*\S+\s*추천|상대할\s*(?:탱커|딜러|힐러|지원가)\s*추천|"
    r"(?:교체|대체)\s*픽|(?:바꿀|갈아탈)\s*(?:탱커|딜러|힐러|지원가|영웅)|"
    r"다른\s*(?:탱커|딜러|힐러|지원가|영웅)\s*(?:으?로)\s*(?:갈아타|갈아탄|바꾼)"
)
_NO_SWAP = re.compile(r"(?:교체|대체)\s*(?:추천)?(?:은|을|는)?\s*(?:빼|말고|하지\s*마|없이|제외)")
_TARGET = re.compile(r"([가-힣\w:.]+?)(?:을|를)\s*상대할")
_SWAP_SECTION = re.compile(r"(?m)^\s*영웅을\s*바꾼다면\s*[:：].*\Z", re.DOTALL)


def merge_compound_context(state):
    merged = merge_context_node(state)
    if not merged.get("current_hero") or merged.get("current_hero_uncertain") or merged.get("has_stats"):
        return merged

    question = (merged.get("message") or state.get("message") or "").split("이어서 묻는 말:")[-1]
    if not _TACTICS.search(question) or _NO_SWAP.search(question):
        return merged
    if not (also_asks_swap(question) or _SWAP.search(question)):
        return merged
    requested_roles = parse_role_filter(merged.get("role_filter")) if merged.get("role_filter_explicit") else []
    if requested_roles and merged.get("current_hero_role") not in requested_roles:
        return merged

    target = merged.get("target_enemy")
    opponents = merged.get("enemy_team") or []
    if not target and len(opponents) == 1:
        target = opponents[0]
    if not target and not opponents and not merged.get("ally_team"):
        named = [hero for hero in find_all_heroes(question) if hero != merged["current_hero"]]
        if len(named) == 1 and re.search(r"(?:가|이)\s*(?:짜증나|힘들)", question):
            target = named[0]
            opponents = [target]
        else:
            explicit = {hero for match in _TARGET.finditer(question) for hero in find_all_heroes(match[1])}
            if len(explicit) == 1 and explicit <= set(named):
                target = explicit.pop()
                opponents = [target]

    if not target:
        return merged
    patch = {**(merged.get("context_patch") or {}), "last_intent": "stay", "target_enemy": target}
    merged.update(
        intent="stay",
        recommend_card_mode=None,
        matchup_subject=None,
        llm_skill_tag=None,
        compound_swap_target=target,
        target_enemy=target,
        enemy_team=opponents,
        opponent_order=rank_opponents(merged["current_hero"], opponents),
        context_patch=patch,
    )
    return merged


def generate_compound_answer(state):
    result = generate_answer_node(state)
    target = state.get("compound_swap_target")
    if not target or result.get("error") or not result.get("answer"):
        return result

    current = state["current_hero"]
    roster = ROLE_HEROES.get(state.get("current_hero_role"), ())
    excluded = {current, target, *(state.get("ally_team") or []), *(state.get("enemy_team") or [])}
    candidates = [
        {"hero": hero, "note": reason}
        for hero, reason in SWAP_REASONS.get(target, ())
        if hero in roster and hero not in excluded and reason
    ][:2]

    # Only remove a trailing recommendation block in the format used by the answer node.
    tactics = _SWAP_SECTION.sub("", result["answer"]).rstrip()
    result["answer"] = tactics or "현재 영웅의 대처 답변을 받지 못했어요."
    if candidates:
        result["recommend_card"] = {
            "mode": "swap",
            "heroes": candidates,
        }
        result["recommended_heroes"] = [entry["hero"] for entry in candidates]
    else:
        result["answer"] += f"\n\n{target} 상대 교체는 같은 역할에서 상성 근거가 있는 후보를 찾지 못했어요."
    return result
