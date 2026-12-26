/* 前端复核 · 设计台「全站直播订阅」事件单测（node 直接跑：node test_design_live_all_frontend_20261227.js）
 *
 * 做法：把 frontend/design_studio.js 里
 *   · liveStop / liveWatch / LIVE（约 2083-2104 行）
 *   · var LIVE_ALL … liveAllReload（约 2106-2152 行）
 * 这两段原样切出来 new Function 里 eval，外部用桩替换 S / apiGetDoc / setDoc / liveAppend / toast / EventSource。
 * 这样测的是「文件里真实的代码」，不是复写的副本。
 */
'use strict';
const fs = require('fs');
const path = require('path');

const JS = path.join(__dirname, '..', '..', 'frontend', 'design_studio.js');
const src = fs.readFileSync(JS, 'utf8');
const lineOf = (idx) => src.slice(0, idx).split('\n').length;

const a0 = src.indexOf('  /* ---------- 直播：订阅文档的实时落笔（SSE）');
const b0 = src.indexOf('  /* ---------- 全站直播：');
const c0 = src.indexOf('  function drawIn(el) {');
if (a0 < 0 || b0 < 0 || c0 < 0) { console.error('锚点没找到，脚本需要按新行号更新'); process.exit(1); }
const liveBlock = src.slice(a0, b0);
const liveAllBlock = src.slice(b0, c0);

