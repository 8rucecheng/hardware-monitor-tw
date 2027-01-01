// 電腦硬體監控工具 — 前端主程式
import {
  fmtBytes, fmtRate, fmtBits, fmtDuration, fmtClock, fmtNum, fmtSensor, fmtTime, esc, fmtDecBytes,
} from './format.js';
import { LineChart, chartBox, invalidateTheme, cssColor } from './chart.js';

const APP_ID = 'hwmonitor-tw';
// 此網頁需要的最低後端版本（monitor/app.py 的 VERSION）。後端 API 有新增時才需要調高；
// 原始碼執行時網頁檔會先更新，後端較舊時會顯示「請重新啟動」提示列
const CLIENT_VERSION = '1.10.3';
const verTuple = v => String(v || '0').split('.').map(n => parseInt(n, 10) || 0);
const verLess = (a, b) => {
  const x = verTuple(a), y = verTuple(b);
  for (let i = 0; i < Math.max(x.length, y.length); i++) if ((x[i] || 0) !== (y[i] || 0)) return (x[i] || 0) < (y[i] || 0);
  return false;
};
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const PALETTE = ['#e8590c', '#1c7ed6', '#2f9e44', '#ae3ec9', '#f59f00', '#0ca678', '#d6336c', '#4263eb',
  '#74b816', '#f76707', '#15aabf', '#7048e8', '#e64980', '#5c940d'];
const TABS = ['perf', 'temps', 'fans', 'disks', 'sources'];
const SRC_LABEL = { system: 'Windows', smart: 'SMART', nvml: 'NVML', hwinfo: 'HWiNFO', lhm: 'LHM', acpi: 'ACPI', battery: '電池', hpwmi: 'HP BIOS' };

const store = { t: [], v: {}, interval: 1 };
const S = {
  status: null, metaVersion: -1, sensors: {}, hw: {}, hwList: [], aliases: {}, lastSeq: -1, stats: {},
  statsSince: 0, capacity: 3600, connected: false, paused: false, disks: [], diskSettings: {},
  tab: TABS.includes(pref('tab', 'perf')) ? pref('tab', 'perf') : 'perf',   // 已移除的頁籤（例如感測器）改回效能頁
  win: +pref('win', 300), perfSel: pref('perfSel', 'cpu0'),
  tempSel: JSON.parse(pref('tempSel', 'null')), fanSel: JSON.parse(pref('fanSel', 'null')),
  cpuView: pref('cpuView', 'total'), pid: null, summary: pref('summary', '0') === '1',
  sumTab: pref('sumTab', 'summary'),
};

function pref(k, d) { try { const v = localStorage.getItem('hwm.' + k); return v == null ? d : v; } catch { return d; } }
// 外觀偏好同時存到監控程式的設定檔（settings.json 的 ui）：換連接埠、瀏覽器清除網站資料後仍記得上次的狀態
const UI_KEYS = ['theme', 'tab', 'win', 'perfSel', 'cpuView', 'summary', 'sumTab', 'tempSel', 'fanSel', 'fcIdle'];
const uiPending = {};
function setPref(k, v) {
  const s = typeof v === 'string' ? v : JSON.stringify(v);
  try { localStorage.setItem('hwm.' + k, s); } catch { /* 忽略 */ }
  if (UI_KEYS.includes(k)) {
    uiPending[k] = s;
    clearTimeout(setPref.h);
    setPref.h = setTimeout(() => flushUiPrefs(), 600);
  }
}
function flushUiPrefs(keepalive = false) {
  const body = { ...uiPending };
  for (const k of Object.keys(uiPending)) delete uiPending[k];
  if (!Object.keys(body).length) return;
  fetch('/api/settings', { method: 'POST', keepalive, headers: { 'Content-Type': 'application/json', 'X-Requested-With': APP_ID },
    body: JSON.stringify({ ui: body }) }).catch(() => {});
}
// 網頁開啟時以設定檔裡的偏好為準；設定檔還沒有（從舊版升級）時，把瀏覽器裡的偏好寫進設定檔
function adoptServerPrefs(st) {
  const ui = st && st.settings && st.settings.ui;
  if (!ui || !Object.keys(ui).length) {
    for (const k of UI_KEYS) { const v = pref(k, null); if (v != null) uiPending[k] = v; }
    flushUiPrefs();
    return;
  }
  for (const k of UI_KEYS) if (typeof ui[k] === 'string') { try { localStorage.setItem('hwm.' + k, ui[k]); } catch { /* 忽略 */ } }
  const json = (k) => { try { return JSON.parse(pref(k, 'null')); } catch { return null; } };
  S.tab = TABS.includes(pref('tab', 'perf')) ? pref('tab', 'perf') : 'perf';
  S.win = +pref('win', 300) || 300;
  S.perfSel = pref('perfSel', 'cpu0');
  S.tempSel = json('tempSel');
  S.fanSel = json('fanSel');
  S.cpuView = pref('cpuView', 'total');
  S.summary = pref('summary', '0') === '1';
  S.sumTab = pref('sumTab', 'summary');
  applyTheme();
  $('#winSel').value = String(S.win);
  $('#sumWin').value = String(S.win);
}
// 關閉視窗前把還沒送出的偏好送出
window.addEventListener('pagehide', () => flushUiPrefs(true));

const api = {
  get: url => fetch(url, { cache: 'no-store' }).then(r => { if (!r.ok) throw new Error(r.status); return r.json(); }),
  post: (url, body) => fetch(url, {
    method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Requested-With': APP_ID },
    body: JSON.stringify(body || {}),
  }).then(r => r.json()),
};

function toast(msg, ms = 2600) {
  const t = $('#toast');
  t.textContent = msg;
  t.classList.add('show');
  clearTimeout(toast.h);
  toast.h = setTimeout(() => t.classList.remove('show'), ms);
}

// ------------------------------------------------------------------ 資料存取
const A = key => S.aliases[key];
function series(id) { return id ? store.v[id] : null; }
function cur(id) {
  const V = series(id);
  if (!V) return null;
  for (let i = V.length - 1; i >= Math.max(0, V.length - 3); i--) if (V[i] != null) return V[i];
  return null;
}
function tEnd() { return store.t.length ? store.t[store.t.length - 1] : Date.now() / 1000; }
function hasData(id) { return !!S.stats[id]; }
// 風扇是否轉動過（從統計開始以來最大值 > 0）
function isSpinning(id) { const st = S.stats[id]; return !!st && st[1] > 0; }
// 風扇頁要列出的風扇：轉動過的，以及所有顯示卡風扇（顯示卡低溫時停轉是正常的，0 RPM 不代表沒接風扇）
function isFanShown(s) { return isSpinning(s.id) || S.hw[s.hw]?.type === 'gpu'; }
function sensorsOf(hwId) { return Object.values(S.sensors).filter(s => s.hw === hwId); }
function hwOfSensor(id) { const s = S.sensors[id]; return s ? S.hw[s.hw] : null; }

async function refreshStatus() {
  const st = await api.get('/api/status');
  const restarted = S.pid && st.pid !== S.pid;   // 伺服器已重新啟動（例如換成新版）
  S.pid = st.pid;
  S.status = st;
  store.interval = st.interval;
  S.capacity = st.capacity;
  $('#hostName').textContent = st.computer ? '— ' + st.computer : '';
  $('#adminBanner').hidden = st.admin || sessionStorage.getItem('hwm.bannerClosed') === '1';
  S.backendOld = verLess(st.version, CLIENT_VERSION);
  $('#updateBanner').hidden = !S.backendOld;
  if (S.backendOld) {
    $('#updateText').textContent = `執行中的監控程式是舊版（${st.version}），新功能需要重新啟動程式後才能使用。`;
  }
  // 超過保留歷史長度的時間範圍不能選
  $$('#winSel option, #sumWin option').forEach(o => { o.disabled = +o.value > st.capacity * st.interval + 1; });
  if (restarted) {
    await registerWindow();   // 新的後端不認得這個視窗，重新登記（後端會依目前的模式套用透明度）
    updateOpacityUI();
    await reloadAll();
    // 視窗本身沒有關閉，置頂狀態仍在；這裡只同步按鈕顯示
    if (st.settings && st.settings.always_on_top && !S.topmost) applyTopmost(true);
  }
  return st;
}

async function refreshMeta() {
  const m = await api.get('/api/meta');
  S.metaVersion = m.version;
  S.sensors = Object.fromEntries(m.sensors.map(s => [s.id, s]));
  S.hw = Object.fromEntries(m.hardware.map(h => [h.id, h]));
  S.hwList = m.hardware;
  S.aliases = m.aliases;
  // 已移除的感測器（例如拔掉的外接硬碟）：丟掉舊資料，之後同一編號接上別顆磁碟時不會混在一起
  for (const id of Object.keys(store.v)) if (!S.sensors[id]) delete store.v[id];
  for (const s of m.sensors) if (!store.v[s.id]) store.v[s.id] = new Array(store.t.length).fill(null);
}

async function loadHistory() {
  const n = Math.min(S.capacity, Math.ceil(S.win / store.interval) + 5);
  const d = await api.get(`/api/data?since=-1&window=${n}`);
  store.t = d.t.slice();
  for (const id of Object.keys(store.v)) store.v[id] = d.v[id] ? d.v[id].slice() : new Array(d.t.length).fill(null);
  for (const id of Object.keys(d.v)) if (!store.v[id]) store.v[id] = d.v[id].slice();
  S.lastSeq = d.to;
  S.stats = d.stats;
  S.statsSince = d.stats_since;
  S.loadedSpan = n;
}

function appendData(d) {
  const k = d.t.length;
  if (!k) { S.stats = d.stats; return; }
  for (const id of Object.keys(d.v)) if (!store.v[id] && S.sensors[id]) store.v[id] = new Array(store.t.length).fill(null);
  for (const t of d.t) store.t.push(t);
  for (const [id, arr] of Object.entries(store.v)) {
    const col = d.v[id];
    for (let i = 0; i < k; i++) arr.push(col ? col[i] : null);
  }
  const max = S.capacity;
  if (store.t.length > max + 120) {
    const cut = store.t.length - max;
    store.t.splice(0, cut);
    for (const arr of Object.values(store.v)) arr.splice(0, cut);
  }
  S.lastSeq = d.to;
  S.stats = d.stats;
  S.statsSince = d.stats_since;
}

async function reloadAll() {
  store.t = []; store.v = {};
  S.lastSeq = -1;
  await refreshMeta();
  await loadHistory();
  rebuildAll();
}

async function refreshDisks() {
  try {
    const d = await api.get('/api/disks');
    S.disks = d.disks || [];
    S.diskSettings = d.settings || {};
  } catch { /* 忽略 */ }
}

// ------------------------------------------------------------------ 輪詢
let pollN = 0;
async function poll() {
  const started = performance.now();
  try {
    const d = await api.get(`/api/data?since=${S.lastSeq}&window=${S.capacity}`);
    if (d.to < S.lastSeq) {
      await reloadAll();
    } else {
      if (d.meta_version !== S.metaVersion) await refreshMeta();
      appendData(d);
    }
    setConn(true);
    pollN++;
    if (pollN % 5 === 0) refreshStatus().then(() => { if (S.tab === 'sources') renderSources(); }).catch(() => {});
    if (pollN % 5 === 1) refreshDisks().then(() => { if (S.tab === 'disks') updateDiskCards(); });
    if (d.meta_version !== S.lastBuiltMeta) { S.lastBuiltMeta = d.meta_version; onMetaChanged(); }
    if (!S.paused) renderTick();
  } catch (e) {
    setConn(false);
  }
  const iv = (store.interval || 1) * 1000;
  setTimeout(poll, Math.max(200, iv - (performance.now() - started)));
}

function setConn(ok) {
  if (ok === S.connected) return;
  S.connected = ok;
  const c = $('#conn');
  c.className = 'conn ' + (ok ? 'ok' : 'err');
  c.querySelector('span').textContent = ok ? '即時' : '連線中斷';
  const sc = $('#sumConn');
  sc.className = 'conn ' + (ok ? 'ok' : 'err');
  sc.title = ok ? '即時' : '連線中斷';
}

// ------------------------------------------------------------------ 介面骨架
function bindUI() {
  $$('#tabs button').forEach(b => b.onclick = () => switchTab(b.dataset.tab));
  $('#winSel').onchange = e => setWindow(+e.target.value);
  $('#topmostBtn').onclick = toggleTopmost;
  $('#sumTopmostBtn').onclick = toggleTopmost;
  $('#lockBtn').onclick = toggleLock;
  $('#sumLockBtn').onclick = toggleLock;
  bindOpacity();
  $('#summaryBtn').onclick = () => setSummary(true);
  $('#expandBtn').onclick = () => setSummary(false);
  $$('#sumTabs button').forEach(b => b.onclick = () => setSumTab(b.dataset.st));
  $('#sumWin').onchange = e => setWindow(+e.target.value);
  // 和工作管理員一樣：雙擊圖表即可收合成摘要；在摘要視窗的溫度、風扇頁雙擊圖表則展開
  for (const id of ['#perfDetail', '#tempsPane', '#fansPane']) {
    $(id).addEventListener('dblclick', e => { if (e.target.closest('.chart-canvas')) setSummary(!S.summary); });
  }
  $('#pauseBtn').onclick = () => {
    S.paused = !S.paused;
    $('#pauseBtn').classList.toggle('on', S.paused);
    $('#pauseIcon').setAttribute('d', S.paused ? 'M4 2.5l9 5.5-9 5.5z' : 'M4 3h3v10H4zM9 3h3v10H9z');
    toast(S.paused ? '已暫停圖表更新（資料仍持續記錄）' : '已繼續更新');
  };
  $('#themeBtn').onclick = () => {
    const order = ['auto', 'light', 'dark'];
    const curT = pref('theme', 'auto');
    const next = order[(order.indexOf(curT) + 1) % 3];
    setPref('theme', next);
    applyTheme();
    toast({ auto: '深淺色：跟隨系統', light: '深淺色：淺色', dark: '深淺色：深色' }[next]);
  };
  matchMedia('(prefers-color-scheme: dark)').addEventListener('change', () => { invalidateTheme(); renderTick(true); });
  $('#elevateBtn').onclick = elevate;
  $('#updateRestartBtn').onclick = restartBackend;
  $('#bannerClose').onclick = () => { sessionStorage.setItem('hwm.bannerClosed', '1'); $('#adminBanner').hidden = true; };
  $('#dailyHours').onchange = async e => {
    const v = +e.target.value;
    if (!(v > 0 && v <= 24)) return;
    await api.post('/api/settings', { daily_hours: v });
    toast('已更新推估條件，數秒後重新計算');
  };
}

function applyTheme() {
  const t = pref('theme', 'auto');
  if (t === 'auto') document.documentElement.removeAttribute('data-theme');
  else document.documentElement.setAttribute('data-theme', t);
  invalidateTheme();
  renderTick(true);
}

function switchTab(tab) {
  S.tab = tab;
  setPref('tab', tab);
  $$('#tabs button').forEach(b => b.classList.toggle('active', b.dataset.tab === tab));
  $$('.tab').forEach(s => s.classList.toggle('active', s.id === 'tab-' + tab));
  if (tab === 'disks') { buildDiskCards(); refreshDisks().then(updateDiskCards); }
  if (tab === 'sources') renderSources();
  if (tab === 'perf') buildPerf();
  if (tab === 'temps' || tab === 'fans') buildSensorPage(tab);
  renderTick(true);
}

async function setWindow(w) {
  S.win = w;
  setPref('win', String(w));
  $('#winSel').value = String(w);
  $('#sumWin').value = String(w);
  const need = Math.ceil(w / store.interval) + 5;
  if (need > (S.loadedSpan || 0) && store.t.length < need) {
    await loadHistory();
  }
  renderTick(true);
}

function onMetaChanged() {
  refreshDisks().then(() => { if (S.tab === 'disks') updateDiskCards(); });   // 插拔磁碟：健康度、容量與磁碟健康頁立即跟上
  if (S.summary) { buildSummary(); if (S.sumTab === 'summary') return; }
  if (S.tab === 'perf' && !S.summary) buildPerf();
  if (S.tab === 'temps' || S.tab === 'fans') buildSensorPage(S.tab);
}

function rebuildAll() {
  if (S.summary) { buildSummary(); if (S.sumTab === 'summary') return; }
  if (S.tab === 'perf' && !S.summary) buildPerf();
  if (S.tab === 'temps' || S.tab === 'fans') buildSensorPage(S.tab);
  if (S.tab === 'disks') buildDiskCards();
  if (S.tab === 'sources') renderSources();
}

let lastRender = 0;
function renderTick(force) {
  const now = performance.now();
  if (!force && now - lastRender < 150) return;
  lastRender = now;
  if (S.summary && S.sumTab === 'summary') renderSummary();
  else if (S.tab === 'perf' && !S.summary) renderPerf();
  else if ((S.tab === 'temps' || S.tab === 'fans') && sensorPages[S.tab]) sensorPages[S.tab].update(tEnd());
}

// ================================================================== 硬體重點資訊頁（程式內部代號 perf）
const perf = { items: [], detail: null };

/**
 * 效能頁左側與摘要介面的項目（兩邊共用同一份清單與卡片樣式）。
 * 順序依使用者拖曳過的順序排列。
 */
