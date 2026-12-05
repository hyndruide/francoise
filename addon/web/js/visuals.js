/**
 * Diagrams and charts in the chat.
 *
 * The assistant writes them as text, in fenced code blocks:
 * - ```mermaid : diagrams (flowchart, states, sequence, timeline, pie), drawn
 *   by mermaid.js, loaded only when the first diagram shows up (~2.7 MB).
 * - ```chart : measurements as JSON, drawn here: time series with uPlot,
 *   categories as SVG bars. One chart per unit (never two y-axes). A series
 *   may name a Home Assistant entity ({"entity_id": ...}) instead of carrying
 *   its data: the values are then fetched from the bridge (/api/chart-data),
 *   so the assistant never copies hundreds of points into its reply.
 *
 * Blocks are drawn once the message is complete (not while it streams). The
 * source stays reachable ("Code"), the data as a table ("Tableau"), and the
 * figure can be saved as PNG.
 */

// Dark categorical palette, fixed order (validated against the chat surface
// #1e222b: lightness band, chroma, CVD and normal-vision separation, 3:1 contrast).
const SERIES_COLORS = ['#338ced', '#e76624', '#00a888', '#d28e05', '#e24d8b', '#0aac23'];
const SURFACE = '#1e222b';
const TEXT = '#f0f3f6';
const TEXT_SECONDARY = '#9da7b3';
const GRID = 'rgba(255, 255, 255, 0.08)';
const FONT = '-apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif';
const CHART_HEIGHT = 260;
const MAX_POINTS = 2000;

const numberFormat = new Intl.NumberFormat('fr-FR', { maximumFractionDigits: 2 });
const fmt = (v) => (v == null || Number.isNaN(v) ? '—' : numberFormat.format(v));
const withUnit = (v, unit) => (v == null ? '—' : `${fmt(v)}${unit ? ` ${unit}` : ''}`);

import { apiCall } from './api.js';

// --------------------------------------------------------------------------
// Script loading (relative URLs: they follow the Home Assistant Ingress prefix)
const scripts = {};
function loadScript(src) {
  if (!scripts[src]) {
    scripts[src] = new Promise((resolve, reject) => {
      const tag = document.createElement('script');
      tag.src = src;
      tag.onload = resolve;
      tag.onerror = () => {
        delete scripts[src];
        tag.remove();
        reject(new Error(`chargement de ${src} impossible`));
      };
      document.head.appendChild(tag);
    });
  }
  return scripts[src];
}

function loadStyle(href) {
  if (document.querySelector(`link[href="${href}"]`)) return;
  const link = document.createElement('link');
  link.rel = 'stylesheet';
  link.href = href;
  document.head.appendChild(link);
}

let mermaidReady = null;
function loadMermaid() {
  if (!mermaidReady) {
    mermaidReady = loadScript('libs/mermaid.min.js').then(() => {
      window.mermaid.initialize({
        startOnLoad: false,
        securityLevel: 'strict',
        theme: 'dark',
        fontFamily: FONT,
        // SVG text instead of HTML labels: the PNG export can then draw it.
        htmlLabels: false,
        // Natural size (readable text), scrolled sideways when wider than the message.
        flowchart: { htmlLabels: false, curve: 'basis', useMaxWidth: false },
        sequence: { useMaxWidth: false },
        state: { useMaxWidth: false },
        timeline: { useMaxWidth: false },
        themeVariables: {
          background: SURFACE,
          primaryColor: '#262b36',
          primaryTextColor: TEXT,
          primaryBorderColor: '#338ced',
          lineColor: TEXT_SECONDARY,
          secondaryColor: '#262b36',
          tertiaryColor: '#17191e',
          fontSize: '14px',
        },
      });
      return window.mermaid;
    });
    mermaidReady.catch(() => {
      mermaidReady = null;
    });
  }
  return mermaidReady;
}

function loadUPlot() {
  loadStyle('libs/uPlot.min.css');
  return loadScript('libs/uPlot.iife.min.js').then(() => window.uPlot);
}

// mermaid.render is not re-entrant: one diagram at a time, results cached by source.
const svgCache = new Map();
let renderQueue = Promise.resolve();
let diagramCounter = 0;

function renderMermaid(source) {
  if (svgCache.has(source)) return Promise.resolve(svgCache.get(source));
  const job = renderQueue.then(async () => {
    const mermaid = await loadMermaid();
    const id = `mermaid-diagram-${++diagramCounter}`;
    try {
      const { svg } = await mermaid.render(id, source);
      svgCache.set(source, svg);
      return svg;
    } finally {
      document.getElementById(id)?.remove();
      document.getElementById(`d${id}`)?.remove();
    }
  });
  renderQueue = job.catch(() => {});
  return job;
}

