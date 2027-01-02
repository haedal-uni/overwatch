// 스탯창 분석 결과로 만드는 "결과 카드"(이미지로 저장·공유)와 "내 기록"(이 브라우저에만 쌓이는 판 기록).
// 서버에는 아무것도 저장하지 않는다. 기록은 localStorage에만 있어 브라우저 데이터를 지우거나 기기를 바꾸면 사라진다.
// 판마다 승패(result)를 남길 수 있다(티어는 받지 않는다: 친구와 파티로 한 판은 내 티어와 다른 판이 잡힌다).
// "여러 판 분석"은 판마다 서버가 매긴 판정(match.play)과 승패를 세어 반복되는 점을 보여 준다.
(function () {
  "use strict";

  const KEY = "owcoach.records.v1";
  const MAX_RECORDS = 100;
  const ROLE_LABELS = { tank: "탱커", damage: "딜러", support: "힐러" };
  const RESULT_LABELS = { win: "승리", loss: "패배", draw: "무승부" };
  // 이긴 판과 진 판의 죽은 횟수를 비교하는 기준: 승패가 갈린 판 10판, 그중 이긴 판·진 판 각각 3판 이상.
  const COMPARE_MIN = 10;
  const COMPARE_MIN_EACH = 3;
  let iconBase = "";
  let escapeHtml = (s) => String(s);
  let ask = null;

  // ---------- 저장 ----------
  function load() {
    try {
      const list = JSON.parse(localStorage.getItem(KEY) || "[]");
      return Array.isArray(list) ? list : [];
    } catch (e) {
      return [];
    }
  }
  function store(list) {
    try { localStorage.setItem(KEY, JSON.stringify(list.slice(0, MAX_RECORDS))); } catch (e) { /* 저장이 막힌 브라우저 */ }
    if (window.OwSync) window.OwSync.dirty();
  }

  // 승패를 고르면 그 판의 익명 통계에도 남긴다(실패해도 기록에는 영향이 없다).
  function reportResult(record) {
    const key = record.match && record.match.stat_key;
    if (!key || !record.result) return;
    const m = document.cookie.match(/(?:^|; )csrftoken=([^;]+)/);
    fetch("/chat/api/match-result/", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRFToken": m ? decodeURIComponent(m[1]) : "" },
      body: JSON.stringify({ stat_key: key, result: record.result }),
    }).catch(() => {});
  }

  function setResult(id, result) {
    const list = load();
    const record = list.find((r) => r.id === id);
    if (!record) return null;
    record.result = result || undefined;
    store(list);
    reportResult(record);
    return record;
  }

  // 스탯창으로 분석한 판에서 내 영웅을 센다(2판 이상 한 영웅, 많은 순 3명). 추천 질문에 함께 보낸다.
  function mainHeroes(limit = 3, min = 2) {
    const counts = {};
    load().forEach((r) => {
      const hero = r.match && r.match.self_hero;
      if (hero && !/^미확인|unknown/i.test(hero)) counts[hero] = (counts[hero] || 0) + 1;
    });
    return Object.entries(counts)
      .filter(([, n]) => n >= min)
      .sort((a, b) => b[1] - a[1])
      .slice(0, limit)
      .map(([hero, count]) => ({ hero, count }));
  }

  // 내 플레이 스타일을 묻는 질문에 함께 보내는 요약(숫자만). 내 줄을 알아본 판만 쓰고, 영웅별로
  // "같은 판 같은 역할의 다른 선수(양 팀) 평균 대비 몇 %"를 평균한다. 닉네임·팀 구성은 보내지 않는다.
  function recordsSummary(maxHeroes = 5) {
    const mine = load().filter((r) => {
      const me = r.match && (r.match.ally || []).find((p) => p.is_self);
      return me && me.hero && !/^미확인|unknown/i.test(me.hero);
    });
    if (!mine.length) return null;
    const mean = (arr) => (arr.length ? arr.reduce((a, b) => a + b, 0) / arr.length : null);
    const round1 = (v) => (v == null ? null : Math.round(v * 10) / 10);
    const byHero = {};
    mine.forEach((r) => {
      const me = r.match.ally.find((p) => p.is_self);
      (byHero[me.hero] = byHero[me.hero] || []).push(r);
    });
    const heroes = Object.entries(byHero).sort((a, b) => b[1].length - a[1].length).slice(0, maxHeroes).map(([hero, games]) => {
      const mes = games.map((r) => r.match.ally.find((p) => p.is_self));
      const peers = {};
      ["damage", "healing", "mitigation", "kills", "deaths"].forEach((key) => {
        const pcts = games.map((r, i) => {
          const me = mes[i];
          const others = (r.match.ally || []).concat(r.match.enemy || []).filter((p) => p !== me && p.role === me.role && p[key] != null);
          const base = mean(others.map((p) => Number(p[key])));
          return me[key] != null && base ? (Number(me[key]) / base - 1) * 100 : null;
        }).filter((v) => v != null);
        peers[key] = pcts.length ? round1(mean(pcts)) : null;
      });
      const ranked = games.filter((r) => r.match.self_rank);
      const kda = (key) => round1(mean(mes.map((p) => p[key]).filter((v) => v != null)));
      return {
        hero, role: mes[0].role || null, games: games.length,
        wins: games.filter((r) => r.result === "win").length,
        losses: games.filter((r) => r.result === "loss").length,
        avg_rank: ranked.length ? round1(mean(ranked.map((r) => r.match.self_rank))) : null,
        avg_kda: { kills: kda("kills"), deaths: kda("deaths"), assists: kda("assists") },
        vs_peers: peers,
      };
    });
    const ranked = mine.filter((r) => r.match.self_rank);
    return {
      games: mine.length,
      wins: mine.filter((r) => r.result === "win").length,
      losses: mine.filter((r) => r.result === "loss").length,
      draws: mine.filter((r) => r.result === "draw").length,
      avg_rank: ranked.length ? round1(mean(ranked.map((r) => r.match.self_rank))) : null,
      heroes,
    };
  }

  const hasNumbers = (match) => !!match && (match.ally || []).some((p) => p.kills != null || p.damage != null);

  // 숫자를 읽은 판만 남긴다(같은 분석을 두 번 넣지 않는다).
  // result(win·loss·draw)를 주면 그 승패로 기록한다(일괄 올리기).
  function save(match, id, result) {
    if (!hasNumbers(match)) return null;
    const list = load();
    if (id && list.some((r) => r.id === id)) return list.find((r) => r.id === id);
    const record = { id: id || String(Date.now()), ts: Date.now(), match };
    if (result === "win" || result === "loss" || result === "draw") record.result = result;
    list.unshift(record);
    store(list);
    return record;
  }

  const selfOf = (match) => (match.ally || []).find((p) => p.is_self) || null;
  const n = (v) => (v == null ? "-" : Number(v).toLocaleString("ko-KR"));
  const avg = (arr) => (arr.length ? arr.reduce((a, b) => a + b, 0) / arr.length : null);
  const fmt1 = (v) => (v == null ? "-" : (Math.round(v * 10) / 10).toString());
  const iconUrl = (hero) => (hero && !hero.startsWith("미확인") ? iconBase + encodeURIComponent(hero) + ".png" : "");
  const dateText = (ts) => {
    const d = new Date(ts);
    return (d.getMonth() + 1) + "/" + d.getDate() + " " + String(d.getHours()).padStart(2, "0") + ":" + String(d.getMinutes()).padStart(2, "0");
  };

  // ---------- 결과 카드(캔버스로 그려 이미지로 저장) ----------
  function loadImage(src) {
    return new Promise((resolve) => {
      if (!src) { resolve(null); return; }
      const img = new Image();
      img.onload = () => resolve(img);
      img.onerror = () => resolve(null);
      img.src = src;
    });
  }

  function roundRect(ctx, x, y, w, h, r) {
    ctx.beginPath();
    ctx.moveTo(x + r, y);
    ctx.arcTo(x + w, y, x + w, y + h, r);
    ctx.arcTo(x + w, y + h, x, y + h, r);
    ctx.arcTo(x, y + h, x, y, r);
    ctx.arcTo(x, y, x + w, y, r);
    ctx.closePath();
  }

  async function drawCard(record) {
    const match = record.match;
    const me = selfOf(match);
    // 순위가 있으면 순위 순서, 없으면 스탯창 순서(우리팀만)
    const byHero = {};
    (match.ally || []).forEach((p) => { if (p.hero) byHero[p.hero] = p; });
    const rows = match.ranking && match.ranking.length
      ? match.ranking.map((r) => ({ rank: r.rank, hero: r.hero, label: r.type_label, final: r.final, isMe: r.is_me, p: byHero[r.hero] || null }))
      : (match.ally || []).map((p, i) => ({ rank: null, hero: p.hero || "미확인", label: ROLE_LABELS[p.role] || "", final: null, isMe: p.is_self, p }));

    const W = 1080;
    const ROW_H = 138;
    const top = me ? 400 : 250;
    const H = top + rows.length * ROW_H + 60;
    const canvas = document.createElement("canvas");
    canvas.width = W;
    canvas.height = H;
    const ctx = canvas.getContext("2d");
    const font = (w, px) => w + " " + px + "px 'Noto Sans KR', 'Apple SD Gothic Neo', 'Malgun Gothic', sans-serif";

    const bg = ctx.createLinearGradient(0, 0, 0, H);
    bg.addColorStop(0, "#1d2740");
    bg.addColorStop(1, "#111827");
    ctx.fillStyle = bg;
    ctx.fillRect(0, 0, W, H);
    ctx.fillStyle = "#f99e1a";
    ctx.fillRect(0, 0, W, 14);

    ctx.fillStyle = "#f99e1a";
    ctx.font = font(800, 34);
    ctx.fillText("오버워치 코치 AI", 72, 96);
    ctx.fillStyle = "#9aa4b8";
    ctx.font = font(600, 30);
    ctx.textAlign = "right";
    ctx.fillText(dateText(record.ts), W - 72, 96);
    ctx.textAlign = "left";
    ctx.fillStyle = "#ffffff";
    ctx.font = font(800, 60);
    ctx.fillText("이번 판 우리팀 순위", 72, 186);

    const icons = await Promise.all(rows.map((r) => loadImage(iconUrl(r.p ? r.p.hero : r.hero))));
    const meIcon = me ? await loadImage(iconUrl(me.hero)) : null;

    if (me) {
      roundRect(ctx, 72, 226, W - 144, 140, 28);
      ctx.fillStyle = "rgba(249, 158, 26, 0.16)";
      ctx.fill();
      if (meIcon) {
        ctx.save();
        roundRect(ctx, 100, 248, 96, 96, 22);
        ctx.clip();
        ctx.drawImage(meIcon, 100, 248, 96, 96);
        ctx.restore();
      }
      ctx.fillStyle = "#ffffff";
      ctx.font = font(800, 44);
      ctx.fillText((me.hero || "내 영웅") + "(나)", 222, 292);
      ctx.fillStyle = "#ffcf7a";
      ctx.font = font(700, 32);
      const rankText = match.self_rank ? match.self_rank + "위   " : "";
      ctx.fillText(rankText + n(me.kills) + " / " + n(me.deaths) + " / " + n(me.assists), 222, 340);
    }

    rows.forEach((r, i) => {
      const y = top + i * ROW_H;
      roundRect(ctx, 72, y, W - 144, ROW_H - 18, 24);
      ctx.fillStyle = r.isMe ? "rgba(249, 158, 26, 0.22)" : "rgba(255, 255, 255, 0.06)";
      ctx.fill();
      if (r.isMe) { ctx.strokeStyle = "#f99e1a"; ctx.lineWidth = 3; ctx.stroke(); }
      ctx.fillStyle = r.rank === 1 ? "#ffcf3e" : "#c7cfdd";
      ctx.font = font(800, 46);
      ctx.textAlign = "center";
      ctx.fillText(r.rank ? String(r.rank) : "·", 130, y + 76);
      ctx.textAlign = "left";
      if (icons[i]) {
        ctx.save();
        roundRect(ctx, 176, y + 16, 88, 88, 20);
        ctx.clip();
        ctx.drawImage(icons[i], 176, y + 16, 88, 88);
        ctx.restore();
      } else {
        roundRect(ctx, 176, y + 16, 88, 88, 20);
        ctx.fillStyle = "#2c3650";
        ctx.fill();
      }
      ctx.fillStyle = "#ffffff";
      ctx.font = font(800, 38);
      ctx.fillText(r.hero + (r.isMe ? "(나)" : ""), 290, y + 58);
      ctx.fillStyle = "#9aa4b8";
      ctx.font = font(600, 28);
      const p = r.p;
      const main = p ? (p.role === "support" ? "치유 " + n(p.healing) : p.role === "tank" && p.mitigation ? "경감 " + n(p.mitigation) : "피해 " + n(p.damage)) : "";
      ctx.fillText([r.label, p ? n(p.kills) + "/" + n(p.deaths) + "/" + n(p.assists) : "", main].filter(Boolean).join("  ·  "), 290, y + 100);
    });
    return canvas;
  }

  async function openCard(record) {
    const overlay = modal("🏅 결과 카드", "이미지로 저장해서 친구에게 보내 보세요.", '<div class="rec-empty">카드를 만드는 중...</div>');
    const canvas = await drawCard(record);
    const url = canvas.toDataURL("image/png");
    const body = overlay.querySelector(".rec-body");
    const canShare = !!(navigator.canShare && window.isSecureContext);
    body.innerHTML = '<img class="rec-card-img" alt="이번 판 우리팀 순위 카드" src="' + url + '">' +
      '<div class="rec-card-actions"><a class="rec-btn primary" download="overwatch-result-' + record.id + '.png" href="' + url + '">이미지 저장</a>' +
      (canShare ? '<button type="button" class="rec-btn" id="recShareBtn">공유하기</button>' : "") + "</div>";
    const share = body.querySelector("#recShareBtn");
    if (share) {
      share.addEventListener("click", () => {
        canvas.toBlob((blob) => {
          const file = new File([blob], "overwatch-result.png", { type: "image/png" });
          if (navigator.canShare({ files: [file] })) navigator.share({ files: [file], title: "이번 판 우리팀 순위" }).catch(() => {});
        });
      });
    }
  }

  // 분석 결과 말풍선에 붙이는 승패 칸과 버튼
  function resultBoxHtml(record) {
    if (!record.result) {
      return '<div class="rec-ask"><b>이번 판 결과는?</b><span>눌러 두면 자주 진 상대를 찾아 드려요</span>' +
        '<div class="rec-ask-btns"><button type="button" class="win" data-rec-result="win">이겼어요</button>' +
        '<button type="button" class="loss" data-rec-result="loss">졌어요</button>' +
        '<button type="button" class="draw" data-rec-result="draw">무승부</button></div></div>';
    }
    const decided = load().filter((r) => r.result === "win" || r.result === "loss").length;
    const note = "승패를 기록한 판: " + decided + "판\n" + (decided >= COMPARE_MIN
      ? "'내 기록'에서 여러 판 분석을 확인해 보세요"
      : COMPARE_MIN + "판이 모이면 이긴 판과 진 판도 비교해 드려요");
    return '<div class="rec-saved ' + record.result + '"><span>' + RESULT_LABELS[record.result] + "로 기록했어요</span>" +
      '<button type="button" data-rec-result="">바꾸기</button></div><div class="rec-saved-note">' + escapeHtml(note) + "</div>";
  }

  function actionBar(match, id) {
    let record = save(match, id);
    if (!record) return null;
    const wrap = document.createElement("div");
    wrap.className = "rec-wrap";
    const box = document.createElement("div");
    box.innerHTML = resultBoxHtml(record);
    const bar = document.createElement("div");
    bar.className = "rec-actions";
    bar.innerHTML = '<button type="button" class="rec-chip" data-rec="card">🏅 결과 카드 만들기</button>' +
      '<button type="button" class="rec-chip" data-rec="list">📈 내 기록 보기</button>';
    wrap.append(box, bar);
    wrap.addEventListener("click", (e) => {
      const r = e.target.closest("[data-rec-result]");
      if (r) {
        record = setResult(record.id, r.dataset.recResult) || record;
        box.innerHTML = resultBoxHtml(record);
        return;
      }
      const b = e.target.closest("[data-rec]");
      if (!b) return;
      if (b.dataset.rec === "card") openCard(record);
      else openRecords();
    });
    return wrap;
  }

  // ---------- 내 기록 ----------
  function modal(title, sub, bodyHtml) {
    document.querySelector(".rec-overlay")?.remove();
    const overlay = document.createElement("div");
    overlay.className = "save-modal-overlay rec-overlay";
    overlay.innerHTML = '<div class="mx-modal rec-modal"><div class="mx-head"><div class="mx-head-top"><h3>' + title +
      '</h3><button type="button" class="save-modal-close" data-rec-close>×</button></div>' +
      (sub ? '<div class="mx-head-sub">' + sub + "</div>" : "") + '</div><div class="mx-body rec-body">' + bodyHtml + "</div></div>";
    overlay.addEventListener("click", (e) => { if (e.target === overlay || e.target.closest("[data-rec-close]")) overlay.remove(); });
    document.body.appendChild(overlay);
    return overlay;
  }

  function heroImg(hero, cls) {
    return hero ? '<img class="' + cls + '" src="' + iconUrl(hero) + '" alt="" onerror="this.style.visibility=\'hidden\'">' : '<span class="' + cls + ' none">?</span>';
  }

  function recordsHtml(list) {
    if (!list.length) {
      return '<div class="rec-empty">아직 기록이 없어요.<br>판이 끝나고 TAB 스탯창을 캡처해서 올리면 판마다 여기에 쌓여요.</div>';
    }
    const mine = list.filter((r) => selfOf(r.match));
    const ranked = mine.filter((r) => r.match.self_rank);
    const sum = (key) => avg(mine.map((r) => selfOf(r.match)[key]).filter((v) => v != null));
    const heroCount = {};
    mine.forEach((r) => { const h = selfOf(r.match).hero; if (h) heroCount[h] = (heroCount[h] || 0) + 1; });
    const topHero = Object.keys(heroCount).sort((a, b) => heroCount[b] - heroCount[a])[0];

    const wins = list.filter((r) => r.result === "win").length;
    const losses = list.filter((r) => r.result === "loss").length;
    const draws = list.filter((r) => r.result === "draw").length;
    let html = '<div class="rec-tiles">' +
      tile("판 수", list.length + "판") +
      tile("승률", wins + losses ? Math.round((wins / (wins + losses)) * 100) + '%<small class="rec-wl">' + wins + "승 " + losses + "패" + (draws ? " " + draws + "무" : "") + "</small>" : "-") +
      tile("평균 순위", ranked.length ? fmt1(avg(ranked.map((r) => r.match.self_rank))) + "위" : "-") +
      tile("평균 K / D / A", mine.length ? fmt1(sum("kills")) + " / " + fmt1(sum("deaths")) + " / " + fmt1(sum("assists")) : "-") +
      tile("많이 한 영웅", topHero ? heroImg(topHero, "rec-tile-ico") + escapeHtml(topHero) : "-") + "</div>" +
      '<button type="button" class="rec-compare-btn" data-rec-view="analysis">여러 판 분석 보기<svg viewBox="0 0 18 18" width="16" height="16" aria-hidden="true"><path d="M7 3 L13 9 L7 15" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/></svg></button>';

    // 최근 5판과 그 전을 비교한다(내 줄을 인식한 판만).
    if (ranked.length >= 6) {
      const recent = ranked.slice(0, 5);
      const before = ranked.slice(5);
      const rA = avg(recent.map((r) => r.match.self_rank));
      const rB = avg(before.map((r) => r.match.self_rank));
      const dA = avg(recent.map((r) => selfOf(r.match).deaths).filter((v) => v != null));
      const dB = avg(before.map((r) => selfOf(r.match).deaths).filter((v) => v != null));
      // 화면에 적히는 값으로 비교한다(같은 값인데 올랐다고 하지 않게).
      const change = (now, old, less, more) => (Number(fmt1(now)) < Number(fmt1(old)) ? less : Number(fmt1(now)) > Number(fmt1(old)) ? more : " 비슷해요");
      const lines = [];
      if (rA != null && rB != null) lines.push("평균 순위 " + fmt1(rB) + "위 → <b>" + fmt1(rA) + "위</b>" + change(rA, rB, " 올랐어요", " 내려갔어요"));
      if (dA != null && dB != null) lines.push("평균 데스 " + fmt1(dB) + " → <b>" + fmt1(dA) + "</b>" + change(dA, dB, " 줄었어요", " 늘었어요"));
      if (lines.length) html += '<div class="rec-trend"><div class="rec-sec">최근 5판 vs 그 전</div>' + lines.map((l) => "<div>" + l + "</div>").join("") + "</div>";
    }

    const mains = mainHeroes();
    html += '<div class="rec-trend"><div class="rec-sec">챗봇 추천에 반영돼요</div><div>' + (mains.length
      ? "자주 한 영웅(<b>" + mains.map((m) => escapeHtml(m.hero)).join(", ") + "</b>)과 운용이 비슷한 영웅을 먼저 추천해요."
      : "같은 영웅을 2판 이상 하면, 챗봇이 그 영웅과 운용이 비슷한 영웅을 먼저 추천해요.") +
      "</div><div>기록이 쌓일수록 정확해져요.</div></div>";

    const heroes = Object.keys(heroCount).sort((a, b) => heroCount[b] - heroCount[a]);
    if (heroes.length) {
      html += '<div class="rec-sec">영웅별</div><div class="rec-heroes">' + heroes.map((h) => {
        const games = mine.filter((r) => selfOf(r.match).hero === h);
        const rk = games.filter((r) => r.match.self_rank);
        const a = (key) => fmt1(avg(games.map((r) => selfOf(r.match)[key]).filter((v) => v != null)));
        return '<div class="rec-hero">' + heroImg(h, "rec-hero-ico") + '<div class="rec-hero-main"><b>' + escapeHtml(h) + "</b><span>" + games.length + "판" +
          (rk.length ? " · 평균 " + fmt1(avg(rk.map((r) => r.match.self_rank))) + "위" : "") + "</span></div>" +
          '<div class="rec-hero-kda">' + a("kills") + " / " + a("deaths") + " / " + a("assists") + "</div></div>";
      }).join("") + "</div>";
    }

    html += '<div class="rec-sec">최근 판</div><div class="rec-list">' + list.slice(0, 30).map((r) => {
      const me = selfOf(r.match);
      const main = me ? (me.role === "support" ? "치유 " + n(me.healing) : "피해 " + n(me.damage)) : "";
      return '<div class="rec-row">' + heroImg(me && me.hero, "rec-row-ico") + '<div class="rec-row-main"><b>' +
        (me ? escapeHtml(me.hero || "내 영웅 미확인") : "내 줄을 찾지 못한 판") + (r.match.self_rank ? ' <em class="rec-rank">' + r.match.self_rank + "위</em>" : "") +
        "</b><span>" + dateText(r.ts) + (me ? " · " + n(me.kills) + "/" + n(me.deaths) + "/" + n(me.assists) + " · " + main : "") + "</span></div>" +
        (r.result
          ? '<button type="button" class="rec-res ' + r.result + '" data-rec-cycle="' + escapeHtml(r.id) + '">' + RESULT_LABELS[r.result] + "</button>"
          : '<span class="rec-res-pick"><button type="button" class="win" data-rec-set="' + escapeHtml(r.id) + '" data-to="win">승</button>' +
            '<button type="button" class="loss" data-rec-set="' + escapeHtml(r.id) + '" data-to="loss">패</button></span>') +
        '<button type="button" class="rec-mini" data-rec-card="' + escapeHtml(r.id) + '">카드</button></div>';
    }).join("") + "</div>" + '<div class="rec-hint">승리·패배 표시를 누르면 바꿀 수 있어요</div>' +
      '<button type="button" class="rec-clear" data-rec-clear>기록 모두 지우기</button>';
    return html;
  }

  // ---------- 여러 판 분석 ----------
  const ANALYSIS_MIN = 5; // 이보다 적으면 분석하지 않는다. 상대·영웅별 성적도 같은 수를 쓴다.
  const RECENT = 10;      // 반복되는 점은 최근 판에서만 센다.
  const REPEAT_MIN = 3;   // 이만큼 반복돼야 말한다.
  const FOE_GAP = 0.1;    // 평소 지는 비율보다 이만큼은 더 져야 "자주 진 상대"다.
  // 판정 코드(chat/domain/match_insight.py) → [문장, 짧은 이름, 물어볼 말]
  const BAD = {
    deaths: ["많이 죽었어요", "많이 죽음", "자꾸 죽어. 어떻게 살아남아야 해?"],
    both: ["피해와 처치가 적었어요", "피해·처치 적음", "피해도 처치도 적어. 어떻게 플레이해야 해?"],
    kills: ["처치에 덜 참여했어요", "처치 적음", "처치를 더 하려면 어떻게 플레이해야 해?"],
    damage: ["피해가 적었어요", "피해 적음", "피해를 더 주려면 어떻게 플레이해야 해?"],
    healing: ["치유가 적었어요", "치유 적음", "치유량을 늘리려면 어떻게 플레이해야 해?"],
    support_damage: ["공격을 덜 했어요", "공격 적음", "치유하면서 공격도 하려면 어떻게 플레이해야 해?"],
    shield: ["공격을 거의 하지 않았어요", "공격 거의 안 함", "방벽만 들게 돼. 공격은 언제 해야 해?"],
  };
  const GOOD = {
    kills: ["처치에 잘 참여했어요", "처치 참여"],
    damage: ["피해량이 높았어요", "피해"],
    healing: ["치유량이 높았어요", "치유"],
    support_damage: ["공격도 잘 도왔어요", "공격 도움"],
    deaths: ["잘 살아남았어요", "잘 살아남음"],
  };
  const heroOf = (r) => selfOf(r.match).hero;
  const knownHero = (h) => !!h && !/^미확인|unknown/i.test(h);
  const isWin = (r) => r.result === "win";
  const deathsValue = (r) => { const v = selfOf(r.match).deaths; return v == null ? null : Number(v); };
  const sd = (arr) => { const a = avg(arr); return a == null ? 0 : Math.sqrt(avg(arr.map((x) => (x - a) * (x - a)))); };
  // 이긴 판·진 판 평균 차이가 판마다 흔들리는 폭(표준편차)의 절반보다 작으면 "비슷하다"고 말한다.
  const CLEAR_GAP = 0.5;
  const euro = (w) => { const c = w.charCodeAt(w.length - 1) - 0xac00; if (c < 0 || c > 11171) return "로"; return c % 28 && c % 28 !== 8 ? "으로" : "로"; };
  const eulReul = (w) => { const c = w.charCodeAt(w.length - 1) - 0xac00; return c >= 0 && c <= 11171 && c % 28 ? "을" : "를"; };

  // 판정이 없는 옛 기록만 서버에서 다시 판정받는다(AI를 쓰지 않고, 서버에 저장하지 않는다).
  async function fillPlay() {
    const missing = load().filter((r) => r.match && !r.match.play && selfOf(r.match));
    if (!missing.length) return false;
    const pick = (p) => ({ hero: p.hero, role: p.role, kills: p.kills, deaths: p.deaths, assists: p.assists, damage: p.damage, healing: p.healing, mitigation: p.mitigation, is_self: !!p.is_self });
    const m = document.cookie.match(/(?:^|; )csrftoken=([^;]+)/);
    try {
      const res = await fetch("/chat/api/match-play/", {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-CSRFToken": m ? decodeURIComponent(m[1]) : "" },
        body: JSON.stringify({ matches: missing.map((r) => ({ ally: (r.match.ally || []).map(pick), enemy: (r.match.enemy || []).map(pick) })) }),
      });
      if (!res.ok) return false;
      const plays = (await res.json()).plays || [];
      const byId = {};
      missing.forEach((r, i) => { if (plays[i]) byId[r.id] = plays[i]; });
      const list = load();
      list.forEach((r) => { if (byId[r.id]) r.match.play = byId[r.id]; });
      store(list);
      return Object.keys(byId).length > 0;
    } catch (e) {
      return false;
    }
  }

  // 가장 많이 반복된 판정 하나. { code, games }
  function repeated(games, kind, labels) {
    const by = {};
    games.forEach((r) => ((r.match.play || {})[kind] || []).forEach((c) => { if (labels[c]) (by[c] = by[c] || []).push(r); }));
    // 좋았다 나빴다 하는 지표는 한쪽으로 말하지 않는다(반대 판정이 절반을 넘으면 뺀다).
    const other = kind === "good" ? "bad" : "good";
    const against = (code) => games.filter((r) => ((r.match.play || {})[other] || []).some((c) =>
      c === code || (c === "both" && (code === "kills" || code === "damage")) || (code === "both" && (c === "kills" || c === "damage")))).length;
    const code = Object.keys(by).filter((c) => by[c].length >= REPEAT_MIN && against(c) * 2 <= by[c].length)
      .sort((a, b) => by[b].length - by[a].length)[0];
    return code ? { code, games: by[code] } : null;
  }

  function mostPlayed(games) {
    const count = {};
    games.forEach((r) => { count[heroOf(r)] = (count[heroOf(r)] || 0) + 1; });
    return Object.keys(count).sort((a, b) => count[b] - count[a])[0];
  }

  const askBtn = (question, label) => '<button type="button" class="rec-ask-go" data-rec-ask="' + escapeHtml(question) + '">' + label + "</button>";

  // "6번 이하로 죽은 판은 8판 중 7판 승리"처럼 실제 판 수로 보여 줄 기준. 이긴 판과 진 판 평균의 가운데에서 나눈다.
  function deathLine(games, w, l) {
    const limit = Math.ceil((w + l) / 2) - 1;
    const few = games.filter((r) => deathsValue(r) <= limit);
    const many = games.filter((r) => deathsValue(r) > limit);
    if (limit < 1 || !few.length || !many.length) return null;
    const wins = (list) => list.filter(isWin).length;
    if (wins(few) / few.length <= wins(many) / many.length) return null;
    return { limit, few: few.length, fewWin: wins(few), many: many.length, manyWin: wins(many) };
  }

  function repeatHtml(games, decided) {
    const recent = games.filter((r) => r.match.play && r.match.play.bad).slice(0, RECENT);
    if (recent.length < ANALYSIS_MIN) return "";
    const bad = repeated(recent, "bad", BAD);
    const good = repeated(recent, "good", GOOD);
    const times = (x) => recent.length + "판 중 " + x.games.length + "판에서 ";
    const label = (name) => "<small>" + name + " (최근 " + recent.length + "판)</small>";
    let html = "";
    if (bad) {
      html += '<div class="rec-top">' + label("가장 먼저 고칠 것") + "<b>" + times(bad) + BAD[bad.code][0] + "</b>" +
        askBtn("나는 " + mostPlayed(bad.games) + "인데 " + BAD[bad.code][2], "고치는 법 물어보기") + "</div>";
    } else if (deathStat(decided).line) {
      html += '<div class="rec-top"><small>가장 먼저 고칠 것</small><b>진 판에서 유독 많이 죽었어요</b>' +
        askBtn("나는 " + mostPlayed(decided.filter((r) => !isWin(r))) + "인데 " + BAD.deaths[2], "고치는 법 물어보기") + "</div>";
    } else {
      html += '<div class="rec-top good"><small>최근 ' + recent.length + "판</small><b>자주 반복된 아쉬운 점은 없어요</b></div>";
    }
    if (good) html += '<div class="rec-top good">' + label("잘하고 있는 것") + "<b>" + times(good) + GOOD[good.code][0] + "</b></div>";
    return html;
  }

  // 이긴 판과 진 판의 죽은 횟수 비교. 판이 모자라면 w가 null이다.
  function deathStat(decided) {
    const games = decided.filter((r) => deathsValue(r) != null);
    const wins = games.filter(isWin);
    const losses = games.filter((r) => !isWin(r));
    const stat = { games, wins, losses, w: null, l: null, clear: false, line: null };
    if (games.length < COMPARE_MIN || wins.length < COMPARE_MIN_EACH || losses.length < COMPARE_MIN_EACH) return stat;
    // 화면에 적는 값과 차이가 어긋나지 않게 먼저 반올림한다.
    stat.w = Number(fmt1(avg(wins.map(deathsValue))));
    stat.l = Number(fmt1(avg(losses.map(deathsValue))));
    stat.clear = Math.abs(stat.l - stat.w) / (sd(games.map(deathsValue)) || 1) >= CLEAR_GAP;
    stat.line = stat.clear && stat.l > stat.w ? deathLine(games, stat.w, stat.l) : null;
    return stat;
  }

  function deathHtml(decided) {
    const { games, wins, losses, w, l, clear, line } = deathStat(decided);
    if (w == null) {
      return '<p class="rec-note">승패를 남긴 판이 ' + COMPARE_MIN + "판 모이면 비교해 드려요\n지금 " + games.length + "판 (이긴 판 " + wins.length + " · 진 판 " + losses.length + "), 각각 " + COMPARE_MIN_EACH + "판 이상 필요해요</p>";
    }
    const say = !clear ? "이긴 판과 진 판이 비슷해요" : (l > w ? "진 판에서 " : "이긴 판에서 ") + fmt1(Math.abs(l - w)) + "번 더 죽었어요";
    const max = Math.max(w, l) || 1;
    const row = (cls, name, v) => '<div class="rec-vs-row"><span class="rec-vs-tag ' + cls + '">' + name + '</span><span class="rec-vs-bar"><i class="' + cls + '" style="width:' + Math.max(2, v / max * 100) + '%"></i></span><em>' + fmt1(v) + "번</em></div>";
    return '<div class="rec-vs"><small>한 판 평균</small><b>' + say + "</b>" + row("w", "이긴 판", w) + row("l", "진 판", l) +
      (line ? "<p>" + line.limit + "번 이하로 죽은 " + line.few + "판 중 " + line.fewWin + "판 승리\n" + (line.limit + 1) + "번 이상 죽은 " + line.many + "판 중 " + line.manyWin + "판 승리</p>" +
        '<div class="rec-goal"><small>다음 판 목표</small>' + line.limit + "번 이하로 죽기</div>" : "") + "</div>";
  }

  function foesHtml(decided) {
    if (decided.length < ANALYSIS_MIN) return '<p class="rec-note">승패를 남긴 판이 ' + ANALYSIS_MIN + "판 모이면 찾아 드려요 (지금 " + decided.length + "판)</p>";
    const usual = decided.filter((r) => !isWin(r)).length / decided.length;
    const by = {};
    decided.forEach((r) => new Set((r.match.enemy || []).map((p) => p.hero).filter(knownHero)).forEach((h) => (by[h] = by[h] || []).push(r)));
    const met = Object.keys(by).filter((h) => by[h].length >= ANALYSIS_MIN);
    const foes = met.map((h) => ({ hero: h, games: by[h], loss: by[h].filter((r) => !isWin(r)).length }))
      .filter((f) => f.loss / f.games.length >= Math.max(0.5, usual + FOE_GAP))
      .sort((a, b) => b.loss / b.games.length - a.loss / a.games.length || b.games.length - a.games.length).slice(0, 3);
    if (!foes.length) {
      return '<p class="rec-note">' + (met.length ? ANALYSIS_MIN + "판 이상 만난 상대 중\n유독 자주 진 상대는 없어요" : "같은 상대를 " + ANALYSIS_MIN + "판 이상 만나면 찾아 드려요") + "</p>";
    }
    return '<div class="rec-heroes">' + foes.map((f) => {
      const me = mostPlayed(f.games);
      return '<div class="rec-hero">' + heroImg(f.hero, "rec-hero-ico") + '<div class="rec-hero-main"><b>' + escapeHtml(f.hero) + "</b><span>" + f.games.length + "판 중 " + f.loss + "판 패배</span></div>" +
        askBtn(me + euro(me) + " 플레이하는데 상대 " + f.hero + eulReul(f.hero) + " 어떻게 상대해야 할까? 스킬 활용법 위주로 알려줘", "상대하는 법") + "</div>";
    }).join("") + '</div><div class="rec-hint">내 평소 성적: ' + decided.length + "판 중 " + decided.filter((r) => !isWin(r)).length + "판 패배</div>";
  }

  function heroesHtml(games) {
    const by = {};
    games.forEach((r) => (by[heroOf(r)] = by[heroOf(r)] || []).push(r));
    const heroes = Object.keys(by).filter((h) => by[h].length >= ANALYSIS_MIN).sort((a, b) => by[b].length - by[a].length);
    if (!heroes.length) return '<p class="rec-note">한 영웅을 ' + ANALYSIS_MIN + "판 이상 하면 보여 드려요</p>";
    return '<div class="rec-heroes">' + heroes.map((h) => {
      const list = by[h];
      const count = (res) => list.filter((r) => r.result === res).length;
      const score = count("win") + count("loss") ? " · " + count("win") + "승 " + count("loss") + "패" : "";
      const tag = (x, labels, cls) => x ? '<i class="' + cls + '">' + labels[x.code][1] + " " + x.games.length + "판</i>" : "";
      const tags = tag(repeated(list, "good", GOOD), GOOD, "g") + tag(repeated(list, "bad", BAD), BAD, "b");
      return '<div class="rec-hero">' + heroImg(h, "rec-hero-ico") + '<div class="rec-hero-main"><b>' + escapeHtml(h) + "</b><span>" + list.length + "판" + score +
        " · 평균 " + fmt1(avg(list.map(deathsValue).filter((v) => v != null))) + "번 죽음</span>" + (tags ? '<div class="rec-tags">' + tags + "</div>" : "") + "</div></div>";
    }).join("") + "</div>";
  }

  function analysisHtml(role) {
    const tabs = '<div class="rec-tabs">' + [["", "전체"], ["tank", "탱커"], ["damage", "딜러"], ["support", "힐러"]].map(([k, t]) =>
      '<button type="button" class="' + (k === role ? "on" : "") + '" data-rec-role="' + k + '">' + t + "</button>").join("") + "</div>";
    const games = load().filter((r) => { const me = selfOf(r.match); return me && knownHero(me.hero) && (!role || me.role === role); });
    if (games.length < ANALYSIS_MIN) {
      return tabs + '<div class="rec-locked"><b>' + (role ? ROLE_LABELS[role] + "로 한 " : "") + ANALYSIS_MIN + "판이 모이면\n분석해 드려요</b>" +
        '<div class="rec-progress"><i style="width:' + Math.round(games.length / ANALYSIS_MIN * 100) + '%"></i></div><span>지금 ' + games.length + "판</span>" +
        "<p>판이 끝나고 스탯창을 올리면 쌓여요.\n이긴 판과 진 판을 모두 올려야 정확해요.</p></div>";
    }
    const decided = games.filter((r) => r.result === "win" || r.result === "loss");
    return tabs + repeatHtml(games, decided) +
      '<div class="rec-sec">자주 진 상대</div>' + foesHtml(decided) +
      '<div class="rec-sec">내가 죽은 횟수</div>' + deathHtml(decided) +
      '<div class="rec-sec">영웅별 성적</div>' + heroesHtml(games);
  }

  function tile(label, value) {
    return '<div class="rec-tile"><span>' + label + "</span><b>" + value + "</b></div>";
  }

  function openRecords() {
    const list = load();
    const overlay = modal("📈 내 기록", "", recordsHtml(list));
    const body = overlay.querySelector(".rec-body");
    const title = overlay.querySelector(".mx-head h3");
    let role = "";
    const show = (view) => {
      title.textContent = view === "analysis" ? "여러 판 분석" : "📈 내 기록";
      body.innerHTML = view === "analysis" ? analysisHtml(role) : recordsHtml(load());
      body.dataset.view = view;
      body.scrollTop = 0;
      if (view !== "list") body.insertAdjacentHTML("afterbegin", '<button type="button" class="rec-back" data-rec-view="list">← 내 기록</button>');
    };
    overlay.addEventListener("click", (e) => {
      const view = e.target.closest("[data-rec-view]");
      if (view) {
        show(view.dataset.recView);
        if (view.dataset.recView === "analysis") fillPlay().then((changed) => { if (changed && body.dataset.view === "analysis") show("analysis"); });
        return;
      }
      const q = e.target.closest("[data-rec-ask]");
      if (q) { overlay.remove(); if (ask) ask(q.dataset.recAsk); return; }
      const rl = e.target.closest("[data-rec-role]");
      if (rl) { role = rl.dataset.recRole; return show("analysis"); }
      const cyc = e.target.closest("[data-rec-cycle]");
      if (cyc) {
        const r = load().find((x) => x.id === cyc.dataset.recCycle);
        const next = { win: "loss", loss: "draw", draw: "win" }[r && r.result] || "win";
        setResult(cyc.dataset.recCycle, next);
        return show("list");
      }
      const set = e.target.closest("[data-rec-set]");
      if (set) { setResult(set.dataset.recSet, set.dataset.to); return show("list"); }
      const card = e.target.closest("[data-rec-card]");
      if (card) {
        const record = load().find((r) => r.id === card.dataset.recCard);
        if (record) openCard(record);
        return;
      }
      if (e.target.closest("[data-rec-clear]") && window.confirm("이 브라우저에 쌓인 기록을 모두 지울까요?")) {
        store([]);
        overlay.querySelector(".rec-body").innerHTML = recordsHtml([]);
      }
    });
  }

  window.MatchRecords = {
    init(opts) {
      iconBase = opts.iconBase || "";
      ask = opts.ask || null;
      if (opts.escapeHtml) escapeHtml = opts.escapeHtml;
    },
    actionBar,
    openRecords,
    mainHeroes,
    recordsSummary,
    save,
  };
})();
