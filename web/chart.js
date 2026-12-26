// 輕量 Canvas 折線圖（工作管理員風格），不依賴外部函式庫
import { niceCeil, fmtTime, fmtWindow, esc } from './format.js';

let themeCache = null;
export function invalidateTheme() { themeCache = null; }
function theme() {
  if (themeCache) return themeCache;
  const cs = getComputedStyle(document.documentElement);
  const g = n => cs.getPropertyValue(n).trim();
  themeCache = {
    grid: g('--grid'), border: g('--chart-border'), bg: g('--chart-bg'), text: g('--text-3'),
    cross: g('--text-2'),
  };
  return themeCache;
}
export function cssColor(name) {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim() || name;
}

function lowerBound(arr, x) {
  let lo = 0, hi = arr.length;
  while (lo < hi) { const m = (lo + hi) >> 1; if (arr[m] < x) lo = m + 1; else hi = m; }
  return lo;
}

function withAlpha(color, a) {
  if (color.startsWith('#')) {
    let c = color.slice(1);
    if (c.length === 3) c = c.split('').map(x => x + x).join('');
    const n = parseInt(c, 16);
    return `rgba(${n >> 16 & 255},${n >> 8 & 255},${n & 255},${a})`;
  }
  if (color.startsWith('rgb(')) return color.replace('rgb(', 'rgba(').replace(')', `,${a})`);
  return color;
}

/**
 * @param {HTMLElement} host 放置 canvas 的容器
 * @param {object} o 選項：series[{id,color,label,dash,fill,width}], yMin, yMax('auto'|number|fn), binary,
 *                   minTop, fmt(v)→字串, grid, gridCols, gridRows, spark(迷你圖), onMax(v)
 */
export class LineChart {
  constructor(host, o = {}) {
    this.host = host;
    this.o = Object.assign({ yMin: 0, yMax: 'auto', binary: false, minTop: 0, grid: true,
      gridCols: 10, gridRows: 5, spark: false, fmt: v => String(v), fill: true }, o);
    this.series = o.series || [];
    this.canvas = document.createElement('canvas');
    host.appendChild(this.canvas);
    this.ctx = this.canvas.getContext('2d');
    this.hoverX = null;
    if (!this.o.spark) {
      this.tip = document.createElement('div');
      this.tip.className = 'chart-tip';
      host.appendChild(this.tip);
      host.addEventListener('mousemove', e => { const r = this.canvas.getBoundingClientRect(); this.hoverX = e.clientX - r.left; this.redraw(); });
      host.addEventListener('mouseleave', () => { this.hoverX = null; this.tip.style.display = 'none'; this.redraw(); });
    }
    this.ro = new ResizeObserver(() => this.resize());
    this.ro.observe(host);
    this.resize();
  }

  destroy() { this.ro.disconnect(); }

  resize() {
    const dpr = window.devicePixelRatio || 1;
    const w = Math.max(10, this.host.clientWidth), h = Math.max(10, this.host.clientHeight);
    this.w = w; this.h = h;
    this.canvas.width = Math.round(w * dpr);
    this.canvas.height = Math.round(h * dpr);
    this.canvas.style.width = w + 'px';
    this.canvas.style.height = h + 'px';
    this.ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    this.redraw();
  }

  redraw() { if (this.last) this.draw(...this.last); }

