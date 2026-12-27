// 챗봇 첫 방문 기능 소개. 장면은 휴대폰 실제 화면의 틀을 따른다(화면이 바뀌면 여기도 고친다).
// 답변 예시는 demo/demo_data.js·chat/graph/canned.py의 답을 줄인 것이다.
(function () {
  if (!window.OwIntro) return;
  const icons = document.currentScript.dataset.icons;
  const img = (name, extra = "") => `<img src="${icons}${encodeURIComponent(name)}.png" alt="" ${extra}>`;

  const style = document.createElement("style");
  style.textContent = `
.owi .c{position:relative;height:100%;background:#fff;color:#16233b;font-size:12px}
.owi .c-top{display:flex;align-items:center;gap:8px;height:42px;padding:0 10px;border-bottom:1px solid #e6ecf7;font-weight:800;font-size:13px}
.owi .c-ico{display:flex;align-items:center;justify-content:center;width:28px;height:28px;border:1px solid #dbe4f3;border-radius:50%;font-weight:700;flex:none}
.owi .c-body{display:flex;flex-direction:column;gap:8px;padding:10px 11px}
.owi .c-h{font-size:17px;font-weight:800}
.owi .c-mut{color:#71809b;font-size:11px}
.owi .c-big{display:flex;align-items:center;gap:10px;background:#2563eb;color:#fff;border-radius:16px;padding:12px}
.owi .c-big img{width:34px;height:34px;border-radius:50%;border:2px solid #fff;margin-right:-14px}
.owi .c-cards{display:grid;grid-template-columns:repeat(4,1fr);gap:6px}
.owi .c-cards span{display:flex;flex-direction:column;align-items:center;gap:4px;min-height:66px;padding:8px 2px;border:1px solid #e2e9f5;border-radius:12px;font-weight:700;font-size:10px;text-align:center}
.owi .c-cards i{font-style:normal;font-size:16px}
.owi .c-ex{border:1px solid #e2e9f5;border-radius:11px;padding:8px 10px}
.owi .c-foot{position:absolute;left:0;right:0;bottom:0;display:flex;flex-direction:column;gap:6px;padding:8px 9px 9px;border-top:1px solid #e6ecf7;background:#fff}
.owi .c-tools{display:flex;align-items:center;gap:5px}
.owi .c-pill{border:1px solid #dbe4f3;border-radius:999px;padding:4px 8px;font-weight:700;font-size:11px;white-space:nowrap}
.owi .c-pill.red{color:#d33a45;border-color:#f4c3c7;background:#fff3f4}
.owi .c-seg{display:flex;margin-left:auto;background:#eef3fc;border-radius:999px;padding:2px}
.owi .c-seg span{border-radius:999px;padding:3px 8px;font-weight:700;font-size:11px;color:#55657f}
.owi .c-seg span.on,.owi .c-seg span.tapped{background:#2563eb;color:#fff;outline:0}
.owi .c-in{display:flex;align-items:center;gap:6px;border:1px solid #cfdcf3;border-radius:14px;padding:6px 6px 6px 11px}
.owi .c-in>span:first-child{flex:1;min-height:20px;overflow:hidden;white-space:nowrap}
.owi .c-send{background:#2563eb;color:#fff;border-radius:10px;padding:6px 11px;font-weight:800}
.owi .c-me{align-self:flex-end;max-width:85%;background:#2563eb;color:#fff;border-radius:14px 14px 4px 14px;padding:8px 11px}
.owi .c-ai{align-self:stretch;background:#f4f7fd;border:1px solid #e2e9f5;border-radius:14px 14px 14px 4px;padding:9px 11px;white-space:pre-line;line-height:1.6}
.owi .c-dim{position:absolute;inset:0;background:rgba(20,30,50,.45)}
.owi .c-sheet{position:absolute;left:0;right:0;bottom:0;top:46px;display:flex;flex-direction:column;gap:8px;background:#fff;border-radius:20px 20px 0 0;padding:12px 12px 10px}
.owi .c-title{display:flex;justify-content:space-between;align-items:center;font-weight:800;font-size:14px}
.owi .c-prog{display:grid;grid-template-columns:repeat(3,1fr);gap:5px}
.owi .c-prog i{height:4px;border-radius:4px;background:#dbe7fb}
.owi .c-prog i.on{background:#2563eb}
.owi .c-tabs{display:flex;background:#eef3fc;border-radius:12px;padding:3px}
.owi .c-tabs span{flex:1;text-align:center;border-radius:9px;padding:5px;font-weight:700;color:#55657f}
.owi .c-tabs span.on,.owi .c-tabs span.tapped{background:#fff;color:#16233b;outline:0}
.owi .c-grid{display:grid;grid-template-columns:repeat(4,1fr);gap:8px 6px}
.owi .c-grid span{display:flex;flex-direction:column;align-items:center;gap:3px;font-weight:700;font-size:10px;white-space:nowrap;border-radius:12px}
.owi .c-grid img{width:50px;height:50px;border-radius:14px;object-fit:cover;background:#eef3fc}
.owi .c-grid span.tapped{outline:0}
.owi .c-grid span.tapped img{box-shadow:0 0 0 3px #2563eb}
.owi .c-cta{margin-top:auto;background:#2563eb;color:#fff;border-radius:13px;padding:11px;text-align:center;font-weight:800}
.owi .c-step{position:absolute;inset:0;display:flex;flex-direction:column;gap:8px;background:#fff;border-radius:20px 20px 0 0;padding:12px 12px 10px}
.owi .c-table{width:100%;border-collapse:collapse;font-size:11px}
.owi .c-table td,.owi .c-table th{border-bottom:1px solid #e2e9f5;padding:4px 2px;text-align:left}
.owi .c-table img{width:20px;height:20px;border-radius:50%;vertical-align:middle;margin-right:4px}
.owi .c-hand{display:grid;grid-template-columns:repeat(5,1fr);gap:5px}
.owi .c-hand span{display:flex;flex-direction:column;align-items:center;gap:3px;border:1px solid #e2e9f5;border-radius:11px;padding:5px 2px;font-weight:700;font-size:9.5px;white-space:nowrap}
.owi .c-hand img{width:46px;height:56px;object-fit:cover;border-radius:8px}`;
  document.head.appendChild(style);

  const top = '<div class="c-top"><span class="c-ico">‹</span>오버워치 코치 AI<span class="c-ico" style="margin-left:auto">⌂</span><span class="c-ico">⋯</span></div>';
  const foot = (input = "질문을 입력하세요", extra = {}) => `<div class="c-foot">
    <div class="c-tools"><span class="c-pill">📍 맵</span><span class="c-pill red" ${extra.death || ""}>☠ 죽었어요</span>
      <span class="c-seg"><span class="on">간단히</span><span>자세히</span><span>명령조</span></span></div>
    <div class="c-in"><span>${input}</span><span class="c-ico" ${extra.mic || ""}>🎤</span><span class="c-ico" ${extra.image || ""}>🖼</span><span class="c-send" ${extra.send || ""}>전송</span></div></div>`;
  const hero = (name, extra = "") => `<span ${extra}>${img(name)}${name}</span>`;
  const sheetHead = (title) => `<div class="c-title">${title}<span class="c-ico">✕</span></div>`;
  const prog = (n) => `<div class="c-prog">${[1, 2, 3].map((i) => `<i class="${i <= n ? "on" : ""}"></i>`).join("")}</div>`;
  const tabs = '<div class="c-tabs"><span class="on">전체</span><span>탱커</span><span>딜러</span><span>힐러</span></div>';
  const home = (extra = {}) => `<div class="c">${top}<div class="c-body">
    <div class="c-h">지금 판, 뭐가 막혀요?</div><div class="c-mut">영웅을 누르거나, 스탯창을 올리거나, 그냥 적어도 돼요.</div>
    <div class="c-big" ${extra.ask || ""}><span>${img("아나")}${img("겐지")}${img("트레이서")}</span><span style="margin-left:14px"><b style="font-size:14px">영웅으로 묻기</b><br>타자 없이 아이콘만 눌러서</span></div>
    <div class="c-cards"><span ${extra.shot || ""}><i>🗂</i>스탯창 분석</span><span ${extra.records || ""}><i>📊</i>내 기록</span><span ${extra.guide || ""}><i>⚔️</i>영웅 가이드</span><span ${extra.card || ""}><i>🃏</i>카운터 카드 대결</span></div>
    <div class="c-mut">이렇게 물어봐도 돼요</div><div class="c-ex">겐지 카운터 알려줘</div><div class="c-ex">왕의 길 수비 운영 알려줘</div></div>${foot()}</div>`;

  const slides = [
    {
      title: "첫 화면에서 골라 시작",
      text: "큰 버튼과 네 개의 카드에서\n하고 싶은 것을 누르면 돼요.",
      scene: home({ ask: 'data-press="800" data-once="1"', shot: 'data-press="2000" data-once="1"', records: 'data-press="2800" data-once="1"', guide: 'data-press="3600" data-once="1"', card: 'data-press="4400" data-once="1"' }),
    },
    {
      title: "영웅으로 묻기",
      text: "내 영웅 → 상대 영웅 → 상황을 누르면\n타자 없이 질문이 만들어져요.",
      loop: 11000,
      scene: `<div class="c">${top}<div class="c-dim"></div><div class="c-sheet" style="padding:0">
        <div class="c-step" data-out="2600">${sheetHead("영웅으로 물어보기")}${prog(1)}<div class="c-h">지금 하는 영웅은?</div>${tabs}
          <div class="c-grid">${hero("라인하르트")}${hero("윈스턴")}${hero("디바", 'data-press="1300"')}${hero("자리야")}${hero("오리사")}${hero("시그마")}${hero("라마트라")}${hero("레킹볼")}</div><div class="c-cta" data-press="2200">디바로 다음</div></div>
        <div class="c-step" data-in="2600" data-out="5600">${sheetHead("영웅으로 물어보기")}${prog(2)}<div class="c-h">상대 영웅은?</div>${tabs}
          <div class="c-grid">${hero("메르시", 'data-press="3300"')}${hero("파라", 'data-press="3900"')}${hero("아나", 'data-press="4500"')}${hero("겐지")}${hero("리퍼")}${hero("애쉬")}${hero("모이라")}${hero("시그마")}</div><div class="c-cta" data-press="5200">다음</div></div>
        <div class="c-step" data-in="5600" data-out="7600">${sheetHead("영웅으로 물어보기")}${prog(3)}<div class="c-h">어떤 상황이에요?</div>
          <div class="c-ex">자꾸 죽어요</div><div class="c-ex">어떻게 상대해요?</div><div class="c-ex" data-press="6600">누구부터 노려요?</div><div class="c-ex">뭘로 바꿔야 해요?</div></div>
        <div class="c-step" data-in="7600"><div class="c-me">나는 디바인데 상대 조합이 메르시, 파라, 아나야. 누구부터 노려야 해?</div>
          <div class="c-ai">1순위 메르시: 부스터와 융합포로 제거
2순위 아나: 순간 화력을 집중
3순위 파라: 부스터로 접근해 처치</div></div></div></div>`,
    },
    {
      title: "직접 적어서 묻기",
      text: "아래 입력창에 그대로 적고 전송하세요.\n마이크로 말해도 적혀요.",
      scene: `<div class="c">${top}<div class="c-body"><div class="c-me" data-in="2200">겐지 카운터 알려줘</div>
        <div class="c-ai" data-in="3200"><b>겐지 상대하기 좋은 영웅</b><div class="c-grid" style="margin-top:8px">${hero("윈스턴")}${hero("시메트라")}${hero("브리기테")}${hero("모이라")}</div></div></div>
        ${foot('<span data-type="500" data-out="2200">겐지 카운터 알려줘</span>', { send: 'data-press="1900" data-once="1"' })}</div>`,
    },
    {
      title: "간단히 · 자세히 · 명령조",
      text: "간단히는 짧은 말, 자세히는 이유까지,\n명령조는 \"~하기\"로 딱 끊어 줘요.",
      loop: 13000,
      scene: `<div class="c">${top}<div class="c-body"><div class="c-me">리퍼로 상대 아나를 어떻게 처리해?</div>
        <div data-out="4200"><div class="c-mut">간단히 — 게임 중에 빠르게</div><div class="c-ai">수면총이 빠진 뒤에 들어가요.
망령화는 수면총을 피할 때 아껴요.
그림자 밟기로 뒤를 노려요.</div></div>
        <div data-in="4200" data-out="8600"><div class="c-mut">자세히 — 판이 끝나고 복기할 때</div><div class="c-ai">리퍼로 아나를 상대하는 것은 충분히 가능하며, 아나의 핵심 스킬을 무력화하는 운영이 중요합니다.

1. 망령화(Shift)를 진입용으로 낭비하지 말고, 아나의 수면총(Shift)이나 생체 수류탄(E)을 피하는 용도로 아껴두세요.
2. 그림자 밟기(E)는 아나의 시야가 닿지 않는 우회로로 이동해 기습하는 데 사용하세요.</div></div>
        <div data-in="8600"><div class="c-mut">명령조 — 한눈에 읽게</div><div class="c-ai">수면총 빠진 뒤 진입하기.
망령화는 수면총 대응용으로 아끼기.
그림자 밟기로 후방 접근하기.</div></div></div>
        <div class="c-foot">${[["간단히", 'data-out="4200"'], ["자세히", 'data-in="4200" data-out="8600"'], ["명령조", 'data-in="8600"']].map(([on, when]) =>
          `<div class="c-tools" ${when}><span class="c-mut">여기서 바꿔요 →</span><span class="c-seg" style="font-size:13px">${["간단히", "자세히", "명령조"].map((n) => `<span class="${n === on ? "on" : ""}">${n}</span>`).join("")}</span></div>`).join("")}</div></div>`,
    },
    {
      title: "스탯창 분석",
      text: "그림 버튼으로 TAB 스탯창 캡처를 올리고\n전송하면 이번 판을 분석해 줘요.",
      loop: 9000,
      scene: `<div class="c">${top}<div class="c-body">
        <div class="c-ex" data-in="1300" data-out="2800">📎 스탯창 캡처 1장 첨부됨</div>
        <div data-in="3200" class="c-ai" style="white-space:normal"><b>우리팀</b><table class="c-table"><tr><th>영웅</th><th>K/D/A</th><th>피해</th><th>치유</th></tr>
          <tr><td>${img("라인하르트")}라인하르트</td><td>7/5/9</td><td>9200</td><td>0</td></tr><tr><td>${img("겐지")}겐지</td><td>11/6/4</td><td>8400</td><td>0</td></tr><tr><td>${img("아나")}아나</td><td>5/3/15</td><td>3100</td><td>9800</td></tr></table></div>
        <div class="c-ai" data-in="4800"><b>코치 피드백</b>
겐지 11킬은 상대를 잘 압박했어요.
6데스는 힐러 시야 안에서 싸우면 줄일 수 있어요.</div></div>
        ${foot("질문을 입력하세요", { image: 'data-press="700" data-once="1"', send: 'data-press="2500" data-once="1"' })}</div>`,
    },
    {
      title: "자주 하는 영웅에 맞춰 추천",
      text: "분석한 판이 쌓이면 자주 한 영웅과\n운용이 비슷한 영웅을 먼저 추천해요.",
      loop: 9000,
      scene: `<div class="c">${top}<div class="c-body">
        <div class="c-ai" data-in="300" style="white-space:normal"><b>내 기록</b> <span class="c-mut">예시 화면</span><table class="c-table"><tr><td>${img("솔저76")}솔저76</td><td>8판</td></tr><tr><td>${img("애쉬")}애쉬</td><td>3판</td></tr></table></div>
        <div class="c-me" data-in="1800">이 조합에 나는 뭘 하면 좋아?</div>
        <div class="c-ai" data-in="3000">주로 하시는 영웅과 비슷하게 쓸 수 있으면서 조합에도 맞는 영웅을 맨 앞에 둘게요.</div>
        <div class="c-me" data-in="4600">내 플레이 스타일 알려줘</div>
        <div class="c-ai" data-in="5600">쌓인 판의 수치로 장단점을 정리해 드려요.</div></div>${foot()}</div>`,
    },
    {
      title: "죽었어요",
      text: "게임 중에 죽으면 이 버튼 → 상대를 누르세요.\n부활 전에 읽을 두 줄이 나와요.",
      loop: 8000,
      scene: `<div class="c">${top}<div class="c-body"></div>${foot("질문을 입력하세요", { death: 'data-press="800" data-once="1"' })}
        <div class="c-dim" data-in="1500"></div><div class="c-sheet" data-in="1500" style="top:190px">
          <div data-out="3800">${sheetHead("죽었어요")}<div class="c-h" style="margin:8px 0">누구한테 죽었어요?</div><div class="c-grid">${hero("윈스턴", 'data-press="3000"')}${hero("리퍼")}${hero("파라")}${hero("겐지")}</div></div>
          <div data-in="3800">${sheetHead("아나 → 윈스턴")}<div class="c-ai" style="margin-top:8px"><b>할 일</b>
수면총과 생체 수류탄이 준비되면 아군과 함께 공격해요.
<b>이유</b>
방벽으로 수면총과 치유를 막기 때문이에요.</div></div></div></div>`,
    },
    {
      title: "영웅 가이드",
      text: "영웅을 누르면\n운영 · 특전 · 조합 · 상성을 볼 수 있어요.",
      loop: 9000,
      scene: `<div class="c">${top}<div class="c-dim"></div><div class="c-sheet" style="top:30px;padding:0">
        <div class="c-step" data-out="2800">${sheetHead("⚔️ 영웅 가이드")}<div class="c-mut">영웅을 고르면 운영·특전·조합·상성을 볼 수 있어요.</div>
          <div class="c-tabs"><span>탱커</span><span class="on">딜러</span><span>힐러</span></div>
          <div class="c-grid" style="grid-template-columns:repeat(3,1fr)">${hero("겐지", 'data-press="1900"')}${hero("트레이서")}${hero("리퍼")}${hero("캐서디")}${hero("애쉬")}${hero("파라")}${hero("메이")}${hero("한조")}${hero("솜브라")}</div></div>
        <div class="c-step" data-in="2800">${sheetHead("‹ 겐지")}<div class="c-tabs" data-out="4600"><span class="on">운영</span><span>특전</span><span>조합</span><span data-press="4000" data-once="1">상성</span></div><div class="c-tabs" data-in="4600"><span>운영</span><span>특전</span><span>조합</span><span class="on">상성</span></div>
          <div data-out="4600" class="c-ai">포지션 잡기 · 스킬 · 먼저 처리할 것</div>
          <div data-in="4600"><div class="c-mut">상대하기 어려운 영웅</div><div class="c-grid" style="margin:6px 0 10px">${hero("윈스턴")}${hero("시메트라")}${hero("브리기테")}${hero("모이라")}</div>
            <div class="c-mut">상대하기 쉬운 영웅</div><div class="c-grid" style="margin-top:6px">${hero("위도우메이커")}${hero("아나")}${hero("젠야타")}${hero("한조")}</div></div></div></div></div>`,
    },
    {
      title: "카운터 카드 대결",
      text: "상대가 낸 영웅을 손패 5장 중에서\n맞받아쳐요. 7라운드로 겨뤄요.",
      loop: 8000,
      scene: `<div class="c"><div class="c-top"><span class="c-ico">✕</span>카운터 카드 대결<span class="c-pill" style="margin-left:auto">일반적인 상성 기준</span></div><div class="c-body">
        <div class="c-title"><span>라운드 1 / 7</span><span>나 <span data-out="3600">0</span><span data-in="3600">1</span> : 0 상대</span></div>
        <div style="border:1px solid #e2e9f5;border-radius:14px;padding:10px;text-align:center"><b style="color:#c4571c">상대가 낸 카드</b><br>${img("파라", 'style="width:90px;height:100px;object-fit:cover;border-radius:12px;margin:6px 0"')}<br><b>파라</b></div>
        <div class="c-mut">내 손패</div><div class="c-hand">${hero("애쉬", 'data-press="1800"')}${hero("라인하르트")}${hero("리퍼")}${hero("루시우")}${hero("메이")}</div>
        <div class="c-cta" data-press="2900" data-once="1" data-out="3600">애쉬 내기</div>
        <div class="c-ai" data-in="3600"><b>이겼어요!</b> 파라에게는 히트스캔이 강해요.</div></div></div>`,
    },
  ];
  window.OwIntro.once("owcoach.intro.v1", { slides, size: [320, 520], wideSize: [720, 460], accent: "#2563eb", label: "챗봇 기능 소개" });
})();