function perfEntries() {
  const list = [];
  const hw = S.hwList;
  const own = h => ['system', 'smart', 'nvml'].includes(h.source);
  const cpu = hw.find(h => h.id === 'cpu0');
  if (cpu) list.push({ id: 'cpu0', kind: 'cpu', hw: cpu });
  const mem = hw.find(h => h.id === 'mem');
  if (mem) list.push({ id: 'mem', kind: 'memory', hw: mem });
  hw.filter(h => h.type === 'disk' && own(h) && /^disk\d+$/.test(h.id))
    .sort((a, b) => a.order - b.order).forEach(h => list.push({ id: h.id, kind: 'disk', hw: h }));
  hw.filter(h => h.type === 'gpu' && /^gpu\d+$/.test(h.id)).forEach(h => list.push({ id: h.id, kind: 'gpu', hw: h }));
  hw.filter(h => h.type === 'battery' && /^bat\d+$/.test(h.id)).forEach(h => list.push({ id: h.id, kind: 'battery', hw: h }));
  hw.filter(h => h.type === 'network' && h.id.startsWith('net:'))
    .forEach(h => list.push({ id: h.id, kind: 'network', hw: h }));
  // 套用使用者拖曳調整過的順序；新出現的項目（例如新插上的磁碟）排在最後
  const order = savedOrder();
  if (order.length) {
    const pos = id => { const i = order.indexOf(id); return i < 0 ? 1e6 : i; };
    list.forEach((e, i) => { e.dflt = i; });
    list.sort((a, b) => (pos(a.id) - pos(b.id)) || (a.dflt - b.dflt));
  }
  return list;
}

// ---------------------------------------------------------------- 項目順序與介面鎖定
function savedOrder() { return (S.status && S.status.settings && S.status.settings.perf_order) || []; }
function isLocked() { return !!(S.status && S.status.settings && S.status.settings.ui_locked); }

function saveOrder(ids) {
  // 目前沒有顯示的項目（例如拔掉的磁碟）接在後面保留，重新出現時不會跑到最前面；已移除的卡片（@temps、board）不保留
  const keep = savedOrder().filter(id => !ids.includes(id) && !id.startsWith('@') && id !== 'board');
  const merged = ids.length ? [...ids, ...keep] : [];
  if (S.status) S.status.settings.perf_order = merged;
  api.post('/api/settings', { perf_order: merged }).catch(() => toast('順序儲存失敗'));
}

const drag = { id: null, container: null, target: null, before: false };

function clearDropMarks(container) {
  $$('.drop-top,.drop-bottom,.drop-left,.drop-right', container)
    .forEach(x => x.classList.remove('drop-top', 'drop-bottom', 'drop-left', 'drop-right'));
}

/**
 * 讓清單項目可以拖曳排序（介面鎖定時停用）。
 * items：[{ id, el }]，順序即目前顯示順序；rebuild：放開後重建畫面
 */
function attachReorder(container, items, rebuild) {
  const locked = isLocked();
  container.classList.toggle('reorderable', !locked);
  for (const { id, el } of items) {
    el.draggable = !locked;
    if (locked) continue;
    el.addEventListener('dragstart', e => {
      drag.id = id; drag.container = container; drag.target = null;
      e.dataTransfer.effectAllowed = 'move';
      e.dataTransfer.setData('text/plain', id);
      el.classList.add('dragging');
    });
    el.addEventListener('dragend', () => {
      el.classList.remove('dragging');
      clearDropMarks(container);
      drag.id = null;
    });
    el.addEventListener('dragover', e => {
      if (!drag.id || drag.container !== container || drag.id === id) return;
      e.preventDefault();
      e.dataTransfer.dropEffect = 'move';
      const r = el.getBoundingClientRect();
      // 同一列還有其他項目（摘要介面多欄排列）時依左右判斷，否則依上下判斷
      const row = items.some(x => x.el !== el && Math.abs(x.el.getBoundingClientRect().top - r.top) < 4);
      const before = row ? e.clientX < r.left + r.width / 2 : e.clientY < r.top + r.height / 2;
      clearDropMarks(container);
      el.classList.add(row ? (before ? 'drop-left' : 'drop-right') : (before ? 'drop-top' : 'drop-bottom'));
      drag.target = id; drag.before = before;
    });
    el.addEventListener('drop', e => {
      if (!drag.id || drag.container !== container || !drag.target) return;
      e.preventDefault();
      const ids = items.map(x => x.id).filter(x => x !== drag.id);
      let at = ids.indexOf(drag.target);
      if (!drag.before) at += 1;
      ids.splice(at, 0, drag.id);
      clearDropMarks(container);
      saveOrder(ids);
      rebuild();
      renderTick(true);
    });
  }
}

async function toggleLock() {
  const on = !isLocked();
  if (S.status) S.status.settings.ui_locked = on;
  updateLockButtons();
  if (S.summary) buildSummary(); else if (S.tab === 'perf') buildPerfList();
  renderTick(true);
  try {
    await api.post('/api/settings', { ui_locked: on });
    toast(on ? '介面已鎖定：項目順序與摘要視窗位置不會再被改動' : '介面已解鎖：可以拖曳項目調整順序');
  } catch {
    toast('設定失敗');
  }
}

function updateLockButtons() {
  const on = isLocked();
  $$('.lock-btn').forEach(b => {
    b.classList.toggle('is-on', on);
    b.setAttribute('aria-pressed', on ? 'true' : 'false');
    b.title = on ? '介面鎖定：開啟（按一下解鎖）' : '介面鎖定：關閉（按一下鎖定項目順序）';
  });
}

function buildPerf() {
  buildPerfList();
  buildPerfDetail();
}

function sideColor(kind) {
  return cssColor({ cpu: '--c-cpu', memory: '--c-mem', disk: '--c-disk', gpu: '--c-gpu', network: '--c-net', battery: '--c-bat' }[kind] || '--accent');
}

function buildPerfList() {
  const el = $('#perfList');
  for (const it of perf.items) it.chart && it.chart.destroy();
  el.innerHTML = '';
  const entries = perfEntries();
  perf.sig = entriesSig(entries);
  if (!entries.find(e => e.id === S.perfSel)) S.perfSel = entries[0] ? entries[0].id : null;
  perf.items = entries.map(e => {
    const d = document.createElement('div');
    d.className = 'side-item' + (e.id === S.perfSel ? ' active' : '');
    d.onclick = () => {
      S.perfSel = e.id; setPref('perfSel', e.id);
      $$('.side-item', el).forEach(x => x.classList.toggle('active', x === d));
      buildPerfDetail();
      renderTick(true);
    };
    el.appendChild(d);
    return { ...e, ...buildCard(e, d) };
  });
  attachReorder(el, perf.items.map(it => ({ id: it.id, el: it.el })), buildPerfList);
  if (!isLocked()) {
    // 未鎖定時的操作提示；調整過順序才顯示「還原預設順序」
    const foot = document.createElement('div');
    foot.className = 'side-foot';
    foot.innerHTML = `<span>拖曳項目可調整順序</span>${savedOrder().length ? '<button class="link" type="button">還原預設順序</button>' : ''}`;
    const reset = $('button', foot);
    if (reset) reset.onclick = () => { saveOrder([]); buildPerfList(); renderTick(true); toast('已還原預設順序'); };
    el.appendChild(foot);
  }
}

/** 卡片清單的識別字串：項目或走勢圖的資料來源改變（例如勾選了別的感測器）時要重建卡片 */
function entriesSig(entries) { return entries.map(e => e.id + ':' + sideSeries(e).join(',')).join('|'); }

function sideSeries(e) {
  switch (e.kind) {
    case 'cpu': return [A('cpu0.usage')].filter(Boolean);
    case 'memory': return [A('mem.usage')].filter(Boolean);
    case 'disk': return [A(`${e.id}.read`), A(`${e.id}.write`)].filter(Boolean);
    case 'gpu': return [A(`${e.id}.usage`)].filter(Boolean);
    case 'network': return [A(`${e.id}.recv`), A(`${e.id}.send`)].filter(Boolean);
    case 'battery': return [A(`${e.id}.charge`)].filter(Boolean);
    default: return [];
  }
}

function allOfKind(kind) {
  return Object.values(S.sensors).filter(s => s.kind === kind)
    .sort((a, b) => (S.hw[a.hw]?.order ?? 999) - (S.hw[b.hw]?.order ?? 999));
}

function fmtTemp(v) { return v == null ? '—' : v.toFixed(0) + ' °C'; }

// ---------------------------------------------------------------- 感測器 → 卡片的對應
// 「溫度」「風扇」頁籤勾選的感測器，依所屬硬體顯示在對應卡片的右側；
// 主機板上與 CPU 有關的讀數（CPU、CPU Socket、CPU Fan、水冷幫浦）歸到 CPU；
// 其餘主機板讀數（系統溫度、VRM、晶片組、機殼風扇…）與對不上其他卡片的感測器歸到「記憶體」
const OTHER_CARD = 'mem';
const CPU_ON_BOARD = /^(cpu|pump|aio|w_?pump|water)|\bpump\b/i;
const sensorCard = { v: -1, map: {} };

function cardOf(id) {
  if (sensorCard.v !== S.metaVersion) { sensorCard.v = S.metaVersion; sensorCard.map = {}; }
  if (!(id in sensorCard.map)) sensorCard.map[id] = findCard(S.sensors[id]);
  return sensorCard.map[id];
}

function findCard(s) {
  const h = s && S.hw[s.hw];
  if (!h) return null;
  if (/^(cpu0|mem|disk\d+|gpu\d+|bat\d+)$/.test(h.id)) return h.id;   // 本工具自己讀到的硬體
  const norm = x => String(x || '').toLowerCase().replace(/\(r\)|\(tm\)|[^a-z0-9]/g, '');
  const ownOf = (type, re) => S.hwList.filter(x => x.type === type && re.test(x.id));
  switch (h.type) {
    case 'cpu': return S.hw.cpu0 ? 'cpu0' : OTHER_CARD;
    case 'memory': return OTHER_CARD;
    case 'disk': {
      const hit = ownOf('disk', /^disk\d+$/).find(d => d.name && norm(h.name).includes(norm(d.name)));
      return hit ? hit.id : OTHER_CARD;
    }
    case 'gpu': {
      const gpus = ownOf('gpu', /^gpu\d+$/);
      const same = gpus.filter(g => norm(h.name).includes(norm(g.name)) || norm(g.name).includes(norm(h.name)));
      if (same.length > 1) {
        // 同型號多張顯示卡：依同一個資料來源中出現的順序對應
        const peers = S.hwList.filter(x => x.type === 'gpu' && x.source === h.source && norm(x.name) === norm(h.name));
        return (same[peers.indexOf(h)] || same[0]).id;
      }
      if (same.length === 1) return same[0].id;
      return gpus.length === 1 ? gpus[0].id : OTHER_CARD;
    }
    default: return CPU_ON_BOARD.test(s.name) && S.hw.cpu0 ? 'cpu0' : OTHER_CARD;
  }
}

/** 溫度頁、風扇頁目前勾選的感測器（從沒調整過時使用預設勾選） */
function selOf(kind) {
  const key = kind === 'temperature' ? 'tempSel' : 'fanSel';
  return (S[key] || defaultSel(kind)).filter(id => S.sensors[id]);
}

// 與溫度／風扇頁表格相同的排序：CPU 溫度、CPU、主機板、其他
function sensorRank(s) {
  return s.id === A('cpu.temp') ? 0 : S.hw[s.hw]?.type === 'cpu' ? 1 : S.hw[s.hw]?.type === 'motherboard' ? 2 : 3;
}

function cardSensors(cardId, kind) {
  const order = allOfKind(kind).map(s => s.id);
  return selOf(kind).filter(id => hasData(id) && cardOf(id) === cardId)
    .sort((a, b) => (sensorRank(S.sensors[a]) - sensorRank(S.sensors[b])) || (order.indexOf(a) - order.indexOf(b)));
}

// ---------------------------------------------------------------- 資訊卡片（效能頁側欄與摘要介面共用）
// 左：走勢圖，圖下方是次要資訊（硬體名稱、其他硬體資訊）
// 右：主要資訊（硬體種類、使用率／讀寫速度／網路速度、溫度、風扇轉速、健康度、容量使用率）
const ICON = {
  temp: '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"><path d="M6.5 9.2V3a1.5 1.5 0 0 1 3 0v6.2a3 3 0 1 1-3 0z"/><path d="M8 7v4.2"/></svg>',
  fan: '<svg viewBox="0 0 16 16" fill="currentColor"><circle cx="8" cy="8" r="1.4"/><path d="M8 6.3c-.6-2.2.2-4.3 2-4.3 1.6 0 2.1 1.9.6 3.3-.7.6-1.6 1-2.6 1zM9.7 8c2.2-.6 4.3.2 4.3 2 0 1.6-1.9 2.1-3.3.6-.6-.7-1-1.6-1-2.6zM8 9.7c.6 2.2-.2 4.3-2 4.3-1.6 0-2.1-1.9-.6-3.3.7-.6 1.6-1 2.6-1zM6.3 8C4.1 8.6 2 7.8 2 6c0-1.6 1.9-2.1 3.3-.6.6.7 1 1.6 1 2.6z"/></svg>',
  health: '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round"><path d="M8 14S2 10.4 2 6.2A3.2 3.2 0 0 1 8 4.6a3.2 3.2 0 0 1 6 1.6C14 10.4 8 14 8 14z"/></svg>',
  cap: '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5"><circle cx="8" cy="8" r="5.8"/><path d="M8 2.2V8h5.8" stroke-linejoin="round"/></svg>',
};
const MAX_ROWS = 4;   // 同一種讀數（溫度或風扇）在一張卡片上最多列幾行，其餘合併成「另 N 項」

function buildCard(e, root) {
  root.classList.add('hw-card');
  root.style.setProperty('--kc', sideColor(e.kind));
  root.innerHTML = `<div class="hc-chart"></div>
    <div class="hc-sec"><div class="hc-name"></div><div class="hc-extra"></div></div>
    <div class="hc-main"><div class="hc-head"><span class="hc-type"></span><span class="hc-val"></span></div><div class="hc-rows"></div></div>`;
  return {
    el: root, chart: new LineChart($('.hc-chart', root), sparkOpts(e)), rowSig: null, rowEls: [],
    f: { type: $('.hc-type', root), val: $('.hc-val', root), name: $('.hc-name', root), extra: $('.hc-extra', root), rows: $('.hc-rows', root) },
  };
}

function setText(el, txt, title) {
  if (el.textContent !== txt) el.textContent = txt;
  if (title !== undefined && el.title !== title) el.title = title;
}

function renderCard(c, te) {
  c.chart.draw(store, te, S.win);
  const info = cardInfo(c, c.cap);
  setText(c.f.type, info.type, info.type);
  const valHtml = info.vals.map(v => (Array.isArray(v) ? `<span><i>${esc(v[0])}</i>${esc(v[1])}</span>` : `<span>${esc(v)}</span>`)).join('');
  if (c.f.val.innerHTML !== valHtml) c.f.val.innerHTML = valHtml;
  const vcls = 'hc-val' + (info.vals.length > 1 ? ' multi' : '') + (info.cls ? ' ' + info.cls : '');
  if (c.f.val.className !== vcls) c.f.val.className = vcls;
  c.f.val.title = info.valTitle || '';
  setText(c.f.name, info.name, info.nameTitle || info.name);
  setText(c.f.extra, info.extra, info.extra);
  const sig = info.rows.map(r => r.key).join('|');
  if (sig !== c.rowSig) {
    c.rowSig = sig;
    c.f.rows.innerHTML = info.rows.map(r =>
      `<div class="hc-row"><i class="ic ic-${r.icon}">${ICON[r.icon] || ''}</i><span class="lb"></span><span class="vv"></span></div>`).join('');
    c.rowEls = $$('.hc-row', c.f.rows).map(el => ({ el, lb: $('.lb', el), vv: $('.vv', el) }));
  }
  info.rows.forEach((r, i) => {
    const x = c.rowEls[i];
    const cls = 'hc-row' + (r.cls ? ' ' + r.cls : '');
    if (x.el.className !== cls) x.el.className = cls;
    setText(x.lb, r.label);
    setText(x.vv, r.value);
    if (x.el.title !== (r.title || '')) x.el.title = r.title || '';
  });
}

function shortCpu(name) {
  return String(name || '').replace(/\((R|TM)\)/gi, '').replace(/\s+CPU\s*@.*$/i, '').replace(/\s+\d+-Core Processor$/i, '')
    .replace(/\s{2,}/g, ' ').trim();
}

/** 溫度、風扇讀數列（依「溫度」「風扇」頁籤的勾選） */
function sensorRows(cardId, warn, hot, cap = MAX_ROWS) {
  const rows = [];
  const add = (kind, icon, fmt, clsOf) => {
    const ids = cardSensors(cardId, kind);
    const shown = ids.length > cap ? ids.slice(0, cap - 1) : ids;
    for (const id of shown) {
      const s = S.sensors[id], h = S.hw[s.hw], v = cur(id);
      rows.push({ key: id, icon, label: s.name, value: fmt(v), cls: clsOf(v),
        title: `${s.name} — ${h ? h.name : s.hw} · ${SRC_LABEL[s.source] || s.source}` });
    }
    const rest = ids.slice(shown.length);
    if (rest.length) {
      const vals = rest.map(id => cur(id)).filter(v => v != null);
      rows.push({ key: kind + '+' + rest.length, icon, label: `另 ${rest.length} 項`,
        value: vals.length ? `最高 ${fmt(Math.max(...vals))}` : '—',
        cls: kind === 'temperature' && vals.length ? clsOf(Math.max(...vals)) : '',
        title: rest.map(id => `${S.sensors[id].name}：${fmt(cur(id))}`).join('\n') });
    }
  };
  add('temperature', 'temp', fmtTemp, v => tempCls(v, warn, hot));
  // CPU 風扇／水冷幫浦停轉時標紅；顯示卡風扇低負載時停轉是正常的
  add('fan', 'fan', v => (v == null ? '—' : `${fmtNum(v)} RPM`), v => (cardId === 'cpu0' && v === 0 ? 'bad' : ''));
  return rows;
}

