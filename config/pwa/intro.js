// 기능 소개 슬라이드. 장면은 intro_slides.js가 HTML로 준다.
// 장면 속 data-in(나타남)·data-out(사라짐)·data-press(누름)·data-type(타자) 값은 장면 시작 뒤 ms이고, 끝나면 반복한다.
(function () {
  const SIZE = [320, 340];  // 장면의 기본 크기(가로, 세로). 서비스마다 size·wideSize로 바꾼다.
  const CSS = `
.owi{--a:#4f46e5;position:relative;display:flex;flex-direction:column;gap:10px;box-sizing:border-box;width:min(380px,100%);padding:16px 14px 12px;border-radius:20px;background:#fff;color:#1f2430;font:14px/1.5 Pretendard,"Noto Sans KR",system-ui,sans-serif;box-shadow:0 18px 50px rgba(10,14,30,.28);text-align:left;word-break:keep-all}
.owi *{box-sizing:border-box;margin:0;padding:0;letter-spacing:0;text-transform:none}
.owi-back{position:fixed;inset:0;z-index:100000;display:flex;align-items:center;justify-content:center;padding:12px;background:rgba(12,16,30,.62);overflow:auto}
.owi-back .owi{margin:auto}
.owi-head{display:flex;align-items:center;justify-content:space-between;gap:8px}
.owi-head b{font-size:16px;color:#1f2430}
.owi .owi-close{border:0;background:#eef0f5;color:#3c4254;border-radius:999px;padding:5px 12px;font:600 13px/1.4 inherit;cursor:pointer;width:auto;min-height:0}
.owi-view{position:relative;width:100%;overflow:hidden;border-radius:14px;touch-action:pan-y}
.owi-screen{position:absolute;left:0;top:0;transform-origin:0 0;overflow:hidden;background:#f6f7fb;color:#1f2430;font-size:12.5px;line-height:1.45;pointer-events:none;user-select:none}
.owi-text{min-height:66px;text-align:center;font-size:14px;color:#3c4254;white-space:pre-line}
.owi-nav{display:flex;align-items:center;justify-content:space-between;gap:8px}
.owi .owi-arrow{border:0;border-radius:10px;min-width:64px;min-height:36px;width:auto;padding:0 12px;background:#eef0f5;color:#3c4254;font:700 13px/1 inherit;cursor:pointer}
.owi .owi-arrow.next{background:var(--a);color:#fff}
.owi .owi-arrow:disabled{opacity:.35;cursor:default}
.owi-dots{display:flex;flex-wrap:wrap;justify-content:center}
.owi .owi-dot{border:0;background:none;width:18px;height:28px;min-height:0;padding:0;cursor:pointer;display:flex;align-items:center;justify-content:center}
.owi-dot::after{content:"";width:7px;height:7px;border-radius:9px;background:#cdd1de;transition:width .2s}
.owi-dot[aria-current="true"]::after{width:16px;background:var(--a)}
.owi [data-in]{opacity:0;transform:translateY(6px);transition:opacity .35s,transform .35s}
.owi [data-in].on{opacity:1;transform:none}
.owi [data-out]{transition:opacity .25s}
.owi [data-out].off{display:none!important}
.owi [data-press]{position:relative;transition:transform .15s}
.owi [data-press].tap{transform:scale(.93)}
.owi [data-press].tap::after{content:"";position:absolute;left:50%;top:50%;width:30px;height:30px;margin:-15px;border-radius:50%;background:rgba(255,190,40,.55);animation:owi-tap .6s ease-out forwards}
.owi [data-press].tapped{outline:2px solid var(--a);outline-offset:-1px}
.owi [data-press][data-lite]{transition:filter .15s}
.owi [data-press][data-lite].tap{transform:none;filter:brightness(.88)}
.owi [data-press][data-lite].tap::after{display:none}
@keyframes owi-tap{from{transform:scale(.4);opacity:1}to{transform:scale(1.8);opacity:0}}
.owi .s-bar{display:flex;align-items:center;gap:6px;padding:8px 10px;background:#fff;border-bottom:1px solid #e6e8f0;font-weight:700}
.owi .s-bar small{margin-left:auto;color:#8a90a3;font-weight:500}
.owi .s-body{display:flex;flex-direction:column;gap:7px;padding:9px 10px}
.owi .s-card{background:#fff;border:1px solid #e6e8f0;border-radius:11px;padding:8px 10px}
.owi .s-me{align-self:flex-end;max-width:86%;background:var(--a);color:#fff;border-radius:13px 13px 3px 13px;padding:7px 10px}
.owi .s-ai{align-self:flex-start;max-width:92%;background:#fff;border:1px solid #e6e8f0;border-radius:13px 13px 13px 3px;padding:7px 10px;white-space:pre-line}
.owi .s-row{display:flex;align-items:center;gap:6px;flex-wrap:wrap}
.owi .s-chip{display:inline-flex;align-items:center;gap:4px;border:1px solid #d9dce8;background:#fff;border-radius:999px;padding:4px 9px;white-space:nowrap}
.owi .s-btn{display:inline-flex;align-items:center;justify-content:center;border-radius:9px;background:var(--a);color:#fff;padding:7px 11px;font-weight:700;white-space:nowrap}
.owi .s-btn.ghost{background:#eef0f5;color:#3c4254}
.owi .s-input{flex:1;min-height:32px;border:1px solid #d9dce8;border-radius:9px;background:#fff;padding:6px 9px;color:#1f2430}
.owi .s-mut{color:#7b8194;font-size:11.5px}
.owi .s-face{width:34px;height:34px;border-radius:50%;object-fit:cover;border:2px solid #fff;box-shadow:0 0 0 1px #d9dce8;background:#fff}
.owi .s-bottom{position:absolute;left:10px;right:10px;bottom:9px;display:flex;flex-direction:column;gap:6px}
 .owi .only-wide{display:none}
.owi .wide .only-wide{display:flex}
.owi .wide .only-narrow{display:none}
.owi-back .owi.pcwide{width:min(920px,100%)}
@media (prefers-reduced-motion:reduce){.owi [data-in],.owi [data-press]{transition:none;animation:none}}
`;
  function style() {
    if (document.getElementById("owi-style")) return;
    const tag = document.createElement("style");
    tag.id = "owi-style";
    tag.textContent = CSS;
    document.head.appendChild(tag);
  }
  const still = () => matchMedia("(prefers-reduced-motion: reduce)").matches;

  // box 안에 슬라이드를 그리고 { destroy }를 돌려준다. onClose가 있으면 닫기 버튼과 "시작하기"가 생긴다.
  function mount(box, opts) {
    style();
    const slides = opts.slides;
    const root = document.createElement("section");
    root.className = "owi";
    root.setAttribute("aria-roledescription", "carousel");
    root.setAttribute("aria-label", opts.label || "기능 소개");
    if (opts.accent) root.style.setProperty("--a", opts.accent);
    root.innerHTML = `<div class="owi-head"><b></b>${opts.onClose ? '<button type="button" class="owi-close">건너뛰기</button>' : ""}</div>
      <div class="owi-view"><div class="owi-screen" aria-hidden="true"></div></div>
      <p class="owi-text" aria-live="polite"></p>
      <div class="owi-nav"><button type="button" class="owi-arrow prev">이전</button><div class="owi-dots"></div><button type="button" class="owi-arrow next">다음</button></div>`;
    box.appendChild(root);
    const $ = (s) => root.querySelector(s);
    const view = $(".owi-view"), screen = $(".owi-screen"), prev = $(".prev"), next = $(".next");
    let index = 0, timers = [];
    const later = (ms, fn) => timers.push(setTimeout(fn, ms));
    const clear = () => { timers.forEach(clearTimeout); timers = []; };

    let mode = "";
    function fit() {
      const wide = !!opts.wideSize && innerWidth >= 900;
      const [w, h] = wide ? opts.wideSize : opts.size || SIZE;
      // 설명은 어디서나 장면 아래에 둔다(옆에 두지 않는다).
      root.classList.toggle("pcwide", wide);
      screen.classList.toggle("wide", wide);
      screen.style.width = w + "px";
      screen.style.height = h + "px";
      // 낮은 화면에서도 버튼까지 보이도록 높이도 함께 본다.
      const width = Math.min(root.clientWidth - 28, Math.max(180, innerHeight - 220) * w / h);
      view.style.width = width + "px";
      view.style.height = width * h / w + "px";
      view.style.alignSelf = "center";
      screen.style.transform = `scale(${width / w})`;
      mode = wide ? "wide" : "narrow";
    }

    function play() {
      clear();
      const slide = slides[index];
      screen.innerHTML = slide.scene;
      const all = (name) => screen.querySelectorAll(`[data-${name}]`);
      if (still()) {
        all("in").forEach((el) => el.classList.add("on"));
        all("out").forEach((el) => el.classList.add("off"));
        return;
      }
      all("in").forEach((el) => later(+el.dataset.in, () => el.classList.add("on")));
      all("out").forEach((el) => later(+el.dataset.out, () => el.classList.add("off")));
      all("press").forEach((el) => later(+el.dataset.press, () => {
        el.classList.add("tap");
        later(450, () => { el.classList.remove("tap"); if (!el.dataset.once) el.classList.add("tapped"); });
      }));
      all("type").forEach((el) => {
        const chars = Array.from(el.textContent);
        el.textContent = "";
        later(+el.dataset.type, () => chars.forEach((c, i) => later(i * 55, () => { el.textContent += c; })));
      });
      later(slide.loop || 7000, play);
    }

    const dots = slides.map((slide, i) => {
      const dot = document.createElement("button");
      dot.type = "button";
      dot.className = "owi-dot";
      dot.setAttribute("aria-label", `${i + 1}번째: ${slide.title}`);
      dot.addEventListener("click", () => go(i));
      $(".owi-dots").appendChild(dot);
      return dot;
    });

    function go(i) {
      index = Math.max(0, Math.min(slides.length - 1, i));
      $(".owi-head b").textContent = slides[index].title;
      $(".owi-text").textContent = slides[index].text;
      dots.forEach((d, n) => d.setAttribute("aria-current", n === index));
      const last = index === slides.length - 1;
      prev.disabled = index === 0;
      next.disabled = last && !opts.onClose;
      next.textContent = last && opts.onClose ? "시작하기" : "다음";
      play();
    }
    const step = (d) => { if (opts.onUse) opts.onUse(); go(index + d); };
    prev.addEventListener("click", () => step(-1));
    next.addEventListener("click", () => (index === slides.length - 1 && opts.onClose ? opts.onClose() : step(1)));
    $(".owi-dots").addEventListener("click", () => opts.onUse && opts.onUse());
    $(".owi-close")?.addEventListener("click", () => opts.onClose());

    let startX = null;
    view.addEventListener("pointerdown", (e) => { startX = e.clientX; });
    view.addEventListener("pointerup", (e) => {
      if (startX !== null && Math.abs(e.clientX - startX) > 40) step(e.clientX < startX ? 1 : -1);
      startX = null;
    });
    root.addEventListener("keydown", (e) => {
      if (e.key === "ArrowRight") step(1);
      else if (e.key === "ArrowLeft") step(-1);
    });
    const resize = new ResizeObserver(fit);
    resize.observe(root);
    addEventListener("resize", fit);
    fit();
    go(0);
    return { root, destroy() { clear(); resize.disconnect(); removeEventListener("resize", fit); root.remove(); } };
  }

  function open(opts) {
    if (document.querySelector(".owi-back")) return;
    const before = document.activeElement;
    const back = document.createElement("div");
    back.className = "owi-back";
    back.setAttribute("role", "dialog");
    back.setAttribute("aria-modal", "true");
    document.body.appendChild(back);
    const close = () => {
      intro.destroy();
      back.remove();
      removeEventListener("keydown", onKey, true);
      before?.focus?.();
    };
    // 뒤에 있는 화면의 단축키가 같이 움직이지 않게 여기서 멈춘다.
    const onKey = (e) => {
      if (e.key === "Escape") { e.preventDefault(); e.stopImmediatePropagation(); close(); return; }
      if (e.key === "Tab") {
        const items = [...back.querySelectorAll("button:not(:disabled)")];
        const at = items.indexOf(document.activeElement);
        e.preventDefault();
        items[(at + (e.shiftKey ? -1 : 1) + items.length) % items.length].focus();
      }
    };
    addEventListener("keydown", onKey, true);
    const intro = mount(back, { ...opts, onClose: close });
    intro.root.querySelector(".next").focus({ preventScroll: true });
  }

  const seen = (key) => { try { return localStorage.getItem(key) === "1"; } catch (e) { return true; } };
  const mark = (key) => { try { localStorage.setItem(key, "1"); } catch (e) {} };

  // 이 브라우저에서 아직 안 본 사람에게 한 번만 띄운다(저장소를 못 쓰면 띄우지 않는다).
  function once(key, opts) {
    if (seen(key)) return;
    mark(key);
    open(opts);
  }

  window.OwIntro = { mount, open, once, seen, mark };
})();
