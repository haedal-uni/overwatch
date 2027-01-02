// 한 판 분석 카드: 잘한 점, 아쉬운 점, 다음 판에 할 것 하나, 조심할 상대. 내용은 서버(chat/domain/match_insight.py)가 정한다.
(() => {
  const count = (v) => (v == null ? "-" : v);

  function build(insight, { iconBase, escapeHtml, onAsk }) {
    const face = (hero, cls) => '<img class="' + cls + '" src="' + iconBase + encodeURIComponent(hero) + '.png" alt="" onerror="this.style.visibility=\'hidden\'">';
    const point = (kind, label, p) => '<div class="mi-point ' + kind + '"><span>' + label + "</span><div><b>" + escapeHtml(p.title) + "</b>" +
      (p.detail ? "<small>" + escapeHtml(p.detail) + "</small>" : "") + "</div></div>";

    const card = document.createElement("div");
    card.className = "mi-card";
    let html = '<div class="mi-head">' + face(insight.hero, "mi-face") + "<div><b>" + escapeHtml(insight.hero) +
      (insight.rank ? ' <em>우리팀 ' + insight.rank + "위</em>" : "") + "</b><span>처치 " + count(insight.kills) + " · 죽음 " +
      count(insight.deaths) + " · 도움 " + count(insight.assists) + "</span></div></div>";
    html += (insight.good || []).map((p) => point("good", "잘한 점", p)).join("");
    if (insight.bad) html += point("bad", "아쉬운 점", insight.bad);
    if (insight.switched) html += '<p class="mi-note">판 도중 영웅을 바꾼 것 같아 피해와 처치는 비교하지 않았어요</p>';
    html += '<div class="mi-tip"><small>다음 판에 할 것 하나</small><b>' + escapeHtml(insight.tip) + "</b></div>";
    if (insight.watch && insight.watch.length) {
      html += '<div class="mi-watch"><small>이번 상대 중 조심할 영웅</small><div>' + insight.watch.map((w, i) =>
        '<button type="button" data-watch="' + i + '">' + face(w.hero, "mi-watch-face") + "<span>" + escapeHtml(w.hero) + "</span><i>상대하는 법</i></button>").join("") + "</div></div>";
    }
    card.innerHTML = html;
    card.addEventListener("click", (e) => {
      const b = e.target.closest("[data-watch]");
      if (b) onAsk(insight.watch[Number(b.dataset.watch)].question);
    });
    return card;
  }

  window.MatchInsight = { build };
})();
