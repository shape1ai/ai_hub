// 每日花費長條圖（不需要網路、不依賴外部圖表套件）
// 規格：長條最寬 24px、頂端 4px 圓角、從同一條基準線長出；格線細、淡；
// 每根長條（含整欄空白區）都可 hover／鍵盤聚焦，顯示日期與金額；只直接標示最高的一天。
(function () {
  const root = document.getElementById('daily-chart');
  const dataEl = document.getElementById('daily-data');
  if (!root || !dataEl) return;

  const raw = JSON.parse(dataEl.textContent || '[]');
  let points = raw.map(function (d) {
    return { label: d.date.slice(5).replace('-', '/'), full: d.date, value: Number(d.spend) || 0 };
  });
  // 期間超過約 3 個月時改成「每月」一根，避免長條細到看不見
  if (points.length > 92) {
    const byMonth = new Map();
    raw.forEach(function (d) {
      const k = d.date.slice(0, 7);
      byMonth.set(k, (byMonth.get(k) || 0) + (Number(d.spend) || 0));
    });
    points = Array.from(byMonth, function (e) {
      return { label: e[0].slice(2).replace('-', '/'), full: e[0].replace('-', ' 年 ') + ' 月', value: e[1] };
    });
  }

  const svg = root.querySelector('svg');
  const tip = root.querySelector('.tooltip');
  const NS = 'http://www.w3.org/2000/svg';

  function money(v) {
    if (v === 0) return '$0';
    if (Math.abs(v) < 0.01) return '$' + v.toFixed(4);
    return '$' + v.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  }
  function tickText(v, step) {
    const digits = step < 0.01 ? 4 : step < 0.1 ? 3 : step < 1 ? 2 : (step % 1 ? 1 : 0);
    return '$' + v.toLocaleString('en-US', { minimumFractionDigits: digits, maximumFractionDigits: digits });
  }
  // 刻度取整齊的數字：間距只用 1、2、2.5、5 × 10 的次方（例如 0.5、1、1.5、2）
  function niceScale(v) {
    if (v <= 0) return { step: 0.25, count: 4 };
    const raw = v / 4;
    const mag = Math.pow(10, Math.floor(Math.log10(raw)));
    const mults = [1, 2, 2.5, 5, 10];
    let step = mag * 10;
    for (let i = 0; i < mults.length; i++) if (mults[i] * mag >= raw) { step = mults[i] * mag; break; }
    return { step: step, count: Math.max(1, Math.ceil(v / step - 1e-9)) };
  }
  function el(name, attrs, parent) {
    const n = document.createElementNS(NS, name);
    for (const k in attrs) n.setAttribute(k, attrs[k]);
    (parent || svg).appendChild(n);
    return n;
  }
  function label(x, y, s, cls, anchor) {
    const t = el('text', { x: x, y: y, class: cls, 'text-anchor': anchor || 'middle' });
    t.textContent = s; // 一律 textContent，不用 innerHTML
    return t;
  }
  function colPath(x, y, w, base) {
    const h = base - y;
    const r = Math.min(4, w / 2, h);
    return 'M' + x + ',' + base + 'V' + (y + r) + 'Q' + x + ',' + y + ' ' + (x + r) + ',' + y +
      'H' + (x + w - r) + 'Q' + (x + w) + ',' + y + ' ' + (x + w) + ',' + (y + r) + 'V' + base + 'Z';
  }

  function draw() {
    while (svg.firstChild) svg.removeChild(svg.firstChild);
    const W = Math.max(280, root.clientWidth);
    const H = 250, padL = 54, padR = 8, padT = 24, padB = 28;
    svg.setAttribute('viewBox', '0 0 ' + W + ' ' + H);
    svg.setAttribute('height', H);
    const plotW = W - padL - padR, plotH = H - padT - padB, base = padT + plotH;

    const maxV = points.reduce(function (m, p) { return Math.max(m, p.value); }, 0);
    const scale = niceScale(maxV), step = scale.step, ticks = scale.count, top = step * ticks;
    for (let i = 0; i <= ticks; i++) {
      const y = base - plotH * i / ticks;
      el('line', { x1: padL, x2: W - padR, y1: y, y2: y, class: i === 0 ? 'base' : 'gridline' });
      label(padL - 8, y + 4, tickText(step * i, step), 'tick', 'end');
    }

    const n = Math.max(points.length, 1);
    const slot = plotW / n;
    const bw = Math.max(2, Math.min(24, slot - 2));
    const every = Math.max(1, Math.ceil(n / Math.max(1, Math.floor(plotW / 58))));
    let peak = -1;
    points.forEach(function (p, i) { if (p.value > 0 && (peak < 0 || p.value > points[peak].value)) peak = i; });

    const cols = [];
    points.forEach(function (p, i) {
      const cx = padL + slot * i + slot / 2;
      const h = plotH * p.value / top;
      const y = base - h;
      // 命中區：整欄高度、比長條寬（含間隙），游標不用瞄準細長條
      const hit = el('rect', { x: padL + slot * i, y: padT, width: slot, height: plotH, class: 'hit', tabindex: 0,
        role: 'img', 'aria-label': p.full + ' ' + money(p.value) });
      const col = h > 0.5 ? el('path', { d: colPath(cx - bw / 2, y, bw, base), class: 'col' }) : null;
      cols.push(col);
      if (i % every === 0 || i === n - 1) label(cx, base + 18, p.label, 'tick');

      function show() {
        cols.forEach(function (c, j) { if (c) c.classList.toggle('dim', j !== i); });
        tip.textContent = '';
        const v = document.createElement('strong'); v.textContent = money(p.value);
        const d = document.createElement('span'); d.textContent = p.full;
        tip.appendChild(v); tip.appendChild(d);
        const left = Math.min(Math.max(cx, 60), W - 60);
        tip.style.left = left + 'px';
        tip.style.top = Math.min(y, base - 4) + 'px';
        tip.classList.add('show');
      }
      function hide() {
        cols.forEach(function (c) { if (c) c.classList.remove('dim'); });
        tip.classList.remove('show');
      }
      hit.addEventListener('pointerenter', show);
      hit.addEventListener('focus', show);
      hit.addEventListener('pointerleave', hide);
      hit.addEventListener('blur', hide);
    });

    // 只直接標示最高的一天（其他數值在提示框與表格裡）
    if (peak >= 0) {
      const cx = padL + slot * peak + slot / 2;
      const y = base - plotH * points[peak].value / top;
      const t = label(Math.min(Math.max(cx, padL + 30), W - padR - 30), y - 8, money(points[peak].value), 'peak');
      t.setAttribute('aria-hidden', 'true');
    }
  }

  draw();
  let timer;
  window.addEventListener('resize', function () { clearTimeout(timer); timer = setTimeout(draw, 120); });
})();
