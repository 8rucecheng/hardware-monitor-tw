// 數值格式化工具
export function fmtBytes(v, dec = 1) {
  if (v == null || isNaN(v)) return '—';
  const u = ['B', 'KB', 'MB', 'GB', 'TB', 'PB'];
  let i = 0;
  let x = Math.abs(v);
  while (x >= 1024 && i < u.length - 1) { x /= 1024; i++; }
  const d = i === 0 ? 0 : (x >= 100 ? 0 : dec);
  return (v < 0 ? '-' : '') + x.toFixed(d) + ' ' + u[i];
}

export function fmtDecBytes(v) {
  if (v == null || isNaN(v)) return '—';
  if (v >= 1e12) return (v / 1e12).toFixed(2) + ' TB';
  if (v >= 1e9) return (v / 1e9).toFixed(1) + ' GB';
  if (v >= 1e6) return (v / 1e6).toFixed(1) + ' MB';
  return (v / 1e3).toFixed(0) + ' KB';
}

export function fmtRate(v) { return v == null || isNaN(v) ? '—' : fmtBytes(v) + '/s'; }

export function fmtBits(v) {
  if (v == null || isNaN(v)) return '—';
  const u = ['bps', 'Kbps', 'Mbps', 'Gbps'];
  let i = 0, x = v;
  while (x >= 1000 && i < u.length - 1) { x /= 1000; i++; }
  return x.toFixed(x >= 100 || i === 0 ? 0 : 1) + ' ' + u[i];
}

export function fmtDuration(sec) {
  if (sec == null || isNaN(sec)) return '—';
  sec = Math.floor(sec);
  const d = Math.floor(sec / 86400), h = Math.floor(sec % 86400 / 3600),
    m = Math.floor(sec % 3600 / 60), s = sec % 60;
  const p = n => String(n).padStart(2, '0');
  return `${d}:${p(h)}:${p(m)}:${p(s)}`;
}

export function fmtClock(mhz) {
  if (mhz == null || isNaN(mhz)) return '—';
  return mhz >= 1000 ? (mhz / 1000).toFixed(2) + ' GHz' : Math.round(mhz) + ' MHz';
}

export function fmtNum(v, dec = 0) {
  if (v == null || isNaN(v)) return '—';
  return Number(v).toLocaleString('zh-TW', { minimumFractionDigits: dec, maximumFractionDigits: dec });
}

// 依感測器單位格式化
export function fmtSensor(v, s) {
  if (v == null || isNaN(v)) return '—';
  const dec = s && s.decimals != null ? s.decimals : 1;
  switch (s && s.unit) {
    case '%': return v.toFixed(dec) + ' %';
    case '°C': return v.toFixed(dec) + ' °C';
    case 'RPM': return fmtNum(v, 0) + ' RPM';
    case 'MHz': return fmtNum(v, 0) + ' MHz';
    case 'B': return fmtBytes(v);
    case 'B/s': return fmtRate(v);
    case 'bps': return fmtBits(v);
    case 'W': return v.toFixed(dec) + ' W';
    case 'V': return v.toFixed(3) + ' V';
    case 'A': return v.toFixed(2) + ' A';
    case 'h': return fmtNum(v, 0) + ' 小時';
    case 's': return fmtDuration(v);
    case 'ms': return v.toFixed(2) + ' ms';
    case 'GB': return v.toFixed(2) + ' GB';
    case 'MB': return v.toFixed(1) + ' MB';
    case '': case undefined: case null: return fmtNum(v, dec);
    default: return (Math.abs(v) >= 100 ? fmtNum(v, 0) : v.toFixed(dec)) + ' ' + s.unit;
  }
}

// 圖表 Y 軸用的簡短格式
export function axisFormatter(unit) {
  switch (unit) {
    case 'B/s': return v => fmtRate(v);
    case 'B': return v => fmtBytes(v, 0);
    case 'bps': return v => fmtBits(v);
    case '%': return v => Math.round(v) + '%';
    case '°C': return v => Math.round(v) + '°C';
    case 'MHz': return v => v >= 1000 ? (v / 1000).toFixed(1) + ' GHz' : Math.round(v) + ' MHz';
    case 'RPM': return v => fmtNum(v) + ' RPM';
    case 'W': return v => Math.round(v) + ' W';
    case 'ms': return v => v.toFixed(1) + ' ms';
    default: return v => (Math.abs(v) >= 100 ? fmtNum(v) : +v.toFixed(2)) + (unit ? ' ' + unit : '');
  }
}

export function fmtTime(t) {
  const d = new Date(t * 1000);
  const p = n => String(n).padStart(2, '0');
  return `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
}

export function fmtWindow(sec) {
  if (sec < 60) return `${sec} 秒`;
  return `${Math.round(sec / 60)} 分鐘`;
}

export function esc(s) {
  return String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

// 「好看」的上限值：1、2、2.5、5 × 10^n；位元組類用 1024 進位
export function niceCeil(v, binary = false) {
  if (!(v > 0)) return 1;
  if (binary) {
    let base = 1;
    while (v > base * 1024) base *= 1024;
    const r = v / base;
    for (const m of [1, 2, 4, 8, 16, 32, 64, 128, 256, 512, 1024]) if (r <= m) return m * base;
    return 1024 * base;
  }
  const e = Math.pow(10, Math.floor(Math.log10(v)));
  for (const m of [1, 1.2, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10]) if (v <= m * e) return m * e;
  return 10 * e;
}