  /** store: {t:[], v:{id:[]}}，tEnd：右端時間，win：視窗秒數 */
  draw(store, tEnd, win) {
    this.last = [store, tEnd, win];
    const { ctx, w, h, o } = this;
    if (!w || !h || !store) return;
    const th = theme();
    ctx.clearRect(0, 0, w, h);
    const t0 = tEnd - win;
    const T = store.t;
    const i0 = Math.max(0, lowerBound(T, t0) - 1);
    const n = T.length;

    // Y 範圍
    let yMax = o.yMax;
    if (typeof yMax === 'function') yMax = yMax(store);
    if (yMax === 'auto' || yMax == null || !(yMax > 0)) {
      let m = 0;
      for (const s of this.series) {
        const V = store.v[s.id];
        if (!V) continue;
        for (let i = i0; i < n; i++) { const v = V[i]; if (v != null && v > m) m = v; }
      }
      yMax = niceCeil(Math.max(m * 1.05, o.minTop || 0), o.binary);
    }
    let yMin = typeof o.yMin === 'function' ? o.yMin(store) : o.yMin;
    if (yMin === 'auto') {
      let m = Infinity;
      for (const s of this.series) {
        const V = store.v[s.id];
        if (!V) continue;
        for (let i = i0; i < n; i++) { const v = V[i]; if (v != null && v < m) m = v; }
      }
      yMin = isFinite(m) ? Math.max(0, Math.floor((m - (yMax - m) * 0.15) / 5) * 5) : 0;
    }
    this.yMax = yMax; this.yMin = yMin;
    if (o.onMax) o.onMax(yMax, yMin);

    const pad = o.spark ? 1 : 0;
    const X = t => (t - t0) / win * (w - 1);
    const Y = v => h - pad - (Math.min(Math.max(v, yMin), yMax) - yMin) / (yMax - yMin || 1) * (h - 2 * pad - 1) - 0.5;

    // 格線（隨時間捲動，像工作管理員）
    if (o.grid && !o.spark) {
      ctx.strokeStyle = th.grid;
      ctx.lineWidth = 1;
      ctx.beginPath();
      for (let r = 1; r < o.gridRows; r++) {
        const y = Math.round(h * r / o.gridRows) + 0.5;
        ctx.moveTo(0, y); ctx.lineTo(w, y);
      }
      const step = win / o.gridCols;
      const off = (tEnd % step) / step * (w / o.gridCols);
      for (let c = 0; c <= o.gridCols; c++) {
        const x = Math.round(w - off - c * w / o.gridCols) + 0.5;
        if (x > 0 && x < w) { ctx.moveTo(x, 0); ctx.lineTo(x, h); }
      }
      ctx.stroke();
    }

    // 資料線
    this.series.forEach((s, si) => {
      const V = store.v[s.id];
      if (!V) return;
      const color = s.color;
      ctx.lineWidth = s.width || (o.spark ? 1.25 : 1.5);
      ctx.strokeStyle = color;
      ctx.setLineDash(s.dash ? [4, 3] : []);
      const fill = s.fill ?? (o.fill && si === 0);
      // 分段（遇到 null 斷開）
      let seg = [];
      const flush = () => {
        if (seg.length < 1) return;
        if (fill && seg.length > 1) {
          ctx.beginPath();
          ctx.moveTo(seg[0][0], h);
          for (const [x, y] of seg) ctx.lineTo(x, y);
          ctx.lineTo(seg[seg.length - 1][0], h);
          ctx.closePath();
          ctx.fillStyle = withAlpha(color, o.spark ? 0.18 : 0.14);
          ctx.fill();
        }
        ctx.beginPath();
        ctx.moveTo(seg[0][0], seg[0][1]);
        if (seg.length === 1) ctx.lineTo(seg[0][0] + 1, seg[0][1]);
        for (let k = 1; k < seg.length; k++) ctx.lineTo(seg[k][0], seg[k][1]);
        ctx.stroke();
        seg = [];
      };
      let prevT = null;
      const gap = (store.interval || 1) * 3.5;
      for (let i = i0; i < n; i++) {
        const v = V[i];
        if (v == null || (prevT != null && T[i] - prevT > gap)) { flush(); }
        if (v != null) seg.push([X(T[i]), Y(v)]);
        prevT = T[i];
      }
      flush();
    });
    ctx.setLineDash([]);

    // 外框
    if (!o.spark) {
      ctx.strokeStyle = th.border;
      ctx.lineWidth = 1;
      ctx.strokeRect(0.5, 0.5, w - 1, h - 1);
    }

    // 滑鼠十字線與提示
    if (this.hoverX != null && this.tip && n) {
      const tx = t0 + this.hoverX / (w - 1) * win;
      let i = lowerBound(T, tx);
      if (i >= n) i = n - 1;
      if (i > 0 && Math.abs(T[i - 1] - tx) < Math.abs(T[i] - tx)) i--;
      if (T[i] >= t0) {
        const x = X(T[i]);
        ctx.strokeStyle = th.cross;
        ctx.setLineDash([2, 2]);
        ctx.beginPath(); ctx.moveTo(Math.round(x) + 0.5, 0); ctx.lineTo(Math.round(x) + 0.5, h); ctx.stroke();
        ctx.setLineDash([]);
        let html = `<div class="tt">${fmtTime(T[i])}</div>`;
        for (const s of this.series) {
          const V = store.v[s.id];
          const v = V ? V[i] : null;
          if (V) {
            ctx.fillStyle = s.color;
            if (v != null) { ctx.beginPath(); ctx.arc(x, Y(v), 3, 0, Math.PI * 2); ctx.fill(); }
          }
          html += `<div><i style="background:${s.color}"></i>${esc(s.label || '')} <b>${v == null ? '—' : esc((s.fmt || o.fmt)(v))}</b></div>`;
        }
        this.tip.innerHTML = html;
        this.tip.style.display = 'block';
        const tw = this.tip.offsetWidth;
        this.tip.style.left = (x + 12 + tw > w ? x - tw - 12 : x + 12) + 'px';
        this.tip.style.top = '6px';
      }
    }
  }
}

/** 建立含標題列與時間刻度的圖表區塊 */
export function chartBox(parent, { title = '', height = 220, cls = '', legend = null, ...opts }) {
  const box = document.createElement('div');
  box.className = 'chart-box ' + cls;
  box.innerHTML = `
    <div class="chart-head"><span class="ct">${esc(title)}</span><span class="clegend"></span><span class="cmax"></span></div>
    <div class="chart-canvas" style="height:${height}px"></div>
    <div class="chart-foot"><span class="cwin"></span><span class="cmin">0</span></div>`;
  parent.appendChild(box);
  const maxEl = box.querySelector('.cmax');
  const minEl = box.querySelector('.cmin');
  const fmt = opts.axisFmt || opts.fmt || (v => v);
  const chart = new LineChart(box.querySelector('.chart-canvas'), {
    ...opts,
    onMax: (mx, mn) => { maxEl.textContent = fmt(mx); minEl.textContent = fmt(mn || 0); },
  });
  chart.box = box;
  chart.winEl = box.querySelector('.cwin');
  chart.setLegend = items => {
    box.querySelector('.clegend').innerHTML = items.map(it =>
      `<span class="lg"><i style="background:${it.color}${it.dash ? ';background:repeating-linear-gradient(90deg,' + it.color + ' 0 4px,transparent 4px 7px)' : ''}"></i>${esc(it.label)}</span>`).join('');
  };
  if (legend) chart.setLegend(legend);
  const origDraw = chart.draw.bind(chart);
  chart.draw = (store, tEnd, win) => { chart.winEl.textContent = fmtWindow(win); origDraw(store, tEnd, win); };
  return chart;
}
