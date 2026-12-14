# 오버워치 2 RAG 코칭 챗봇

오버워치 2에서 상대 조합에 어떻게 대응할지 묻는 플레이어에게 영웅 상성, 카운터 픽, 운영 팁을 문서에 근거해 안내합니다. 

이어지는 질문에서도 현재 영웅, 역할, 상대 영웅, 맵을 기억합니다.

**개인 개발·배포 운영** · Python, Django, LangGraph, ChromaDB, Gemini

<br>

## 데모

https://github.com/user-attachments/assets/55608d31-8515-4a07-b698-2bdbb32e7998

<br>

## 배포 후 개선 사례

지인들과 실제 경기 중에 사용하면서 챗봇이 상대 영웅을 내 영웅으로 잘못 파악하거나 경기 중 바꿀 수 없는 역할의 영웅을 추천하는 문제를 발견했습니다. 

턴마다 문맥 추출·검색·생성 결과를 기록하고, 불만족 피드백이 남은 대화를 재실행해 어느 단계에서 답이 어긋났는지 확인했습니다. 

예를 들어 “상대는 윈스턴이야”에서 윈스턴을 내 영웅으로 기록하던 문맥 병합 규칙을 수정했습니다.

| 개선 항목 | 변경 내용 | 측정 결과 |
| --- | --- | --- |
| 멀티턴 문맥 파악 | LLM과 규칙 기반 추출 결과를 항목별로 병합하고 역할 제약을 응답 전에 확인 | 슬롯 정확도 **0.88 → 0.98** · 규칙 작성에 쓰지 않은 50턴, 295개 슬롯, 3회 평균 |
| 문서 검색 | 스킬 문서 chunk 본문에 영웅 이름이 포함된 상위 제목을 붙여 검색 누락을 줄임 | **Hit@10 26/30 → 29/30** · 당시 첫 턴 질문 30개의 원문으로 검색 단계 평가 |
| 간단히 모드 | LLM 호출을 4회에서 2회로 줄이고 검색 임베딩을 묶어 처리 | 응답 시간 중앙값 **6.4초 → 4.0초** · 동일 질문 5개를 각각 3회 실행 |

<br>

## 답변 처리 흐름

멀티턴 문맥 유지와 역할 고정(Role Lock)을 처리하기 위해 단일 RAG 체인을 LangGraph 상태 그래프로 재설계했습니다.

1. 입력을 검증하고 스탯과 대화 문맥을 추출해 세션 상태에 병합합니다. 영웅이나 맵이 바뀌면 이전 상대 정보를 초기화합니다.
2. 역할이나 영웅 정보가 모호하면 추가로 확인하고, 주제와 무관한 질문에는 안내를 반환합니다.
3. 질문과 세션 상태를 바탕으로 ChromaDB에서 문서를 검색합니다.      

   질문에 따라 전략 판단을 거쳐 일반 답변, 상성 카드, 추천 카드 중 필요한 형태로 응답합니다.

<details>
<summary>LangGraph 노드 구성 보기</summary>

<img src="https://github.com/user-attachments/assets/152df4dc-5bc0-49a8-a410-ab256b1ec99d" alt="LangGraph 답변 처리 흐름도" width="720">

</details>

<br>

## 기능 화면

**이미지 분석** · 경기 화면을 첨부해 스탯을 읽고 질문에 활용할 수 있습니다.

<img src="https://github.com/user-attachments/assets/881567f9-4e82-41e1-9204-bfe1b45c040a" alt="경기 화면을 첨부한 이미지 분석 예시" width="720">

<details>
<summary>맵 선택, 스탯 감지, 대화 저장 화면 보기</summary>

**맵 선택**

<img src="https://github.com/user-attachments/assets/6ccc5e90-ca8e-4885-94e5-061636b3d268" alt="맵 선택 화면" width="480">

**텍스트 입력에서 스탯 감지**

<img src="https://github.com/user-attachments/assets/3bd9320a-3136-44b9-a134-ac5358a3be87" alt="채팅 입력에서 스탯을 감지한 화면" width="720">

**대화 저장 및 불러오기**

<img src="https://github.com/user-attachments/assets/b6f9314e-3dd7-449d-8c48-5712a5044205" alt="저장된 대화를 불러오는 화면" width="720">

</details>

<br>

## 로컬 실행

Python 3.11 이상과 uv가 필요합니다. 

저장소 루트에 `.env` 파일을 만들고 로컬용 `SECRET_KEY`와 `GEMINI_API_KEY`를 설정합니다.

```sh
uv sync
uv run python manage.py migrate
uv run python manage.py runserver
```

서버를 시작한 뒤 챗봇 화면을 엽니다. 

검색 DB가 없으면 검색을 처음 준비할 때 문서를 임베딩해 ChromaDB를 생성합니다.
