"""AI 답변 한 턴의 단계별 기록(trace)과 자동 의심 검사.

그래프 최종 상태에서 문맥·검색·답변 단계가 무엇을 받고 냈는지 뽑아 AI 로그 metadata에 남긴다.
자동 검사는 "의심"만 표시하고, 어느 단계가 틀어졌는지는 관리자가 표시한다(ChatLog.fail_stage).
"""

import logging
import re
from collections import Counter
from typing import Any, Dict, List, Optional

from chat.domain.answer_format import fix_skill_keys
from chat.domain.heroes import find_all_heroes, hero_name_regex, normalize_hero_name
from chat.domain.intent_rules import _hero_name_variants, hero_negated_as_self

logger = logging.getLogger(__name__)

TRACE_VERSION = 1

# (저장 값, 화면 이름). 관리자가 표시하는 "틀어진 단계".
FAIL_STAGES = [
    ("context", "문맥"),
    ("retrieval", "검색"),
    ("answer", "답변"),
    ("other", "기타"),
    ("ok", "문제없음"),
]
STAGE_LABELS = dict(FAIL_STAGES)

# LLM이 처음 뽑은 값과 규칙을 거친 최종 값을 짝지어 비교할 항목.
_CONTEXT_PAIRS = (
    ("intent", "llm_intent", "intent"),
    ("current_hero", "llm_current_hero", "current_hero"),
    ("target_enemy", "llm_target_enemy", "target_enemy"),
    ("enemy_team", "llm_enemy_team", "enemy_team"),
    ("ally_team", "llm_ally_team", "ally_team"),
)

_FLAG_KEYS = (
    "is_perk_question", "is_target_priority_question", "is_team_comp_question",
    "is_ally_target_choice", "is_hero_kit_question", "is_hero_list_followup",
    "is_answer_followup", "role_neutral_question", "is_records_question",
    "need_clarification", "llm_map_feature",
)

# 검사용 자기 선언: 원래 파이프라인 규칙이 놓치는 표현도 잡으려고 더 느슨하게 쓴다.
_SELF_PREFIX = r"(?<![가-힣])(?:난|나는|나|저는|제가|내가)\s*"
_SELF_SUFFIX = (
    r"\s*(?:은|는)?\s*(?:인데|이야|이에요|예요|입니다|이고|인뎁|"
    r"(?:로|으로)\s*(?:플레이|하|해|쓰|가|갈|즐기|잡))"
)
# 상대·아군 표지가 바로 앞에 붙어 있으면 내 영웅 선언이 아니다.
_OTHER_SIDE_BEFORE = re.compile(r"(?:상대팀|상대|적팀|적군|적|아군팀|아군|우리팀|우리)\s*(?:은|는|이|가|도|의)?\s*$")


def _norm(value: Any) -> Any:
    """None과 빈 목록을 같은 '없음'으로 본다(안 그러면 LLM이 안 준 칸이 규칙이 바꾼 것으로 보인다)."""
    if isinstance(value, (list, tuple, set)):
        return sorted(str(v) for v in value if v) or None
    return value or None


def _doc_path(metadata: Dict[str, Any]) -> str:
    return " > ".join(str(metadata[k]) for k in ("H1", "H2", "H3") if (metadata or {}).get(k))


def _context_heroes(state: Dict[str, Any]) -> set:
    heroes = set()
    for key in ("current_hero", "target_enemy"):
        if state.get(key):
            heroes.add(normalize_hero_name(state[key]))
    for key in ("ally_team", "enemy_team", "focus_heroes", "compared_heroes"):
        heroes.update(normalize_hero_name(h) for h in (state.get(key) or []) if h)
    return heroes


