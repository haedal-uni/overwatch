"""LLM 호출과 응답 파싱, 문서 검색을 감싸는 얇은 유틸.

LangChain 버전에 따라 달라지는 호출 방식을 여기서 흡수한다.
"""

import json
import logging
import re
import time
from typing import Any, Dict, List

logger = logging.getLogger(__name__)


def call_llm_text(llm: Any, prompt: str) -> str:
    t0 = time.time()
    response = llm.invoke(prompt)
    logger.info("[TIMING] LLM 호출: %.2fs (prompt_len=%d)", time.time() - t0, len(prompt))
    if hasattr(response, "content"):
        content = response.content
        if isinstance(content, list):
            parts = []
            for item in content:
                if isinstance(item, str):
                    parts.append(item)
                elif isinstance(item, dict):
                    parts.append(item.get("text", str(item)))
                else:
                    parts.append(str(item))
            return "\n".join(parts)
        return str(content)
    return str(response)


def call_llm_text_creative(llm: Any, prompt: str) -> str:
    creative_llm = llm
    if hasattr(llm, "bind"):
        try:
            creative_llm = llm.bind(temperature=0.7)
        except Exception:
            creative_llm = llm
    return call_llm_text(creative_llm, prompt)


def safe_json_loads(text: str, default: Any) -> Any:
    try:
        cleaned = str(text or "").strip()
        fence_match = re.search(r'```(?:json)?\s*([\s\S]*?)\s*```', cleaned)
        if fence_match:
            cleaned = fence_match.group(1).strip()
        try:
            return json.loads(cleaned)
        except json.JSONDecodeError:
            # 모델이 키나 값 한가운데에 줄바꿈 문자를 끼워 넣는 경우가 있어("target_\nenemy"), 문자열 안의 줄바꿈만 지우고 다시 읽는다.
            return json.loads(_drop_newlines_in_strings(cleaned))
    except Exception:
        logger.warning("JSON 파싱 실패. raw=%s", text)
        return default


def _drop_newlines_in_strings(text: str) -> str:
    out = []
    in_string = False
    escaped = False
    for ch in text:
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            elif ch in "\r\n":
                continue
        elif ch == '"':
            in_string = True
        out.append(ch)
    return "".join(out)


def retrieve_documents(retriever: Any, query: str) -> List[Any]:
    if hasattr(retriever, "invoke"):
        return retriever.invoke(query)
    if hasattr(retriever, "get_relevant_documents"):
        return retriever.get_relevant_documents(query)
    raise TypeError("retriever는 invoke 또는 get_relevant_documents 메서드를 가져야 합니다.")


def retrieve_documents_batch(retriever: Any, queries: List[str]) -> List[List[Any]]:
    """검색어들을 한 번에 임베딩한 뒤 검색어마다 벡터로 찾는다(결과는 queries 순서)."""
    vectorstore = getattr(retriever, "vectorstore", None)
    embeddings = getattr(vectorstore, "embeddings", None)
    if len(queries) < 2 or embeddings is None or not hasattr(vectorstore, "similarity_search_by_vector"):
        return [retrieve_documents(retriever, query) for query in queries]
    k = (getattr(retriever, "search_kwargs", None) or {}).get("k", 4)
    vectors = embeddings.embed_documents(list(queries))
    return [vectorstore.similarity_search_by_vector(vector, k=k) for vector in vectors]


def document_to_dict(doc: Any) -> Dict[str, Any]:
    if hasattr(doc, "page_content"):
        return {"content": doc.page_content, "metadata": getattr(doc, "metadata", {})}
    return {"content": str(doc), "metadata": {}}