/**
 * 卡片顯示的文字。type：硬體種類；vals：使用率／讀寫速度／網路速度；name、extra：圖下方的次要資訊；
 * rows：右側的溫度、風扇、健康度、容量使用率；cls：主要數值的警示色（warn / bad）
 */
function cardInfo(it, cap = MAX_ROWS) {
  const h = it.hw;
  const join = arr => arr.filter(Boolean).join(' · ');
  switch (it.kind) {
    case 'cpu': {
      const u = cur(A('cpu0.usage')), clk = cur(A('cpu0.clock')), p = cur(A('cpu.power'));
      return { type: 'CPU', vals: [fmtPct(u)], name: shortCpu(h.name), nameTitle: h.name,
        extra: join([clk != null ? fmtClock(clk) : '', p != null ? `${p.toFixed(0)} W` : '']),
        rows: sensorRows('cpu0', 80, 95, cap) };
    }
    case 'memory': {
      const u = cur(A('mem.used')), tot = cur(A('mem.total')), pct = cur(A('mem.usage'));
      return { type: '記憶體', vals: [fmtPct(pct)], cls: pct >= 90 ? 'warn' : '',
        name: join([h.info['類型'], h.info['速度']]) || '記憶體', nameTitle: h.info['模組'] || '',
        extra: `${u != null ? (u / 2 ** 30).toFixed(1) : '—'}／${tot != null ? (tot / 2 ** 30).toFixed(1) : '—'} GB`,
        rows: sensorRows('mem', 75, 90, cap) };
    }
    case 'disk': {
      const n = it.id.slice(4), letters = h.info['磁碟機代號'];
      const rd = cur(A(`${it.id}.read`)), wr = cur(A(`${it.id}.write`));
      const d = S.disks.find(x => x.hw === it.id);
      const rows = sensorRows(it.id, 60, 70, cap);
      if (d) {
        rows.push({ key: 'health', icon: 'health', label: '健康度',
          value: d.life != null ? `${d.life}%` : healthText(d.health),
          cls: d.health === 'bad' ? 'bad' : d.health === 'caution' ? 'warn' : '',
          title: `健康狀態：${healthText(d.health)}${d.life != null ? `，健康度 ${d.life}%` : ''}` });
        const sp = d.space;
        if (sp && sp.total) {
          const pct = sp.used / sp.total * 100;
          rows.push({ key: 'cap', icon: 'cap', label: '容量使用率', value: `${Math.round(pct)}%`,
            cls: pct >= 90 ? 'bad' : pct >= 80 ? 'warn' : '',
            title: `${fmtBytes(sp.used)}／${fmtBytes(sp.total)}，可用 ${fmtBytes(sp.total - sp.used)}（${sp.letters}）` });
        }
      }
      return { type: `磁碟 ${n}` + (letters && letters !== '—' ? ` (${letters})` : ''),
        vals: [['讀', fmtRate(rd)], ['寫', fmtRate(wr)]], valTitle: '讀取速度／寫入速度',
        name: h.name, extra: join([h.info['容量'], h.info['類型']]), rows };
    }
    case 'gpu': {
      const g = it.id, u = cur(A(`${g}.usage`)), pw = cur(A(`${g}.power`));
      const vu = cur(A(`${g}.vram_used`)), vt = cur(A(`${g}.vram_total`));
      return { type: `GPU ${g.slice(3)}`, vals: [fmtPct(u)], name: h.name,
        extra: join([vu != null ? `VRAM ${fmtBytes(vu)}${vt ? '／' + fmtBytes(vt, 0) : ''}` : '', pw != null ? `${pw.toFixed(0)} W` : '']),
        rows: sensorRows(g, 80, 90, cap) };
    }
    case 'battery': {
      const b = it.id, ch = cur(A(`${b}.charge`)), stt = cur(A(`${b}.state`)), hl = cur(A(`${b}.health`));
      const pw = batPower(b);
      const rows = sensorRows(b, 45, 55, cap);
      if (hl != null) {
        rows.push({ key: 'health', icon: 'health', label: '健康度', value: `${Math.round(hl)}%`,
          cls: hl < 60 ? 'bad' : hl < 80 ? 'warn' : '', title: '電池健康度：完全充電容量 ÷ 設計容量' });
      }
      const onAc = stt != null && (stt & 1);
      return { type: '電池', vals: [fmtPct(ch)], name: h.name,
        cls: ch == null || onAc ? '' : ch <= 10 ? 'bad' : ch <= 20 ? 'warn' : '',
        extra: join([batState(stt), pw ? `${pw.toFixed(1)} W` : '']), rows };
    }
    case 'network': {
      const sd = cur(A(`${it.id}.send`)), rv = cur(A(`${it.id}.recv`));
      return { type: h.info['類型'] || '網路', vals: [['↓', fmtBits(rv)], ['↑', fmtBits(sd)]], valTitle: '接收／傳送',
        name: h.info['介面卡名稱'] || h.name, extra: join([h.name, h.info['連線速度']]), rows: [] };
    }
    default: return { type: '', vals: [], name: '', extra: '', rows: [] };
  }
}

function sparkOpts(e) {
  const color = sideColor(e.kind);
  const opts = { spark: true, series: sideSeries(e).map((id, i) => ({ id, color, dash: i > 0, fill: i === 0 })) };
  if (['cpu', 'memory', 'gpu', 'battery'].includes(e.kind)) opts.yMax = 100;
  if (e.kind === 'network') opts.minTop = 100_000;
  if (e.kind === 'disk') { opts.binary = true; opts.minTop = 1024 * 1024; }
  return opts;
}

function renderPerf() {
  const te = tEnd();
  // 勾選的感測器或磁碟、網路介面卡改變時，卡片清單跟著重建
  if (entriesSig(perfEntries()) !== perf.sig) {
    buildPerfList();
    if (perf.detailId !== S.perfSel) buildPerfDetail();
  }
  for (const it of perf.items) renderCard(it, te);
  if (perf.detail && perf.detail.update) perf.detail.update(te);
}

function fmtPct(v) { return v == null ? '—' : Math.round(v) + '%'; }
function isAcpi(id) { return id && S.sensors[id] && S.sensors[id].source === 'acpi'; }

function buildPerfDetail() {
  if (perf.detail) (perf.detail.charts || []).forEach(c => c.destroy());
  const el = $('#perfDetail');
  el.innerHTML = '';
  const e = perfEntries().find(x => x.id === S.perfSel);
  perf.detailId = e ? e.id : null;
  if (!e) { perf.detail = null; return; }
  const builders = { cpu: buildCPU, memory: buildMem, disk: buildDisk, gpu: buildGPU, network: buildNet, battery: buildBattery };
  perf.detail = builders[e.kind](e.hw, el, e) || null;
}

function head(el, title, sub) {
  const h = document.createElement('div');
  h.className = 'd-head';
  h.innerHTML = `<h1>${esc(title)}</h1><div class="sub">${esc(sub || '')}</div>`;
  el.appendChild(h);
  return h;
}

function statsBlock(el, info) {
  const wrap = document.createElement('div');
  wrap.className = 'stats';
  wrap.innerHTML = `<div class="big-stats"></div><div class="kv"></div>`;
  el.appendChild(wrap);
  const kv = $('.kv', wrap);
  kv.innerHTML = Object.entries(info || {}).map(([k, v]) => `<div class="k">${esc(k)}:</div><div class="v">${esc(v)}</div>`).join('');
  const big = $('.big-stats', wrap);
  const cells = {};
  return {
    set(key, label, value, cls = '') {
      let c = cells[key];
      if (!c) {
        c = document.createElement('div');
        c.className = 'big-stat';
        c.innerHTML = `<div class="k">${esc(label)}</div><div class="v"></div>`;
        big.appendChild(c);
        cells[key] = c;
      }
      c.className = 'big-stat ' + cls;
      const v = $('.v', c);
      if (v.innerHTML !== value) v.innerHTML = value;
    },
    setInfo(info2) {
      kv.innerHTML = Object.entries(info2 || {}).map(([k, v]) => `<div class="k">${esc(k)}:</div><div class="v">${esc(v)}</div>`).join('');
    },
  };
}

function tempCls(v, warn = 75, hot = 90) { return v == null ? '' : v >= hot ? 'bad' : v >= warn ? 'warn' : ''; }

function noteEl(el, html) {
  const n = document.createElement('div');
  n.className = 'note';
  n.innerHTML = html;
  el.appendChild(n);
  $$('[data-goto]', n).forEach(a => a.onclick = ev => { ev.preventDefault(); switchTab(a.dataset.goto); });
  return n;
}

const pctFmt = v => Math.round(v) + '%';

// ---------------------------------------------------------------- CPU
function buildCPU(hw, el) {
  const charts = [];
  const c = cssColor('--c-cpu');
  head(el, 'CPU', hw.name);
  const tools = document.createElement('div');
  tools.className = 'd-tools';
  tools.innerHTML = `<div class="seg"><button data-v="total">整體使用率</button><button data-v="lp">邏輯處理器</button></div>`;
  el.appendChild(tools);
  $$('button', tools).forEach(b => {
    b.classList.toggle('active', b.dataset.v === S.cpuView);
    b.onclick = () => { S.cpuView = b.dataset.v; setPref('cpuView', S.cpuView); buildPerfDetail(); renderTick(true); };
  });
  if (S.cpuView === 'lp') {
    const lps = sensorsOf('cpu0').filter(s => /^lp\d+$/.test(s.role || '')).sort((a, b) => +a.role.slice(2) - +b.role.slice(2));
    const cols = Math.ceil(Math.sqrt(lps.length * 1.6));
    const grid = document.createElement('div');
    grid.className = 'lp-grid';
    grid.style.gridTemplateColumns = `repeat(${cols}, minmax(0, 1fr))`;
    el.appendChild(grid);
    for (const s of lps) {
      charts.push(chartBox(grid, { title: `CPU ${s.role.slice(2)}`, height: 70, yMax: 100, gridRows: 4, gridCols: 6,
        series: [{ id: s.id, color: c, label: '使用率' }], fmt: pctFmt }));
    }
  } else {
    charts.push(chartBox(el, { title: '% 使用率', height: 250, yMax: 100, series: [{ id: A('cpu0.usage'), color: c, label: '使用率' }], fmt: pctFmt }));
  }
  const row = document.createElement('div');
  row.className = 'row2';
  el.appendChild(row);
  charts.push(chartBox(row, { title: '速度', height: 120, minTop: 1000, series: [{ id: A('cpu0.clock'), color: c, label: '速度' }],
    fmt: v => fmtClock(v), axisFmt: v => fmtClock(v) }));
  const tid = A('cpu.temp');
  const acpi = isAcpi(tid);
  if (tid) {
    charts.push(chartBox(row, { title: acpi ? '溫度（ACPI 熱區，非 CPU 核心）' : `溫度（${S.sensors[tid].name}）`, height: 120, yMin: 'auto', minTop: 50,
      series: [{ id: tid, color: cssColor('--c-temp'), label: '溫度' }], fmt: v => v.toFixed(1) + ' °C', axisFmt: v => Math.round(v) + ' °C' }));
  }
  const pid = A('cpu.power');
  if (pid) {
    charts.push(chartBox(el, { title: 'CPU 封裝功耗', height: 90, minTop: 20, series: [{ id: pid, color: '#d4a017', label: '功耗' }],
      fmt: v => v.toFixed(1) + ' W', axisFmt: v => Math.round(v) + ' W' }));
  }
  if (!tid || acpi) {
    noteEl(el, `<b>目前沒有 CPU 核心溫度來源。</b>${acpi ? '上方顯示的是主機板 ACPI 熱區，僅供參考。' : ''}
      要取得 CPU 封裝／核心溫度與功耗：開啟 HWiNFO 的「Shared Memory Support」，或啟用 LibreHardwareMonitor（需系統管理員 + PawnIO）。
      <a href="#" data-goto="sources">查看設定方式 →</a>`);
  }
  const st = statsBlock(el, hw.info);
  return {
    charts,
    update(te) {
      for (const ch of charts) ch.draw(store, te, S.win);
      st.set('u', '使用率', fmtPct(cur(A('cpu0.usage'))));
      st.set('s', '速度', fmtClock(cur(A('cpu0.clock'))));
      if (tid) {
        const t = cur(tid);
        st.set('t', acpi ? '溫度 (ACPI)' : '溫度', fmtTemp(t), acpi ? '' : tempCls(t, 80, 95));
      }
      if (pid) st.set('p', '封裝功耗', (cur(pid) ?? 0).toFixed(1) + ' <small>W</small>');
      // 效能上限（Windows 效能計數器，不需驅動）：低於 100% 代表正在降頻（過熱、省電模式或電源計畫限制）
      const lim = cur(A('cpu0.perf_limit')), pas = cur(A('acpi.passive'));
      if (lim != null) {
        const limited = lim < 99.5 || (pas != null && pas < 99.5);
        st.set('lim', '效能上限', `${Math.round(lim)}%${pas != null && pas < 99.5 ? ` <small>熱區降頻 ${Math.round(pas)}%</small>` : limited ? ' <small>受限</small>' : ''}`,
          limited ? 'warn' : '');
      }
      st.set('pr', '處理程序', fmtNum(cur(A('cpu0.processes'))));
      st.set('th', '執行緒', fmtNum(cur(A('cpu0.threads'))));
      st.set('hd', '控制代碼', fmtNum(cur(A('cpu0.handles'))));
      st.set('up', '運作時間', fmtDuration(cur(A('cpu0.uptime'))));
    },
  };
}

// ---------------------------------------------------------------- 記憶體
function buildMem(hw, el) {
  const charts = [];
  const c = cssColor('--c-mem');
  const total = cur(A('mem.total'));
  head(el, '記憶體', total ? fmtBytes(total) : '');
  charts.push(chartBox(el, { title: '記憶體使用量', height: 230, yMax: () => cur(A('mem.total')) || 1,
    series: [{ id: A('mem.used'), color: c, label: '使用中' }], fmt: v => fmtBytes(v), axisFmt: v => fmtBytes(v, 1) }));
  const comp = document.createElement('div');
  comp.className = 'comp';
  comp.innerHTML = `<div class="chart-head"><span>記憶體組合</span></div><div class="comp-bar"></div><div class="comp-legend"></div>`;
  el.appendChild(comp);
  charts.push(chartBox(el, { title: '已認可（虛擬記憶體）', height: 90, yMax: () => cur(A('mem.commit_limit')) || 1,
    series: [{ id: A('mem.committed'), color: c, label: '已認可' }], fmt: v => fmtBytes(v), axisFmt: v => fmtBytes(v, 0) }));
  const st = statsBlock(el, hw.info);
  return {
    charts,
    update(te) {
      for (const ch of charts) ch.draw(store, te, S.win);
      const used = cur(A('mem.used')), avail = cur(A('mem.available')), tot = cur(A('mem.total')),
        cached = cur(A('mem.cached')), mod = cur(A('mem.modified'));
      if (tot) {
        const standby = Math.max(0, (cached || 0) - (mod || 0));
        const free = Math.max(0, (avail || 0) - standby);
        const parts = [
          ['使用中', Math.max(0, used - (mod || 0)), withA(c, 0.55)], ['已修改', mod || 0, withA('#c77700', 0.6)],
          ['待命', standby, withA(c, 0.2)], ['可用', free, 'transparent'],
        ];
        $('.comp-bar', comp).innerHTML = parts.map(([n, v, col]) => `<div title="${n}: ${fmtBytes(v)}" style="width:${v / tot * 100}%;background:${col}"></div>`).join('');
        $('.comp-legend', comp).innerHTML = parts.map(([n, v, col]) => `<span><i style="background:${col}"></i>${n} ${fmtBytes(v)}</span>`).join('');
      }
      st.set('u', '使用中', `${fmtBytes(used)} <small>(${fmtPct(cur(A('mem.usage')))})</small>`);
      st.set('a', '可用', fmtBytes(avail));
      st.set('c', '已認可', `${fmtBytes(cur(A('mem.committed')), 1)}/${fmtBytes(cur(A('mem.commit_limit')), 1)}`);
      st.set('k', '已快取', fmtBytes(cached));
      st.set('pp', '分頁集區', fmtBytes(cur(A('mem.paged'))));
      st.set('np', '非分頁集區', fmtBytes(cur(A('mem.nonpaged'))));
      st.set('sw', '分頁檔使用率', fmtPct(cur(A('mem.swap'))));
    },
  };
}

function withA(color, a) {
  if (color.startsWith('#')) {
    const n = parseInt(color.slice(1), 16);
    return `rgba(${n >> 16 & 255},${n >> 8 & 255},${n & 255},${a})`;
  }
  return color;
}