def _declared_heroes(message: str) -> List[str]:
    """질문에서 "내가 이 영웅을 한다"고 말한 것 같은 영웅(느슨한 검사용)."""
    found = []
    for hero in dict.fromkeys(find_all_heroes(message)):
        if hero_negated_as_self(hero, message):
            continue
        for name in _hero_name_variants(hero):
            pattern = rf"(?:{_SELF_PREFIX}{re.escape(name)}|{hero_name_regex(name)}{_SELF_SUFFIX})"
            hit = None
            for match in re.finditer(pattern, message):
                if not _OTHER_SIDE_BEFORE.search(message[: match.start()].rstrip()):
                    hit = match
                    break
            if hit:
                found.append(hero)
                break
    return found


def _context_checks(state: Dict[str, Any], message: str, changed: List[str]) -> List[Dict[str, str]]:
    checks = []
    final_hero = normalize_hero_name(state.get("current_hero")) if state.get("current_hero") else None
    pending = bool(state.get("need_clarification"))

    for hero in _declared_heroes(message):
        if normalize_hero_name(hero) != final_hero:
            checks.append({
                "stage": "context", "level": "warn",
                "text": f"내 영웅을 {hero}라고 말한 것 같은데 잡히지 않았어요(최종 내 영웅: {final_hero or '없음'}).",
            })

    # 상대로 말한 영웅을 내 영웅으로 잘못 잡은 경우(앞 대화에서 이어받은 영웅은 제외).
    enemies = {normalize_hero_name(h) for h in (state.get("enemy_team") or []) + [state.get("target_enemy")] if h}
    inherited = normalize_hero_name((state.get("conversation_context") or {}).get("current_hero") or "") or None
    declared = {normalize_hero_name(h) for h in _declared_heroes(message)}
    if final_hero and final_hero in enemies and final_hero not in declared and final_hero != inherited:
        checks.append({
            "stage": "context", "level": "warn",
            "text": f"내 영웅이 {final_hero}로 잡혔는데 상대 영웅에도 들어 있고, 내가 한다고 말한 적은 없어요(상대를 내 영웅으로 잘못 잡았을 수 있어요).",
        })

    mentioned = {normalize_hero_name(h) for h in find_all_heroes(message)}
    if not pending and state.get("intent") != "off_topic":
        missing = sorted(h for h in mentioned if h and h not in _context_heroes(state))
        if missing:
            checks.append({
                "stage": "context", "level": "warn",
                "text": f"질문에 나온 영웅 {', '.join(missing)}이(가) 내 영웅·아군·상대·주제 어디에도 반영되지 않았어요.",
            })

    if changed:
        checks.append({"stage": "context", "level": "info", "text": f"규칙이 LLM 값을 바꿨어요: {', '.join(changed)}."})
    if pending:
        checks.append({"stage": "context", "level": "info", "text": "되묻기 답변이에요."})
    return checks


def _retrieval_checks(state: Dict[str, Any], docs: List[Dict[str, Any]], answer: str) -> List[Dict[str, str]]:
    checks = []
    if not (state.get("retrieval_queries") or docs):
        return checks

    paths = " ".join(d["path"] for d in docs)
    subjects = []
    for key in ("current_hero", "target_enemy"):
        if state.get(key):
            subjects.append(normalize_hero_name(state[key]))
    subjects += [normalize_hero_name(h) for h in (state.get("focus_heroes") or []) if h]
    for hero in dict.fromkeys(h for h in subjects if h):
        if not any(name in paths for name in _hero_name_variants(hero)):
            checks.append({
                "stage": "retrieval", "level": "warn",
                "text": f"{hero}에 대한 조각이 가져온 {len(docs)}개 안에 하나도 없어요.",
            })

    # 카드 답변은 표에서 만들어져 검색 조각과 상관없다.
    if answer and not (state.get("matchup_card") or state.get("recommend_card")):
        known = _context_heroes(state) | {normalize_hero_name(h) for h in find_all_heroes(state.get("message", ""))}
        known |= {normalize_hero_name(h) for h in find_all_heroes(state.get("retrieval_text", ""))}
        known |= {normalize_hero_name(h) for h in (state.get("recommended_heroes") or [])}
        ungrounded = sorted({normalize_hero_name(h) for h in find_all_heroes(answer)} - known)
        if ungrounded:
            checks.append({
                "stage": "retrieval", "level": "warn",
                "text": f"답에 나온 영웅 {', '.join(ungrounded)}이(가) 질문·문맥·검색 조각 어디에도 없어요.",
            })
    return checks