console.log('==== 0) 代码定位（行号） ====');
console.log('liveWatch 段         :', lineOf(a0 + 2) + ' - ' + lineOf(b0 - 1));
console.log('LIVE_ALL  段         :', lineOf(b0 + 2) + ' - ' + lineOf(c0 - 1));
console.log('var LIVE_ALL         : L' + lineOf(src.indexOf('var LIVE_ALL')));
console.log('function liveAllWatch: L' + lineOf(src.indexOf('function liveAllWatch')));
console.log('function liveAllJump : L' + lineOf(src.indexOf('function liveAllJump')));
console.log('function liveAllReload: L' + lineOf(src.indexOf('function liveAllReload')));
console.log('boot() 里 liveAllWatch(): L' + lineOf(src.indexOf('liveAllWatch();   // 全站直播')));
console.log('liveWatch readyState 判定: L' + lineOf(src.indexOf('LIVE.es.readyState !== 2')));
console.log('liveAllWatch 的 es 守卫  : L' + lineOf(src.indexOf('LIVE_ALL.es && LIVE_ALL.es.readyState !== 2')));
console.log('liveAllWatch 的 onerror  : L' + lineOf(src.indexOf('LIVE_ALL.es.onerror')));
console.log('liveAllFlush             : L' + lineOf(src.indexOf('function liveAllFlush')));
console.log('aiGenerate 调 liveAppend : ' + (src.indexOf('liveAppend([nd])') > 0 ? 'L' + lineOf(src.indexOf('liveAppend([nd])')) : '未找到'));
console.log('旧单节点调用 liveAppend(nd); 残留: ' + (src.indexOf('liveAppend(nd);') >= 0));
console.log('liveAppend 定义次数      :', (src.match(/function liveAppend\s*\(/g) || []).length,
  '→ 行号', (src.match(/function liveAppend\s*\(/g) || []).map((_, i) => {
    let p = -1; for (let k = 0; k <= i; k++) p = src.indexOf('function liveAppend(', p + 1); return lineOf(p);
  }).join(', '));

/* ---------- 桩 ---------- */
const esList = [];
class FakeEventSource {
  constructor(url) { this.url = url; this.readyState = 1; this.onmessage = null; this.closed = false; esList.push(this); }
  close() { this.closed = true; this.readyState = 2; }
  emit(obj) { if (this.onmessage) this.onmessage({ data: JSON.stringify(obj) }); }
}

const S = { doc: { id: 'docA', version: 3, nodes: [] }, dirty: false };
const fetched = [];   // apiGetDoc 调用记录
const setDocs = [];   // setDoc 调用记录 [id, opts]
const appended = [];  // liveAppend 调用记录（参数原样）
const toasts = [];    // toast 调用记录 [level, msg]

function apiGetDoc(id) {
  fetched.push(id);
  return Promise.resolve({ id: id, name: (id === 'docB' ? '雪山简笔' : '新画'), version: 1, nodes: [] });
}
function setDoc(d, opts) { setDocs.push([d.id, opts]); S.doc = d; }
function liveAppend(nodes) { appended.push(nodes); }
function toast(m, lv) { toasts.push([lv || '', m]); }

// 接管 setTimeout：liveAllJump 里的 15s 超时兜底别真等 15 秒，攒起来手动触发
const timers = [];
const realSetTimeout = global.setTimeout;
global.setTimeout = function (fn, ms) { timers.push({ fn: fn, ms: ms }); return 0; };

const api = new Function('API', 'S', 'apiGetDoc', 'setDoc', 'liveAppend', 'toast', 'EventSource',
  "'use strict';\n" + liveBlock + '\n' + liveAllBlock +
  '\nreturn { LIVE: LIVE, liveWatch: liveWatch, LIVE_ALL: LIVE_ALL, liveAllWatch: liveAllWatch, liveAllJump: liveAllJump, liveAllReload: liveAllReload };'
)('/api/design', S, apiGetDoc, setDoc, liveAppend, toast, FakeEventSource);

const tick = () => new Promise((r) => setImmediate(r));
let pass = 0, fail = 0;
function chk(name, ok, detail) {
  if (ok) { pass++; console.log('  PASS  ' + name + (detail ? '  — ' + detail : '')); }
  else { fail++; console.log('  FAIL  ' + name + (detail ? '  — ' + detail : '')); }
}

(async function main() {
  console.log('\n==== 1) liveAllWatch() 订阅 ====');
  api.liveAllWatch();
  chk('订阅 URL = API + /live', esList.length === 1 && esList[0].url === '/api/design/live', esList.map((e) => e.url).join(','));
  chk('重复调用 liveAllWatch() 不重复建连接', (api.liveAllWatch(), esList.length === 1));
  const all = esList[0];

  console.log('\n==== 2) doc_created → 自动跳转（replay:false） ====');
  all.emit({ type: 'hello' });
  all.emit({ type: 'doc_created', doc_id: 'docB', name: '雪山简笔' });
  chk('doc_created 立即调 apiGetDoc("docB")', fetched.length === 1 && fetched[0] === 'docB', 'fetched=' + JSON.stringify(fetched));
  chk('doc_created 当下还没 setDoc（异步拉文档）', setDocs.length === 0);
  await tick(); await tick();
  chk('拉回文档后 setDoc("docB", {replay:false})', setDocs.length === 1 && setDocs[0][0] === 'docB' && setDocs[0][1] && setDocs[0][1].replay === false,
    JSON.stringify(setDocs));
  chk('S.doc 已切到 docB', S.doc.id === 'docB');

  console.log('\n==== 3) nodes 事件（同一 doc）→ liveAppend ====');
  all.emit({ type: 'nodes', doc_id: 'docB', nodes: [{ id: 'n1', type: 'LINE' }] });
  chk('同一 doc 的 nodes → liveAppend 被调 1 次', appended.length === 1, 'appended[0]=' + JSON.stringify(appended[0]));
  chk('传给 liveAppend 的是「节点数组」(liveAppend 的 2175 行版本吃数组)', Array.isArray(appended[0]) && appended[0].length === 1);
  all.emit({ type: 'nodes', doc_id: 'docZZZ', nodes: [{ id: 'x1' }] });
  chk('别的 doc 的 nodes → 不调 liveAppend', appended.length === 1);
  all.emit({ type: 'nodes', nodes: [{ id: 'no-doc-id' }] });
  chk('nodes 缺 doc_id → 被丢弃（全站频道后端必然带 doc_id，此条仅记录行为）', appended.length === 1);

  console.log('\n==== 4) doc_saved：version 相同不刷新 / 不同才刷新 ====');
  const beforeFetch = fetched.length, beforeSet = setDocs.length;
  all.emit({ type: 'doc_saved', doc_id: 'docB', version: 1 });   // S.doc.version 也是 1
  await tick();
  chk('doc_saved 同 version → 不拉文档、不 setDoc', fetched.length === beforeFetch && setDocs.length === beforeSet,
    'fetched=' + fetched.length + ' setDocs=' + setDocs.length);
  all.emit({ type: 'doc_saved', doc_id: 'docB', version: 2 });
  await tick(); await tick();
  chk('doc_saved version 变了 → liveAllReload → apiGetDoc + setDoc(replay:false)',
    fetched.length === beforeFetch + 1 && setDocs.length === beforeSet + 1 && setDocs[setDocs.length - 1][1].replay === false,
    JSON.stringify(setDocs[setDocs.length - 1]));

  console.log('\n==== 5) S.dirty 为真：不强跳，只 toast ====');
  S.doc = { id: 'docA', version: 3, nodes: [] };
  S.dirty = true;
  const beforeSet2 = setDocs.length, beforeToast = toasts.length;
  all.emit({ type: 'doc_created', doc_id: 'docC', name: '新画' });
  await tick(); await tick();
  chk('dirty 时 doc_created → 不 setDoc', setDocs.length === beforeSet2);
  chk('dirty 时 doc_created → 一条 warn toast', toasts.length === beforeToast + 1 && toasts[toasts.length - 1][0] === 'warn', JSON.stringify(toasts[toasts.length - 1]));

  console.log('\n==== 6) 【发现】dirty 时后续每笔 nodes 都会再 toast 一次 ====');
  const t0 = toasts.length;
  all.emit({ type: 'nodes', doc_id: 'docC', nodes: [{ id: 'c1' }] });
  all.emit({ type: 'nodes', doc_id: 'docC', nodes: [{ id: 'c2' }] });
  all.emit({ type: 'nodes', doc_id: 'docC', nodes: [{ id: 'c3' }] });
  chk('dirty 时 3 笔 nodes → toast 多出 ' + (toasts.length - t0) + ' 条（预期 ≤1，实际逐笔刷屏）', toasts.length - t0 <= 1,
    '新增 toast=' + (toasts.length - t0));
  S.dirty = false;

  console.log('\n==== 7) 跳转在途（apiGetDoc 未返回）期间来的 nodes 应缓冲补上（修后） ====');
  S.doc = { id: 'docA', version: 3, nodes: [] };
  const beforeApp = appended.length, beforeSet3 = setDocs.length;
  all.emit({ type: 'doc_created', doc_id: 'docD', name: '新画D' });
  all.emit({ type: 'nodes', doc_id: 'docD', nodes: [{ id: 'd1' }] });   // 同步紧跟：jumping 在途 → 进 LIVE_ALL.pending
  all.emit({ type: 'nodes', doc_id: 'docD', nodes: [{ id: 'd2' }] });
  await tick(); await tick();
  const lastApp = appended[appended.length - 1];
  chk('跳转期间 nodes → 缓冲后补调 liveAppend（不漏笔）', appended.length > beforeApp && Array.isArray(lastApp) && lastApp.length === 2,
    'appended 增量=' + (appended.length - beforeApp) + '，补上的笔数=' + (Array.isArray(lastApp) ? lastApp.length : '-') + '（setDoc 成功=' + (setDocs.length > beforeSet3) + '）');

  console.log('\n==== 7b) liveAllJump 的 15s 超时兜底（跳转卡死时清 pending、解除占用、可重试） ====');
  const tBeforeJump = timers.length;
  all.emit({ type: 'doc_created', doc_id: 'docTO', name: '超时测试' });
  chk('liveAllJump 排了一个 15000ms 的兜底定时器', timers.length === tBeforeJump + 1 && timers[timers.length - 1].ms === 15000,
    '前一次=' + tBeforeJump + ' 后=' + timers.length + ' ms=' + (timers.length ? timers[timers.length - 1].ms : '-'));
  all.emit({ type: 'nodes', doc_id: 'docTO', nodes: [{ id: 'to1' }] });   // 在途 → 进 pending
  chk('在途时 pending 里有 1 笔', (api.LIVE_ALL.pending['docTO'] || []).length === 1);
  timers[timers.length - 1].fn();   // 手动触发超时（apiGetDoc 一直没回来）
  chk('超时后 jumping 解除、pending 清空', api.LIVE_ALL.jumping === '' && !api.LIVE_ALL.pending['docTO']);
  const fBefore = fetched.length;
  all.emit({ type: 'nodes', doc_id: 'docTO', nodes: [{ id: 'to2' }] });   // 占用解除后再来 nodes → 应重新尝试跳转
  chk('超时后再来 nodes → 重新尝试 liveAllJump（apiGetDoc 再调一次）', fetched.length === fBefore + 1, 'fetched=' + fetched.length);
  await tick(); await tick();

  console.log('\n==== 7c) pending 缓冲上限 500 笔（防无限堆积） ====');
  S.doc = { id: 'docA', version: 3, nodes: [] };
  const beforeCap = appended.length;
  all.emit({ type: 'doc_created', doc_id: 'docCap', name: '上限测试' });
  for (let k = 0; k < 520; k++) all.emit({ type: 'nodes', doc_id: 'docCap', nodes: [{ id: 'cap' + k }] });
  chk('pending 上限 500（520 笔只留最后 500 笔）', (api.LIVE_ALL.pending['docCap'] || []).length === 500,
    'pending=' + (api.LIVE_ALL.pending['docCap'] || []).length);
  await tick(); await tick();
  const capApp = appended[appended.length - 1];
  chk('flush 后 liveAppend 收到 500 笔（封顶那批）', appended.length > beforeCap && Array.isArray(capApp) && capApp.length === 500,
    '补上的笔数=' + (Array.isArray(capApp) ? capApp.length : '-'));

  console.log('\n==== 8) liveWatch：readyState===2 重建连接 ====');
  api.liveWatch('docE');
  const es1 = esList[esList.length - 1];
  chk('liveWatch 建了 /docs/docE/live', es1.url === '/api/design/docs/docE/live', es1.url);
  const n1 = esList.length;
  api.liveWatch('docE');
  chk('连接健康(readyState=1) → 复用，不新建', esList.length === n1);
  es1.readyState = 2;   // 模拟连接已关（服务端重启 / 404 之后 EventSource 进入 CLOSED）
  api.liveWatch('docE');
  chk('readyState=2 → liveStop + 重建 EventSource', esList.length === n1 + 1 && es1.closed === true, 'esList=' + esList.length);

  console.log('\n==== 9) 全站直播连接 readyState=2 后应重建（修后） ====');
  chk('liveAllWatch 挂了 onerror 兜底（readyState=2 → 3s 后重连）', typeof all.onerror === 'function');
  const nAll = esList.filter((e) => e.url === '/api/design/live').length;
  api.LIVE_ALL.es.readyState = 2;
  api.liveAllWatch();
  const nAll2 = esList.filter((e) => e.url === '/api/design/live').length;
  chk('全站连接 CLOSED 后 liveAllWatch() 能重建（同 liveWatch 的修法）', nAll2 === nAll + 1,
    '/live 连接数 ' + nAll + ' → ' + nAll2);

  console.log('\n==== 10) doc_deleted ====');
  const tD = toasts.length;
  all.emit({ type: 'doc_deleted', doc_id: S.doc.id });
  chk('当前文档被删 → toast 提示', toasts.length === tD + 1, JSON.stringify(toasts[toasts.length - 1]));

  console.log('\n==== 结果：PASS ' + pass + ' / FAIL ' + fail + ' ====');
  process.exitCode = fail ? 2 : 0;
})().catch((e) => { console.error(e); process.exit(1); });