// --------------------------------------------------------------------------
// Chart spec -> aligned data
function parseX(value) {
  if (typeof value === 'number') return { kind: 'number', value };
  const text = String(value ?? '').trim();
  if (/^\d{4}-\d{2}-\d{2}/.test(text)) {
    const ms = Date.parse(text);
    if (!Number.isNaN(ms)) return { kind: 'time', value: ms / 1000 };
  }
  return { kind: 'category', value: text };
}

function toNumber(value) {
  if (value == null || value === '') return null;
  const n = typeof value === 'number' ? value : Number(String(value).replace(',', '.'));
  return Number.isFinite(n) ? n : null;
}

/** Validate a ```chart JSON spec; returns {type, title, groups: [{unit, kind, xs, labels, series}]}. */
export function readChartJson(text) {
  try {
    return JSON.parse(text);
  } catch (e) {
    throw new Error(`JSON invalide (${e.message})`);
  }
}

const isReference = (s) => s && typeof s.entity_id === 'string' && !Array.isArray(s.data);

/** Replace the series that name an entity by their values, fetched from Home Assistant. */
async function resolveEntitySeries(spec) {
  if (!Array.isArray(spec?.series) || !spec.series.some(isReference)) return { spec, warnings: [] };
  const result = await apiCall('api/chart-data', { method: 'POST', body: JSON.stringify({ spec }) });
  return { spec: { ...spec, series: result.series || [] }, warnings: result.warnings || [] };
}

/** Short French label of a timestamp, as precise as the spacing of the points. */
function timeLabel(t, step) {
  const d = new Date(t * 1000);
  if (step >= 28 * 86400) return d.toLocaleDateString('fr-FR', { month: 'short', year: 'numeric' });
  const day = d.toLocaleDateString('fr-FR', { day: 'numeric', month: 'short' });
  return step >= 86400 ? day : `${day} ${d.getHours()}h`;
}

export function parseChartSpec(input) {
  const spec = typeof input === 'string' ? readChartJson(input) : input;
  if (!spec || !Array.isArray(spec.series) || !spec.series.length) {
    throw new Error('« series » doit être une liste non vide');
  }
  const series = spec.series.map((s, i) => {
    if (!s || !Array.isArray(s.data)) throw new Error(`série ${i + 1} : « data » doit être une liste de points [x, y]`);
    const points = s.data.slice(0, MAX_POINTS).map((p) => {
      const [x, y] = Array.isArray(p) ? p : [p?.x, p?.y];
      return { x: parseX(x), y: toNumber(y) };
    });
    return {
      name: String(s.name || `Série ${i + 1}`),
      unit: String(s.unit ?? spec.unit ?? ''),
      color: SERIES_COLORS[i % SERIES_COLORS.length],
      points,
    };
  });
  const kinds = new Set(series.flatMap((s) => s.points.map((p) => p.x.kind)));
  const kind = kinds.size === 1 ? [...kinds][0] : 'category';
  const type = spec.type === 'bar' || (spec.type !== 'line' && kind === 'category') ? 'bar' : 'line';

  // One chart per unit: never two y-axes.
  const units = [...new Set(series.map((s) => s.unit))];
  const groups = units.map((unit) => {
    const members = series.filter((s) => s.unit === unit);
    let xs;
    let labels = null;
    if (kind === 'category') {
      labels = [...new Set(members.flatMap((s) => s.points.map((p) => String(p.x.value))))];
      xs = labels.map((_, i) => i);
    } else {
      xs = [...new Set(members.flatMap((s) => s.points.map((p) => p.x.value)))].sort((a, b) => a - b);
    }
    const index = new Map((labels || xs).map((v, i) => [kind === 'category' ? v : v, i]));
    const aligned = members.map((s) => {
      const ys = new Array(xs.length).fill(null);
      s.points.forEach((p) => {
        const i = index.get(kind === 'category' ? String(p.x.value) : p.x.value);
        if (i != null) ys[i] = p.y;
      });
      return { ...s, ys };
    });
    if (type === 'bar' && kind === 'time') {
      // Bars per period (day, month...): dates become category labels.
      const step = Math.min(...xs.slice(1).map((x, i) => x - xs[i]).filter((d) => d > 0), Infinity);
      labels = xs.map((x) => timeLabel(x, Number.isFinite(step) ? step : 86400));
      return { unit, kind: 'category', xs: xs.map((_, i) => i), labels, series: aligned };
    }
    return { unit, kind, xs, labels, series: aligned };
  });
  if (!groups.some((g) => g.series.some((s) => s.ys.some((v) => v != null)))) {
    throw new Error('aucune valeur à dessiner');
  }
  return { type, title: String(spec.title || ''), groups };
}

