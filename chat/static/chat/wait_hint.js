// 답변을 기다리는 동안 질문에 나온 영웅의 작은 카드를 띄운다. 자료는 화면을 열 때 한 번 받아 두고,
// 답변이 오면 #typing 줄과 함께 사라진다. 자료를 아직 못 받았거나 영웅이 없으면 아무것도 하지 않는다.
(() => {
  const iconBase = document.currentScript.dataset.icons || '';
  // 서버 hero_name_regex와 같은 규칙: 두 글자 이하는 단어 첫머리나 편 표지 바로 뒤만 영웅으로 본다.
  const MARKERS = ['상대팀', '상대', '적팀', '적', '우리팀', '우리', '아군팀', '아군'];
  const WORD = /[가-힣A-Za-z0-9]/;
  let data = null;
  let names = [];

  fetch('/chat/api/wait-hints/')
    .then((res) => (res.ok ? res.json() : null))
    .then((json) => {
      if (!json) return;
      data = json;
      names = [...Object.keys(json.heroes), ...Object.keys(json.aliases)]
        .sort((a, b) => b.length - a.length)
        .map((name) => [name, json.heroes[name] ? name : json.aliases[name]]);
    })
    .catch(() => { });

  const atWordStart = (text, i) => i === 0 || !WORD.test(text[i - 1]);
  const afterMarker = (text, i) => MARKERS.some((m) => text.slice(i - m.length, i) === m && atWordStart(text, i - m.length));

  function findHeroes(text) {
    let masked = text;
    const mask = (start, length) => { masked = masked.slice(0, start) + '\0'.repeat(length) + masked.slice(start + length); };
    [...data.maps].sort((a, b) => b.length - a.length).forEach((map) => {
      for (let i = masked.indexOf(map); i >= 0; i = masked.indexOf(map)) mask(i, map.length);
    });
    const found = [];
    names.forEach(([name, hero]) => {
      for (let i = masked.indexOf(name); i >= 0; i = masked.indexOf(name, i + 1)) {
        if (name.length <= 2 && !atWordStart(masked, i) && !afterMarker(masked, i)) continue;
        found.push({ hero, start: i });
        mask(i, name.length);
      }
    });
    return found.sort((a, b) => a.start - b.start);
  }

  // 상대라고 밝힌 영웅이나 카운터 질문이면 상대하기 어려운 영웅, 그 밖에는 첫 영웅의 자리 잡기.
  function pick(text) {
    const found = findHeroes(text);
    if (!found.length) return null;
    const enemy = found.find((f) => /(상대|적)(팀|군)?(은|는|이|가)?\s*$/.test(text.slice(0, f.start)));
    const hero = (enemy || found[0]).hero;
    const info = data.heroes[hero];
    const wantsHard = enemy || /카운터/.test(text) || !info.position;
    if (wantsHard && info.hard.length) return { hero, title: `${hero}에게 까다로운 상대`, list: info.hard };
    if (info.position) return { hero, title: `${hero} 자리 잡기`, line: info.position };
    return null;
  }

  function icon(hero, className) {
    const img = document.createElement('img');
    img.className = className;
    img.src = `${iconBase}${encodeURIComponent(hero)}.png`;
    img.alt = hero;
    return img;
  }

  function attach(row, text) {
    const hint = data && text ? pick(text) : null;
    if (!hint) return;
    const card = document.createElement('div');
    card.className = 'wait-hint';
    card.appendChild(icon(hint.hero, 'wait-hint-face'));
    const body = document.createElement('div');
    const title = document.createElement('div');
    title.className = 'wait-hint-title';
    title.textContent = hint.title;
    body.appendChild(title);
    const content = document.createElement('div');
    content.className = 'wait-hint-content';
    if (hint.list) {
      hint.list.forEach((name) => {
        const item = document.createElement('span');
        item.append(icon(name, 'wait-hint-mini'), name);
        content.appendChild(item);
      });
    } else {
      content.textContent = hint.line;
    }
    body.appendChild(content);
    card.appendChild(body);
    row.querySelector('.bubble-wrap')?.appendChild(card);
  }

  window.OwWaitHint = { attach };
})();