// ---------------------------------------------------------------- 磁碟
function buildDisk(hw, el, e) {
  const charts = [];
  const c = cssColor('--c-disk');
  const n = e.id.slice(4);
  const letters = hw.info['磁碟機代號'];
  head(el, `磁碟 ${n}` + (letters && letters !== '—' ? ` (${letters})` : ''), hw.name);
  charts.push(chartBox(el, { title: '使用中時間', height: 170, yMax: 100, series: [{ id: A(`${e.id}.active`), color: c, label: '使用中時間' }], fmt: pctFmt }));
  const rateLegend = [{ color: c, label: '讀取速度' }, { color: c, label: '寫入速度', dash: true }];
  charts.push(chartBox(el, { title: '磁碟傳輸速率', height: 150, binary: true, minTop: 1024 * 1024, legend: rateLegend,
    series: [{ id: A(`${e.id}.read`), color: c, label: '讀取' }, { id: A(`${e.id}.write`), color: c, label: '寫入', dash: true, fill: false }],
    fmt: v => fmtRate(v), axisFmt: v => fmtRate(v) }));
  const temps = sensorsOf(e.id).filter(s => s.kind === 'temperature' && hasData(s.id));
  if (temps.length) {
    charts.push(chartBox(el, { title: '溫度 (SMART)', height: 100, yMin: 'auto', minTop: 50,
      legend: temps.length > 1 ? temps.map((s, i) => ({ color: i ? PALETTE[i] : cssColor('--c-temp'), label: s.name })) : null,
      series: temps.map((s, i) => ({ id: s.id, color: i ? PALETTE[i] : cssColor('--c-temp'), label: s.name, fill: i === 0 })),
      fmt: v => v.toFixed(0) + ' °C', axisFmt: v => Math.round(v) + ' °C' }));
  }
  const link = noteEl(el, '');
  link.style.display = 'none';
  const st = statsBlock(el, hw.info);
  return {
    charts,
    update(te) {
      for (const ch of charts) ch.draw(store, te, S.win);
      st.set('a', '使用中時間', fmtPct(cur(A(`${e.id}.active`))));
      st.set('r', '平均回應時間', `${(cur(A(`${e.id}.resp`)) ?? 0).toFixed(2)} <small>ms</small>`);
      st.set('rd', '讀取速度', fmtRate(cur(A(`${e.id}.read`))));
      st.set('wr', '寫入速度', fmtRate(cur(A(`${e.id}.write`))));
      const t = cur(A(`${e.id}.temp`));
      if (t != null) st.set('t', '溫度', fmtTemp(t), tempCls(t, 60, 70));
      const d = S.disks.find(x => x.hw === e.id);
      if (d) {
        const h = healthText(d.health);
        st.set('h', '健康狀態', `<span class="badge ${d.health || 'unknown'}">${h}</span>`);
        if (d.life != null) st.set('l', '健康度', `${d.life}<small> %</small>`, d.life <= 10 ? 'bad' : d.life <= 30 ? 'warn' : '');
        const sp = d.space;
        if (sp && sp.total) {
          const pct = sp.used / sp.total * 100;
          st.set('cap', '容量使用率', `${Math.round(pct)}<small> %（${fmtBytes(sp.used)}／${fmtBytes(sp.total)}）</small>`,
            pct >= 90 ? 'bad' : pct >= 80 ? 'warn' : '');
        }
        if (d.written != null) st.set('w', '總寫入量', fmtDecBytes(d.written));
        const html = !d.smart_ok && d.note ? esc(d.note)
          : `SMART 詳細資料、剩餘壽命推估請見 <a href="#" data-goto="disks">磁碟健康 →</a>`;
        if (link.dataset.html !== html) {
          link.dataset.html = html;
          link.style.display = '';
          link.innerHTML = html;
          $$('[data-goto]', link).forEach(a => a.onclick = ev => { ev.preventDefault(); switchTab(a.dataset.goto); });
        }
      }
    },
  };
}

function healthText(h) {
  return { good: '良好', caution: '注意', bad: '不良', unknown: '未知' }[h || 'unknown'] || '未知';
}

// ---------------------------------------------------------------- GPU
function buildGPU(hw, el, e) {
  const charts = [];
  const c = cssColor('--c-gpu');
  const g = e.id;
  head(el, `GPU ${g.slice(3)}`, hw.name);
  const row = document.createElement('div');
  row.className = 'row4';
  el.appendChild(row);
  for (const [role, title] of [['usage', 'GPU 使用率'], ['memctl', '記憶體控制器'], ['enc', '影像編碼'], ['dec', '影像解碼']]) {
    if (A(`${g}.${role}`)) charts.push(chartBox(row, { title, height: 110, yMax: 100, gridRows: 4, gridCols: 6, series: [{ id: A(`${g}.${role}`), color: c, label: title }], fmt: pctFmt }));
  }
  charts.push(chartBox(el, { title: '專用 GPU 記憶體使用量', height: 90, yMax: () => cur(A(`${g}.vram_total`)) || 1,
    series: [{ id: A(`${g}.vram_used`), color: c, label: '已使用' }], fmt: v => fmtBytes(v), axisFmt: v => fmtBytes(v, 1) }));
  const row2 = document.createElement('div');
  row2.className = 'row3';
  el.appendChild(row2);
  if (A(`${g}.temp`)) {
    charts.push(chartBox(row2, { title: '溫度', height: 110, yMin: 'auto', minTop: 50, series: [{ id: A(`${g}.temp`), color: cssColor('--c-temp'), label: '溫度' }],
      fmt: v => v.toFixed(0) + ' °C', axisFmt: v => Math.round(v) + ' °C' }));
  }
  const fanIds = sensorsOf(g).filter(s => s.kind === 'fan');
  if (fanIds.length) {
    charts.push(chartBox(row2, { title: '風扇轉速', height: 110, minTop: 1000, legend: fanIds.length > 1 ? fanIds.map((s, i) => ({ color: PALETTE[i + 1], label: s.name })) : null,
      series: fanIds.map((s, i) => ({ id: s.id, color: PALETTE[i + 1], label: s.name, fill: i === 0 })),
      fmt: v => fmtNum(v) + ' RPM', axisFmt: v => fmtNum(v) + ' RPM' }));
  }
  if (A(`${g}.power`)) {
    charts.push(chartBox(row2, { title: '功耗', height: 110, minTop: 50, series: [{ id: A(`${g}.power`), color: '#d4a017', label: '功耗' }],
      fmt: v => v.toFixed(1) + ' W', axisFmt: v => Math.round(v) + ' W' }));
  }
  charts.push(chartBox(el, { title: '時脈', height: 90, minTop: 1000,
    legend: [{ color: c, label: '核心' }, { color: PALETTE[3], label: '記憶體' }],
    series: [{ id: A(`${g}.clock`), color: c, label: '核心' }, { id: A(`${g}.clock_mem`), color: PALETTE[3], label: '記憶體', fill: false }],
    fmt: v => fmtNum(v) + ' MHz', axisFmt: v => fmtNum(v) + ' MHz' }));
  const st = statsBlock(el, hw.info);
  return {
    charts,
    update(te) {
      for (const ch of charts) ch.draw(store, te, S.win);
      st.set('u', 'GPU 使用率', fmtPct(cur(A(`${g}.usage`))));
      const t = cur(A(`${g}.temp`));
      st.set('t', '溫度', fmtTemp(t), tempCls(t, 80, 90));
      st.set('m', '專用 GPU 記憶體', `${fmtBytes(cur(A(`${g}.vram_used`)))}/${fmtBytes(cur(A(`${g}.vram_total`)), 0)}`);
      if (A(`${g}.fan_rpm`)) st.set('f', '風扇', `${fmtNum(cur(A(`${g}.fan_rpm`)))} <small>RPM (${fmtPct(cur(A(`${g}.fan`)))})</small>`);
      else if (A(`${g}.fan`)) st.set('f', '風扇', fmtPct(cur(A(`${g}.fan`))));
      st.set('p', '功耗', `${(cur(A(`${g}.power`)) ?? 0).toFixed(1)} <small>W</small>`);
      st.set('c', '核心時脈', `${fmtNum(cur(A(`${g}.clock`)))} <small>MHz</small>`);
      st.set('cm', '記憶體時脈', `${fmtNum(cur(A(`${g}.clock_mem`)))} <small>MHz</small>`);
      const ps = cur(A(`${g}.pstate`));
      if (ps != null) st.set('ps', '效能狀態', 'P' + ps);
    },
  };
}

// ---------------------------------------------------------------- 網路
function buildNet(hw, el, e) {
  const charts = [];
  const c = cssColor('--c-net');
  head(el, hw.info['類型'] || '網路', hw.name);
  charts.push(chartBox(el, { title: '輸送量', height: 260, minTop: 100_000,
    legend: [{ color: c, label: '接收' }, { color: c, label: '傳送', dash: true }],
    series: [{ id: A(`${e.id}.recv`), color: c, label: '接收' }, { id: A(`${e.id}.send`), color: c, label: '傳送', dash: true, fill: false }],
    fmt: v => fmtBits(v), axisFmt: v => fmtBits(v) }));
  const st = statsBlock(el, hw.info);
  return {
    charts,
    update(te) {
      for (const ch of charts) ch.draw(store, te, S.win);
      st.set('s', '傳送', fmtBits(cur(A(`${e.id}.send`))));
      st.set('r', '接收', fmtBits(cur(A(`${e.id}.recv`))));
    },
  };
}

// ---------------------------------------------------------------- 電池（筆電）
// 狀態旗標（Windows BATTERY_STATUS.PowerState）：1 接上電源、2 放電、4 充電、8 電量危急
function batState(st) {
  if (st == null) return '';
  if (st & 8) return '電量危急';
  if (st & 4) return '充電中';
  if (st & 2) return '使用電池中';
  if (st & 1) return '已接上電源';
  return '';
}
// 目前的充電或放電功率（W）；兩者都是 0 或讀不到時回傳 null
function batPower(b) {
  const dis = cur(A(`${b}.discharge`)), chg = cur(A(`${b}.chargerate`));
  const v = Math.max(dis || 0, chg || 0);
  return v >= 0.05 ? v : null;
}

function buildBattery(hw, el, e) {
  const charts = [];
  const c = cssColor('--c-bat');
  const b = e.id;
  head(el, '電池', hw.name);
  charts.push(chartBox(el, { title: '電量', height: 200, yMax: 100,
    series: [{ id: A(`${b}.charge`), color: c, label: '電量' }],
    fmt: v => v.toFixed(0) + '%', axisFmt: v => v + '%' }));
  if (A(`${b}.discharge`) || A(`${b}.chargerate`)) {
    charts.push(chartBox(el, { title: '功率', height: 150, minTop: 10,
      legend: [{ color: c, label: '放電' }, { color: c, label: '充電', dash: true }],
      series: [{ id: A(`${b}.discharge`), color: c, label: '放電' },
        { id: A(`${b}.chargerate`), color: c, label: '充電', dash: true, fill: false }],
      fmt: v => v.toFixed(1) + ' W', axisFmt: v => v.toFixed(0) + ' W' }));
  }
  const st = statsBlock(el, hw.info);
  const num = (id, d, unit) => { const v = cur(id); return v == null ? '—' : `${v.toFixed(d)} <small>${unit}</small>`; };
  return {
    charts,
    update(te) {
      for (const ch of charts) ch.draw(store, te, S.win);
      const stt = cur(A(`${b}.state`)), ch = cur(A(`${b}.charge`)), hl = cur(A(`${b}.health`));
      const pw = batPower(b), onAc = stt != null && (stt & 1);
      st.set('c', '電量', fmtPct(ch), ch == null || onAc ? '' : ch <= 10 ? 'bad' : ch <= 20 ? 'warn' : '');
      st.set('s', '狀態', batState(stt) || '—', stt != null && (stt & 8) ? 'bad' : '');
      st.set('p', (stt != null && (stt & 4)) ? '充電功率' : '放電功率', pw == null ? '—' : `${pw.toFixed(1)} <small>W</small>`);
      st.set('r', '剩餘容量', num(A(`${b}.remaining`), 1, 'Wh'));
      st.set('v', '電壓', num(A(`${b}.voltage`), 2, 'V'));
      st.set('h', '健康度', fmtPct(hl), hl == null ? '' : hl < 60 ? 'bad' : hl < 80 ? 'warn' : '');
      if (A(`${b}.temp`)) st.set('t', '電池溫度', fmtTemp(cur(A(`${b}.temp`))), tempCls(cur(A(`${b}.temp`)), 45, 55));
    },
  };
}

// ---------------------------------------------------------------- 溫度總覽／風扇
function defaultSel(kind) {
  const ids = [];
  if (kind === 'temperature') {
    if (A('cpu.temp')) ids.push(A('cpu.temp'));
    for (const s of allOfKind('temperature')) {
      if ((s.role === 'temp' && s.source !== 'acpi') && !ids.includes(s.id)) ids.push(s.id);
    }
    for (const s of allOfKind('temperature')) {
      const h = S.hw[s.hw];
      if (ids.length >= 8) break;
      if (h && h.type === 'motherboard' && ['hwinfo', 'lhm'].includes(s.source) && !ids.includes(s.id)) ids.push(s.id);
    }
  } else {
    for (const s of allOfKind('fan')) if (isFanShown(s) && ids.length < 10) ids.push(s.id);
  }
  return ids;
}

// 「溫度」「風扇」頁籤
const sensorPages = { temps: null, fans: null };

function buildSensorPage(tab) {
  const old = sensorPages[tab];
  if (old) { old.charts.forEach(c => c.destroy()); if (old.fc) old.fc.destroy(); }
  const el = $(tab === 'temps' ? '#tempsPane' : '#fansPane');
  el.innerHTML = '';
  const page = buildMulti(tab === 'temps' ? 'temperature' : 'fan', el);
  if (tab === 'fans') {
    // 風扇頁下方：轉速控制（完整介面與摘要視窗的風扇頁相同）
    const fc = buildFanControl(el);
    const base = page.update;
    page.update = te => { base(te); fc.update(); };
    page.fc = fc;
  }
  sensorPages[tab] = page;
}

function buildMulti(kind, el) {
  const isTemp = kind === 'temperature';
  const charts = [];
  head(el, isTemp ? '溫度' : '風扇', isTemp ? '各硬體溫度 (°C)' : '風扇轉速 (RPM)');
  const key = isTemp ? 'tempSel' : 'fanSel';
  let sel = (S[key] || defaultSel(kind)).filter(id => S.sensors[id]);
  if (!S[key]) sel = defaultSel(kind);
  const absent = (S[key] || []).filter(id => !S.sensors[id]);   // 目前不在的感測器（例如拔掉的外接硬碟）：保留勾選，接回時恢復
  // CPU 溫度／主機板風扇排最前面；風扇：隱藏從未轉動過的（主機板上沒接風扇的插座，一直是 0 RPM）
  const withData = allOfKind(kind).filter(s => hasData(s.id));
  const sensors = withData.filter(s => isTemp || isFanShown(s)).sort((a, b) => sensorRank(a) - sensorRank(b));
  const hiddenFans = withData.length - sensors.length;
  const colorOf = id => PALETTE[sel.indexOf(id) % PALETTE.length];
  const mk = () => sel.map(id => ({ id, color: colorOf(id), label: labelOf(id), fill: false, width: 1.6 }));
  const chart = chartBox(el, { title: isTemp ? '溫度 (°C)' : '轉速 (RPM)', height: S.summary ? 180 : 300,
    yMin: isTemp ? 'auto' : 0, minTop: isTemp ? 50 : 1000, series: mk(), fill: false,
    fmt: isTemp ? v => v.toFixed(1) + ' °C' : v => fmtNum(v) + ' RPM',
    axisFmt: isTemp ? v => Math.round(v) + ' °C' : v => fmtNum(v) + ' RPM' });
  charts.push(chart);
  if (!isTemp && !sensors.some(s => s.source === 'hwinfo' || s.source === 'lhm')) {
    noteEl(el, `目前只讀得到顯示卡風扇。<b>CPU 風扇與機殼風扇</b>需要讀取主機板 Super I/O 晶片：
      開啟 HWiNFO 的「Shared Memory Support」，或啟用 LibreHardwareMonitor。<a href="#" data-goto="sources">查看設定方式 →</a>`);
  }
  if (isTemp && (!A('cpu.temp') || isAcpi(A('cpu.temp')))) {
    noteEl(el, `目前沒有 CPU 核心溫度與主機板溫度來源。<a href="#" data-goto="sources">查看如何啟用 →</a>`);
  }
  if (hiddenFans > 0) {
    const n = document.createElement('p');
    n.className = 'muted small';
    n.textContent = `已隱藏 ${hiddenFans} 個從未轉動的風扇讀數（主機板上沒有接風扇的插座，一直是 0 RPM）。`;
    el.appendChild(n);
  }
  const tbl = document.createElement('table');
  tbl.className = 'multi-table';
  tbl.innerHTML = `<thead><tr><th title="勾選的感測器會畫在上方圖表，並顯示在「硬體重點資訊」頁籤對應硬體的資訊卡片上">感測器（勾選以顯示在圖表與資訊卡片）</th><th>目前</th><th>最小</th><th>最大</th><th>平均</th></tr></thead><tbody></tbody>`;
  el.appendChild(tbl);
  const tb = $('tbody', tbl);
  const rows = sensors.map(s => {
    const tr = document.createElement('tr');
    const h = S.hw[s.hw];
    tr.innerHTML = `<td><label><input type="checkbox"><span class="sw"></span><span>${esc(s.name)} <span class="src">— ${esc(h ? h.name : s.hw)} · ${SRC_LABEL[s.source] || s.source}</span></span></label></td>
      <td class="c"></td><td class="mn"></td><td class="mx"></td><td class="av"></td>`;
    const cb = $('input', tr);
    cb.checked = sel.includes(s.id);
    cb.onchange = () => {
      if (cb.checked) sel.push(s.id); else sel = sel.filter(x => x !== s.id);
      S[key] = [...sel, ...absent]; setPref(key, S[key]);
      chart.series = mk();
      paint();
      chart.redraw();
    };
    tb.appendChild(tr);
    return { s, tr };
  });
  function labelOf(id) {
    const s = S.sensors[id];
    const h = s && S.hw[s.hw];
    return s ? `${s.name}${h ? ' · ' + shortHw(h.name) : ''}` : id;
  }
  function paint() {
    for (const { s, tr } of rows) $('.sw', tr).style.background = sel.includes(s.id) ? colorOf(s.id) : 'transparent';
  }
  paint();
  return {
    charts,
    update(te) {
      chart.draw(store, te, S.win);
      for (const { s, tr } of rows) {
        const stt = S.stats[s.id];
        $('.c', tr).textContent = fmtSensor(cur(s.id), s);
        $('.mn', tr).textContent = stt ? fmtSensor(stt[0], s) : '—';
        $('.mx', tr).textContent = stt ? fmtSensor(stt[1], s) : '—';
        $('.av', tr).textContent = stt ? fmtSensor(stt[2], s) : '—';
      }
    },
  };
}