// --------------------------------------------------------------------------
// Line charts (uPlot)
const fullDate = (t) => new Date(t * 1000).toLocaleString('fr-FR', { dateStyle: 'medium', timeStyle: 'short' });

/** French time ticks: "14:00", with the day under the first tick of each day ("14:00\n5 déc."). */
function timeTicks(u, splits, axisIdx, space, incr) {
  return splits.map((t, i) => {
    const d = new Date(t * 1000);
    const day = d.toLocaleDateString('fr-FR', { day: 'numeric', month: 'short' });
    if (incr >= 86400) return day;
    const hm = d.toLocaleTimeString('fr-FR', { hour: '2-digit', minute: '2-digit' });
    const prev = i > 0 ? new Date(splits[i - 1] * 1000) : null;
    return !prev || prev.toDateString() !== d.toDateString() ? `${hm}\n${day}` : hm;
  });
}

/** Hover readout: crosshair + tooltip with the x value and every series at that point. */
function tooltipPlugin(group, isTime) {
  let tip;
  return {
    hooks: {
      init: (u) => {
        tip = document.createElement('div');
        tip.className = 'chart-tooltip';
        u.root.parentElement.appendChild(tip);
      },
      setCursor: (u) => {
        const i = u.cursor.idx;
        if (i == null || u.cursor.left < 0) {
          tip.style.display = 'none';
          return;
        }
        const x = u.data[0][i];
        const rows = group.series
          .map((s, j) => ({ s, v: u.data[j + 1][i] }))
          .filter(({ v }) => v != null)
          .map(({ s, v }) => `<div><span class="chart-swatch" style="background:${s.color}"></span>${svgEscape(s.name)} : <strong>${svgEscape(withUnit(v, s.unit))}</strong></div>`);
        if (!rows.length) {
          tip.style.display = 'none';
          return;
        }
        tip.innerHTML = `<div class="chart-tooltip-x">${svgEscape(isTime ? fullDate(x) : fmt(x))}</div>${rows.join('')}`;
        tip.style.display = 'block';
        const over = u.over.getBoundingClientRect();
        const box = u.root.parentElement.getBoundingClientRect();
        const left = over.left - box.left + u.cursor.left;
        const flip = left + tip.offsetWidth + 16 > box.width;
        tip.style.left = `${flip ? left - tip.offsetWidth - 12 : left + 12}px`;
        tip.style.top = `${over.top - box.top + Math.max(0, u.cursor.top - 40)}px`;
      },
    },
  };
}

function lineChart(uPlot, group, width) {
  const isTime = group.kind === 'time';
  const opts = {
    width,
    height: CHART_HEIGHT,
    scales: { x: { time: isTime } },
    // Our own legend (above) and tooltip: uPlot's table legend is hidden.
    legend: { show: false },
    cursor: { points: { size: 8 }, y: false },
    plugins: [tooltipPlugin(group, isTime)],
    series: [
      {},
      ...group.series.map((s) => ({
        label: s.name,
        stroke: s.color,
        width: 2,
        spanGaps: true,
        points: { show: group.xs.length <= 40, size: 8, fill: s.color },
      })),
    ],
    axes: [
      {
        stroke: TEXT_SECONDARY,
        grid: { stroke: GRID, width: 1 },
        ticks: { show: false },
        size: 48,
        ...(isTime ? { values: timeTicks } : { values: (u, vals) => vals.map(fmt) }),
      },
      {
        stroke: TEXT_SECONDARY,
        grid: { stroke: GRID, width: 1 },
        ticks: { show: false },
        size: 56,
        values: (u, vals) => vals.map((v) => withUnit(v, group.unit)),
      },
    ],
  };
  return (target) => new uPlot(opts, [group.xs, ...group.series.map((s) => s.ys)], target);
}