def _answer_checks(raw_answer: str) -> List[Dict[str, str]]:
    checks = []
    if raw_answer:
        try:
            from chat.rag.doc_sections import get_skill_keys

            if fix_skill_keys(raw_answer, get_skill_keys()) != raw_answer:
                checks.append({
                    "stage": "answer", "level": "info",
                    "text": "후처리가 스킬 단축키를 고쳤어요(LLM이 틀리게 썼다는 뜻).",
                })
        except Exception:
            logger.exception("[TRACE] 단축키 검사 실패")
    return checks


def build_trace(state: Dict[str, Any], result: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """그래프 최종 상태에서 단계별 기록과 자동 검사 결과를 만든다."""
    result = result or {}
    message = state.get("message") or ""
    final_answer = result.get("answer") or ""
    raw_answer = state.get("answer") or ""

    llm, final, changed = {}, {}, []
    for label, llm_key, final_key in _CONTEXT_PAIRS:
        llm[label] = state.get(llm_key)
        final[label] = state.get(final_key)
        if _norm(llm[label]) != _norm(final[label]):
            changed.append(label)
    llm["skill_tag"] = state.get("llm_skill_tag")
    llm["map_feature"] = state.get("llm_map_feature")
    final["role_filter"] = state.get("role_filter")
    final["focus_heroes"] = state.get("focus_heroes") or []
    flags = [k for k in _FLAG_KEYS if state.get(k)]

    docs = []
    for doc in state.get("retrieved_docs") or []:
        query = str(doc.get("query") or "")
        docs.append({
            "id": doc.get("doc_id"),
            "path": _doc_path(doc.get("metadata") or {}),
            "query": query[:80],
            "direct": "원문 직접 조회" in query or "직접 조회" in query,
            "len": len(doc.get("content") or ""),
        })

    checks = (
        _context_checks(state, message, changed)
        + _retrieval_checks(state, docs, final_answer)
        + _answer_checks(raw_answer)
    )
    answer = {"raw_len": len(raw_answer), "final_len": len(final_answer)}
    if raw_answer and raw_answer != final_answer:
        answer["raw"] = raw_answer[:1500]

    return {
        "v": TRACE_VERSION,
        "context": {"llm": llm, "final": final, "changed": changed, "flags": flags},
        "retrieval": {
            "queries": [str(q)[:120] for q in (state.get("retrieval_queries") or [])],
            "docs": docs,
            "used_doc_ids": list(state.get("used_doc_ids") or []),
        },
        "answer": answer,
        "checks": checks,
    }


def warned_stages(trace: Optional[Dict[str, Any]]) -> set:
    return {c.get("stage") for c in ((trace or {}).get("checks") or []) if c.get("level") == "warn"}


def stage_stats(rows, stages=("context", "retrieval", "answer"), labels=None) -> List[Dict[str, Any]]:
    """rows: (trace, fail_stage) 목록. 관리자가 표시한 단계와 자동 의심이 얼마나 겹쳤는지 센다."""
    labels = labels or STAGE_LABELS
    marked, warned, both = Counter(), Counter(), Counter()
    for trace, fail_stage in rows:
        auto = warned_stages(trace)
        for stage in stages:
            is_marked = fail_stage == stage
            marked[stage] += is_marked
            warned[stage] += stage in auto
            both[stage] += is_marked and stage in auto
    return [
        {
            "stage": stage, "label": labels[stage],
            "marked": marked[stage], "warned": warned[stage], "both": both[stage],
            "recall": round(100 * both[stage] / marked[stage]) if marked[stage] else None,
            "precision": round(100 * both[stage] / warned[stage]) if warned[stage] else None,
        }
        for stage in stages
    ]