function shortHw(name) { return name.length > 28 ? name.slice(0, 26) + '…' : name; }

// ---------------------------------------------------------------- 風扇轉速控制（風扇頁下方）
// 後端自動偵測這台電腦「可由軟體控制」的風扇（LibreHardwareMonitor），每個風扇可選：
// 自動（交給 BIOS／顯示卡驅動，預設）、固定轉速、溫度曲線。安全規則（最低轉速、全速保護）都在後端執行。
const FC_MODES = [['auto', '自動'], ['fixed', '固定轉速'], ['curve', '溫度曲線']];
const FC_T0 = 20, FC_T1 = 100;                      // 曲線圖顯示的溫度範圍（°C）
const FC_W = 420, FC_H = 200, FC_L = 36, FC_R = 10, FC_T = 10, FC_B = 24;
const fcX = t => FC_L + (t - FC_T0) / (FC_T1 - FC_T0) * (FC_W - FC_L - FC_R);
const fcY = p => FC_T + (1 - p / 100) * (FC_H - FC_T - FC_B);
const cfl = ch => ch.curve_floor ?? ch.floor;          // 溫度曲線模式的最低轉速（%）
const fcInterp = (pts, t) => {
  if (t <= pts[0][0]) return pts[0][1];
  for (let i = 1; i < pts.length; i++) {
    const [t0, p0] = pts[i - 1], [t1, p1] = pts[i];
    if (t <= t1) return t1 > t0 ? p0 + (p1 - p0) * (t - t0) / (t1 - t0) : p1;
  }
  return pts[pts.length - 1][1];
};

function buildFanControl(el) {
  const box = document.createElement('div');
  box.className = 'fc';
  box.innerHTML = `<div class="fc-head"><h2>轉速控制</h2><span class="badge bad fc-emg" hidden></span>
      <button class="btn small fc-reset" hidden>全部恢復自動</button></div>
    <div class="fc-msg"></div><div class="fc-grid"></div><div class="fc-foot"></div>`;
  el.appendChild(box);
  const grid = $('.fc-grid', box), msg = $('.fc-msg', box), foot = $('.fc-foot', box);
  const fc = { state: null, cards: new Map(), busy: false, last: 0, sig: '', dead: false,
    showIdle: pref('fcIdle', '0') === '1' };

  $('.fc-reset', box).onclick = async () => {
    const r = await api.post('/api/fans/reset').catch(() => null);
    if (r && r.ok) { apply(r.state); toast('所有風扇已交還 BIOS／顯示卡驅動控制'); } else toast('操作失敗');
  };

  async function load() {
    if (fc.busy || fc.dead) return;
    fc.busy = true;
    fc.last = performance.now();
    try { apply(await api.get('/api/fans')); }
    catch {
      fc.state = null;
      msg.innerHTML = '';
      delete msg.dataset.ok;
      noteEl(msg, S.backendOld ? '轉速控制需要新版監控程式，請按上方提示列重新啟動程式。' : '暫時無法取得風扇控制狀態。');
    } finally { fc.busy = false; }
  }

  async function save(ch, body) {
    const r = await api.post('/api/fans', { id: ch.id, ...body }).catch(() => null);
    if (!r || !r.ok) { toast(r && r.message ? r.message : '設定失敗'); load(); return false; }
    apply(r.state);
    return true;
  }

  function apply(st) {
    if (fc.dead) return;
    fc.state = st;
    $('.fc-emg', box).hidden = !st.emergency;
    $('.fc-emg', box).textContent = `緊急全速中：CPU 或顯示卡達 ${st.emergency_temp} °C`;
    $('.fc-reset', box).hidden = !st.available || !st.channels.some(c => c.mode !== 'auto');
    if (!st.available) {
      grid.innerHTML = ''; foot.innerHTML = ''; fc.cards.clear(); fc.sig = '';
      msg.innerHTML = '';
      delete msg.dataset.ok;
      noteEl(msg, `${esc(st.reason)}${/LibreHardwareMonitor/.test(st.reason) ? ' <a href="#" data-goto="sources">前往設定 →</a>' : ''}`);
      return;
    }
    if (!msg.dataset.ok) {
      msg.dataset.ok = '1';
      msg.innerHTML = '';
      noteEl(msg, `每個風扇可選<b>自動</b>（交給 BIOS／顯示卡驅動，預設）、<b>固定轉速</b>或依溫度變化的<b>溫度曲線</b>。
        安全機制：有最低轉速（溫度曲線一律不低於 ${st.curve_min ?? 40}%）、讀不到溫度時全速、CPU 或顯示卡達 ${st.emergency_temp} °C 時所有自訂風扇全速，結束程式時自動交還 BIOS／驅動控制。
        <br>注意：程式被強制結束或當機時，風扇會停在最後設定的轉速，直到重新開機或重新啟動本程式；也請勿同時使用 MSI Center、Afterburner 等其他風扇控制軟體。`);
    }
    // 隱藏「主機板上沒接風扇的接頭」（從沒轉過且沒有自訂控制）；顯示卡風扇低溫時會停轉，一律顯示
    const idleOf = c => c.kind !== 'gpu' && !c.spun && c.mode === 'auto';
    const visible = st.channels.filter(c => fc.showIdle || !idleOf(c));
    const hidden = st.channels.length - visible.length;
    const sig = visible.map(c => c.id).join('|');
    if (sig !== fc.sig) {
      fc.sig = sig;
      grid.innerHTML = '';
      fc.cards.clear();
      for (const ch of visible) fc.cards.set(ch.id, makeCard(ch));
    }
    for (const ch of visible) fc.cards.get(ch.id).set(ch);
    foot.innerHTML = '';
    if (hidden > 0 || fc.showIdle) {
      const idle = st.channels.filter(idleOf).length;
      if (idle) {
        const a = document.createElement('a');
        a.href = '#';
        a.className = 'small';
        a.textContent = fc.showIdle ? `隱藏沒有接風扇的接頭（${idle} 個）` : `顯示 ${idle} 個沒有接風扇的接頭`;
        a.onclick = ev => { ev.preventDefault(); fc.showIdle = !fc.showIdle; setPref('fcIdle', fc.showIdle ? '1' : '0'); apply(fc.state); };
        foot.appendChild(a);
      }
    }
  }

  // 「加入來源」下拉選單的選項：CPU 溫度排最前面，其次 CPU、顯示卡、主機板、磁碟；已選的不列出
  function sourceOptions(exclude) {
    const st = fc.state;
    const rank = s => s.id === st.cpu_temp ? 0 : ({ cpu: 1, gpu: 2, motherboard: 3, disk: 4 }[s.hw_type] ?? 5);
    return [...st.sources].filter(s => !exclude.includes(s.id)).sort((a, b) => rank(a) - rank(b)).map(s =>
      `<option value="${esc(s.id)}">${esc(s.name)} — ${esc(shortHw(s.hw_name))}</option>`).join('');
  }
  const srcInfo = id => (fc.state && fc.state.sources.find(s => s.id === id)) || null;
  // 選取的來源中目前最高的溫度（即時值）
  const hottest = ids => {
    let best = null;
    for (const id of ids || []) { const v = cur(id); if (v != null && (best == null || v > best)) best = v; }
    return best;
  };

  function makeCard(ch0) {
    const card = document.createElement('div');
    card.className = 'fc-card';
    card.innerHTML = `<div class="fc-top"><div class="fc-name"><b>${esc(ch0.name)}</b>
        <span class="src">${ch0.kind === 'gpu' ? '顯示卡' : '主機板'} · ${esc(shortHw(ch0.hw_name))}</span></div>
        <div class="fc-live"><span class="fc-rpm">—</span><small> RPM</small><span class="fc-pct"></span></div></div>
      <div class="seg fc-mode">${FC_MODES.map(([k, v]) => `<button data-m="${k}">${v}</button>`).join('')}</div>
      <div class="fc-body"></div>
      ${ch0.pump ? '<div class="fc-warn small">若這個接頭接的是水冷幫浦，建議維持「自動」或設定較高的固定轉速。</div>' : ''}
      <div class="fc-status small"><span class="dot"></span><span class="txt"></span></div>`;
    grid.appendChild(card);
    const body = $('.fc-body', card);
    let ch = ch0, mode = null, curve = null;
    $$('.fc-mode button', card).forEach(b => b.onclick = () => {
      if (b.dataset.m !== ch.mode) save(ch, { mode: b.dataset.m });
    });

    function renderBody() {
      mode = ch.mode;
      curve = null;
      $$('.fc-mode button', card).forEach(b => b.classList.toggle('active', b.dataset.m === mode));
      if (mode === 'auto') {
        body.innerHTML = `<p class="muted small">${ch.kind === 'gpu'
          ? '由顯示卡驅動依溫度控制（低負載時可能停轉）。'
          : '由 BIOS 依主機板的風扇設定控制。'}</p>`;
      } else if (mode === 'fixed') {
        body.innerHTML = `<div class="fc-fixed"><input type="range" min="${ch.floor}" max="${ch.max}" step="1" value="${ch.fixed}">
          <span class="fc-fixed-v">${Math.round(ch.fixed)}%</span></div>
          <p class="muted small">最低 ${ch.floor}%（安全底線）。</p>`;
        const r = $('input', body), v = $('.fc-fixed-v', body);
        r.oninput = () => { v.textContent = r.value + '%'; };
        r.onchange = () => save(ch, { fixed: +r.value });
      } else {
        body.innerHTML = `<div class="fc-src"><div class="fc-src-head"><span>溫度來源<span class="fc-src-note" hidden>（取最高溫）</span></span>
            <button class="btn small fc-def" title="套用預設曲線">預設曲線</button></div><div class="fc-chips"></div></div>
          <svg class="fc-svg" viewBox="0 0 ${FC_W} ${FC_H}"></svg>
          <p class="muted small">可加入多個溫度來源，曲線依其中最高的溫度調整。拖曳圓點調整曲線；在空白處按兩下新增點，在圓點上按右鍵刪除。溫度曲線的最低轉速為 ${cfl(ch)}%（灰色區域）。</p>`;
        $('.fc-def', body).onclick = () => save(ch, { points: ch.default_points });
        renderChips();
        curve = makeCurve($('svg', body));
      }
    }

    // 溫度來源標籤：每個來源一個標籤（顯示即時溫度，最熱的加框），× 移除，「＋ 加入來源」新增
    function renderChips() {
      const box = $('.fc-chips', body);
      if (!box) return;
      const ids = ch.source_ids || [];
      $('.fc-src-note', body).hidden = ids.length < 2;
      const opts = sourceOptions(ids);
      box.innerHTML = ids.map(id => {
        const s = srcInfo(id);
        return `<span class="fc-chip" data-id="${esc(id)}" title="${esc(s ? `${s.name} — ${s.hw_name}` : id)}">
          <span class="nm">${esc(s ? s.label : id)}</span><span class="tv"></span>${ids.length > 1
            ? '<button class="x" title="移除這個來源" aria-label="移除這個來源">×</button>' : ''}</span>`;
      }).join('') + (ids.length < 8 && opts
        ? `<select class="fc-add" title="加入溫度來源（多個來源時取最高溫）"><option value="">＋ 加入來源</option>${opts}</select>` : '');
      $$('.fc-chip .x', box).forEach(b => b.onclick = () => {
        const id = b.closest('.fc-chip').dataset.id;
        save(ch, { sources: ids.filter(x => x !== id) });
      });
      const add = $('.fc-add', box);
      if (add) add.onchange = () => { if (add.value) save(ch, { sources: [...ids, add.value] }); };
      liveChips();
    }

    function liveChips() {
      const chips = $$('.fc-chip', body);
      if (!chips.length) return;
      let hot = null, hv = null;
      for (const c of chips) {
        const v = cur(c.dataset.id);
        $('.tv', c).textContent = v == null ? '讀不到' : v.toFixed(0) + ' °C';
        c.classList.toggle('lost', v == null);
        if (v != null && (hv == null || v > hv)) { hv = v; hot = c; }
      }
      chips.forEach(c => c.classList.toggle('hot', chips.length > 1 && c === hot));
    }

    // 溫度曲線圖：拖曳點調整、雙擊新增、右鍵刪除；放開滑鼠時才儲存
    function makeCurve(svg) {
      let pts = ch.points.map(p => [...p]);
      let drag = null;
      const toData = ev => {
        const pt = svg.createSVGPoint();
        pt.x = ev.clientX; pt.y = ev.clientY;
        const p = pt.matrixTransform(svg.getScreenCTM().inverse());
        const t = FC_T0 + (p.x - FC_L) / (FC_W - FC_L - FC_R) * (FC_T1 - FC_T0);
        const v = (1 - (p.y - FC_T) / (FC_H - FC_T - FC_B)) * 100;
        return [Math.round(Math.min(FC_T1, Math.max(FC_T0, t))), Math.round(Math.min(ch.max, Math.max(cfl(ch), v)))];
      };
      function draw() {
        let g = '';
        for (let t = FC_T0; t <= FC_T1; t += 10) {
          g += `<line class="grid" x1="${fcX(t)}" x2="${fcX(t)}" y1="${FC_T}" y2="${FC_H - FC_B}"/>`;
          g += `<text class="axis" x="${fcX(t)}" y="${FC_H - 8}" text-anchor="middle">${t}°</text>`;
        }
        for (let p = 0; p <= 100; p += 20) {
          g += `<line class="grid" x1="${FC_L}" x2="${FC_W - FC_R}" y1="${fcY(p)}" y2="${fcY(p)}"/>`;
          g += `<text class="axis" x="${FC_L - 5}" y="${fcY(p) + 3.5}" text-anchor="end">${p}%</text>`;
        }
        g += `<rect class="floor" x="${FC_L}" y="${fcY(cfl(ch))}" width="${FC_W - FC_L - FC_R}" height="${fcY(0) - fcY(cfl(ch))}"/>`;
        const line = [[FC_T0, fcInterp(pts, FC_T0)], ...pts.filter(p => p[0] > FC_T0 && p[0] < FC_T1), [FC_T1, fcInterp(pts, FC_T1)]];
        g += `<polyline class="line" points="${line.map(([t, p]) => `${fcX(t)},${fcY(Math.max(cfl(ch), p))}`).join(' ')}"/>`;
        g += '<g class="now-g"></g>';
        pts.forEach(([t, p], i) => {
          if (t < FC_T0 || t > FC_T1) return;
          g += `<circle class="pt${drag === i ? ' on' : ''}" data-i="${i}" cx="${fcX(t)}" cy="${fcY(p)}" r="6"><title>${t} °C → ${p}%</title></circle>`;
        });
        if (drag != null) {
          const [t, p] = pts[drag];
          const right = fcX(t) > FC_W - 90;
          g += `<text class="tip" x="${fcX(t) + (right ? -10 : 10)}" y="${Math.max(FC_T + 12, fcY(p) - 10)}" text-anchor="${right ? 'end' : 'start'}">${t} °C → ${p}%</text>`;
        }
        svg.innerHTML = g;
        now();
      }
      // 目前溫度與實際輸出的位置
      function now() {
        const g = $('.now-g', svg);
        if (!g) return;
        const t = hottest(ch.source_ids) ?? ch.temp;
        if (t == null || drag != null) { g.innerHTML = ''; return; }
        const tc = Math.min(FC_T1, Math.max(FC_T0, t));
        const out = ch.out ?? cur(ch.id);
        let h = `<line class="now" x1="${fcX(tc)}" x2="${fcX(tc)}" y1="${FC_T}" y2="${FC_H - FC_B}"/>`;
        if (out != null) h += `<circle class="now-dot" cx="${fcX(tc)}" cy="${fcY(out)}" r="4.5"/>`;
        const right = fcX(tc) > FC_W - 110;
        h += `<text class="now-lbl" x="${fcX(tc) + (right ? -6 : 6)}" y="${FC_T + 11}" text-anchor="${right ? 'end' : 'start'}">${t.toFixed(0)} °C${out != null ? ' · ' + Math.round(out) + '%' : ''}</text>`;
        g.innerHTML = h;
      }
      svg.addEventListener('pointerdown', ev => {
        const i = ev.target.dataset ? ev.target.dataset.i : undefined;
        if (ev.button !== 0 || i === undefined) return;
        ev.preventDefault();
        drag = +i;
        svg.setPointerCapture(ev.pointerId);
        draw();
      });
      svg.addEventListener('pointermove', ev => {
        if (drag == null) return;
        let [t, p] = toData(ev);
        const lo = drag > 0 ? pts[drag - 1][0] + 1 : FC_T0;
        const hi = drag < pts.length - 1 ? pts[drag + 1][0] - 1 : FC_T1;
        t = Math.min(hi, Math.max(lo, t));
        pts[drag] = [t, p];
        draw();
      });
      const end = () => {
        if (drag == null) return;
        drag = null;
        draw();
        save(ch, { points: pts });
      };
      svg.addEventListener('pointerup', end);
      svg.addEventListener('pointercancel', end);
      svg.addEventListener('dblclick', ev => {
        if (ev.target.dataset && ev.target.dataset.i !== undefined) return;
        if (pts.length >= 8) { toast('最多 8 個點'); return; }
        const [t, p] = toData(ev);
        if (pts.some(q => Math.abs(q[0] - t) < 1)) return;
        pts = [...pts, [t, p]].sort((a, b) => a[0] - b[0]);
        draw();
        save(ch, { points: pts });
      });
      svg.addEventListener('contextmenu', ev => {
        const i = ev.target.dataset ? ev.target.dataset.i : undefined;
        if (i === undefined) return;
        ev.preventDefault();
        if (pts.length <= 2) { toast('至少需要 2 個點'); return; }
        pts = pts.filter((_, k) => k !== +i);
        draw();
        save(ch, { points: pts });
      });
      draw();
      return {
        dragging: () => drag != null,
        sync() { if (drag == null) { pts = ch.points.map(p => [...p]); draw(); } },
        now,
      };
    }

    function live() {
      const rpm = ch.fan_id ? (cur(ch.fan_id) ?? ch.rpm) : null;
      const pct = cur(ch.id) ?? ch.value;
      $('.fc-rpm', card).textContent = rpm == null ? '—' : fmtNum(rpm);
      $('.fc-pct', card).textContent = pct == null ? '' : Math.round(pct) + '%';
      if (curve) { curve.now(); liveChips(); }
    }

    return {
      set(next) {
        const prev = ch;
        ch = next;
        if (mode !== ch.mode) renderBody();
        else if (mode === 'curve' && curve) {
          if (JSON.stringify(prev.source_ids) !== JSON.stringify(ch.source_ids)) renderChips();
          if (JSON.stringify(prev.points) !== JSON.stringify(ch.points) || cfl(prev) !== cfl(ch)) curve.sync();
        } else if (mode === 'fixed') {
          const r = $('input', body);
          if (document.activeElement !== r && +r.value !== ch.fixed) { r.value = ch.fixed; $('.fc-fixed-v', body).textContent = Math.round(ch.fixed) + '%'; }
        }
        const stEl = $('.fc-status', card);
        stEl.className = `fc-status small ${ch.mode === 'auto' ? 'auto' : ch.level}`;
        $('.txt', stEl).textContent = ch.status || '';
        live();
      },
      live,
    };
  }

  load();
  return {
    update() {
      if (fc.dead) return;
      for (const c of fc.cards.values()) c.live();
      if (performance.now() - fc.last > 2000) load();
    },
    destroy() { fc.dead = true; },
  };
}