// --------------------------------------------------------------------------
// Bar charts (SVG): grouped bars, rounded data-ends, 2px gaps, hover tooltip
function niceTicks(min, max, count = 5) {
  if (min === max) max = min + 1;
  const raw = (max - min) / count;
  const mag = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 2.5, 5, 10].map((m) => m * mag).find((s) => s >= raw) || raw;
  const lo = Math.floor(min / step) * step;
  const hi = Math.ceil(max / step) * step;
  const ticks = [];
  for (let v = lo; v <= hi + step / 2; v += step) ticks.push(Math.round(v / step) * step);
  return ticks;
}

function barPath(x, y0, w, y1, r) {
  // Rounded on the data end only, anchored to the baseline.
  const up = y1 <= y0;
  const h = Math.abs(y0 - y1);
  const rr = Math.min(r, w / 2, h);
  if (up) {
    return `M${x},${y0}V${y1 + rr}Q${x},${y1} ${x + rr},${y1}H${x + w - rr}Q${x + w},${y1} ${x + w},${y1 + rr}V${y0}Z`;
  }
  return `M${x},${y0}V${y1 - rr}Q${x},${y1} ${x + rr},${y1}H${x + w - rr}Q${x + w},${y1} ${x + w},${y1 - rr}V${y0}Z`;
}

const svgEscape = (s) => String(s).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));

function barChartSvg(group, width) {
  const m = { top: 12, right: 12, bottom: 34, left: 64 };
  const plotW = Math.max(60, width - m.left - m.right);
  const plotH = CHART_HEIGHT - m.top - m.bottom;
  const values = group.series.flatMap((s) => s.ys).filter((v) => v != null);
  const ticks = niceTicks(Math.min(0, ...values), Math.max(0, ...values));
  const yMin = ticks[0];
  const yMax = ticks[ticks.length - 1];
  const y = (v) => m.top + plotH - ((v - yMin) / (yMax - yMin)) * plotH;
  const n = group.labels.length;
  const k = group.series.length;
  const slot = plotW / n;
  const inner = slot * 0.72;
  const barW = Math.max(2, (inner - (k - 1) * 2) / k);
  const labelEvery = Math.ceil(n / Math.max(1, Math.floor(plotW / 64)));

  const parts = [
    `<svg xmlns="http://www.w3.org/2000/svg" width="${width}" height="${CHART_HEIGHT}" viewBox="0 0 ${width} ${CHART_HEIGHT}" font-family='${FONT}' font-size="11">`,
  ];
  ticks.forEach((t) => {
    parts.push(`<line x1="${m.left}" x2="${width - m.right}" y1="${y(t)}" y2="${y(t)}" stroke="${GRID}" stroke-width="1"/>`);
    parts.push(`<text x="${m.left - 8}" y="${y(t) + 4}" text-anchor="end" fill="${TEXT_SECONDARY}">${svgEscape(withUnit(t, group.unit))}</text>`);
  });
  group.labels.forEach((label, i) => {
    const x0 = m.left + i * slot + (slot - inner) / 2;
    group.series.forEach((s, j) => {
      const v = s.ys[i];
      if (v == null) return;
      const x = x0 + j * (barW + 2);
      const tip = `${label} · ${k > 1 ? `${s.name} : ` : ''}${withUnit(v, s.unit)}`;
      parts.push(
        `<path class="chart-bar" d="${barPath(x, y(0), barW, y(v), 4)}" fill="${s.color}" data-tip="${svgEscape(tip)}"><title>${svgEscape(tip)}</title></path>`,
      );
    });
    if (i % labelEvery === 0) {
      parts.push(`<text x="${m.left + i * slot + slot / 2}" y="${CHART_HEIGHT - m.bottom + 18}" text-anchor="middle" fill="${TEXT_SECONDARY}">${svgEscape(label)}</text>`);
    }
  });
  parts.push(`<line x1="${m.left}" x2="${width - m.right}" y1="${y(0)}" y2="${y(0)}" stroke="${TEXT_SECONDARY}" stroke-width="1"/>`);
  parts.push('</svg>');
  return parts.join('');
}

function attachBarTooltip(holder) {
  const tip = document.createElement('div');
  tip.className = 'chart-tooltip';
  holder.appendChild(tip);
  holder.addEventListener('mousemove', (e) => {
    const bar = e.target.closest?.('.chart-bar');
    if (!bar) {
      tip.style.display = 'none';
      return;
    }
    const box = holder.getBoundingClientRect();
    tip.textContent = bar.getAttribute('data-tip');
    tip.style.display = 'block';
    tip.style.left = `${e.clientX - box.left + 12}px`;
    tip.style.top = `${e.clientY - box.top - 28}px`;
  });
  holder.addEventListener('mouseleave', () => {
    tip.style.display = 'none';
  });
}

