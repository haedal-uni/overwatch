"""답변을 기다리는 동안 띄우는 작은 영웅 카드의 자료(LLM·검색 없음)."""

from typing import Any, Dict

from chat.domain.heroes import HERO_ALIASES, HERO_TO_ROLE, MAPS
from chat.rag.hero_guides import get_hero_guide
from chat.rag.matchup_tables import get_hero_matchup

MAX_HARD_OPPONENTS = 3


def build_wait_hints() -> Dict[str, Any]:
    """영웅별 {hard: 상대하기 어려운 영웅, position: 자리 잡기 한 줄}과 이름 인식용 별칭·맵 이름."""
    heroes = {}
    for hero in HERO_TO_ROLE:
        data = get_hero_matchup(hero) or {}
        hard = sorted(data.get("hard", []), key=lambda item: item["signed"])
        heroes[hero] = {
            "hard": [item["hero"] for item in hard[:MAX_HARD_OPPONENTS]],
            "position": (get_hero_guide(hero) or {}).get("position_key") or "",
        }
    return {"heroes": heroes, "aliases": HERO_ALIASES, "maps": MAPS}
