// 시연 화면. 케이스를 열 때마다 서버가 예시 기록을 처음 상태로 다시 넣는다 (POST /demo/open/{번호}).
// 주소 끝의 #A-1-1로 케이스를 바로 연다.
(() => {
  const $ = s => document.querySelector(s), el = (tag, text, cls) => Object.assign(document.createElement(tag), { textContent: text ?? '', className: cls || '' });
  let cases = [], now = -1, busy = false;
  // 휴대폰: 케이스 목록과 안내를 위쪽 단추로 여닫는다 (넓은 화면에서는 늘 보인다)
  function sheet(v) {
    document.body.dataset.sheet = v || '';
    $('#openlist').setAttribute('aria-expanded', v === 'list'); $('#openguide').setAttribute('aria-expanded', v === 'guide');
    if (v === 'list') document.querySelector('.case[aria-current=true]')?.scrollIntoView({ block: 'center' });
  }
  $('#openlist').onclick = () => sheet(document.body.dataset.sheet === 'list' ? '' : 'list');
  $('#openguide').onclick = () => sheet(document.body.dataset.sheet === 'guide' ? '' : 'guide');

  async function ask(method, path) {
    const r = await fetch(path, { method }).catch(e => { throw window.demoFetch ? e : Error('시연이 꺼져 있어요. demo_start.bat을 다시 실행하세요.'); });
    const d = await r.json();
    if (!r.ok) throw Error(d.error);
    return d;
  }
  function fail(e) { $('#err').textContent = e.message; $('#err').hidden = false; }

  async function open(i) {
    if (busy || !cases[i]) return;
    busy = true;
    const c = cases[i];
    try {
      await ask('POST', `/demo/open/${c.no}`);
      now = i; sheet('');
      $('#barname').textContent = `${c.no} ${c.label}`;
      $('#err').hidden = true;
      $('#no').textContent = c.no; $('#stock').textContent = c.no.startsWith('L-') ? c.label : `임시 종목: ${c.stock}`; $('#stock').title = c.stock;
      $('#situation').textContent = c.situation;
      $('#tasks').replaceChildren(...c.tasks.map(t => el('li', t)));
      document.querySelectorAll('.case').forEach((b, k) => { b.setAttribute('aria-current', k === i); if (k === i) b.scrollIntoView({ block: 'nearest' }); });
      $('#prev').disabled = !i; $('#next').disabled = i === cases.length - 1;
      history.replaceState(null, '', `#${c.no}`);
      const f = el('iframe'); f.id = 'view'; f.title = '투자 점검 화면'; f.src = `/journal/check.html?case=${c.no}#${c.view}`;   // 새로 만든다: 답하던 화면이 남지 않게
      $('#view').replaceWith(f);
    } catch (e) { fail(e); } finally { busy = false; }
  }

  $('#prev').onclick = () => open(now - 1);
  $('#next').onclick = () => open(now + 1);
  $('#again').onclick = () => open(now);
  const fromHash = () => Math.max(0, cases.findIndex(c => c.no === decodeURIComponent(location.hash.slice(1))));
  addEventListener('hashchange', () => open(fromHash()));

  if (window.demoFetch) fail(Error('목업을 준비하고 있어요. 처음에는 조금 걸려요.'));   // 브라우저 안에서 돌리는 사본 (scripts/demo_public/docs)
  ask('GET', '/demo/cases').then(d => {
    for (const g of d.groups) {
      $('#list').append(el('h2', g.name));
      for (const c of g.cases) {
        const i = cases.push(c) - 1, b = el('button', '', 'case'), t = el('span');
        t.append(el('strong', c.label), el('small', c.stock));
        b.append(el('b', c.no), t);
        b.onclick = () => open(i);
        $('#list').append(b);
      }
    }
    return open(fromHash());
  }).catch(fail);
})();