function legendHtml(group) {
  if (group.series.length < 2) return '';
  return `<div class="chart-legend">${group.series
    .map((s) => `<span class="chart-legend-item"><span class="chart-swatch" style="background:${s.color}"></span>${svgEscape(s.name)}</span>`)
    .join('')}</div>`;
}

function tableHtml(group) {
  const head = `<tr><th>${group.kind === 'time' ? 'Date' : ''}</th>${group.series.map((s) => `<th>${svgEscape(s.name)}${s.unit ? ` (${svgEscape(s.unit)})` : ''}</th>`).join('')}</tr>`;
  const rows = group.xs.map((x, i) => {
    const label = group.labels
      ? group.labels[i]
      : group.kind === 'time'
        ? new Date(x * 1000).toLocaleString('fr-FR', { dateStyle: 'short', timeStyle: 'short' })
        : fmt(x);
    return `<tr><td>${svgEscape(label)}</td>${group.series.map((s) => `<td>${fmt(s.ys[i])}</td>`).join('')}</tr>`;
  });
  return `<table class="chart-table">${head}${rows.join('')}</table>`;
}

async function drawChart(body, spec) {
  const uPlot = spec.type === 'line' ? await loadUPlot() : null;
  body.innerHTML = '';
  spec.groups.forEach((group) => {
    const figure = document.createElement('div');
    figure.className = 'chart-figure';
    const subtitle = spec.groups.length > 1 ? `<div class="chart-subtitle">${svgEscape(group.unit || 'sans unité')}</div>` : '';
    figure.innerHTML = `${subtitle}${legendHtml(group)}<div class="chart-plot"></div><div class="chart-table-wrap" hidden>${tableHtml(group)}</div>`;
    body.appendChild(figure);
    const plot = figure.querySelector('.chart-plot');
    const width = () => Math.max(280, Math.floor(plot.clientWidth || body.clientWidth || 600));
    if (spec.type === 'line' && group.kind !== 'category') {
      const create = lineChart(uPlot, group, width());
      const chart = create(plot);
      const observer = new ResizeObserver(() => {
        if (!plot.isConnected) return observer.disconnect();
        chart.setSize({ width: width(), height: CHART_HEIGHT });
      });
      observer.observe(plot);
    } else {
      plot.innerHTML = barChartSvg(group, width());
      attachBarTooltip(plot);
      let last = width();
      const observer = new ResizeObserver(() => {
        if (!plot.isConnected) return observer.disconnect();
        if (Math.abs(width() - last) < 8) return;
        last = width();
        const tip = plot.querySelector('.chart-tooltip');
        plot.innerHTML = barChartSvg(group, last);
        if (tip) plot.appendChild(tip);
      });
      observer.observe(plot);
    }
  });
}

// --------------------------------------------------------------------------
// PNG export
function download(blob, name) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = name;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function svgToCanvas(svg, scale = 2) {
  return new Promise((resolve, reject) => {
    const clone = svg.cloneNode(true);
    const box = svg.getBoundingClientRect();
    const w = Math.ceil(box.width) || 800;
    const h = Math.ceil(box.height) || 400;
    clone.setAttribute('width', w);
    clone.setAttribute('height', h);
    clone.setAttribute('xmlns', 'http://www.w3.org/2000/svg');
    const data = new XMLSerializer().serializeToString(clone);
    const img = new Image();
    img.onload = () => {
      const canvas = document.createElement('canvas');
      canvas.width = w * scale;
      canvas.height = h * scale;
      const ctx = canvas.getContext('2d');
      ctx.fillStyle = SURFACE;
      ctx.fillRect(0, 0, canvas.width, canvas.height);
      ctx.drawImage(img, 0, 0, canvas.width, canvas.height);
      resolve(canvas);
    };
    img.onerror = () => reject(new Error('conversion en image impossible'));
    img.src = `data:image/svg+xml;charset=utf-8,${encodeURIComponent(data)}`;
  });
}

async function exportPng(block, name) {
  const body = block.querySelector('.visual-body');
  const sources = [...body.querySelectorAll('.chart-plot canvas, .chart-plot svg, .mermaid-figure svg')];
  if (!sources.length) return;
  const canvases = await Promise.all(sources.map((s) => (s.tagName.toLowerCase() === 'canvas' ? s : svgToCanvas(s))));
  const pad = 16;
  const width = Math.max(...canvases.map((c) => c.width)) + pad * 2;
  const height = canvases.reduce((sum, c) => sum + c.height + pad, pad);
  const out = document.createElement('canvas');
  out.width = width;
  out.height = height;
  const ctx = out.getContext('2d');
  ctx.fillStyle = SURFACE;
  ctx.fillRect(0, 0, width, height);
  let top = pad;
  canvases.forEach((c) => {
    ctx.drawImage(c, pad, top);
    top += c.height + pad;
  });
  out.toBlob((blob) => blob && download(blob, `${name}.png`), 'image/png');
}

