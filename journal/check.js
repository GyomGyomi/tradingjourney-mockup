'use strict';
// 투자 점검 화면 (docs/prd-accounts-interview.md). 질문 순서와 저장할 것은 서버(journal/interview.py)가 정한다. 여기서는 그리기와 보내기만 한다.
// 주소 #today · #queue · #memory/{id} · #accounts · #settings. 대화 중에는 #talk/{점검 id}라서 새로 고쳐도 이어진다.
(() => {
  const $ = (s, el = document) => el.querySelector(s), $$ = (s, el = document) => [...el.querySelectorAll(s)];
  const esc = v => String(v ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const NAV = [['today', '오늘의 점검', '오늘'], ['queue', '전체 점검', '전체'], ['memory', '투자 기억', '기억'], ['accounts', '계좌 · 이체', '계좌'], ['settings', '설정', '설정']];
  const PAGE = 60;
  const S = { today: null, key: null, talk: null, skip: new Set(), hash: null, stale: null, draft: '', err: '', busy: false,
    tab: '전체', find: '', show: PAGE, hist: null, mem: null, memList: null, memQ: '', acct: null, tr: null, past: null, offer: null };

  async function api(method, path, body) {
    const opt = { method, headers: {} };
    if (method !== 'GET') { opt.headers['Content-Type'] = 'application/json'; opt.body = JSON.stringify(body ?? {}); }
    let res, data;
    try { res = await fetch('/api/journal' + path, opt); data = await res.json(); } catch { throw Object.assign(new Error('서버에 연결하지 못했어요. 서버를 켜고 다시 누르세요'), { data: {} }); }
    if (!res.ok) throw Object.assign(new Error(data.error || '처리하지 못했어요'), { data });
    return data;
  }

  // ---------- 글 ----------
  const money = (v, cur = 'KRW') => v == null ? '없음' : cur === 'KRW' ? Math.round(v).toLocaleString('ko-KR') + '원' : cur === 'USD' ? (v < 0 ? '-$' : '$') + Math.abs(v).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 }) : v.toLocaleString() + ' ' + cur;
  const qty = v => v == null ? '모름' : v.toLocaleString('ko-KR', { maximumFractionDigits: 4 }) + '주';
  const pct = v => v == null ? '' : `${v > 0 ? '+' : ''}${v.toFixed(1)}%`;
  const tone = v => v > 0 ? 'up' : v < 0 ? 'down' : '';
  const day = d => d ? `${+d.slice(5, 7)}/${+d.slice(8, 10)}` : '';
  const full = d => d ? d.slice(0, 10).replaceAll('-', '.') : '없음';
  const todayStr = () => { const d = new Date(); return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`; };
  const COLORS = ['#183d80', '#0d6b62', '#7a3d8f', '#9a4b1c', '#35618f', '#7c2f45', '#4a5a1e'];
  const logo = (name, small) => { const n = String(name || '메모'), c = COLORS[[...n].reduce((a, x) => a + x.charCodeAt(0), 0) % COLORS.length]; return `<span class="logo${small ? ' s' : ''}" style="background:${c}" aria-hidden="true">${esc(n.replace(/\s/g, '').slice(0, 2))}</span>`; };
  const pill = (t, c = '') => `<span class="pill ${c}">${esc(t)}</span>`;
  const KCOLOR = { risk: 'red', reason: 'orange', event: 'orange', plan: 'blue', retro: 'green', review: 'blue', watch: '', free: '' };
  const RCOLOR = { '저장': 'green', '변화 없음': '', '부분 확인': 'orange', '위험 남음': 'red', '유보': 'orange' };
  const none = t => `<p class="none">${esc(t)}</p>`;
  const holding = f => !f ? '' : f.qty > 0 ? `보유 ${qty(f.qty)}` : f.stage === '보유' ? '보유 0주' : `관심 · ${f.stage}`;

  let toastT;
  function toast(text, undo) {
    const t = $('#toast'); t.innerHTML = `<span>${esc(text)}</span>${undo ? '<button type="button">되돌리기</button>' : ''}`; t.classList.add('on');
    if (undo) $('button', t).onclick = async () => { t.classList.remove('on'); try { await undo(); } catch (e) { toast(e.message); } };
    clearTimeout(toastT); toastT = setTimeout(() => t.classList.remove('on'), undo ? 8000 : 4000);
  }

  // ---------- 틀 ----------
  const route = () => { const [v, id] = location.hash.slice(1).split('/'); return { v: v === 'talk' || v === 'past' || NAV.some(n => n[0] === v) ? v : 'today', id: +id || null }; };
  const cardOf = k => S.today?.cards.find(c => c.key === k);
  const deckCards = () => (S.today?.deck || []).map(cardOf).filter(Boolean);
  const current = () => { const d = deckCards(); return d.find(c => c.key === S.key) || d[0] || null; };
  const risks = () => (S.today?.cards || []).filter(c => c.kind === 'risk' && !c.snoozed_until);

  function nav() {
    $('#preset').textContent = S.today && route().v !== 'accounts' ? `프리셋: ${S.today.preset}` : '';   // 계좌 화면에는 고르는 칸이 있다
    const v = route().v, t = S.today, n = { today: t?.deck.length, queue: t ? t.cards.length : 0, accounts: t ? t.transfers.candidates + t.transfers.waiting : 0 };
    $('#nav').innerHTML = NAV.map(([k, name, short]) => `<a href="#${k}" aria-label="${name}" ${(v === 'talk' || v === 'past' ? 'today' : v) === k ? 'aria-current="page"' : ''}><span class="wide">${name}</span><span class="short">${short}</span>${n[k] ? `<b class="num ${k === 'accounts' ? 'red' : ''}">${n[k]}</b>` : ''}</a>`).join('');
  }
  const top = (title, right = '') => { const d = new Date(); return `<header class="top"><div><small>${d.getMonth() + 1}월 ${d.getDate()}일 ${'일월화수목금토'[d.getDay()]}요일</small><h1>${esc(title)}</h1></div><div class="row">${right}</div></header>`; };
  const freeBtn = () => `<button class="btn light" data-a="free">${S.today?.free_session ? '쓰던 자유 기록 이어 쓰기' : '+ 자유 기록'}</button>`;

  async function refresh() { S.today = await api('GET', '/interview/today'); }
  const narrow = () => matchMedia('(max-width:900px)').matches;
  async function go() {
    const r = route(), moved = S.at !== location.hash; S.at = location.hash;
    try {
      if (!S.today || r.v !== 'talk') await refresh();
      if (r.v === 'talk') { if (S.talk?.id !== r.id) setTalk(await api('GET', `/interview/sessions/${r.id}`)); }
      if (r.v === 'past' && !S.past) await loadPast();
      if (r.v === 'memory') await loadMemory(r.id);
      if (r.v === 'accounts') await loadAccounts();
      if (r.v === 'queue' && S.tab === '끝냄' && !S.hist) await loadHistory();
    } catch (e) { $('#main').innerHTML = top('투자 점검') + `<section class="panel pad"><p class="err">${esc(e.message)}</p><div><button class="btn" data-a="retry">다시 불러오기</button></div></section>`; nav(); return; }
    draw();
    if (moved && r.v !== 'talk') { scrollTo(0, 0); if (narrow() && r.v === 'memory' && r.id) $('.split>.panel:last-child').scrollIntoView(); }   // 휴대폰은 페이지가 통째로 스크롤된다
  }
  function draw() {
    const v = route().v; nav();
    $('#main').innerHTML = ({ today: deckHTML, talk: talkHTML, past: pastHTML, queue: queueHTML, memory: memoryHTML, accounts: accountsHTML, settings: settingsHTML })[v]();
    if (v === 'today') bindSwipe();
    if (v === 'talk' || v === 'past') { const b = $('.chatbody'); if (b) b.scrollTop = b.scrollHeight; const t = $('#say'); if (t && v === 'talk' && S.talk.question && !S.talk.question.options.length) t.focus({ preventScroll: true }); if (narrow()) showLast(); }
  }
  function showLast() {   // 휴대폰: 마지막 질문과 답 칸을 같이 보인다. 다 안 들어가면 질문을 먼저 보인다
    const foot = $('.chatfoot'), q = [...document.querySelectorAll('.chatbody .msg:not(.me)')].pop();
    if (!foot) { scrollTo(0, 0); return; }
    foot.scrollIntoView({ block: 'end' });
    if (q && q.getBoundingClientRect().top < 8) q.scrollIntoView({ block: 'start' });
  }

  // ---------- 오늘의 카드 ----------
  function factsHTML(f) {
    if (!f) return '';
    const plus = v => v > 0 ? '+' : '', won = (v, sign = '') => f.currency !== 'KRW' && v != null && f.krw_rate ? `<small>약 ${sign}${money(v * f.krw_rate)}</small>` : '';   // 외화는 원화로도 보인다
    return `<div class="metric num"><div><small>${f.price_on ? `${day(f.price_on)} 종가` : '종가'}</small><b>${money(f.price, f.currency)}</b> <span class="${tone(f.change_pct)}">${pct(f.change_pct)}</span></div>
      <div><small>평균단가</small><b>${f.qty > 0 ? money(f.avg, f.currency) : '없음'}</b></div>
      <div title="종가 × 보유 수량. 모든 계좌를 더한 값"><small>평가금액</small><b>${money(f.value, f.currency)}</b>${won(f.value)}</div>
      <div title="(종가 − 평균단가) × 보유 수량. 이미 판 주식의 손익은 넣지 않음"><small>평가손익</small><b class="${tone(f.pnl)}">${plus(f.pnl)}${money(f.pnl, f.currency)}</b> <span class="${tone(f.pnl)}">${f.pnl != null ? pct(f.pnl_pct) : ''}</span>${won(f.pnl, plus(f.pnl))}</div></div>`;
  }
  function contextHTML(f) {
    const rows = [['판단을 가를 사실', f.condition], ['계획', f.plan], ['다음 확인', f.next_action], ['다시 볼 날', f.review_on && full(f.review_on)]];
    return `<section class="panel pad" style="flex:0 1 auto"><div class="head"><h2>투자 맥락</h2><a class="link" href="#memory/${f.entry_id}">투자 기억 보기 →</a></div>
      <div class="scroll">${rows.map(([k, v]) => `<div class="block"><div class="label">${k}</div><p>${esc(v || '적은 것이 없어요.')}</p></div>`).join('')}</div></section>`;
  }
  const row = (c, a = 'open') => `<button class="item" data-a="${a}" data-k="${esc(c.key)}">${logo(c.fact.name, 1)}<span class="t"><strong>${esc(c.fact.name)}</strong><small>${esc(c.label)} · ${esc(c.trigger)}</small></span><span aria-hidden="true">›</span></button>`;
  function rightHTML(f) {
    const rs = risks().filter(c => route().v !== 'talk' || c.key !== S.talk?.key), next = deckCards().filter(c => c.key !== current()?.key || route().v === 'talk').filter(c => c.key !== S.talk?.key).slice(0, 3);
    return `<aside class="right">${rs.length ? `<section class="panel riskbox"><div class="head"><h2>먼저 볼 위험</h2>${rs.length > 2 ? '<button class="link" data-a="risks">모두 보기 →</button>' : ''}</div>${rs.slice(0, 2).map(c => row(c)).join('')}</section>` : ''}
      ${f ? contextHTML(f) : ''}
      <section class="panel pad" style="flex:none"><div class="head" style="margin-bottom:4px"><h2>다음 카드</h2><a class="link" href="#queue">전체 보기 →</a></div>${next.length ? next.map(c => row(c, route().v === 'talk' ? 'open' : 'pick')).join('') : none('다음 카드가 없어요.')}</section></aside>`;
  }
  function statsHTML() {
    const t = S.today, n = t.transfers.candidates + t.transfers.waiting;
    return `<div class="stats num"><button class="stat ${t.counts.risk ? 'red' : ''}" data-a="risks"><span>위험 확인${t.counts.pending_sell ? ` · 매도 전 ${t.counts.pending_sell}` : ''}</span><strong>${t.counts.risk}</strong></button>
      <button class="stat" data-a="tab" data-v="끝냄"><span>오늘 끝낸 점검</span><strong>${t.answered_today}</strong></button>
      <button class="stat" data-a="tab" data-v="미룸"><span>미룬 카드</span><strong>${t.counts.snoozed}</strong></button>
      <a class="stat ${n ? 'red' : ''}" href="#accounts"><span>확인할 이체</span><strong>${n}</strong></a></div>`;
  }
  // 처음 안내: 관심만 있거나, 매매는 있는데 이유가 하나도 없을 때 한 줄. 아무 기록도 없으면 묻지 않는다
  function startHTML() {
    const w = S.today.start; if (!w) return '';
    return `<div class="notice" style="flex:none;margin-bottom:12px"><b>${w === 'watch' ? '이미 산 종목도 있으세요?' : '매매 기록에 이유가 아직 없어요.'}</b><br>${w === 'watch' ? '거래내역 파일을 넣으면 종목과 매매가 채워져요.' : '괜찮으시면 조금씩 적어 볼까요? 언제든 멈출 수 있어요.'}<div class="row" style="margin-top:8px">${w === 'watch' ? '<a class="btn small" href="/journal/sources.html">거래내역 파일 넣기</a><button class="btn small" data-a="startno" data-v="1">아직 없어요</button>' : '<button class="btn small" data-a="past">보유 종목부터</button><button class="btn small" data-a="past" data-v="recent">최근 매매부터</button><button class="btn small" data-a="startno">나중에</button>'}</div></div>`;
  }
  function deckHTML() {
    const d = deckCards(), c = current(), done = S.today.finished_today, total = done + d.length;
    let body;
    if (!c) {
      const more = S.today.counts.all > 0;
      body = `<div class="empty"><i aria-hidden="true">✓</i><h2>${done ? '오늘의 카드를 마쳤어요' : '오늘 볼 카드가 없어요'}</h2><p>${more ? '다른 카드는 전체 점검에 있어요.' : S.today.counts.risk ? '위험 카드를 확인하세요.' : '새 매매나 새 사실이 생기면 카드가 나와요.'}</p><div class="row" style="justify-content:center">${more ? '<a class="btn primary" href="#queue">전체 점검 보기</a>' : ''}<a class="btn" href="#memory">투자 기억 보기</a></div></div>`;
    } else {
      const f = c.fact;
      body = `<div class="head"><h2>오늘의 카드</h2><span class="sub num">${done} / ${total} 끝냄</span></div><div class="progress"><span style="width:${total ? done / total * 100 : 0}%"></span></div>
        <div class="stack ${d.length < 2 ? 'one' : ''}"><article class="card" id="card" tabindex="0" aria-label="${esc(f.name)} ${esc(c.label)}. 오른쪽 화살표는 점검, 왼쪽 화살표는 나중에"><div class="stamp l">나중에</div><div class="stamp r">점검하기</div>
          <div class="who">${logo(f.name)}<div><h3 class="name" title="${esc(f.name)}">${esc(f.name)}</h3><span class="sub">${esc(f.code)} · ${esc(f.market)}</span></div>${pill(c.label, KCOLOR[c.kind])}</div>
          <div class="row" style="margin-top:11px">${pill(holding(f))}${c.priority === 1 ? pill(c.level, 'orange') : ''}${c.session_id ? pill('답하던 카드', 'green') : ''}</div>
          ${factsHTML(f)}
          <div class="box"><div class="label">지난번 투자 가설${f.thesis_on ? ` · ${full(f.thesis_on)}` : ''}</div><strong>${esc(f.thesis || '적은 가설이 없어요.')}</strong></div>
          <div class="why"><div class="label">지금 확인하는 이유</div><strong>${esc(c.trigger)}</strong>${c.detail ? `<p>${esc(c.detail)}</p>` : ''}<footer>${esc(c.source)}</footer></div></article></div>
        <div class="actions"><button class="swipe" data-a="later" data-k="${esc(c.key)}">← 나중에</button><button class="swipe r" data-a="open" data-k="${esc(c.key)}">${c.session_id ? '이어서 답하기' : '점검하기'} →</button></div>
        <p class="hint">카드를 밀거나 <kbd>←</kbd> <kbd>→</kbd> 키를 누르세요.</p>`;
    }
    return top('오늘의 점검', freeBtn()) + statsHTML() + `<div class="work"><section class="panel pad">${startHTML()}${body}</section>${rightHTML(c?.fact)}</div>`;
  }
  function bindSwipe() {
    const el = $('#card'); if (!el) return;
    let x0 = null, y0 = 0, dx = 0;
    el.onpointerdown = e => { if (e.button) return; x0 = e.clientX; y0 = e.clientY; dx = 0; };
    el.onpointermove = e => {
      if (x0 == null) return;
      const x = e.clientX - x0;
      if (!el.classList.contains('drag')) { if (Math.abs(x) < 8 || Math.abs(x) < Math.abs(e.clientY - y0)) return; el.classList.add('drag'); el.setPointerCapture(e.pointerId); }
      dx = x; el.style.transform = `translateX(${dx}px) rotate(${dx / 30}deg)`;
      $('.stamp.l', el).style.opacity = Math.min(1, Math.max(0, -dx / 110)); $('.stamp.r', el).style.opacity = Math.min(1, Math.max(0, dx / 110));
    };
    el.onpointerup = el.onpointercancel = e => {
      if (x0 == null) return; x0 = null; el.classList.remove('drag'); el.style.transform = ''; $$('.stamp', el).forEach(s => { s.style.opacity = 0; });
      const k = current()?.key; if (e.type === 'pointercancel' || !k) return;
      if (dx > 110) open({ key: k }); else if (dx < -110) later(k);
    };
  }

  // ---------- 미루기 ----------
  function dialog(html, big) { const d = $('#dlg'); d.className = big ? 'big' : ''; d.innerHTML = `<div class="dlg">${html}</div>`; if (!d.open) d.showModal(); return d; }
  const close = () => $('#dlg').close();
  function later(key) {
    const c = cardOf(key);
    dialog(`<h2>언제 다시 볼까요?</h2><p class="sub">${esc(c?.fact.name || S.talk?.title || '')} 카드를 미뤄요. 쓰던 답은 남아요.</p><div class="row">${[1, 3, 7].map(n => `<button class="btn wide" data-a="snooze" data-k="${esc(key)}" data-d="${n}">${n === 1 ? '내일' : n + '일 뒤'}</button>`).join('')}</div><button class="link" data-a="close">닫기</button>`);
  }
  async function snooze(key, days) {
    const r = await api('POST', '/interview/snooze', { key, days }); close(); S.key = null;
    if (route().v === 'talk') location.hash = 'today'; else { await refresh(); draw(); }
    toast(`${day(r.until)}에 다시 보여요.`, async () => { await api('POST', '/interview/snooze', { key, days: 0 }); S.key = key; await refresh(); draw(); });
  }

  // ---------- 대화 ----------
  function setTalk(s) { S.talk = s; S.skip = new Set(); S.hash = null; S.stale = null; S.err = ''; S.draft = ''; S.result = null; S.offer = null; }
  async function open(body) {
    if (S.busy) return; S.busy = true;
    try { setTalk(await api('POST', '/interview/sessions', body)); location.hash = `talk/${S.talk.id}`; }
    catch (e) { toast(e.message); await refresh(); draw(); } finally { S.busy = false; }
  }
  async function step(path, body) {
    if (S.busy) return; S.busy = true;
    try { setTalk(await api('POST', `/interview/sessions/${S.talk.id}/${path}`, body)); }
    catch (e) { if (e.data.session) setTalk(e.data.session); S.err = e.message; } finally { S.busy = false; draw(); }
  }
  const answer = value => step('answer', { code: S.talk.question.code, value, text: value === 'skip' || value === 'unknown' ? null : S.draft.trim() || null });
  async function commit() {
    if (S.busy) return; S.busy = true; S.err = '';
    try {
      const r = await api('POST', `/interview/sessions/${S.talk.id}/commit`, { exclude: [...S.skip], hash: S.hash || undefined });
      if (r.saved) { setTalk(r); S.offer = r.past || null; await refresh(); } else S.err = `저장하지 못했어요. 바뀐 기록은 없어요. 이유: ${r.error}`;
    } catch (e) { S.err = e.message; if (e.data.stale) { S.hash = e.data.hash; S.stale = e.data.fact; } } finally { S.busy = false; draw(); }
  }
  function talkHTML() {
    const s = S.talk, f = s.context.fact;
    const head = `<div class="chathead"><button class="btn small" data-a="home" aria-label="카드로 돌아가기">←</button>${logo(s.title, 1)}<div class="sp"><strong>${esc(s.title)}</strong><div class="sub">${esc(s.label)}</div></div>${['진행', '확인'].includes(s.status) && s.kind !== 'free' ? `<button class="btn small" data-a="later" data-k="${esc(s.key)}">나중에</button>` : ''}</div>`;
    let body;
    if (s.status === '완료' && inTalk()) return top('투자 점검', freeBtn()) + `<div class="work"><section class="panel" style="overflow:hidden">${runHTML()}</section>${rightHTML(null)}</div>`;
    if (s.status === '완료') body = S.offer ? offerHTML(S.offer) : doneHTML(s);
    else if (s.status === '취소') body = `<div class="empty"><h2>취소한 점검이에요</h2><p>저장한 기록은 없어요.</p><button class="btn" data-a="home">카드로 돌아가기</button></div>`;
    else if (!s.question) body = summaryHTML(s);
    else body = questionHTML(s, f);
    return top(s.kind === 'free' ? '자유 기록' : '투자 점검', freeBtn0(s)) + `<div class="work"><section class="panel" style="overflow:hidden">${head}${f?.qty > 0 && f.value !== undefined && ['진행', '확인'].includes(s.status) ? `<div class="talkfacts">${factsHTML(f)}</div>` : ''}${body}</section>${rightHTML(f)}</div>`;
  }
  const freeBtn0 = s => s.kind === 'free' ? '' : freeBtn();
  const tj = t => `<div class="msg"><i aria-hidden="true">TJ</i><div class="bubble">${esc(t)}</div></div>`, me = t => `<div class="msg me"><div class="bubble">${esc(t)}</div></div>`;
  const saidHTML = s => s.turns.map(t => tj(t.question) + me(t.label + (t.text && t.text !== t.label ? '\n' + t.text : ''))).join('');
  function questionHTML(s, f) {
    const q = s.question, x = s.context, n = q.options.length;
    const said = saidHTML(s);
    return `<div class="chatbody scroll">${f ? `<div class="notice"><b>${esc(x.trigger)}</b>${x.detail ? ` · ${esc(x.detail)}` : ''}<br>지난번 가설: ${esc(f.thesis || '적은 가설이 없어요.')}</div>` : ''}${said}<div class="msg"><i aria-hidden="true">TJ</i><div class="bubble">${esc(q.text)}</div></div></div>
      <div class="chatfoot"><p class="err" role="alert">${esc(S.err)}</p>${n ? `<div class="choices ${n === 3 || n > 4 ? 'c3' : ''}">${q.options.map(o => `<button class="choice" data-a="say" data-v="${esc(o.value)}">${esc(o.label)}</button>`).join('')}</div>` : ''}
      <div class="composer"><textarea id="say" rows="1" ${q.num ? 'inputmode="decimal"' : ''} aria-label="직접 적기" placeholder="${esc(n && !q.free ? '덧붙일 말이 있으면 먼저 적고 보기를 고르세요' : q.placeholder)}">${esc(S.draft)}</textarea>${q.free ? '<button class="send" data-a="send" aria-label="답 보내기">↑</button>' : ''}</div>
      <div class="tools">${s.turns.length ? '<button class="link" data-a="back">이전 답 고치기</button>' : ''}<button class="link" data-a="say" data-v="skip">건너뛰기</button><button class="link" data-a="say" data-v="unknown">잘 모르겠어요</button><span class="sp"></span>${s.turns.length ? '<button class="link" data-a="finish">지금 정리하기</button>' : ''}</div></div>`;
  }
  function summaryHTML(s) {
    const risk = s.kind === 'risk', all = s.proposals.length && S.skip.size === s.proposals.length;
    return `<div class="summary scroll"><div><h2 style="font-size:19px">이렇게 기억할게요</h2><p class="sub">${s.proposals.length ? '저장할 것만 남기세요.' : '새 기록은 만들지 않아요.'}</p></div>
      ${s.proposals.map(p => `<label class="prop ${S.skip.has(p.key) ? 'off' : ''}"><input type="checkbox" data-p="${esc(p.key)}" ${S.skip.has(p.key) ? '' : 'checked'}><div><strong>${esc(p.title)}</strong><p>${esc(p.text)}</p>${p.warn ? `<em>${esc(p.warn)}</em>` : ''}</div></label>`).join('')}
      ${s.note ? `<div class="notice ${risk ? 'risk' : ''}">${esc(s.note)}</div>` : ''}
      ${S.stale ? `<div class="notice warn"><b>지금 값</b><br>가설: ${esc(S.stale.thesis || '없음')}<br>계획: ${esc(S.stale.plan || '없음')}<br>${esc(holding(S.stale))}</div>` : ''}
      <p class="err" role="alert">${esc(S.err)}</p>
      <div class="row"><button class="btn" data-a="back">← 답 고치기</button><button class="btn primary sp" data-a="commit" ${S.busy ? 'disabled' : ''}>${S.stale ? '지금 값을 봤어요. 저장하기' : !s.proposals.length || all ? '답만 남기기' : '확인하고 저장'}</button></div></div>`;
  }
  function doneHTML(s) {
    const next = current(), saved = s.proposals.filter(p => p.status === '저장');
    const head = { '저장': '저장했어요', '변화 없음': '점검한 날을 남겼어요', '부분 확인': '답을 남겼어요', '위험 남음': '답을 남겼어요. 위험은 남아 있어요', '유보': '유보를 저장했어요' }[s.resolution] || '저장했어요';
    return `<div class="summary scroll"><div class="empty"><i aria-hidden="true" ${s.resolution === '위험 남음' ? 'style="color:var(--red);background:var(--red-soft)">!' : '>✓'}</i><h2>${head}</h2><p>${saved.length ? saved.map(p => esc(p.title)).join(' · ') : '판단과 계획은 바꾸지 않았어요.'}</p>
      <div class="row" style="justify-content:center">${next ? `<button class="btn primary" data-a="open" data-k="${esc(next.key)}">다음 카드: ${esc(next.fact.name)} →</button>` : '<a class="btn primary" href="#today">오늘의 점검으로</a>'}${s.entry_id ? `<a class="btn" href="#memory/${s.entry_id}">기록 보기</a>` : ''}</div></div></div>`;
  }

  // ---------- 지난 기록 질문 (journal/pastask.py) ----------
  // 언제 여쭤볼지는 서버가 정한다. 남은 건수는 보이지 않는다 (재촉하지 않는다). 매매 이유(type trade)의 저장 · 되돌리기는 매매 이유 적기와 같은 길이고, 나머지 질문은 서버가 준 글과 보기를 그대로 그린다.
  const DID = g => ({ '첫 매수': g.first_of_entry ? '처음 사셨어요' : '다시 사셨어요', '추가 매수': '더 사셨어요', '부분 매도': '일부 파셨어요', '전량 매도': '모두 파셨어요' }[g.kind]);
  const longDay = d => `${+d.slice(0, 4)}년 ${+d.slice(5, 7)}월 ${+d.slice(8, 10)}일`;
  // 점검을 저장하면 저장했다는 화면으로 가지 않고 같은 대화에서 이어서 여쭤본다 (2026-12-31 사용자 결정). 저장했다는 화면은 대화가 다 끝난 뒤에 보인다.
  const OFFER = '점검을 마쳤어요. 괜찮으시면 비어 있는 기록도 여쭤봐도 될까요?';
  const inTalk = () => S.past?.talk && S.past.talk === S.talk?.id && !S.past.stop && S.past.items[S.past.i];
  const offerHTML = g => `<div class="chatbody scroll">${saidHTML(S.talk)}${tj(`${OFFER}\n${g.name} · ${g.type === 'trade' ? `${longDay(g.date)}에 ${DID(g)}.` : g.lead}`)}</div>
      <div class="chatfoot"><div class="trio"><button class="btn light" data-a="past" data-n="1">하나만 답할게요</button><button class="btn light" data-a="past">여러 건 답할게요</button><button class="btn" data-a="pastno">오늘은 괜찮아요</button></div><div class="tools"><button class="link" data-a="pastoff">앞으로 물어보지 않기</button></div></div>`;
  async function loadPast(entry, one) {
    const p = S.past, order = (S.pastOrder ? '&order=recent' : '') + (S.pastGroup ? `&group=${encodeURIComponent(S.pastGroup)}` : ''), r = await api('GET', `/interview/past?entry=${entry || ''}${order}`);
    S.past = { items: r.items, groups: r.groups, part: [], i: 0, entry, one, n: p?.n || 0, undo: p?.undo || [], log: p?.log || [], talk: p?.talk || null, same: false, high: null }; S.draft = ''; S.err = '';
  }
  async function startPast(one) {
    $('#toast').classList.remove('on');   // 앞 대화의 '되돌리기'가 새 대화의 답을 되돌리지 않게
    const g = S.offer, talk = g && route().v === 'talk' ? S.talk.id : null;
    S.past = null; await loadPast(g?.entry_id, one); S.offer = null; S.past.talk = talk;
    if (talk) { S.past.log.push([OFFER, one ? '하나만 답할게요' : '여러 건 답할게요']); draw(); } else if (location.hash === '#past') draw(); else location.hash = 'past';
  }
  const stepOf = g => g.steps ? { ...g, choices: [], save: null, ...g.steps[S.past.part.length] } : g;   // 이어서 묻는 질문은 지금 차례의 것을 보인다
  const askPast = g => g.type !== 'trade' ? (S.past.part.length ? stepOf(g).ask : `${g.name}\n${stepOf(g).ask}`) : `${g.name} · ${longDay(g.date)}에 ${DID(g)}.\n그때 이유가 기억나세요?`;
  const pastBody = () => { const p = S.past; return `<div class="chatbody scroll">${p.talk ? saidHTML(S.talk) : ''}${p.log.slice(-30).map(([q, a]) => tj(q) + me(a)).join('')}${tj(askPast(p.items[p.i]))}</div>`; };
  const pastHead = (g, sub) => `<div class="chathead">${logo(g.name, 1)}<div class="sp"><strong>${esc(g.name)}</strong><div class="sub">${esc(sub)}</div></div>${S.past.n ? pill(`${S.past.n}건 적음`, 'green') : ''}<button class="btn small" data-a="paststop">여기까지 할게요</button></div>`;
  const pastTools = g => `<div class="tools">${g.yet ? `<button class="link" data-a="pastsay" data-v="yet">${esc(g.yet)}</button>` : '<button class="link" data-a="pastsay" data-v="unknown">기억나지 않아요</button>'}<button class="link" data-a="pastsay" data-v="later">다음에 할게요</button>${g.file ? '<a class="link" href="/journal/sources.html">거래내역 파일 넣기 →</a>' : ''}<span class="sp"></span>${S.past.undo.length || S.past.part.length ? '<button class="link" data-a="pastundo">이전 답 고치기</button>' : ''}</div></div>`;
  function askHTML(g0) {
    const g = stepOf(g0);
    return pastHead(g, `지난 기록 · ${g.sub}${g.steps ? ` · ${S.past.part.length + 1} / ${g.steps.length}` : ''}`) + `<div class="talkfacts"><div class="metric num" style="grid-template-columns:repeat(auto-fit,minmax(130px,1fr))">${g.facts.map(([k, v]) => `<div><small>${esc(k)}</small><b>${esc(v)}</b></div>`).join('')}</div></div>${pastBody()}
      <div class="chatfoot"><p class="err" role="alert">${esc(S.err)}</p>
      ${g.choices.length ? `<div class="choices ${[3, 5, 6].includes(g.choices.length) ? 'c3' : ''}">${g.choices.map(c => `<button class="choice" data-a="pastsay" data-v="${esc(c.value)}">${esc(c.label)}</button>`).join('')}</div>` : ''}
      ${g.hint || g.save ? `<div class="composer"><textarea id="say" rows="1" maxlength="500" ${g.num ? 'inputmode="decimal"' : ''} aria-label="${g.num ? '가격' : '직접 적기'}" placeholder="${esc(g.hint)}">${esc(S.draft)}</textarea>${g.save ? `<button class="btn primary" data-a="pastsay" data-v="save" style="white-space:nowrap">${esc(g.save)}</button>` : ''}</div>` : ''}
      ${pastTools(g)}`;
  }
  function runHTML() {
    const p = S.past, g = p.items[p.i], buy = g.side === '매수';
    if (g.type !== 'trade') return askHTML(g);
    return pastHead(g, `지난 매매 · ${g.kind}${g.account ? ` · ${g.account}` : ''}`) + `<div class="talkfacts"><div class="metric num"><div><small>매매일</small><b>${full(g.date)}</b></div><div><small>수량</small><b>${qty(g.qty)}</b></div><div><small>${buy ? '산' : '판'} 가격</small><b>${money(g.price, g.currency)}</b></div><div><small>${buy ? '산 금액' : '판 금액'}</small><b>${money(g.amount, g.currency)}</b></div></div></div>
      ${pastBody()}
      <div class="chatfoot"><p class="err" role="alert">${esc(S.err)}</p>
      <div class="choices c3">${g.reasons.map((r, i) => `<button class="choice" data-a="pastsay" data-v="${esc(r)}"><kbd>${i + 1}</kbd>${esc(r === '기타' ? '다른 이유' : r)}</button>`).join('')}</div>
      ${g.same.length ? `<label class="row sub" style="margin-bottom:9px"><input type="checkbox" id="pastsame" ${p.same ? 'checked' : ''}> 이어서 ${buy ? '산' : '판'} ${g.same.length}건에도 같은 답 적기</label>` : ''}
      <div class="composer"><textarea id="say" rows="1" maxlength="200" aria-label="덧붙일 말" placeholder="덧붙일 말이 있으면 먼저 적고 이유를 고르세요">${esc(S.draft)}</textarea></div>
      ${pastTools(g)}`;
  }
  function pastHTML() {
    const p = S.past, g = p.items[p.i];
    const seg = `<div class="seg" role="group" aria-label="여쭤볼 기록" style="width:min(380px,calc(100vw - 40px))"><button data-a="pastgroup" data-v="" aria-pressed="${!S.pastGroup}">전부</button>${Object.entries(p.groups).map(([k, on]) => `<button data-a="pastgroup" data-v="${k}" aria-pressed="${S.pastGroup === k}" class="${on ? '' : 'zero'}" title="${{ '보유': '보유 종목의 이유 · 조건 · 손절선 · 목표가', '관심': '관심 종목의 이유', '매매': '지난 매매의 이유', '복기': '모두 판 매매의 복기' }[k]}">${k}</button>`).join('')}</div>`;
    if (g && !p.stop) return top('지난 기록', seg) + `<div class="work"><section class="panel" style="overflow:hidden">${runHTML()}</section>${rightHTML(null)}</div>`;
    return top('지난 기록', seg) + `<div class="work"><section class="panel"><div class="empty"><i aria-hidden="true">✓</i><h2>${p.n ? `${p.n}건을 적었어요. 고마워요` : g ? '여기까지 할게요' : '여쭤볼 기록이 없어요'}</h2><p>${g ? '더 적고 싶을 때 전체 점검에서 열 수 있어요.' : S.pastGroup ? '다른 묶음을 골라 보세요.' : '비어 있는 기록이 없어요.'}</p><div class="row" style="justify-content:center">${g ? '<button class="btn" data-a="pastmore">이어서 더 적기</button>' : ''}<button class="btn primary" data-a="home">오늘의 점검으로</button></div>${p.undo.length ? '<p style="margin:14px 0 0"><button class="link" data-a="pastundo">방금 적은 답 고치기</button></p>' : ''}</div></section>${rightHTML(null)}</div>`;
  }
  const pastEnd = () => { const p = S.past; if (p.talk && !inTalk() && p.n) toast(`지난 기록 ${p.n}건을 적었어요. 고마워요.`, pastUndo); };   // 대화 안에서 끝나면 저장했다는 화면으로 가고, 되돌리기는 토스트에 둔다
  async function pastSay(v) {
    const p = S.past, g = p?.items[p.i]; if (S.busy || !g || p.stop) return;
    const text = S.draft.trim();
    if (v === '기타' && text.length < 2) { S.err = '이유를 한 줄로 적고 다시 누르세요.'; draw(); $('#say').focus(); return; }
    if (g.type !== 'trade') return g.steps && v !== 'later' && v !== 'yet' && v !== 'unknown' ? stepSay(p, g, v, text) : askSay(p, g, v, text);
    S.busy = true; S.err = '';
    try {
      const keys = [g.key, ...(p.same ? g.same : [])], later = v === 'later';
      const r = await api('POST', '/trade-reasons', { keys, state: later ? '나중에' : v === 'unknown' ? '기억 안 남' : '적음', ...(later || v === 'unknown' ? {} : { reason: v }), ...(later || !text ? {} : { text }) });
      p.undo.push({ token: r.token, n: later ? 0 : keys.length, g }); p.log.push([askPast(g), (later ? '다음에 할게요' : v === 'unknown' ? '기억나지 않아요' : v === '기타' ? '다른 이유' : v) + (!later && text ? '\n' + text : '') + (keys.length > 1 ? `\n(${keys.length}건에 같은 답)` : '')]); if (!later) p.n += keys.length;
      p.items = p.items.filter((x, i) => i <= p.i || !keys.includes(x.key)); await pastNext();
    } catch (e) { S.err = e.message; } finally { S.busy = false; draw(); pastEnd(); }
  }
  async function pastNext() {
    const p = S.past; p.i += 1; p.part = []; p.same = false; p.high = null; S.draft = '';
    if (p.one) p.stop = true;
    if (!p.items[p.i]) { const stop = p.stop; await loadPast(p.entry, p.one); S.past.stop = stop; }
  }
  // 이어서 묻는 질문: 답을 모아 두었다가 마지막 답에서 한 번에 저장한다
  async function stepSay(p, g, v, text) {
    const s = stepOf(g), c = s.choices.find(x => x.value === v), n = p.log.length;
    if ((!c || c.need) && text.length < 2) { S.err = '한 줄로 적고 다시 누르세요.'; draw(); $('#say').focus(); return; }
    p.log.push([askPast(g), [c?.label, text].filter(Boolean).join('\n')]); p.part.push([s.key, { value: c?.value, text: text || undefined }]); S.draft = ''; S.err = '';
    if (p.part.length < g.steps.length && !c?.end) return draw();
    S.busy = true;
    try {
      const r = await api('POST', '/interview/past', { key: g.key, value: 'save', answers: Object.fromEntries(p.part) });
      p.undo.push({ token: r.token, n: 1, g, logs: p.part.length }); p.n += 1;
      await pastNext();
    } catch (e) { p.log.length = n; p.part.pop(); S.draft = text; S.err = e.message; } finally { S.busy = false; draw(); pastEnd(); }
  }
  async function askSay(p, g, v, text) {
    const num = g.num && v === 'save' ? text.replace(/[\s,원$]/g, '') : null, fail = m => { S.err = m; draw(); $('#say').focus(); };
    if (v === 'save' && (num != null ? !(+num > 0) : text.length < 2)) return fail(num != null ? '가격을 0보다 큰 숫자로 적으세요.' : '한 줄로 적고 다시 누르세요.');
    if (num != null && g.close != null && (g.type === 'target' ? +num <= g.close : +num >= g.close) && p.high !== num) { p.high = num; return fail(`지금 종가 ${money(g.close, g.currency)}보다 ${g.type === 'target' ? '높지 않아요.' : '낮지 않아요. 저장하면 위험 카드가 나올 수 있어요.'} 맞으면 한 번 더 누르세요.`); }
    S.busy = true; S.err = '';
    try {
      const wait = v === 'later' || v === 'yet', r = await api('POST', '/interview/past', { key: g.key, value: v, ...(wait || !text ? {} : { text: num ?? text }) });
      const name = { save: num != null ? money(+num, g.currency) : text, yet: g.yet, later: '다음에 할게요', unknown: '기억나지 않아요' }[v] || g.choices.find(c => c.value === v).label;
      p.undo.push({ token: r.token, n: wait ? 0 : 1, g, logs: p.part.length + 1 }); p.log.push([askPast(g), name + (!wait && v !== 'save' && text ? '\n' + text : '')]); if (!wait) p.n += 1;
      await pastNext();
    } catch (e) { S.err = e.message; } finally { S.busy = false; draw(); pastEnd(); }
  }
  async function pastUndo() {
    const p = S.past, u = p.undo.at(-1);
    if (!S.busy && p.part.length) { p.part.pop(); p.log.pop(); S.err = ''; S.draft = ''; return draw(); }   // 아직 저장하지 않은 답
    if (S.busy || !u) return; S.busy = true;
    try { await api('POST', u.g.type === 'trade' ? '/trade-reasons/undo' : '/interview/past/undo', { token: u.token }); p.undo.pop(); p.log.length -= u.logs || 1; p.n -= u.n; p.stop = false; p.same = false; S.err = ''; S.draft = ''; p.items = [u.g, ...p.items.slice(p.i)]; p.i = 0; }
    catch (e) { S.err = e.message; if (p.stop) toast(e.message); } finally { S.busy = false; draw(); }
  }

  // ---------- 전체 점검 ----------
  const TABS = { '전체': c => !c.snoozed_until, '오늘': c => S.today.deck.includes(c.key), '위험': c => c.kind === 'risk' && !c.snoozed_until, '미룸': c => !!c.snoozed_until, '끝냄': () => false };
  async function loadHistory(more) {
    const h = more ? S.hist : null, r = await api('GET', `/interview/history?q=${encodeURIComponent(S.find)}${h ? `&before=${h.items.at(-1).id}` : ''}`);
    S.hist = { ...r, items: [...(h?.items || []), ...r.items] };
  }
  function queueList() {
    if (S.tab === '끝냄') {
      const h = S.hist; if (!h) return none('불러오고 있어요.');
      return (h.items.map(r => `<button class="q" data-a="see" data-id="${r.id}" data-e="${r.entry_id || ''}"><div class="who">${logo(r.title, 1)}<div><strong>${esc(r.title)}</strong><div class="sub">${esc(r.label)}</div></div>${pill(r.resolution, RCOLOR[r.resolution])}</div><footer><span class="num">${full(r.finished_at)}</span><span>기록 보기 →</span></footer></button>`).join('') || none('끝낸 점검이 없어요.')) + (h.more ? '<button class="btn" data-a="morehist">더 보기</button>' : '');
    }
    const f = S.find.trim().toLowerCase(), cs = S.today.cards.filter(TABS[S.tab]).filter(c => !f || (c.fact.name + c.fact.code + c.label).toLowerCase().includes(f));
    return (cs.slice(0, S.show).map(c => `<button class="q" data-a="open" data-k="${esc(c.key)}"><div class="who">${logo(c.fact.name, 1)}<div><strong>${esc(c.fact.name)}</strong><div class="sub">${esc(holding(c.fact))}</div></div>${pill(c.label, KCOLOR[c.kind])}</div><p><b>${esc(c.trigger)}</b>${c.detail ? `<br>${esc(c.detail)}` : ''}</p><footer><span>${esc(c.source)}</span><span>${c.snoozed_until ? `${day(c.snoozed_until)}까지 미룸` : c.session_id ? '이어서 답하기' : c.answered_on ? `${day(c.answered_on)}에 답함` : '점검하기'} →</span></footer></button>`).join('') || none('이 묶음에 카드가 없어요.'))
      + (cs.length > S.show ? `<button class="btn" data-a="morecards">더 보기 (${cs.length - S.show}개 남음)</button>` : '');
  }
  function queueHTML() {
    const n = Object.fromEntries(Object.entries(TABS).map(([k, fn]) => [k, S.today.cards.filter(fn).length]));
    return top('전체 점검', (S.today.past ? '<button class="btn" data-a="past">지난 기록 적기</button>' : '') + freeBtn()) + `<section class="panel pad" style="flex:1"><div class="row qhead" style="margin-bottom:13px"><div class="seg" role="group" aria-label="묶음" style="flex:0 1 520px">${Object.keys(TABS).map(k => `<button data-a="tab" data-v="${k}" aria-pressed="${S.tab === k}" class="${k !== '끝냄' && !n[k] ? 'zero' : ''}">${k}${k === '끝냄' ? '' : `<small class="num">${n[k]}</small>`}</button>`).join('')}</div><span class="sp"></span><input type="search" id="find" value="${esc(S.find)}" placeholder="종목 찾기" aria-label="종목 찾기" style="width:220px"></div><div class="grid2 scroll fade" id="qlist" style="flex:1">${queueList()}</div></section>`;
  }

  // ---------- 투자 기억 ----------
  async function loadMemory(id) {
    if (!S.memList) S.memList = await api('GET', `/interview/entries?q=${encodeURIComponent(S.memQ)}`);
    id = id || S.mem?.fact.entry_id || S.memList.items[0]?.entry_id;
    S.mem = id ? await api('GET', `/interview/memory/${id}`) : null;
  }
  const memListHTML = () => (S.memList.items.map(e => `<button class="item pick" data-a="mem" data-id="${e.entry_id}" aria-pressed="${S.mem?.fact.entry_id === e.entry_id}">${logo(e.name, 1)}<span class="t"><strong>${esc(e.name)}</strong><small>${esc(e.status === '활성' ? e.stage : '관심 종료')} · ${full(e.last_at)}</small></span></button>`).join('') || none('종목이 없어요.')) + (S.memList.more ? none('50개까지 보여요. 이름으로 찾으세요.') : '');
  function memoryHTML() {
    const m = S.mem;
    return top('투자 기억', freeBtn()) + `<div class="split"><section class="panel pad"><input type="search" id="memq" value="${esc(S.memQ)}" placeholder="종목 찾기" aria-label="종목 찾기" style="margin-bottom:9px;flex:none"><div class="scroll fade" id="memlist" style="flex:1;padding-bottom:24px">${memListHTML()}</div></section>
      <section class="panel pad">${!m ? none('관심 등록한 종목이 없어요. 투자일지에서 종목을 등록하세요.') : `<div class="who" style="margin-bottom:6px;flex:none">${logo(m.fact.name)}<div><h2 class="name">${esc(m.fact.name)}</h2><span class="sub num">${esc(m.fact.code)} · ${esc(holding(m.fact))}</span></div>${m.fact.active ? `<button class="btn light" data-a="self" data-id="${m.fact.entry_id}">이 종목 점검하기</button>` : pill('관심 종료')}</div>
        <div style="flex:none">${factsHTML(m.fact)}</div><div class="head" style="margin-top:15px"><h2>타임라인</h2><span class="sub num">${m.items.length} / ${m.total}건</span></div>
        <div class="scroll fade" style="flex:1;padding-bottom:24px">${m.items.map(x => `<div class="ev"><small class="num">${full(x.at)} · ${esc(x.kind)}</small><h3>${esc(x.title)}</h3>${x.text ? `<p>${esc(x.text)}</p>` : ''}${x.session_id ? `<button class="link" data-a="qa" data-id="${x.session_id}" aria-expanded="false">질문과 답 보기</button><div class="qa" hidden></div>` : ''}</div>`).join('')}${m.more ? '<button class="btn wide" data-a="moremem">더 보기</button>' : ''}</div>`}</section></div>`;
  }
  async function toggleQA(b) {
    const box = b.nextElementSibling;
    if (box.hidden && !box.innerHTML) { const s = await api('GET', `/interview/sessions/${b.dataset.id}`); box.innerHTML = s.turns.map(t => `<div><b>Q.</b> ${esc(t.question)}<br><b>A.</b> ${esc(t.label)}${t.text && t.text !== t.label ? ` · ${esc(t.text)}` : ''}</div>`).join('') + s.proposals.map(p => `<div class="sub">${p.status}: ${esc(p.title)}</div>`).join(''); }
    box.hidden = !box.hidden; b.textContent = box.hidden ? '질문과 답 보기' : '접기'; b.setAttribute('aria-expanded', !box.hidden);
  }

  // ---------- 계좌 · 이체 ----------
  async function loadAccounts() { [S.acct, S.tr, S.presets] = await Promise.all([api('GET', '/accounts'), api('GET', '/transfers'), api('GET', '/presets')]); }
  const aname = k => S.acct.accounts.find(a => a.key === k)?.name || k || '모름';
  function acctHTML(a) {
    const miss = a.ready && !a.ready.configured;
    return `<div class="acct"><div class="who"><div><strong>${esc(a.name)}</strong><div class="sub">${esc(a.broker)} · ${esc(a.method)}</div></div>${pill(a.env, a.env === '모의' ? 'orange' : 'blue')}</div>
      <dl class="num"><dt>보유</dt><dd>${a.holdings}종목</dd><dt>예수금</dt><dd>${a.cash.length ? a.cash.map(c => money(c.cash, c.currency)).join(' · ') : '없음'}</dd><dt>마지막 매매</dt><dd>${full(a.last_trade)}</dd><dt>잔고 대조</dt><dd>${a.diffs == null ? '받은 잔고가 없어요' : a.diffs ? `<b class="up" title="${esc(a.diff_names.join(', '))}">${a.diffs}종목 다름</b>` : `맞음 · ${day(a.snapshot_as_of)}`}</dd></dl>
      ${miss ? `<p class="sub" style="margin-bottom:8px">.env에 이 값을 넣으세요: ${esc(a.ready.missing.join(', '))}</p>` : ''}
      <div class="row">${!a.registered ? `<button class="btn small light" data-a="acctform" data-key="${esc(a.key)}">계좌로 등록</button>` : a.can_sync ? `<button class="btn small light" data-a="sync" data-id="${a.id}" ${miss ? 'disabled' : ''}>한투에서 받기</button>` : ''}${a.method !== 'API' ? '<a class="btn small" href="/journal/sources.html">거래내역 파일 넣기</a>' : ''}<span class="sp"></span>${a.registered ? `<button class="link" data-a="acctform" data-id="${a.id}">고치기</button>` : ''}</div></div>`;
  }
  function candHTML(c, i) {
    return c.kind === '이체'
      ? `<div class="item"><span class="t"><strong>${esc(c.name)} ${qty(c.quantity)}</strong><small>${esc(aname(c.from_account))} → ${esc(aname(c.to_account))} · ${esc(aname(c.to_account))} 잔고가 일지보다 많아요</small></span><button class="btn small" data-a="notmove" data-i="${i}">아니에요</button><button class="btn small primary" data-a="cand" data-i="${i}">이체로 적기</button></div>`
      : `<div class="item"><span class="t"><strong>${esc(c.name)} ${qty(c.quantity)}</strong><small>${esc(aname(c.to_account))}에 있지만 일지에 매매가 없어요. 이전 증권사의 거래내역을 넣으세요</small></span><button class="btn small" data-a="notmove" data-i="${i}">아니에요</button><a class="btn small" href="/journal/sources.html">파일 넣기</a></div>`;
  }
  const TCOLOR = { '완료': 'green', '진행': 'blue', '확인 필요': 'orange', '취소': '' };
  function moveRow(t) {
    const off = t.status === '취소';
    return `<tr class="${off ? 'off' : ''}"><td>${pill(t.status === '진행' ? '이체 중' : t.status, TCOLOR[t.status])}</td><td class="nm" title="${esc(t.name)}"><b>${esc(t.name)}</b><div class="sub">${esc(t.code)}</div></td><td><span class="nb">${esc(aname(t.from_account))} →</span> <span class="nb">${esc(aname(t.to_account))}</span><div class="sub num"><span class="nb">출고 ${full(t.out_on)}</span> <span class="nb">입고 ${full(t.in_on)}</span></div></td>
      <td class="r num"><b>${qty(t.quantity)}</b>${t.short > 0 ? `<div class="up">일지에 ${qty(t.short)} 모자람</div>` : ''}</td><td class="r num">${t.avg_cost != null ? money(t.avg_cost, t.currency) : '없음'}${t.avg_differs ? `<div class="sub">받은 곳 ${money(t.broker_avg ?? t.snapshot_avg, t.currency)}</div>` : ''}</td>
      <td class="r acts">${off ? `<button class="link" data-a="restore" data-id="${t.id}">되돌리기</button>` : `<button class="link" data-a="moveedit" data-id="${t.id}">${t.status === '확인 필요' ? '계좌 고르기' : t.status === '진행' ? '입고 적기' : '고치기'}</button><button class="link" data-a="cancelmove" data-id="${t.id}">취소</button>`}</td></tr>`;
  }
  function accountsHTML() {
    const A = S.acct, cs = S.tr.candidates, ts = S.tr.transfers, max = 100;
    return top('계좌 · 이체', `<label class="row sub">프리셋 <select id="presetsel" style="width:170px">${S.presets.presets.map(p => `<option ${p.name === S.presets.active ? 'selected' : ''}>${esc(p.name)}</option>`).join('')}</select></label><button class="btn primary" data-a="moveform">+ 주식 이체 적기</button>`)
      + `<div class="split accts"><section class="panel pad"><div class="head"><h2>계좌 <span class="sub num">${A.accounts.length}개</span></h2><button class="btn small light" data-a="acctform">+ 계좌 등록</button></div><div class="scroll fade" style="flex:1;padding-bottom:24px">${A.accounts.map(acctHTML).join('') || none('계좌가 없어요. 계좌를 등록하세요.')}</div></section>
      <div class="right">${cs.length ? `<section class="panel pad" style="flex:0 1 auto;max-height:45%"><div class="head"><h2>옮긴 주식인가요? <span class="sub num">${cs.length}건</span></h2>${bulkOf(cs).length > 1 ? `<button class="btn small light" data-a="bulk">${bulkOf(cs).length}종목 한 번에 적기</button>` : ''}</div><div class="scroll">${cs.map(candHTML).join('')}</div></section>` : ''}
      <section class="panel pad" style="flex:1"><div class="head"><h2>주식 이체 <span class="sub num">${ts.length}건</span></h2><span class="sub">이체는 매매가 아니에요. 평균단가와 산 이유가 그대로 따라가요.</span></div><div class="scroll fade tablewrap" style="flex:1;padding-bottom:24px">${ts.length ? `<table class="xfer"><thead><tr><th>상태</th><th>종목</th><th>옮긴 계좌</th><th class="r">수량</th><th class="r">평균단가</th><th></th></tr></thead><tbody>${ts.slice(0, S.moveShow || max).map(moveRow).join('')}</tbody></table>${ts.length > (S.moveShow || max) ? '<button class="btn wide" data-a="moremoves" style="margin-top:10px">더 보기</button>' : ''}` : none('적은 이체가 없어요.')}</div></section></div></div>`;
  }
  async function reloadAccounts() { await Promise.all([loadAccounts(), refresh()]); draw(); }

  function acctForm(id, key) {
    const old = S.acct.accounts.find(a => id ? a.id === id : key && a.key === key), a = old || { broker: S.acct.brokers[0].name, env: S.acct.paper_preset ? '모의' : '실계좌' };
    const F = { broker: a.broker, env: a.env, method: a.method, name: old?.name || '', key: old?.key || '' };
    const b = () => S.acct.brokers.find(x => x.name === F.broker);
    const paint = err => {
      const B = b(); if (!B.methods.includes(F.method)) F.method = B.methods[0]; if (!B.envs.includes(F.env)) F.env = B.envs[0];
      const isApi = F.method === 'API', rd = B.ready?.[F.env];
      const seg = (n, list, v) => `<div class="seg">${list.map(x => `<button type="button" data-s="${n}" data-v="${esc(x)}" aria-pressed="${v === x}">${esc(x)}</button>`).join('')}</div>`;
      dialog(`<h2>${old?.registered ? '계좌 고치기' : '계좌 등록'}</h2><div class="f">증권사${seg('broker', S.acct.brokers.map(x => x.name), F.broker)}</div><p class="sub">${esc(B.help)}</p>
        <div class="cols"><div class="f">종류${seg('env', B.envs, F.env)}</div><div class="f">받는 방법${seg('method', B.methods, F.method)}</div></div>
        <label class="f">화면에 보일 이름<input type="text" id="an" value="${esc(F.name)}" placeholder="예: 미래에셋 종합" maxlength="50"></label>
        ${old || isApi ? '' : `<label class="f">계좌 구분<input type="text" id="ak" value="${esc(F.key)}" placeholder="거래내역 파일을 넣을 때 쓴 계좌 이름" maxlength="50"></label>`}
        ${isApi && rd && !rd.configured ? `<div class="notice warn">.env에 이 값을 직접 넣으세요: ${esc(rd.missing.join(', '))}. 키는 이 화면에 적지 마세요.</div>` : isApi && !old ? '<div class="notice">계좌번호는 .env에서 읽어요. 조회만 해요. 주문은 보내지 않아요.</div>' : ''}
        <p class="err" role="alert">${esc(err)}</p><div class="row"><button class="btn" data-a="close">닫기</button>${old?.registered ? `<button class="btn" id="aoff">${old.active ? '쓰지 않음으로' : '다시 쓰기'}</button>` : ''}<button class="btn primary sp" id="asave">${old?.registered ? '고친 값 저장' : '등록'}</button></div>`);
      const keep = () => { F.name = $('#an').value; if ($('#ak')) F.key = $('#ak').value; };
      $$('#dlg [data-s]').forEach(el => { el.onclick = () => { keep(); F[el.dataset.s] = el.dataset.v; paint(); }; });
      const save = async extra => { keep(); const body = { broker: F.broker, env: F.env, method: F.method, name: F.name || F.key || (F.method === 'API' ? `한투 ${F.env === '모의' ? '모의투자' : F.env}` : ''), ...extra };
        try { if (old?.registered) await api('PATCH', `/accounts/${old.id}`, body); else await api('POST', '/accounts', { ...body, key: F.key || (F.method === 'API' ? undefined : F.name) }); close(); await reloadAccounts(); toast('계좌를 저장했어요.'); } catch (e) { paint(e.message); } };
      $('#asave').onclick = () => save(); if ($('#aoff')) $('#aoff').onclick = () => save({ active: !old.active });
    };
    paint('');
  }

  // 이체 적기: 보낸 계좌를 고르면 그 계좌의 보유가 나온다. 여러 종목을 한 번에 적는다 (하나라도 틀리면 모두 저장하지 않는다)
  // bulk: 후보 여러 건을 한 번에 (같은 보낸 계좌 · 받은 계좌). 수량을 미리 채우고 사용자가 확인한다
  const bulkOf = cs => { const m = cs.filter(c => c.kind === '이체'), f = m[0]; return f ? m.filter(c => c.from_account === f.from_account && c.to_account === f.to_account) : []; };
  async function moveForm(pre, bulk) {
    const H = (await api('GET', '/transfers/holdings')).holdings, one = !!pre;   // one: 고치기 · 후보. 한 종목만
    const F = { from: pre?.from_account || '', to: pre?.to_account || '', out: pre?.out_on || (pre?.id ? '' : todayStr()), in: pre?.in_on || (pre?.id ? '' : todayStr()), wait: false, note: pre?.note || '', q: {}, on: new Set(), find: '', allow: null };
    const accts = S.acct.accounts, held = () => H.map(h => ({ ...h, at: h.accounts.find(a => a.account === F.from) })).filter(h => h.at);
    if (pre) { F.on.add(pre.instrument_id); F.q[pre.instrument_id] = String(pre.quantity); }
    if (bulk) { F.from = bulk[0].from_account; F.to = bulk[0].to_account; bulk.forEach(c => { F.on.add(c.instrument_id); F.q[c.instrument_id] = String(c.quantity); }); }
    const wasQ = pre ? String(pre.quantity) : null;
    const sel = (id, v, skip) => `<select id="${id}"><option value="">고르세요</option>${[...new Set([...accts.filter(a => a.active || a.key === v).map(a => a.key), ...(v ? [v] : [])])].filter(k => !(id === 'mt' && k === '미지정')).map(k => `<option value="${esc(k)}" ${k === v ? 'selected' : ''} ${k === skip ? 'disabled' : ''}>${esc(aname(k))}</option>`).join('')}</select>`;
    const rows = () => {
      const list = held().filter(h => !F.find || (h.name + h.code).toLowerCase().includes(F.find.toLowerCase()));
      return list.map(h => `<tr><td style="width:34px"><input type="checkbox" data-on="${h.instrument_id}" aria-label="${esc(h.name)} 고르기" ${F.on.has(h.instrument_id) ? 'checked' : ''}></td><td><b>${esc(h.name)}</b> <span class="sub">${esc(h.code)}</span></td><td class="r num">${qty(h.at.quantity)}</td><td class="r num">${money(h.at.avg_cost, h.currency)}</td><td class="r" style="width:170px"><input type="text" inputmode="decimal" data-q="${h.instrument_id}" value="${esc(F.q[h.instrument_id] ?? h.at.quantity)}" ${F.on.has(h.instrument_id) ? '' : 'disabled'} aria-label="${esc(h.name)} 수량" class="r num"></td></tr>`).join('');
    };
    const keep = () => { F.from = $('#mf').value; F.to = $('#mt').value; F.out = $('#mo').value; F.in = $('#mi').value || F.in; F.wait = $('#mw').checked; F.note = $('#mn').value; $$('#dlg [data-q]').forEach(i => { if (!i.disabled) F.q[i.dataset.q] = i.value; }); };
    const paint = (err = '') => {
      const h = held(), n = h.filter(x => F.on.has(x.instrument_id)).length;
      dialog(`<h2>${pre?.id ? '주식 이체 고치기' : '주식 이체 적기'}</h2>
        ${pre?.why || bulk ? `<div class="notice">${bulk ? `잔고에서 찾은 ${bulk.length}종목을 골라 두었어요. 날짜와 수량을 확인하세요.` : esc(pre.why)}</div>` : ''}
        <div class="cols"><label class="f">보낸 계좌${sel('mf', F.from, F.to)}</label><label class="f">받은 계좌${sel('mt', F.to, F.from)}</label></div>
        <div class="cols"><label class="f">출고일<input type="date" id="mo" value="${esc(F.out)}" max="${todayStr()}"></label><div class="f">입고일<input type="date" id="mi" aria-label="입고일" value="${F.wait ? '' : esc(F.in)}" max="${todayStr()}" ${F.wait ? 'disabled' : ''}></div></div>
        <label class="row" style="font-size:13.5px"><input type="checkbox" id="mw" ${F.wait ? 'checked' : ''}> 받은 계좌에 아직 들어오지 않았어요</label>
        ${one ? `<label class="f"><span style="font-weight:650;font-size:12.5px;color:#55687f">${esc(pre.name)} 수량 <span class="auto ${F.q[pre.instrument_id] !== wasQ ? 'changed' : ''}" title="처음 값 ${esc(wasQ)}">${F.q[pre.instrument_id] !== wasQ ? '바뀜' : '자동 입력'}</span></span><input type="text" inputmode="decimal" data-q="${pre.instrument_id}" value="${esc(F.q[pre.instrument_id])}"></label>`
          : !F.from ? none('보낸 계좌를 고르면 보유 종목이 나와요.') : !h.length ? `<div class="notice warn">${esc(aname(F.from))}의 일지 보유가 없어요. 이 계좌의 거래내역 파일을 먼저 넣으세요. <a href="/journal/sources.html"><b>파일 넣기 →</b></a></div>`
          : `<div class="row"><b>옮긴 종목</b><span class="sub num" id="mcnt">${n} / ${h.length}개 고름</span><span class="sp"></span><input type="search" id="mfind" value="${esc(F.find)}" placeholder="종목 찾기" aria-label="종목 찾기" style="width:170px"><button class="btn small" data-m="all">${n === h.length ? '모두 풀기' : '모두 고르기'}</button></div><div class="scroll" style="max-height:290px;border:1px solid var(--line);border-radius:12px"><table><thead><tr><th></th><th>종목</th><th class="r">보유</th><th class="r">평균단가</th><th class="r">옮긴 수량</th></tr></thead><tbody id="mrows">${rows()}</tbody></table></div>`}
        <label class="f">메모<input type="text" id="mn" value="${esc(F.note)}" maxlength="500"></label>
        <p class="err" role="alert">${esc(err)}</p>
        <div class="row"><button class="btn" data-a="close">닫기</button>${F.allow ? `<button class="btn" data-m="force">${F.allow === 'allow_short' ? '모자란 채로 저장' : '그래도 저장'}</button>` : ''}<button class="btn primary sp" data-m="save">${pre?.id ? '고친 값 저장' : one ? '이체로 저장' : `${n}종목 이체 저장`}</button></div>`, !one);
      $('#mf').onchange = () => { keep(); if (!one) { F.on = new Set(); F.q = {}; } F.allow = null; paint(); };
      $('#mt').onchange = $('#mw').onchange = () => { keep(); F.allow = null; paint(); };
      bindRows();
      if ($('#mfind')) $('#mfind').oninput = e => { keep(); F.find = e.target.value; $('#mrows').innerHTML = rows(); bindRows(); };
      $$('#dlg [data-m]').forEach(b => { b.onclick = () => { keep(); if (b.dataset.m === 'all') { const hs = held(); F.on = new Set(F.on.size === hs.length ? [] : hs.map(x => x.instrument_id)); return paint(); } save(b.dataset.m === 'force'); }; });
    };
    const count = () => { const hs = held(), n = F.on.size; $('#mcnt').textContent = `${n} / ${hs.length}개 고름`; $('#dlg [data-m=all]').textContent = n === hs.length ? '모두 풀기' : '모두 고르기'; $('#dlg [data-m=save]').textContent = `${n}종목 이체 저장`; };   // 목록을 다시 그리지 않는다 (스크롤 자리를 지킨다)
    const bindRows = () => {
      $$('#dlg [data-on]').forEach(c => { c.onchange = () => { keep(); const id = +c.dataset.on; c.checked ? F.on.add(id) : F.on.delete(id); $(`#dlg [data-q="${id}"]`).disabled = !c.checked; count(); }; });
      if (one) { const i = $('#dlg [data-q]'); i.oninput = () => { const t = $('#dlg .auto'), ch = i.value !== wasQ; t.textContent = ch ? '바뀜' : '자동 입력'; t.classList.toggle('changed', ch); }; }
    };
    const save = async force => {
      if (S.busy) return; S.busy = true;
      const shared = { from_account: F.from, to_account: F.to, out_on: F.out, in_on: F.wait ? null : F.in, note: F.note || null, ...(force ? { [F.allow]: true } : {}) };
      const picked = one ? [pre.instrument_id] : held().filter(h => F.on.has(h.instrument_id)).map(h => h.instrument_id);
      try {
        if (!picked.length) throw Object.assign(new Error('옮긴 종목을 고르세요'), { data: {} });
        const items = picked.map(i => ({ instrument_id: i, quantity: F.q[i] ?? held().find(h => h.instrument_id === i).at.quantity }));
        let ids;
        if (pre?.id) await api('PATCH', `/transfers/${pre.id}`, { ...shared, quantity: items[0].quantity });
        else { const r = await api('POST', '/transfers', { ...shared, items, from_candidate: !!(pre || bulk) }); ids = r.ids; }
        close(); await reloadAccounts();
        toast(pre?.id ? '이체를 고쳤어요.' : `${items.length}종목 이체를 저장했어요.`, ids && (async () => { for (const i of [...ids].reverse()) await api('POST', `/transfers/${i}/cancel`); await reloadAccounts(); }));
      } catch (e) {
        const it = e.data.item != null && !one ? H.find(h => h.instrument_id === picked[e.data.item])?.name + ': ' : '';
        F.allow = e.data.can_force ? 'allow_short' : e.data.duplicate ? 'allow_same' : null; paint(it + e.message);
      } finally { S.busy = false; }
    };
    paint();
  }

  // ---------- 설정 ----------
  function settingsHTML() {
    const c = S.today.settings, seg = (k, list, unit, v) => `<div class="seg num" role="group">${list.map(n => `<button data-a="set" data-n="${k}" data-v="${n}" aria-pressed="${n === v}">${n}${unit}</button>`).join('')}</div>`;
    const w = [...new Set([7, 14, 30, 90, c.watch_days])].sort((a, b) => a - b);
    return top('설정') + `<section class="panel pad" style="max-width:860px"><div class="head"><h2>점검 기준</h2></div>
      <div class="set"><div><h3>하루 카드 수</h3><p class="sub">위험 카드는 이 수에 넣지 않아요.</p></div>${seg('limit', [3, 5, 8], '장', c.limit)}</div>
      <div class="set"><div><h3>보유 종목 점검 간격</h3><p class="sub">마지막 판단이나 점검 뒤로 세요.</p></div>${seg('hold_days', [3, 7, 14], '일', c.hold_days)}</div>
      <div class="set"><div><h3>관심 종목 점검 간격</h3><p class="sub">투자일지의 관심 점검과 같은 값이에요.</p></div>${seg('watch_days', w, '일', c.watch_days)}</div>
      <div class="set"><div><h3>지난 기록 질문</h3><p class="sub">점검을 마친 뒤 가끔 여쭤봐요. 하루에 한 번을 넘지 않아요.</p></div><div class="seg" role="group"><button data-a="pastset" data-v="1" aria-pressed="${c.past}">가끔 묻기</button><button data-a="pastset" data-v="" aria-pressed="${!c.past}">묻지 않기</button></div></div></section>`;
  }

  // ---------- 누르기 ----------
  const A = {
    retry: () => { S.today = null; go(); }, home: () => { location.hash = 'today'; }, close,
    open: b => open({ key: b.dataset.k }), pick: b => { S.key = b.dataset.k; draw(); }, free: () => open({ free: true }), self: b => open({ entry_id: +b.dataset.id }),
    later: b => later(b.dataset.k), snooze: b => snooze(b.dataset.k, +b.dataset.d),
    risks: () => { S.tab = '위험'; S.find = ''; location.hash === '#queue' ? draw() : location.hash = 'queue'; },
    tab: async b => { S.tab = b.dataset.v; S.show = PAGE; S.hist = null; if (route().v !== 'queue') { location.hash = 'queue'; return; } if (S.tab === '끝냄') await loadHistory(); draw(); },
    say: b => answer(b.dataset.v), send: () => answer('text'), back: () => step('back'), finish: () => step('finish'), commit,
    see: b => { if (b.dataset.e) location.hash = `memory/${b.dataset.e}`; else open2(+b.dataset.id); },
    morecards: () => { S.show += PAGE; $('#qlist').innerHTML = queueList(); }, morehist: async () => { await loadHistory(true); $('#qlist').innerHTML = queueList(); },
    mem: b => { location.hash = `memory/${b.dataset.id}`; }, qa: toggleQA,
    moremem: async () => { const r = await api('GET', `/interview/memory/${S.mem.fact.entry_id}?offset=${S.mem.items.length}`); const y = $$('.split .scroll')[1].scrollTop; S.mem.items.push(...r.items); S.mem.more = r.more; draw(); $$('.split .scroll')[1].scrollTop = y; },
    set: async b => { S.today.settings = await api('POST', '/interview/settings', { [b.dataset.n]: +b.dataset.v }); draw(); refresh().then(nav); },
    pastgroup: async b => { S.pastGroup = b.dataset.v; await loadPast(S.past.entry); draw(); },
    past: b => { S.pastGroup = ''; S.pastOrder = b.dataset.v === 'recent'; return startPast(b.dataset.n === '1'); }, startno: async b => { await api('POST', '/interview/past/start', { what: S.today.start, done: !!b.dataset.v }); await refresh(); draw(); }, pastsay: b => pastSay(b.dataset.v), pastundo: pastUndo, paststop: () => { S.past.stop = true; draw(); pastEnd(); },
    pastmore: () => { Object.assign(S.past, { stop: false, one: false }); draw(); }, pastno: () => { S.offer = null; draw(); },
    pastoff: async () => { S.today.settings = await api('POST', '/interview/settings', { past: false }); S.offer = null; draw(); toast('앞으로 물어보지 않아요.', async () => { S.today.settings = await api('POST', '/interview/settings', { past: true }); if (route().v === 'settings') draw(); }); },
    pastset: async b => { S.today.settings = await api('POST', '/interview/settings', { past: !!b.dataset.v }); draw(); },
    acctform: b => acctForm(+b.dataset.id || null, b.dataset.key), moveform: () => moveForm(), bulk: () => moveForm(null, bulkOf(S.tr.candidates)),
    sync: async b => { b.disabled = true; b.textContent = '받고 있어요'; try { const r = await api('POST', `/accounts/${b.dataset.id}/sync`); await reloadAccounts(); const n = r.candidates.length; toast(n ? `받았어요. 옮긴 주식인지 확인할 것이 ${n}건 있어요.` : '잔고와 체결을 받았어요.'); } catch (e) { draw(); toast(e.message); } },
    cand: b => { const c = S.tr.candidates[+b.dataset.i]; moveForm({ ...c, id: null, why: `${aname(c.to_account)} 잔고 ${full(c.as_of)} 기준. 날짜를 확인하세요.` }); },
    notmove: async b => { const c = S.tr.candidates[+b.dataset.i], r = await api('POST', '/transfers/dismiss', { instrument_id: c.instrument_id, quantity: c.quantity, from_account: c.from_account, to_account: c.to_account }); await reloadAccounts(); toast('다시 묻지 않아요.', async () => { await api('POST', `/transfers/${r.id}/restore`); await reloadAccounts(); }); },
    moveedit: b => moveForm(S.tr.transfers.find(t => t.id === +b.dataset.id)),
    cancelmove: async b => { const id = b.dataset.id; await api('POST', `/transfers/${id}/cancel`); await reloadAccounts(); toast('이체를 취소했어요.', async () => { await api('POST', `/transfers/${id}/restore`); await reloadAccounts(); }); },
    restore: async b => { await api('POST', `/transfers/${b.dataset.id}/restore`); await reloadAccounts(); },
    moremoves: () => { S.moveShow = (S.moveShow || 100) + 100; draw(); },
  };
  const open2 = id => { location.hash = `talk/${id}`; };

  document.addEventListener('click', async e => {
    const b = e.target.closest('[data-a]'); if (!b || b.disabled) return;
    try { await A[b.dataset.a](b); } catch (err) { toast(err.message); }
  });
  document.addEventListener('change', async e => {
    const t = e.target;
    if (t.dataset.p) { t.checked ? S.skip.delete(t.dataset.p) : S.skip.add(t.dataset.p); draw(); $(`[data-p="${t.dataset.p}"]`)?.focus(); }
    if (t.id === 'pastsame') S.past.same = t.checked;
    if (t.id === 'presetsel') {
      const old = S.presets.active, set = async n => { await api('POST', '/presets/select', { name: n }); Object.assign(S, { today: null, mem: null, memList: null, hist: null, talk: null, key: null, past: null, offer: null }); await go(); };
      try { await set(t.value); toast(`프리셋을 ${t.value}(으)로 바꿨어요.`, () => set(old)); } catch (err) { t.value = old; toast(err.message); }
    }
  });
  let findT;
  document.addEventListener('input', e => {
    const t = e.target;
    if (t.id === 'say') { S.draft = t.value; t.style.height = '42px'; t.style.height = Math.min(110, t.scrollHeight + 2) + 'px'; }
    if (t.id === 'find') { S.find = t.value; S.show = PAGE; clearTimeout(findT); findT = setTimeout(async () => { if (S.tab === '끝냄') await loadHistory(); if ($('#qlist')) $('#qlist').innerHTML = queueList(); }, 180); }
    if (t.id === 'memq') { S.memQ = t.value; clearTimeout(findT); findT = setTimeout(async () => { S.memList = await api('GET', `/interview/entries?q=${encodeURIComponent(S.memQ)}`); if ($('#memlist')) $('#memlist').innerHTML = memListHTML(); }, 180); }
  });
  document.addEventListener('keydown', e => {
    if ((route().v === 'past' || (route().v === 'talk' && inTalk())) && !S.past?.stop && !e.altKey && !e.ctrlKey && !e.metaKey && !e.repeat && !['TEXTAREA', 'INPUT'].includes(e.target.tagName) && /^[1-6]$/.test(e.key)) { const r = S.past?.items[S.past.i]?.reasons?.[+e.key - 1]; if (r) pastSay(r); return; }
    if (e.target.id === 'say' && e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); if (route().v === 'past' || inTalk()) { const g = S.past?.items[S.past.i]; if (g && g.type !== 'trade' && stepOf(g).save) pastSay('save'); } else if (S.talk?.question?.free) answer('text'); return; }
    if ($('#dlg').open || route().v !== 'today' || e.altKey || e.ctrlKey || e.metaKey || ['INPUT', 'TEXTAREA', 'SELECT'].includes(e.target.tagName)) return;
    const c = current(); if (!c) return;
    if (e.key === 'ArrowRight') { e.preventDefault(); open({ key: c.key }); } else if (e.key === 'ArrowLeft') { e.preventDefault(); later(c.key); }
  });
  addEventListener('hashchange', () => { if (route().v !== 'memory') S.memList = null; if (route().v === 'queue') S.hist = null; go(); });
  go();
})();
