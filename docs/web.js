// 화면이 서버에 보내던 요청(/api/journal · /demo)을 worker.js로 돌린다. check.html(안쪽 화면)도 이 demoFetch를 쓴다.
(() => {
  const worker = new Worker('worker.js', { type: 'module' }), wait = new Map(), real = window.fetch.bind(window);
  let n = 0, dead = '';
  const stop = m => { dead = m; for (const w of wait.values()) w[1](Error(m)); wait.clear(); };
  worker.onerror = () => stop('이 브라우저에서는 목업을 켜지 못했어요. 최신 Chrome이나 Safari로 여세요.');
  worker.onmessage = ({ data }) => {
    const w = wait.get(data.id); wait.delete(data.id);
    if (!w) return;
    if (data.error) return w[1](Error('목업을 불러오지 못했어요. 새로 고치세요.'), console.error(data.error));
    const [status, body] = JSON.parse(data.out);
    w[0](new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } }));
  };
  window.demoFetch = (path, opt = {}) => /^\/(api\/journal|demo)\//.test(path)
    ? new Promise((ok, no) => { if (dead) return no(Error(dead)); wait.set(++n, [ok, no]); worker.postMessage({ id: n, method: opt.method || 'GET', path, body: opt.body }); })
    : real(path, opt);
  window.fetch = window.demoFetch;
})();
