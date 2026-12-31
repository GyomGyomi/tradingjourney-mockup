// 브라우저 안의 파이썬(Pyodide)으로 목업의 코드(app.json)를 돌린다. 바깥 서버로 보내는 것은 없다.
import { loadPyodide } from './pyodide/pyodide.mjs';

const ready = (async () => {
  const [py, files] = await Promise.all([loadPyodide({ indexURL: new URL('./pyodide/', import.meta.url).href }), fetch('app.json').then(r => r.json())]);
  for (const [path, text] of Object.entries(files)) {
    const full = `/app/${path}`;
    py.FS.mkdirTree(full.slice(0, full.lastIndexOf('/')));
    py.FS.writeFile(full, text);
  }
  py.runPython("import sys; sys.path.insert(0, '/app')");
  return py.pyimport('journal.webrun');
})();

let last = ready;   // 요청은 들어온 순서대로 하나씩
onmessage = ({ data: { id, method, path, body } }) => {
  last = last.catch(() => {}).then(async () => {
    try { postMessage({ id, out: (await ready).call(method, path, body || '') }); }
    catch (e) { postMessage({ id, error: String(e) }); }
  });
};