// ================================================================== 摘要介面（收合模式）
const sum = { cards: [] };

// 完整介面與摘要視窗的頁籤一對一對應：收合時開對應的摘要頁籤，展開時開對應的完整介面頁籤
const FULL_TO_SUM = { perf: 'summary', temps: 'temps', fans: 'fans', disks: 'disks', sources: 'sources' };
const SUM_TO_FULL = { summary: 'perf', temps: 'temps', fans: 'fans', disks: 'disks', sources: 'sources' };

/** boot：程式開啟時直接以摘要介面顯示（沿用上次的摘要頁籤，目前視窗也不是完整介面的大小） */
function setSummary(on, { resize = true, boot = false } = {}) {
  const fromFull = on && !S.summary && !boot;   // 由完整介面收合
  S.summary = on;
  S.summaryShown = on;
  setPref('summary', on ? '1' : '0');
  document.body.classList.toggle('summary-mode', on);
  if (on) {
    buildSummary();
    setSumTab(fromFull ? (FULL_TO_SUM[S.tab] || 'summary') : S.sumTab);
    if (resize) resizeForSummary(true, fromFull);   // 卡片建好後才量得出需要的大小
  } else {
    toggleOpacityPop(false);
    if (resize) resizeForSummary(false);
    document.body.classList.remove('sum-page');
    for (const c of sum.cards) c.chart.destroy();
    sum.cards = [];
    $('#sumGrid').innerHTML = '';
    switchTab(SUM_TO_FULL[S.sumTab] || 'perf');
  }
  renderTick(true);
}

// 摘要視窗上方的頁籤：「硬體重點資訊」（內部代號 summary）是資訊卡片，其他頁直接在小視窗內顯示完整介面對應頁籤的內容
const SUM_TABS = ['summary', 'temps', 'fans', 'disks', 'sources'];
function setSumTab(st) {
  if (!SUM_TABS.includes(st)) st = 'summary';
  S.sumTab = st;
  setPref('sumTab', st);
  $$('#sumTabs button').forEach(b => b.classList.toggle('active', b.dataset.st === st));
  const sub = S.summary && st !== 'summary';
  document.body.classList.toggle('sum-page', sub);
  if (sub) switchTab(st);
  else renderTick(true);
}

// ---- 視窗位置：由後端以 Windows API 移動「顯示本頁的 Edge 獨立視窗」並記住摘要視窗的位置
// （網頁自己的 moveTo/resizeTo 不可靠，Edge 已在執行時也會忽略啟動參數）。一般瀏覽器分頁不移動、不記錄。
S.cid = 'c' + Math.random().toString(36).slice(2, 10);
S.winCtl = false;   // 是否已向後端登記為可控制的獨立視窗

async function registerWindow(restore = false) {
  const token = 'hwm' + Math.random().toString(36).slice(2, 8);
  const orig = document.title;
  document.title = `${orig} ‧ ${token}`;
  try {
    await new Promise(res => setTimeout(res, 150));
    // summary：視窗目前已是摘要介面（開啟時還沒套用摘要介面前為 false）
    const r = await api.post('/api/window/register', { cid: S.cid, token, summary: !!S.summaryShown, restore });
    S.winCtl = !!r.ok;
  } catch {
    S.winCtl = false;
  } finally {
    document.title = orig;
  }
  return S.winCtl;
}

// 收合：後端記住完整介面的位置，移到上次摘要視窗的位置，大小依內容調整；展開：後端記住摘要視窗位置並還原完整介面
async function resizeForSummary(on, fromFull = true) {
  if (!on) {
    if (S.winCtl) api.post('/api/window/summary', { cid: S.cid, on }).catch(() => {});
    return;
  }
  const f = summaryFit();   // 也會設定卡片寬度（一般瀏覽器分頁同樣適用，只是不調整視窗大小）
  S.fitSig = f.sig;
  if (!S.winCtl) return;
  await api.post('/api/window/summary', { cid: S.cid, on, from_full: fromFull, size: fitPayload(f) }).catch(() => {});
  correctFit(f);
}

// ---- 摘要視窗大小
// 寬度：單欄。卡片寬度以每個數值可能出現的最長文字（例如「讀 1023 MB/s」）計算，數值變動時不會換行、不會讓版面跳動。
// 高度：剛好容納所有卡片，不需要上下捲動。螢幕高度不夠時依序減少每張卡片的溫度／風扇讀數列
// （超過的合併成「另 N 項」），最後再省略圖下方的其他硬體資訊。
const ROW_LABEL_MIN = 92;   // 溫度／風扇讀數列的名稱至少保留的寬度（CSS 像素），更長的名稱以「…」截斷
const FIT_LEVELS = [{ cap: 4 }, { cap: 3 }, { cap: 2 }, { cap: 2, tight: true }];

/** 量出各種數值最長可能的寬度，設為 CSS 變數：數值欄位寬度固定，數字變動時文字不左右移動、不換行 */
function measureSlots() {
  const probe = document.createElement('div');
  probe.className = 'hc-probe';
  probe.innerHTML = '<span class="hc-val multi"><span></span></span><span class="hc-val"><span></span></span><div class="hc-row"><i class="ic"></i><span class="lb">溫度</span><span class="vv"></span></div>';
  document.body.appendChild(probe);
  const widest = (el, texts) => Math.max(...texts.map(t => {
    if (Array.isArray(t)) el.innerHTML = `<i>${esc(t[0])}</i>${esc(t[1])}`; else el.textContent = t;
    return el.getBoundingClientRect().width;
  }));
  const [multi, single, row] = $$('.hc-val.multi > span, .hc-val:not(.multi) > span, .vv', probe);
  const rates = [];
  for (const d of ['1023', '99.9']) {
    for (const u of ['KB', 'MB', 'GB']) rates.push(['讀', `${d} ${u}/s`], ['寫', `${d} ${u}/s`]);
    for (const u of ['Kbps', 'Mbps', 'Gbps']) rates.push(['↓', `${d} ${u}`], ['↑', `${d} ${u}`]);
  }
  const slot = {
    multi: Math.ceil(widest(multi, rates)),
    single: Math.ceil(widest(single, ['100%'])),
    row: Math.ceil(widest(row, ['最高 100 °C', '9,999 RPM', '100%'])),
  };
  document.body.removeChild(probe);
  const root = document.documentElement.style;
  root.setProperty('--hv-multi', slot.multi + 'px');
  root.setProperty('--hv-single', slot.single + 'px');
  root.setProperty('--hv-row', slot.row + 'px');
  S.slot = slot;
  return slot;
}

/**
 * 算出摘要介面需要的大小（CSS 像素）：{ w, h, level, sig }。
 * 量測時暫時把卡片區改成自然高度；同一個執行段落內就還原，畫面不會閃動。
 */
function summaryFit() {
  const slot = S.slot || measureSlots();
  const bodyCls = document.body.classList;
  const page = bodyCls.contains('sum-page');
  if (page) bodyCls.toggle('sum-page', false);   // 停在溫度／風扇等頁時，暫時切回卡片量測
  const te = tEnd();
  const grid = $('#sumGrid');
  const setLevel = lv => {
    sum.level = lv;
    grid.classList.toggle('tight', !!lv.tight);
    for (const c of sum.cards) { c.cap = lv.cap; renderCard(c, te); }
  };
  setLevel(FIT_LEVELS[0]);
  // 卡片寬度：右欄要放得下「硬體種類＋最長的數值」以及讀數列
  let right = 13 + 5 + ROW_LABEL_MIN + 5 + slot.row;
  for (const c of sum.cards) {
    const nv = c.f.val.children.length;
    const val = nv > 1 ? nv * slot.multi + (nv - 1) * 10 : nv ? slot.single : 0;
    right = Math.max(right, c.f.type.scrollWidth + (val ? 8 + val : 0));
  }
  const card = sum.cards[0] && sum.cards[0].card;
  let extra = 0;
  if (card) {
    const cs = getComputedStyle(card);
    extra = parseFloat(cs.paddingLeft) + parseFloat(cs.paddingRight) + parseFloat(cs.borderLeftWidth) + parseFloat(cs.borderRightWidth) +
      parseFloat(cs.columnGap) + (parseFloat(getComputedStyle(document.documentElement).getPropertyValue('--sum-chart-w')) || 112);
  }
  const cardW = Math.ceil(right + extra + 2);
  grid.style.setProperty('--sum-card-w', cardW + 'px');
  grid.style.setProperty('--sum-cols', 1);
  grid.classList.toggle('fixed-cols', true);
  const gcs = getComputedStyle(grid);
  // 預留捲軸寬度：視窗大小調整完成前若短暫出現捲軸，卡片也不會變窄
  const gw = cardW + parseFloat(gcs.paddingLeft) + parseFloat(gcs.paddingRight) + scrollbarWidth();
  const fixed = $('.sum-head').offsetHeight + $('#sumTabs').offsetHeight +
    $$('.banner').filter(b => b.offsetHeight).reduce((a, b) => a + b.offsetHeight, 0);
  const chrome = Math.max(0, window.outerHeight - window.innerHeight);
  const maxH = Math.max(300, (screen.availHeight || 800) - chrome - 4);
  // 一般瀏覽器分頁不調整視窗大小，可以捲動，讀數列維持完整
  const levels = S.winCtl ? FIT_LEVELS : FIT_LEVELS.slice(0, 1);
  const keep = grid.style.cssText;
  let fit = null;
  for (const lv of levels) {
    if (lv !== sum.level) setLevel(lv);
    Object.assign(grid.style, { flex: 'none', height: 'auto', overflow: 'visible', width: gw + 'px' });
    const h = Math.ceil(fixed + grid.offsetHeight);
    grid.style.cssText = keep;
    fit = { w: Math.ceil(gw) + 2, h: h + 2, cardW, level: levels.indexOf(lv) };   // 多留 2 像素：125% 等縮放比例換算成實體像素時可能少 1 像素
    if (fit.h <= maxH) break;
  }
  if (page) bodyCls.toggle('sum-page', true);
  fit.sig = fitSig();
  grid.dataset.fit = `L${fit.level} ${cardW} ${fit.w}x${fit.h} max ${Math.round(maxH)}`;   // 方便檢查：緊湊等級 卡片寬 內容寬x高
  return fit;
}

function scrollbarWidth() {
  if (S.sbw == null) {
    const d = document.createElement('div');
    d.style.cssText = 'position:absolute;left:-9999px;top:0;width:100px;height:100px;overflow:scroll';
    document.body.appendChild(d);
    S.sbw = Math.max(0, d.offsetWidth - d.clientWidth);
    document.body.removeChild(d);
  }
  return S.sbw;
}

/** 會影響摘要介面大小的結構（卡片、讀數列、提示列）；數值本身的變動不影響 */
function fitSig() {
  return [sum.sig, ...sum.cards.map(c => `${c.rowSig}/${c.f.val.children.length}`),
    $$('.banner').map(b => (b.hidden ? 0 : 1)).join('')].join(';');
}

function fitPayload(f) {
  return { w: f.w, h: f.h, iw: window.innerWidth, ih: window.innerHeight, dpr: window.devicePixelRatio || 1 };
}

// 移動後再核對一次：從最大化的完整介面收合時，第一次估計的框線大小可能有幾個像素的誤差
function correctFit(f) {
  S.fitSig = f.sig;
  setTimeout(() => {
    if (!S.summary || !S.winCtl) return;
    const dw = window.innerWidth - f.w, dh = window.innerHeight - f.h;
    if (dw < -1 || dh < -1 || dw > 3 || dh > 3) {
      api.post('/api/window/fit', { cid: S.cid, size: fitPayload(f) }).catch(() => {});
    }
  }, 500);
}

// 摘要內容的結構改變（勾選了別的感測器、磁碟健康資料載入完成、插拔磁碟…）時重新調整視窗大小
function refitSummary() {
  if (!S.summary || S.sumTab !== 'summary' || fitSig() === S.fitSig) return;
  clearTimeout(refitSummary.h);
  refitSummary.h = setTimeout(async () => {
    if (!S.summary || S.sumTab !== 'summary') return;
    const f = summaryFit();
    if (f.sig === S.fitSig) return;
    S.fitSig = f.sig;
    if (!S.winCtl) return;
    await api.post('/api/window/fit', { cid: S.cid, size: fitPayload(f) }).catch(() => {});
    correctFit(f);
  }, 700);
}

function buildSummary() {
  for (const c of sum.cards) c.chart.destroy();
  const grid = $('#sumGrid');
  grid.innerHTML = '';
  const entries = perfEntries();   // 與效能頁相同的卡片；溫度／風扇的完整清單在摘要視窗上方的頁籤切換查看
  sum.sig = entriesSig(entries);
  sum.cards = entries.map(e => {
    const card = document.createElement('button');
    card.type = 'button';
    card.className = 'sum-card';
    card.title = isLocked() ? '點一下展開這個項目的詳細資料' : '點一下展開詳細資料；拖曳可調整順序';
    card.onclick = () => {
      // 展開到完整介面「硬體重點資訊」頁籤的這個項目
      S.perfSel = e.id; setPref('perfSel', e.id);
      setSummary(false);
    };
    grid.appendChild(card);
    return { ...e, card, cap: sum.level ? sum.level.cap : MAX_ROWS, ...buildCard(e, card) };
  });
  attachReorder(grid, sum.cards.map(c => ({ id: c.id, el: c.card })), buildSummary);
  $('#sumHost').textContent = S.status && S.status.computer ? S.status.computer : '';
}

function renderSummary() {
  const te = tEnd();
  if (entriesSig(perfEntries()) !== sum.sig) buildSummary();
  for (const c of sum.cards) renderCard(c, te);
  refitSummary();
}

// ================================================================== 一律在最上層
// 網頁無法自己置頂，所以請後端用 Win32 API 設定。為了讓後端找到「正在顯示本頁」的那個視窗，
// 先把標題暫時加上一段隨機代碼，後端依代碼找到視窗後再把標題改回來。
async function applyTopmost(on) {
  const token = 'hwm' + Math.random().toString(36).slice(2, 8);
  const orig = document.title;
  let r;
  if (!S.winCtl) document.title = `${orig} ‧ ${token}`;   // 已登記的獨立視窗不需要再借用標題
  try {
    if (!S.winCtl) await new Promise(res => setTimeout(res, 150));
    r = await api.post('/api/topmost', { on, token, cid: S.cid });
  } catch {
    r = { ok: false, message: '無法連線到監控程式' };
  } finally {
    document.title = orig;
  }
  if (r.error || r.ok === undefined) {
    // 舊版後端沒有這個 API
    r = { ok: false, oldBackend: true, message: '執行中的監控程式是舊版，請按上方「立即重新啟動」後再試' };
  }
  // pending：Windows 暫時拒絕（偶爾發生在剛登入時），後端會自動重試到成功，按鈕照設定顯示為開啟
  if (r.ok || r.pending) S.topmost = on;
  updateTopmostButtons();
  return r;
}

async function toggleTopmost() {
  const on = !S.topmost;
  $$('.pin-btn').forEach(b => b.classList.add('busy'));
  const r = await applyTopmost(on);
  $$('.pin-btn').forEach(b => b.classList.remove('busy'));
  if (r.ok || r.pending) {
    api.post('/api/settings', { always_on_top: on }).catch(() => {});
    if (S.status) S.status.settings.always_on_top = on;
    toast(r.pending ? r.message : on ? '已開啟：一律在最上層' : '已關閉：一律在最上層');
  } else {
    toast(r.message || '設定失敗', 4500);
  }
}