// --------------------------------------------------------------------------
function slug(text) {
  return (text || 'schema').normalize('NFKD').replace(/[̀-ͯ]/g, '').replace(/[^a-zA-Z0-9]+/g, '-').replace(/^-|-$/g, '').toLowerCase().slice(0, 40) || 'schema';
}

function buildBlock(codeContainer, kind, title) {
  const block = document.createElement('figure');
  block.className = `visual-block visual-${kind}`;
  block.innerHTML = `
    <div class="visual-header">
      <span class="visual-title"></span>
      <span class="visual-actions">
        ${kind === 'chart' ? '<button type="button" class="btn-visual" data-action="table">Tableau</button>' : ''}
        <button type="button" class="btn-visual" data-action="code">Code</button>
        <button type="button" class="btn-visual" data-action="png">PNG</button>
      </span>
    </div>
    <div class="visual-body"><div class="visual-loading">Dessin en cours…</div></div>`;
  block.querySelector('.visual-title').textContent = title;
  codeContainer.parentNode.insertBefore(block, codeContainer);
  block.appendChild(codeContainer);
  codeContainer.hidden = true;
  block.querySelector('.visual-actions').addEventListener('click', (e) => {
    const action = e.target.closest('[data-action]')?.dataset.action;
    if (action === 'code') codeContainer.hidden = !codeContainer.hidden;
    if (action === 'table') block.querySelectorAll('.chart-table-wrap').forEach((t) => (t.hidden = !t.hidden));
    if (action === 'png') exportPng(block, slug(block.querySelector('.visual-title').textContent)).catch(() => {});
  });
  return block;
}

function showError(block, codeContainer, message) {
  block.querySelector('.visual-body').innerHTML = '';
  const error = document.createElement('div');
  error.className = 'visual-error';
  error.textContent = message;
  block.querySelector('.visual-body').appendChild(error);
  block.querySelectorAll('[data-action="png"], [data-action="table"]').forEach((b) => b.remove());
  codeContainer.hidden = false;
}

/**
 * Draw the ```mermaid and ```chart blocks of a container.
 * Call it on finished messages only: a streaming block is still incomplete.
 */
export function renderVisuals(container) {
  container.querySelectorAll('.code-block-container').forEach((codeContainer) => {
    if (codeContainer.dataset.visual) return;
    const code = codeContainer.querySelector('code');
    const lang = (code?.className.match(/language-(\w+)/) || [])[1];
    if (lang !== 'mermaid' && lang !== 'chart') return;
    codeContainer.dataset.visual = 'done';
    const source = (code.textContent || '').trim();

    if (lang === 'mermaid') {
      const block = buildBlock(codeContainer, 'mermaid', 'Schéma');
      renderMermaid(source)
        .then((svg) => {
          const body = block.querySelector('.visual-body');
          body.innerHTML = `<div class="mermaid-figure">${svg}</div>`;
        })
        .catch((err) => showError(block, codeContainer, `Schéma illisible : ${String(err?.message || err).split('\n')[0]}`));
      return;
    }

    let raw;
    try {
      raw = readChartJson(source);
    } catch (err) {
      const block = buildBlock(codeContainer, 'chart', 'Graphique');
      showError(block, codeContainer, `Graphique illisible : ${err.message}`);
      return;
    }
    const block = buildBlock(codeContainer, 'chart', String(raw?.title || '') || 'Graphique');
    const body = block.querySelector('.visual-body');
    if (Array.isArray(raw?.series) && raw.series.some(isReference)) {
      body.querySelector('.visual-loading').textContent = 'Récupération des mesures dans Home Assistant…';
    }
    resolveEntitySeries(raw)
      .then(async ({ spec, warnings }) => {
        await drawChart(body, parseChartSpec(spec));
        if (warnings.length) {
          const note = document.createElement('div');
          note.className = 'chart-warning';
          note.textContent = warnings.join(' ');
          body.appendChild(note);
        }
      })
      .catch((err) => showError(block, codeContainer, `Graphique impossible à dessiner : ${err.message}`));
  });
}