function updateTopmostButtons() {
  $$('.pin-btn').forEach(b => {
    b.classList.toggle('is-on', !!S.topmost);
    b.setAttribute('aria-pressed', S.topmost ? 'true' : 'false');
    b.title = S.topmost ? '一律在最上層：開啟（按一下關閉）' : '一律在最上層：關閉（按一下開啟）';
  });
}

// ================================================================== 摘要介面透明度
// 網頁無法讓自己的視窗半透明，由後端以 Win32 API（WS_EX_LAYERED）設定；只套用在摘要介面，完整介面一律不透明。
// 拉桿拖曳時即時套用並儲存：一次只送一個請求，送完再送最新的值（不會堆積，也不會同時寫入設定檔）。
const MAX_TRANSPARENCY = 80;
const opa = { sending: false, want: null };

function transparency() {
  return S.status && S.status.settings ? +S.status.settings.summary_transparency || 0 : 0;
}

function opacityAvailable() { return S.winCtl && !S.backendOld; }

function updateOpacityUI(v = transparency()) {
  const btn = $('#sumOpacityBtn');
  const ok = opacityAvailable();
  btn.disabled = !ok;
  btn.classList.toggle('is-on', ok && v > 0);
  btn.title = ok ? `透明度：${v}%（按一下調整；也可以在按鈕上捲動滑鼠滾輪）`
    : '透明度：只有獨立視窗（Edge 應用程式模式）可以調整';
  $('#opacityRange').value = v;
  $('#opacityVal').textContent = v + '%';
  if (!ok) toggleOpacityPop(false);
}

function setTransparency(v) {
  v = Math.max(0, Math.min(MAX_TRANSPARENCY, Math.round(v / 5) * 5));
  if (S.status && S.status.settings) S.status.settings.summary_transparency = v;
  updateOpacityUI(v);
  opa.want = v;
  if (!opa.sending) sendTransparency();
}

async function sendTransparency() {
  opa.sending = true;
  try {
    while (opa.want !== null) {
      const v = opa.want;
      opa.want = null;
      const r = await api.post('/api/settings', { summary_transparency: v }).catch(() => null);
      if (!r) { toast('設定失敗：無法連線到監控程式'); break; }
    }
  } finally {
    opa.sending = false;
  }
}

function toggleOpacityPop(open) {
  const pop = $('#opacityPop');
  open = open === undefined ? pop.hidden : open;
  pop.hidden = !open;
  $('#sumOpacityBtn').setAttribute('aria-expanded', open ? 'true' : 'false');
  if (open) $('#opacityRange').focus();
}

function bindOpacity() {
  const btn = $('#sumOpacityBtn');
  btn.onclick = () => toggleOpacityPop();
  $('#opacityRange').oninput = e => setTransparency(+e.target.value);
  // 在按鈕或面板上捲動滑鼠滾輪：每格 5%
  for (const el of [btn, $('#opacityPop')]) {
    el.addEventListener('wheel', e => {
      if (btn.disabled) return;
      e.preventDefault();
      setTransparency(transparency() + (e.deltaY < 0 ? 5 : -5));
    }, { passive: false });
  }
  document.addEventListener('pointerdown', e => { if (!e.target.closest('.opa-wrap')) toggleOpacityPop(false); });
  document.addEventListener('keydown', e => {
    if (e.key === 'Escape' && !$('#opacityPop').hidden) { toggleOpacityPop(false); btn.focus(); }
  });
}

// ================================================================== 磁碟健康頁
const dk = { cards: {}, sig: '' };

function buildDiskCards() {
  const el = $('#diskCards');
  $('#dailyHours').value = S.diskSettings.daily_hours ?? 8;
  const sig = S.disks.map(d => d.n).join(',');
  if (sig === dk.sig && el.children.length) return;
  dk.cards = {};
  dk.sig = sig;
  el.innerHTML = '';
  if (!S.disks.length) { el.innerHTML = `<div class="empty">讀取磁碟資訊中…</div>`; return; }
  for (const d of S.disks) {
    const card = document.createElement('div');
    card.className = 'disk-card';
    card.innerHTML = `
      <div class="dc-head"></div>
      <div class="dc-body">
        <div class="gauges"><div class="gauge life"></div><div class="gauge space"></div></div>
        <div class="facts"></div>
        <div class="estimate"></div>
      </div>
      <details class="smart"><summary>SMART 詳細資料</summary><div class="smart-body"></div></details>`;
    el.appendChild(card);
    dk.cards[d.n] = { card };
  }
  updateDiskCards();
}

/** 環狀圖：pct 為 0–100（null 表示沒有資料），colorVar 為 CSS 色彩變數名稱 */
function ringSvg(pct, colorVar, text, label) {
  const r = 60, C = 2 * Math.PI * r;
  const p = pct == null ? 0 : Math.max(0, Math.min(100, pct));
  return `<svg viewBox="0 0 150 150"><circle cx="75" cy="75" r="${r}" fill="none" stroke="var(--border)" stroke-width="12"/>
    <circle cx="75" cy="75" r="${r}" fill="none" stroke="${cssColor(colorVar)}" stroke-width="12" stroke-linecap="round"
      stroke-dasharray="${C * p / 100} ${C}" transform="rotate(-90 75 75)"/>
    <text x="75" y="72" text-anchor="middle" font-size="30" font-weight="600" fill="var(--text)">${text}</text>
    <text x="75" y="96" text-anchor="middle" font-size="12" fill="var(--text-2)">${label}</text></svg>`;
}

function lifeGaugeHtml(d) {
  const col = { good: '--good', caution: '--warn', bad: '--bad' }[d.health] || '--unknown';
  return ringSvg(d.life, col, d.life == null ? '—' : d.life + '%', '健康度') +
    `<div class="lbl">${d.smart_ok ? (d.protocol === 'NVMe' ? '依 NVMe「Percentage Used」' : '依 SMART 壽命屬性') : ''}</div>`;
}

/** 容量使用率：同一顆磁碟上所有磁碟區（磁碟機代號）合計 */
function spaceGaugeHtml(d) {
  const s = d.space;
  if (!s || !s.total) {
    const why = !s ? '' : s.letters ? '無法讀取磁碟區容量' : '沒有指派磁碟機代號';
    return ringSvg(null, '--unknown', '—', '容量使用率') + `<div class="lbl">${why}</div>`;
  }
  const pct = s.used / s.total * 100;
  const col = pct >= 90 ? '--bad' : pct >= 80 ? '--warn' : '--accent';
  return ringSvg(pct, col, Math.round(pct) + '%', '容量使用率') +
    `<div class="lbl">${fmtBytes(s.used)}／${fmtBytes(s.total)}<br>可用 ${fmtBytes(s.total - s.used)}（${esc(s.letters)}）</div>`;
}

function updateDiskCards() {
  if (S.tab !== 'disks') return;
  const sig = S.disks.map(d => d.n).join(',');
  if (sig !== dk.sig) { buildDiskCards(); return; }
  $('#dailyHours').value = S.diskSettings.daily_hours ?? 8;
  for (const d of S.disks) {
    const c = dk.cards[d.n];
    if (!c) continue;
    const { card } = c;
    const health = d.health || 'unknown';
    const tempTxt = d.temp != null ? `${d.temp} °C` : '—';
    $('.dc-head', card).innerHTML = `<h2>磁碟 ${d.n}：${esc(d.model || '未知型號')}</h2>
      <span class="meta">${esc(fmtCap(d.size))} · ${d.ssd ? 'SSD' : d.ssd === false ? 'HDD' : ''} · ${esc(d.protocol || d.bus || '')}</span>
      <span class="grow"></span>
      <span class="badge ${health}">健康狀態：${healthText(health)}${d.life != null ? `（健康度 ${d.life}%）` : ''}</span>
      <span class="badge ${d.temp >= 70 ? 'bad' : d.temp >= 60 ? 'caution' : 'unknown'}">溫度 ${tempTxt}</span>`;
    $('.gauge.life', card).innerHTML = lifeGaugeHtml(d);
    $('.gauge.space', card).innerHTML = spaceGaugeHtml(d);
    const days = d.poh != null ? ` <span class="muted">≈ ${fmtNum(d.poh / 24, 0)} 天</span>` : '';
    const facts = [
      ['介面', d.bus], ['韌體', d.firmware],
      ['序號', d.serial ? `<span class="serial" title="點一下顯示／隱藏" data-s="${esc(d.serial)}">${esc(maskSerial(d.serial))}</span>` : '—', true],
      ['通電時數', d.poh != null ? `${fmtNum(d.poh)} 小時${days}` : '—', true],
      ['通電次數', d.power_cycles != null ? fmtNum(d.power_cycles) + ' 次' : '—'],
      ['不安全關機', d.unsafe_shutdowns != null ? fmtNum(d.unsafe_shutdowns) + ' 次' : '—'],
      ['總寫入量', d.written != null ? fmtDecBytes(d.written) : '—'],
      ['總讀取量', d.read != null ? fmtDecBytes(d.read) : '—'],
    ];
    if (d.protocol === 'NVMe') {
      facts.push(['可用備用空間', d.spare != null ? `${d.spare}%（門檻 ${d.spare_threshold}%）` : '—']);
      facts.push(['媒體錯誤', d.media_errors != null ? fmtNum(d.media_errors) : '—']);
    }
    if (d.warn_temp) facts.push(['溫度門檻', `警告 ${d.warn_temp} °C／嚴重 ${d.crit_temp ?? '—'} °C`]);
    $('.facts', card).innerHTML = facts.map(([k, v, raw]) => `<div class="k">${k}</div><div class="v">${raw ? v : esc(v ?? '—')}</div>`).join('');
    $$('.serial', card).forEach(sp => sp.onclick = () => {
      sp.textContent = sp.textContent.includes('•') ? sp.dataset.s : maskSerial(sp.dataset.s);
    });
    $('.estimate', card).innerHTML = estimateHtml(d);
    const body = $('.smart-body', card);
    body.innerHTML = smartTableHtml(d);
  }
}

function maskSerial(s) { return s.length <= 4 ? s : s.slice(0, 4) + '•'.repeat(Math.min(10, s.length - 4)); }
function fmtCap(n) { return !n ? '' : n >= 1e12 ? (n / 1e12).toFixed(2) + ' TB' : Math.round(n / 1e9) + ' GB'; }

function estimateHtml(d) {
  const reasons = (d.reasons || []).length ? `<ul class="reasons">${d.reasons.map(r => `<li>${esc(r)}</li>`).join('')}</ul>` : '';
  if (!d.smart_ok) {
    return `<h3>預估剩餘壽命</h3><p>${esc(d.note || '無法讀取 SMART 資料')}</p>
      ${d.protocol === 'ATA' && !(S.status && S.status.admin) ? '<p><button class="btn small" onclick="window.__elevate()">以系統管理員重新啟動</button></p>' : ''}`;
  }
  const e = d.estimate || {};
  const hrs = e.observed_daily_hours || e.assumed_daily_hours || 8;
  const hrsTxt = e.observed_daily_hours ? `依實際觀察每日開機約 ${e.observed_daily_hours} 小時` : `假設每日開機 ${hrs} 小時`;
  let main = '', lines = [];
  if (e.method === 'wear') {
    const y = e.remaining_years;
    main = y > 20 ? '20 年以上' : `約 ${y} 年`;
    lines.push(`已使用壽命 ${d.used}%，平均每 1,000 通電小時消耗約 ${e.wear_per_1000h}%。`);
    lines.push(`依此速度約還可使用 <b>${fmtNum(e.remaining_poh)}</b> 通電小時（${hrsTxt}，≈ ${y > 100 ? '超過 100' : y} 年）。`);
    if (e.estimated_tbw) lines.push(`推估總寫入耐久 ≈ <b>${fmtDecBytes(e.estimated_tbw)}</b>，已寫入 ${fmtDecBytes(d.written)}，約剩 ${fmtDecBytes(e.remaining_tbw)}。`);
    if (e.observed_daily_written != null) lines.push(`本工具觀察 ${e.observed_days} 天：平均每日寫入 ${fmtDecBytes(e.observed_daily_written)}` +
      (e.remaining_years_by_writes ? `，依寫入量推估約 ${e.remaining_years_by_writes > 20 ? '20 年以上' : e.remaining_years_by_writes + ' 年'}。` : '。'));
    if (d.used < 3) lines.push('磨損仍很低（整數百分比），推估年限誤差較大。');
  } else if (e.method === 'too_new') {
    main = '磨損 < 1%';
    lines.push('已使用壽命低於 1%，磨損非常少，資料還不足以推估年限。');
  } else {
    main = d.ssd === false ? '傳統硬碟' : '無法推估';
    lines.push(d.ssd === false ? '傳統硬碟沒有磨損指標，請以健康狀態、重新配置磁區數與待定磁區數判斷；數值開始增加時建議盡快備份。'
      : '此磁碟沒有提供剩餘壽命屬性。');
  }
  return `<h3>預估剩餘壽命</h3><div class="big">${main}</div>${lines.map(l => `<p>${l}</p>`).join('')}${reasons}
    <p class="muted small">線性外推估計，僅供參考。SSD 的「已使用壽命」由廠商韌體計算，達 100% 後多半仍可運作，但應備份並規劃更換。</p>`;
}

function smartTableHtml(d) {
  if (d.fields) {
    return `<table class="smart-table"><thead><tr><th>項目</th><th>數值</th></tr></thead><tbody>
      ${d.fields.map(([k, v]) => `<tr><td class="nm">${esc(k)}</td><td class="mono">${esc(v)}</td></tr>`).join('')}</tbody></table>`;
  }
  if (d.attributes) {
    return `<table class="smart-table"><thead><tr><th>ID</th><th style="text-align:left">屬性</th><th>目前</th><th>最差</th><th>臨界</th><th>原始值</th></tr></thead><tbody>
      ${d.attributes.map(a => {
        const bad = a.threshold && a.current <= a.threshold;
        const warn = [5, 197, 198].includes(a.id) && (a.raw & 0xFFFFFFFF) > 0;
        return `<tr class="${bad ? 'badrow' : warn ? 'warnrow' : ''}"><td class="mono">${a.id.toString(16).toUpperCase().padStart(2, '0')}</td><td class="nm">${esc(a.name)}</td>
          <td>${a.current}</td><td>${a.worst}</td><td>${a.threshold}</td><td class="mono">${fmtNum(a.raw)} <span class="muted">(${a.raw_hex})</span></td></tr>`;
      }).join('')}</tbody></table>`;
  }
  return `<p class="muted" style="padding:0 16px 12px">${esc(d.note || '沒有 SMART 資料')}</p>`;
}

// ================================================================== 資料來源與設定
async function renderSources() {
  const st = S.status;
  if (!st) return;
  const el = $('#sourcesPane');
  const focused = document.activeElement && el.contains(document.activeElement);
  if (focused || S.srcDirty) return; // 使用者正在編輯表單時不重繪
  el.oninput = el.onchange = () => { S.srcDirty = true; };
  const s = st.settings;
  const provHtml = st.providers.map(p => {
    const connected = p.ok && !(p.key === 'hwinfo' && !p.status.startsWith('已連線'));
    const dot = connected ? 'ok' : (p.key === 'hwinfo' && p.ok ? 'wait' : '');
    return `<div class="prov"><span class="dot ${dot}"></span>
      <div><div class="name">${esc(p.title)}</div><div class="desc">${esc(p.description)}</div>${p.detail ? `<div class="det">${esc(p.detail)}</div>` : ''}</div>
      <div class="st">${esc(p.status)}</div></div>`;
  }).join('');
  const sys = st.board ? `${st.board.Manufacturer || ''} ${st.board.Product || ''}` : '—';
  const bios = st.bios ? `${st.bios.SMBIOSBIOSVersion || ''}（${st.bios.ReleaseDate || ''}）` : '—';
  const au = st.autostart;
  const autoHtml = au ? `
    <div class="card">
      <h2>開機啟動</h2>
      <label class="switch-row"><input type="checkbox" class="switch" id="autoStart" ${au.enabled ? 'checked' : ''}>
        <span><b>登入 Windows 時自動啟動監控程式</b></span></label>
      <label class="switch-row sub"><input type="checkbox" class="switch" id="autoOpen" ${s.autostart_open !== false ? 'checked' : ''} ${au.enabled ? '' : 'disabled'}>
        <span>啟動後開啟監控視窗 <span class="muted small">（關閉時只在背景持續記錄；要查看時再執行一次程式即可開啟視窗）</span></span></label>
      <p class="muted small" style="padding-left:46px;margin:2px 0 6px">開啟監控視窗時（開機或手動）一律沿用上次關閉時的介面（摘要或完整）、位置與大小。</p>
      <label class="switch-row sub"><input type="checkbox" class="switch" id="autoAdmin" ${au.mode === 'admin' || (!au.enabled && s.autostart_admin) ? 'checked' : ''} ${au.enabled && au.can_admin ? '' : 'disabled'}>
        <span>以系統管理員身分啟動 <span class="muted small">（使用 Windows 工作排程器，登入時不會跳出 UAC 確認；LibreHardwareMonitor 需要）</span></span></label>
      ${au.enabled && !au.can_admin ? `<p class="warn-text">${au.mode === 'admin' ? '要更改或關閉「以系統管理員身分」的開機啟動，' : '要改成以系統管理員身分啟動，'}監控程式需正以系統管理員執行，請先按下方「以系統管理員重新啟動」。</p>` : ''}
      ${au.stale ? '<p class="warn-text">登記的啟動路徑與目前程式位置不同（程式可能被搬移過），請把開關關閉再開啟以更新。</p>' : ''}
      ${au.both ? '<p class="warn-text">同時存在工作排程與啟動登錄項，登入時可能會啟動兩次；把開關關閉再開啟即可整理。</p>' : ''}
      <p class="muted small">
        ${au.mode === 'admin'
          ? '登入後由工作排程器以<b>系統管理員權限</b>啟動（工作名稱「電腦硬體監控工具」，可在「工作排程器」中查看）。監控視窗本身仍以一般權限開啟。'
          : '以目前使用者、<b>一般權限</b>啟動；LibreHardwareMonitor 的讀數需要改用「以系統管理員身分啟動」。'}
        ${au.console ? '命令視窗會自動縮到工作列，關閉它即結束程式。' : '在背景執行，沒有命令視窗；要結束時按本頁下方的「結束程式」。'}
        ${au.enabled && au.command ? `<br>啟動命令：<span class="mono">${esc(au.command)}</span>` : ''}</p>
    </div>` : '';
  el.innerHTML = autoHtml + `
    <div class="card">
      <h2>執行權限</h2>
      <p>${st.admin ? '✅ 目前以 <b>系統管理員</b> 身分執行。' : '目前以 <b>一般權限</b> 執行。CPU/GPU 使用率、記憶體、磁碟讀寫、網路、NVMe 健康度、NVIDIA 顯示卡都不需要系統管理員權限；SATA 硬碟 SMART 與 LibreHardwareMonitor 需要。'}</p>
      <label class="switch-row"><input type="checkbox" class="switch" id="elevStart" ${s.elevate_on_start !== false ? 'checked' : ''}>
        <span><b>啟動時自動以系統管理員身分執行</b> <span class="muted small">（開啟程式時跳出 UAC 確認；選「否」則以一般權限執行。開機啟動依上方「開機啟動」的設定，不會跳出確認）</span></span></label>
      ${st.admin ? '' : '<div class="actions"><button class="btn primary" id="srcElevate">以系統管理員重新啟動</button></div>'}
    </div>
    <div class="card">
      <h2>資料來源</h2>
      ${provHtml}
    </div>
    <div class="card" id="pawnioCard">${pawnioHtml()}</div>
    <div class="card">
      <h2>如何取得 CPU 溫度與主機板風扇轉速</h2>
      <p>CPU 核心溫度、主機板溫度與 CPU／機殼風扇轉速必須透過核心驅動讀取硬體暫存器，Windows 沒有提供一般程式可用的介面。本工具支援兩種方式：</p>
      <h3>方式 A：HWiNFO 共享記憶體（已安裝 HWiNFO 時建議）</h3>
      <ol>
        <li>開啟 HWiNFO64，選擇「Sensors-only」（僅感測器）模式。</li>
        <li>在感測器視窗按下方的齒輪「Configure Sensors」，或在主畫面開啟 Settings（設定）。</li>
        <li>在 General / User Interface 頁籤勾選 <b>Shared Memory Support</b>，按 OK。</li>
        <li>保持 HWiNFO 感測器視窗開啟（可最小化）。本工具會在幾秒內自動連上，CPU 溫度與 HWiNFO 的溫度、風扇讀數會出現在「硬體重點資訊」、「溫度」、「風扇」頁籤。</li>
      </ol>
      <p class="muted">注意：HWiNFO 免費版的共享記憶體功能有時間限制（啟用後約 12 小時會自動關閉，需要重新勾選），Pro 版無此限制。</p>
      <h3>方式 B：LibreHardwareMonitor（開放原始碼，不需另外開程式）</h3>
      <ol>
        <li>按上方「PawnIO 驅動」的「一鍵安裝」：自動下載安裝驅動、啟用 LibreHardwareMonitor 並重新啟動（需要系統管理員）。</li>
        <li>或手動安裝 PawnIO（官方網站 <span class="mono">pawnio.eu</span>），再到下方設定勾選「啟用 LibreHardwareMonitor」並以系統管理員重新啟動。</li>
      </ol>
    </div>
    <div class="card">
      <h2>設定</h2>
      <div class="form">
        <label for="setInterval">取樣間隔</label>
        <select id="setInterval">${[0.5, 1, 2, 5].map(v => `<option value="${v}" ${+s.interval === v ? 'selected' : ''}>${v} 秒</option>`).join('')}</select>
        <label for="setHistory">保留歷史</label>
        <select id="setHistory">${[10, 30, 60, 120, 240].map(v => `<option value="${v}" ${+s.history_minutes === v ? 'selected' : ''}>${v} 分鐘</option>`).join('')}</select>
        <label for="setOpen">開啟方式</label>
        <select id="setOpen">
          <option value="app" ${s.open_mode === 'app' ? 'selected' : ''}>獨立視窗（Edge 應用程式模式）</option>
          <option value="browser" ${s.open_mode === 'browser' ? 'selected' : ''}>預設瀏覽器分頁</option>
          <option value="none" ${s.open_mode === 'none' ? 'selected' : ''}>不自動開啟</option>
        </select>
        <label for="setSnap">摘要視窗磁吸</label>
        <label style="color:var(--text)"><input type="checkbox" id="setSnap" ${s.summary_snap !== false ? 'checked' : ''}> 收合時，把視窗拖到螢幕邊緣附近放開，會自動吸附貼齊邊緣</label>
        <label for="setLhm">LibreHardwareMonitor</label>
        <label style="color:var(--text)"><input type="checkbox" id="setLhm" ${s.lhm_enabled ? 'checked' : ''}> 啟用（需系統管理員；CPU/主機板感測需 PawnIO）</label>
      </div>
      <div class="actions">
        <button class="btn primary" id="saveSettings">儲存設定</button>
        <button class="btn" id="restartBtn">重新啟動程式</button>
        <span class="muted small" id="saveMsg"></span>
      </div>
    </div>
    <div class="card">
      <h2>匯出記錄</h2>
      <p>將目前圖表時間範圍（最近 ${Math.round(S.win / 60)} 分鐘）內所有感測器的數值匯出成 CSV 檔，可用 Excel 開啟。</p>
      <div class="actions"><a class="btn" href="/api/export.csv?window=${Math.ceil(S.win / (store.interval || 1))}">匯出 CSV</a></div>
    </div>
    <div class="card">
      <h2>系統資訊</h2>
      <div class="kv">
        <div class="k">電腦名稱</div><div class="v">${esc(st.computer)}</div>
        <div class="k">作業系統</div><div class="v">${esc(st.os)}</div>
        <div class="k">主機板</div><div class="v">${esc(sys)}</div>
        <div class="k">BIOS</div><div class="v">${esc(bios)}</div>
        <div class="k">程式版本</div><div class="v">${esc(st.version)}（啟動於 ${fmtTime(st.started)}，PID ${st.pid}）</div>
        <div class="k">資料位址</div><div class="v mono">${esc(location.origin)}</div>
      </div>
      <div class="actions"><button class="btn danger" id="quitBtn">結束程式</button></div>
    </div>`;
  // 開機啟動：切換後立即生效（不需要按「儲存設定」，也不標記表單為編輯中）
  const autoStart = $('#autoStart'), autoOpen = $('#autoOpen'), autoAdmin = $('#autoAdmin');
  if (autoStart) {
    for (const inp of [autoStart, autoOpen, autoAdmin]) inp.oninput = e => e.stopPropagation();
    autoAdmin.onchange = async e => {
      e.stopPropagation();
      autoAdmin.disabled = true;
      const r = await api.post('/api/autostart', { enabled: true, admin: autoAdmin.checked })
        .catch(() => ({ ok: false, message: '無法連線到監控程式' }));
      if (r.ok !== undefined && S.status) {
        const { ok, message, notice, ...state } = r;
        S.status.autostart = state;
      }
      toast(r.ok ? (r.mode === 'admin' ? '開機時會以系統管理員身分啟動（已建立工作排程）' : '開機時會以一般權限啟動')
        : (r.message || '設定失敗'), r.ok ? 3000 : 6000);
      autoAdmin.blur();
      renderSources();
    };
    autoStart.onchange = async e => {
      e.stopPropagation();
      autoStart.disabled = true;
      const want = autoStart.checked;
      const r = await api.post('/api/autostart', { enabled: want }).catch(() => ({ ok: false, message: '無法連線到監控程式' }));
      if (r.ok !== undefined && S.status) {
        const { ok, message, notice, ...state } = r;
        S.status.autostart = state;
      }
      toast(r.ok ? (r.notice || (r.enabled ? '已開啟開機啟動' : '已關閉開機啟動')) : (r.message || '設定失敗'),
        r.ok && !r.notice ? 2600 : 6000);
      autoStart.blur();
      renderSources();
    };
    autoOpen.onchange = async e => {
      e.stopPropagation();
      const r = await api.post('/api/settings', { autostart_open: autoOpen.checked }).catch(() => null);
      if (r && r.settings && S.status) S.status.settings = r.settings;
      toast(r ? (autoOpen.checked ? '開機啟動後會開啟監控視窗' : '開機啟動後只在背景記錄') : '設定失敗');
      autoOpen.blur();
      renderSources();   // 更新「以摘要介面開啟」是否可選
    };
  }
  const elevStart = $('#elevStart');
  elevStart.oninput = e => e.stopPropagation();   // 立即生效，不標記表單為編輯中
  elevStart.onchange = async e => {
    e.stopPropagation();
    const r = await api.post('/api/settings', { elevate_on_start: elevStart.checked }).catch(() => null);
    if (r && r.settings && S.status) S.status.settings = r.settings;
    toast(r ? (elevStart.checked ? '之後開啟程式時會要求系統管理員權限' : '之後開啟程式時以一般權限執行') : '設定失敗');
    elevStart.blur();
  };
  const elev = $('#srcElevate');
  if (elev) elev.onclick = elevate;
  $('#saveSettings').onclick = async () => {
    const body = {
      interval: +$('#setInterval').value, history_minutes: +$('#setHistory').value,
      open_mode: $('#setOpen').value, lhm_enabled: $('#setLhm').checked, summary_snap: $('#setSnap').checked,
    };
    const r = await api.post('/api/settings', body);
    $('#saveMsg').textContent = r.restart_required ? '已儲存，部分設定需要重新啟動程式才會生效。' : '已儲存。';
    S.status.settings = r.settings;
    S.srcDirty = false;
    document.activeElement && document.activeElement.blur();
  };
  $('#restartBtn').onclick = async () => {
    const r = await api.post('/api/restart');
    toast(r.ok ? '重新啟動中…' : r.message);
  };
  bindPawnio();
  refreshPawnio();
  $('#quitBtn').onclick = async () => {
    if (!confirm('確定要結束監控程式？')) return;
    await api.post('/api/quit');
    document.body.innerHTML = '<div class="empty" style="margin-top:20vh">監控程式已結束，可以關閉此視窗。</div>';
  };
}

// ---------------------------------------------------------------- PawnIO 驅動（CPU 溫度、主機板風扇需要）
// Windows 不允許一般程式直接讀 CPU／主機板晶片的暫存器，一定要有核心驅動；這裡讓使用者一鍵安裝，不必自己去找。
function pawnioHtml() {
  const p = S.pawnio;
  const head = '<h2>PawnIO 驅動（CPU 溫度、主機板風扇）</h2>';
  if (!p) return head + '<p class="muted">正在檢查…</p>';
  const st = p.status, ins = p.install, lhm = (S.status?.providers || []).find(x => x.key === 'lhm');
  const running = ins.state === 'running';
  let line, btn = '';
  if (st.installed && st.outdated) {
    line = `<span class="dot"></span>已安裝 ${esc(st.version || '')}，版本過舊（需要 2.0 以上）`;
    btn = `<button class="btn primary" id="pawnioInstall" ${!p.admin || running ? 'disabled' : ''}>${running ? '更新中…' : '更新 PawnIO'}</button>`;
  } else if (st.installed) {
    line = `<span class="dot ok"></span>已安裝${st.version ? ' ' + esc(st.version) : ''}（驅動${esc(st.service || '')}）`;
    if (!p.lhm_enabled) btn = `<button class="btn primary" id="pawnioEnable">啟用 CPU 溫度與主機板感測</button>`;
    else if (lhm && lhm.ok) line += `　·　LibreHardwareMonitor ${esc(lhm.status)}`;
    else if (lhm) line += `　·　LibreHardwareMonitor：${esc(lhm.status)}`;
  } else {
    line = '<span class="dot"></span>未安裝：讀不到 CPU 核心溫度、主機板溫度與風扇，也不能控制主機板風扇';
    btn = `<button class="btn primary" id="pawnioInstall" ${!p.admin || running ? 'disabled' : ''}>${running ? '安裝中…' : '一鍵安裝 PawnIO'}</button>`;
  }
  const note = (!st.installed || st.outdated) ? (p.admin
    ? `<p class="muted small">${p.bundled
        ? '使用本程式附帶的 PawnIO 2.2.0 官方安裝檔，不需要網路；安裝前會核對官方雜湊值與作者 namazso 的數位簽章。'
        : `會${p.winget ? '用 Windows 內建的 winget ' : ''}從官方來源（github.com/namazso/PawnIO.Setup）下載${p.winget ? '並核對雜湊值' : '，核對官方雜湊值與作者 namazso 的數位簽章後'}安裝（需要網路）。`}PawnIO 是 namazso 開發的免費已簽章驅動，LibreHardwareMonitor 也使用它。完成後會自動啟用 LibreHardwareMonitor 並重新啟動本程式。</p>`
    : '<p class="muted small">安裝驅動需要系統管理員權限：請先按右上角提示列的「以系統管理員重新啟動」。公司電腦若沒有管理員權限，無法安裝驅動，仍可使用不需驅動的讀數（CPU 使用率與降頻、記憶體、磁碟、網路、NVIDIA 顯示卡、電池、ACPI 熱區）。</p>') : '';
  const steps = ins.steps && ins.steps.length
    ? `<div class="pawnio-log small ${ins.state === 'failed' ? 'bad' : ''}">${ins.steps.map(x => `<div>${esc(x)}</div>`).join('')}</div>` : '';
  return `${head}<div class="pawnio-line">${line}</div>${btn ? `<div class="actions">${btn}</div>` : ''}${note}${steps}`;
}

function bindPawnio() {
  const ins = $('#pawnioInstall');
  if (ins) ins.onclick = async () => {
    if (!confirm('將從官方來源下載並安裝 PawnIO 驅動（免費軟體，作者 namazso）。\n安裝完成後會自動啟用 LibreHardwareMonitor 並重新啟動本程式。\n\n要繼續嗎？')) return;
    const r = await api.post('/api/pawnio/install').catch(() => null);
    if (!r || !r.ok) { toast(r && r.message ? r.message : '無法開始安裝'); return; }
    S.pawnio = r.state;
    paintPawnio();
    pollPawnio();
  };
  const en = $('#pawnioEnable');
  if (en) en.onclick = async () => {
    await api.post('/api/settings', { lhm_enabled: true });
    const r = await api.post('/api/restart');
    toast(r.ok ? '已啟用，重新啟動中…' : r.message);
  };
}

function paintPawnio() {
  const card = $('#pawnioCard');
  if (!card) return;
  card.innerHTML = pawnioHtml();
  bindPawnio();
}

async function refreshPawnio() {
  try { S.pawnio = await api.get('/api/pawnio'); } catch { return; }
  paintPawnio();
  if (S.pawnio.install.state === 'running') pollPawnio();
}

function pollPawnio() {
  clearTimeout(pollPawnio.h);
  pollPawnio.h = setTimeout(async () => {
    await refreshPawnio();
  }, 1500);
}

async function restartBackend() {
  $('#updateRestartBtn').disabled = true;
  try {
    const r = await api.post('/api/restart');
    toast(r.ok ? '重新啟動中，稍候會自動重新連線…' : (r.message || '重新啟動失敗'), 5000);
  } catch {
    toast('重新啟動失敗');
  }
  setTimeout(() => { $('#updateRestartBtn').disabled = false; }, 8000);
}

async function elevate() {
  toast('請在 Windows 的 UAC 視窗中按「是」…', 6000);
  try {
    const r = await api.post('/api/elevate');
    toast(r.ok ? '已以系統管理員身分重新啟動，正在重新連線…' : r.message, 5000);
  } catch {
    toast('提權失敗');
  }
}
window.__elevate = elevate;

// ================================================================== 啟動
async function boot() {
  applyTheme();
  bindUI();
  measureSlots();
  $('#winSel').value = String(S.win);
  $('#sumWin').value = String(S.win);
  for (let i = 0; ; i++) {
    try {
      await refreshStatus();
      if (S.status.ready) break;
    } catch { setConn(false); }
    await new Promise(r => setTimeout(r, 500));
  }
  adoptServerPrefs(S.status);   // 以設定檔裡記住的外觀偏好為準（上次的介面、頁籤、時間範圍、深淺色…）
  await refreshMeta();
  await loadHistory();
  await refreshDisks();
  setConn(true);
  S.lastBuiltMeta = S.metaVersion;
  updateLockButtons();
  // 上次關閉時是摘要介面就以摘要開啟（監控程式開啟視窗時也會加上 ?view=summary）。後端會把視窗移到上次記住的位置
  const params = new URLSearchParams(location.search);
  const viaSummary = params.get('view') === 'summary';
  if (viaSummary) history.replaceState(null, '', location.pathname);
  const asSummary = viaSummary || S.summary;
  // 獨立視窗：交給後端管理位置（一般瀏覽器分頁會登記失敗，不影響其他功能）；以完整介面開啟時還原上次的位置與大小
  await registerWindow(!asSummary);
  if (asSummary) setSummary(true, { boot: true });
  else switchTab(S.tab);
  updateTopmostButtons();
  updateOpacityUI();
  if (S.status.settings && S.status.settings.always_on_top) applyTopmost(true);   // 恢復上次的置頂設定（沒成功時由後端持續重試）
  setTimeout(poll, 300);
}

boot();
