/**
 * InvenTree Filament Dashboard Panel
 * One card per filament group: part image, stock lifecycle (used → opened → sealed → on order),
 * burn rate, days of cover, reorder status and the next step to take.
 * Reel IDs (4 characters) identify every opened spool or refill.
 */

const FD_API = '/plugin/tileview/filament/';
const FD_PAGE_SIZE = 25;
const FD_DEBOUNCE_MS = 350;
const FD_OPENED_FILTER = 'opened_filament';
const FD_REVIEW_FILTER = 'needs_review';
const FD_DASHBOARD_FILTERS = [FD_OPENED_FILTER, FD_REVIEW_FILTER];
const FD_LAST_LOCATION_KEY = 'inventree_filament_open_location';
const FD_TAB_KEY = 'inventree_filament_dashboard_tab';
const FD_SETTINGS_SECTION_KEY = 'inventree_filament_settings_section';
const FD_SETTINGS_SECTIONS = [
  { key: 'collector', label: 'Bambu Collector', icon: 'printer', help: 'Service health, key approval, settings & actions' },
  { key: 'scanners', label: 'Pi Scanners', icon: 'scanner', help: 'Pairing approvals & registered RFID readers' },
  { key: 'printers', label: 'Printers & Slots', icon: 'layers', help: 'Discovered printers, AMS units & slot locations' },
  { key: 'label_printers', label: 'Label Printers', icon: 'printer', help: 'Dymo/Brother printers, layouts & scan-verify policy' },
  { key: 'shelves', label: 'Shelves & Geometry', icon: 'layers', help: 'Shelf W×D×H, rack columns, Sealed/Opened sync & previews' },
];
const FD_PRINT_DEFAULTS_KEY = 'inventree_filament_label_print_defaults';
const FD_LAST_SHELF_KEY = 'inventree_filament_last_shelf';
const FD_SPECTRUM_COLLAPSED_KEY = 'inventree_filament_spectrum_collapsed';
const FD_SPECTRUM_MODE_KEY = 'inventree_filament_spectrum_mode';
const FD_SPECTRUM_OOS_KEY = 'inventree_filament_spectrum_oos';
const FD_MULTI_RE = /\b(rainbow|gradient|multi[\s-]?colou?r|dual[\s-]?colou?r|dual[\s-]?silk|tri[\s-]?colou?r)\b/i;
const FD_RAINBOW_GRADIENT = 'linear-gradient(135deg, #ff595e, #ffca3a, #8ac926, #1982c4, #6a4c93)';
const FD_REEL_FILTERS = [
  ['all', 'All'], ['opened', 'Opened'], ['sealed', 'Sealed'], ['unidentified', 'Opened without ID'], ['review', 'Needs review'],
  ['shelving', 'Needs shelving'], ['retired', 'Retired'], ['voided', 'Voided'],
];
const FD_REEL_SECTIONS = {
  review: ['Needs review', 'No location, or the stock changed outside the dashboard'],
  unidentified: ['Opened without ID', 'Assign an ID so each opened package can be traced'],
  opened: ['Opened', 'In use and tracked by reel ID'],
  sealed_labelled: ['Sealed \u00b7 labelled', 'Labelled with a reel ID, not opened yet'],
  sealed: ['Sealed', 'Unopened stock; open one package when you need it'],
  retired: ['Retired', 'Permanently depleted, damaged, or otherwise closed'],
  voided: ['Voided', 'Cancelled IDs (hidden from All by default)'],
};
const FD_PERIODS = [30, 90, 180, 365];
const FD_CODE_HELP = '4 characters: letters A\u2013Z (no I or O) and digits 2\u20139.';
const FD_CODE_PATTERN = '[A-HJ-NP-Za-hj-np-z2-9]{4}';
const FD_ORDERINGS = [
  ['urgency', 'Reorder urgency'],
  ['-usage', 'Most used'],
  ['-burn', 'Highest burn rate'],
  ['name', 'Name A\u2192Z'],
  ['-name', 'Name Z\u2192A'],
  ['IPN', 'IPN A\u2192Z'],
  ['-IPN', 'IPN Z\u2192A'],
  ['-in_stock', 'Stock \u2193'],
  ['in_stock', 'Stock \u2191'],
  ['-creation_date', 'Newest'],
  ['creation_date', 'Oldest'],
];
const FD_FILTERS = [
  { section: 'Part type' },
  { key: 'active', label: 'Active' },
  { key: 'is_template', label: 'Template' },
  { key: 'virtual', label: 'Virtual' },
  { section: 'BOM role' },
  { key: 'assembly', label: 'Assembly' },
  { key: 'component', label: 'Component' },
  { section: 'Commerce' },
  { key: 'purchaseable', label: 'Purchaseable' },
  { key: 'salable', label: 'Salable' },
  { key: 'trackable', label: 'Trackable' },
  { section: 'Inventory' },
  { key: 'has_stock', label: 'Has stock' },
  { key: FD_OPENED_FILTER, label: 'Opened filament only' },
  { key: FD_REVIEW_FILTER, label: 'Needs review only' },
];
// Left to right: the reel lifecycle from past usage to future deliveries.
const FD_SEGMENTS = [
  { key: 'consumed', label: 'Used', color: 'var(--mantine-color-gray-5, #adb5bd)', help: 'Fully consumed in the selected period' },
  { key: 'opened', label: 'Opened', color: 'var(--mantine-color-blue-6, #228be6)', help: 'In the opened filament location' },
  { key: 'sealed', label: 'Sealed', color: 'var(--mantine-color-green-6, #40c057)', help: 'In any other location' },
  { key: 'unlocated', label: 'No location', color: 'var(--mantine-color-yellow-6, #fab005)', help: 'Stock without a location' },
  { key: 'exceptions', label: 'Needs review', color: 'var(--mantine-color-orange-6, #fd7e14)', help: 'Reels whose stock changed outside the dashboard, or that cover several packages' },
  { key: 'on_order', label: 'On order', color: 'var(--mantine-color-violet-5, #845ef7)', striped: true, help: 'Open purchase orders' },
];
const FD_REASONS = [
  { value: 'consumed', label: 'Fully consumed', help: 'The reel is empty. Counts toward burn rate.' },
  { value: 'damaged', label: 'Damaged or unusable', help: 'Removed from stock without counting as usage.' },
  { value: 'other', label: 'Other', help: 'Removed without counting as usage. Add a note.' },
];
const FD_ICONS = {
  layers: '<path d="M12 2L2 7l10 5 10-5-10-5zm0 7.27L5.24 6 12 2.73 18.76 6 12 9.27zm0 2.46L2 9l10 5 10-5-10-5zm0 7.27L5.24 13 12 9.73 18.76 13 12 16zm0 1.54L2 12l10 5 10-5-10-5z"/>',
  refresh: '<path d="M17.65 6.35A7.96 7.96 0 0 0 12 4a8 8 0 1 0 7.75 10h-2.08A6 6 0 1 1 12 6c1.66 0 3.14.69 4.22 1.78L13 11h7V4l-2.35 2.35z"/>',
  close: '<path d="M19 6.41 17.59 5 12 10.59 6.41 5 5 6.41 10.59 12 5 17.59 6.41 19 12 13.41 17.59 19 19 17.59 13.41 12z"/>',
  search: '<path d="M15.5 14h-.79l-.28-.27A6.47 6.47 0 0 0 16 9.5 6.5 6.5 0 1 0 9.5 16c1.61 0 3.09-.59 4.23-1.57l.27.28v.79l5 4.99L20.49 19l-4.99-5zm-6 0C7.01 14 5 11.99 5 9.5S7.01 5 9.5 5 14 7.01 14 9.5 11.99 14 9.5 14z"/>',
  help: '<path d="M11 18h2v-2h-2v2zm1-16C6.48 2 2 6.48 2 12s4.48 10 10 10 10-4.48 10-10S17.52 2 12 2zm0 18c-4.41 0-8-3.59-8-8s3.59-8 8-8 8 3.59 8 8-3.59 8-8 8zm0-14c-2.21 0-4 1.79-4 4h2c0-1.1.9-2 2-2s2 .9 2 2c0 2-3 1.75-3 5h2c0-2.25 3-2.5 3-5 0-2.21-1.79-4-4-4z"/>',
  more: '<path d="M6 10c-1.1 0-2 .9-2 2s.9 2 2 2 2-.9 2-2-.9-2-2-2zm12 0c-1.1 0-2 .9-2 2s.9 2 2 2 2-.9 2-2-.9-2-2-2zm-6 0c-1.1 0-2 .9-2 2s.9 2 2 2 2-.9 2-2-.9-2-2-2z"/>',
  chevron: '<path d="M7.41 8.59 12 13.17l4.59-4.58L18 10l-6 6-6-6 1.41-1.41z"/>',
  check: '<path d="M9 16.17 4.83 12l-1.42 1.41L9 19 21 7l-1.41-1.41z"/>',
  printer: '<path d="M19 8H5c-1.66 0-3 1.34-3 3v6h4v4h12v-4h4v-6c0-1.66-1.34-3-3-3zm-3 11H8v-5h8v5zm3-7c-.55 0-1-.45-1-1s.45-1 1-1 1 .45 1 1-.45 1-1 1zm-1-9H6v4h12V3z"/>',
  lock: '<path d="M18 8h-1V6c0-2.76-2.24-5-5-5S7 3.24 7 6v2H6c-1.1 0-2 .9-2 2v10c0 1.1.9 2 2 2h12c1.1 0 2-.9 2-2V10c0-1.1-.9-2-2-2zm-6 9c-1.1 0-2-.9-2-2s.9-2 2-2 2 .9 2 2-.9 2-2 2zm3.1-9H8.9V6c0-1.71 1.39-3.1 3.1-3.1 1.71 0 3.1 1.39 3.1 3.1v2z"/>',
  spool: '<path d="M12 2C6.48 2 2 6.48 2 12s4.48 10 10 10 10-4.48 10-10S17.52 2 12 2zm0 18a8 8 0 1 1 0-16 8 8 0 0 1 0 16zm0-11a3 3 0 1 0 0 6 3 3 0 0 0 0-6zm0 4.5a1.5 1.5 0 1 1 0-3 1.5 1.5 0 0 1 0 3z"/>',
  settings: '<path d="M19.14 12.94c.04-.31.06-.63.06-.94s-.02-.63-.06-.94l2.03-1.58a.5.5 0 0 0 .12-.64l-1.92-3.32a.5.5 0 0 0-.6-.22l-2.39.96a7.03 7.03 0 0 0-1.62-.94l-.36-2.54a.49.49 0 0 0-.49-.41h-3.84a.49.49 0 0 0-.49.41l-.36 2.54c-.58.23-1.12.54-1.62.94l-2.39-.96a.5.5 0 0 0-.6.22L2.71 8.84a.5.5 0 0 0 .12.64l2.03 1.58c-.04.31-.06.63-.06.94s.02.63.06.94l-2.03 1.58a.5.5 0 0 0-.12.64l1.92 3.32c.13.22.39.31.6.22l2.39-.96c.5.4 1.04.71 1.62.94l.36 2.54c.05.24.25.41.49.41h3.84c.24 0 .44-.17.49-.41l.36-2.54c.58-.23 1.12-.54 1.62-.94l2.39.96c.22.09.47 0 .6-.22l1.92-3.32a.5.5 0 0 0-.12-.64l-2.03-1.58zM12 15.6A3.6 3.6 0 1 1 15.6 12 3.6 3.6 0 0 1 12 15.6z"/>',
  scanner: '<path d="M4 4h6v2H6v4H4V4zm10 0h6v6h-2V6h-4V4zM4 14h2v4h4v2H4v-6zm14 4v-4h2v6h-6v-2h4zM7 11h10v2H7v-2z"/>',
  copy: '<path d="M16 1H4a2 2 0 0 0-2 2v14h2V3h12V1zm3 4H8a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h11a2 2 0 0 0 2-2V7a2 2 0 0 0-2-2zm0 16H8V7h11v14z"/>',
};
const fdPanels = new WeakMap();

// ── Utilities ────────────────────────────────────────────────────────────────

function fdIcon(name, size = 16) {
  const span = document.createElement('span');
  span.className = 'fd-icon';
  span.setAttribute('aria-hidden', 'true');
  span.innerHTML = `<svg xmlns="http://www.w3.org/2000/svg" width="${size}" height="${size}" viewBox="0 0 24 24" fill="currentColor">${FD_ICONS[name]}</svg>`;
  return span;
}

function fdCsrfToken() {
  return document.cookie.split('; ').find(cookie => cookie.startsWith('csrftoken='))?.slice(10) || '';
}

function fdErrorText(body, status) {
  if (!body) return `HTTP ${status}`;
  if (typeof body === 'string') return body;
  if (Array.isArray(body)) return body.map(item => fdErrorText(item, status)).join(' ');
  if (body.detail) return String(body.detail);
  const parts = Object.entries(body).map(([field, value]) => {
    const text = Array.isArray(value) ? value.join(' ') : (typeof value === 'object' ? fdErrorText(value, status) : value);
    return ['non_field_errors', 'code', 'confirm_single'].includes(field) ? text : `${field.replace(/_/g, ' ')}: ${text}`;
  });
  return parts.join(' ') || `HTTP ${status}`;
}

class FdError extends Error {
  constructor(message, status, body = null) {
    super(message);
    this.status = status;
    this.body = body;
  }
}

async function fdFetch(url, options = {}) {
  const response = await fetch(url, { credentials: 'same-origin', ...options });
  const json = response.headers.get('content-type')?.includes('application/json');
  const body = json ? await response.json().catch(() => null) : null;
  if (!response.ok) throw new FdError(fdErrorText(body, response.status), response.status, body);
  return body;
}

function fdSend(url, method, data) {
  return fdFetch(url, {
    method,
    headers: { 'Content-Type': 'application/json', 'X-CSRFToken': fdCsrfToken() },
    body: JSON.stringify(data ?? {}),
  });
}

function fdDebounce(fn, ms) {
  let timer;
  return (...args) => { clearTimeout(timer); timer = setTimeout(() => fn(...args), ms); };
}

function fdNavigate(path) {
  window.history.pushState(null, '', path);
  window.dispatchEvent(new PopStateEvent('popstate', { state: null }));
}

function fdNumber(value, digits = 2) {
  if (value == null || value === '') return '\u2014';
  return Number(value).toLocaleString(undefined, { maximumFractionDigits: digits });
}

function fdUnitLabel(unit) {
  if (unit === 'kg') return 'kg';
  if (unit === 'count') return 'ea';
  if (unit === 'unspecified' || !unit) return '';
  return unit;
}

function fdQty(value, unit, digits = 2) {
  const label = fdUnitLabel(unit);
  return label ? `${fdNumber(value, digits)} ${label}` : fdNumber(value, digits);
}

function fdPlural(count, word, plural = `${word}s`) {
  return `${count} ${count === 1 ? word : plural}`;
}

function fdDate(value, withTime = false) {
  if (!value) return '\u2014';
  // Date-only strings are parsed as UTC by Date(); treat them as local days.
  const day = typeof value === 'string' && /^\d{4}-\d{2}-\d{2}$/.exec(value);
  const date = day ? new Date(`${value}T00:00:00`) : new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return withTime
    ? date.toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' })
    : date.toLocaleDateString(undefined, { dateStyle: 'medium' });
}

function fdIsoDate(date) {
  const pad = n => String(n).padStart(2, '0');
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`;
}

function fdEl(tag, className, text) {
  const el = document.createElement(tag);
  if (className) el.className = className;
  if (text != null) el.textContent = text;
  return el;
}

function fdButton(label, onClick, { variant = '', aria, disabled = false, title, icon } = {}) {
  const button = fdEl('button', `fd-btn ${variant}`.trim());
  button.type = 'button';
  if (icon) button.appendChild(fdIcon(icon));
  if (label) button.appendChild(document.createTextNode(label));
  if (aria) button.setAttribute('aria-label', aria);
  if (title) button.title = title;
  button.disabled = disabled;
  if (onClick) button.addEventListener('click', onClick);
  return button;
}

function fdLink(text, path, className = 'fd-link') {
  const link = fdEl('a', className, text);
  link.href = path;
  link.addEventListener('click', event => {
    if (event.ctrlKey || event.metaKey || event.shiftKey || event.button !== 0) return;
    event.preventDefault();
    document.querySelectorAll('dialog.fd-modal[open]').forEach(dialog => dialog.close());
    fdNavigate(path);
  });
  return link;
}

const fdPartUrl = pk => `/web/part/${pk}/details`;
const fdOrderUrl = pk => `/web/purchasing/purchase-order/${pk}/detail`;

function fdMoney(amount, currency) {
  if (amount == null) return '\u2014';
  try {
    return new Intl.NumberFormat(undefined, { style: 'currency', currency: currency || 'USD', currencyDisplay: 'narrowSymbol' }).format(Number(amount));
  } catch {
    return `${fdNumber(amount)} ${currency || ''}`.trim();
  }
}

function fdParseHexColours(value) {
  const tokens = Array.isArray(value) ? value : String(value || '').split(/[\s,;/+]+/);
  const out = [];
  for (const token of tokens) {
    const raw = String(token || '').trim().replace(/^#/, '');
    if (!/^([0-9a-f]{3}|[0-9a-f]{6}|[0-9a-f]{8})$/i.test(raw) || raw === '00000000') continue;
    const expanded = raw.length === 3 ? [...raw].map(char => char.repeat(2)).join('') : raw;
    const hex = `#${expanded.slice(0, 6).toUpperCase()}`;
    if (!out.includes(hex)) out.push(hex);
  }
  return out;
}

function fdSlotColors(obj) {
  return obj?.colors?.length ? obj.colors : obj?.color;
}

function fdFilamentBackground(hex, colourName = '') {
  const colours = fdParseHexColours(hex);
  if (colours.length > 1) return `linear-gradient(135deg, ${colours.join(', ')})`;
  if (colours.length === 1) return colours[0];
  if (FD_MULTI_RE.test(String(colourName || ''))) return FD_RAINBOW_GRADIENT;
  return undefined;
}

function fdColourSwatch(hex, colourName = '') {
  const background = fdFilamentBackground(hex, colourName);
  if (!background) return null;
  const swatch = fdEl('span', 'fd-colour');
  swatch.style.background = background;
  return swatch;
}

function fdHexLuminance(hex) {
  const [r, g, b] = hex.slice(1, 7).match(/../g).map(pair => {
    const channel = parseInt(pair, 16) / 255;
    return channel <= 0.04045 ? channel / 12.92 : ((channel + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

function fdSlotHeaderColour(value) {
  const colours = fdParseHexColours(value);
  if (!colours.length) return null;
  const avgLuminance = colours.reduce((sum, hex) => sum + fdHexLuminance(hex), 0) / colours.length;
  const background = colours.length > 1 ? `linear-gradient(135deg, ${colours.join(', ')})` : colours[0];
  return { background, foreground: avgLuminance >= 0.179 ? '#000' : '#fff' };
}

function fdRgbToOklch(hex) {
  const [sr, sg, sb] = hex.slice(1, 7).match(/../g).map(pair => {
    const c = parseInt(pair, 16) / 255;
    return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
  });
  const lum = 0.2126 * sr + 0.7152 * sg + 0.0722 * sb;
  const l = Math.cbrt(0.4122214708 * sr + 0.5363325363 * sg + 0.0514459929 * sb);
  const m = Math.cbrt(0.2119034982 * sr + 0.6806995451 * sg + 0.1073969566 * sb);
  const s = Math.cbrt(0.0883024619 * sr + 0.2817188376 * sg + 0.6299787005 * sb);
  const L = 0.2104542553 * l + 0.7936177850 * m - 0.0040720468 * s;
  const a = 1.9779984951 * l - 2.4285922050 * m + 0.4505937099 * s;
  const b = 0.0259040371 * l + 0.7827717662 * m - 0.8086757660 * s;
  const C = Math.hypot(a, b);
  const h = (Math.atan2(b, a) * 180 / Math.PI + 360) % 360;
  return { L, C, h, lum };
}

function fdClassifySpectrum(item) {
  const colours = fdParseHexColours(item.hex);
  const isMulti = colours.length > 1 || FD_MULTI_RE.test(`${item.colour || ''} ${item.name || ''}`);
  if (isMulti) {
    const primary = colours.length ? fdRgbToOklch(colours[0]) : { L: 0.6, C: 0.15, h: 0, lum: 0.45 };
    const hueOrder = (primary.h - 16 + 360) % 360;
    return { group: 'multi', colours, oklch: primary, hueOrder, band: Math.floor(hueOrder / 12) };
  }
  if (!colours.length) {
    return { group: 'missing', colours: [], oklch: { L: 0.6, C: 0, h: 0, lum: 0.5 }, hueOrder: 999, band: 999 };
  }
  const oklch = fdRgbToOklch(colours[0]);
  const shadeWord = /\b(white|black|gr[ae]y|silver|charcoal|clear|transparent|natural|ivory)\b/i.test(item.colour || '');
  if (oklch.C < 0.032 || oklch.L < 0.16 || (oklch.L > 0.955 && oklch.C < 0.05) || (oklch.C < 0.052 && shadeWord)) {
    return { group: 'shades', colours, oklch, hueOrder: 0, band: 0 };
  }
  const hueOrder = (oklch.h - 16 + 360) % 360;
  return { group: 'rainbow', colours, oklch, hueOrder, band: Math.floor(hueOrder / 8) };
}

function fdSortSpectrumGroup(entries, group) {
  const titleCmp = (a, b) => (a.item.title || '').localeCompare(b.item.title || '');
  if (group === 'shades') {
    return entries.sort((a, b) => (b.meta.oklch.L - a.meta.oklch.L) || titleCmp(a, b));
  }
  if (group === 'missing') {
    return entries.sort((a, b) => (a.item.type || '').localeCompare(b.item.type || '') || titleCmp(a, b));
  }
  if (group === 'multi') {
    return entries.sort((a, b) => (a.meta.hueOrder - b.meta.hueOrder) || (b.meta.oklch.L - a.meta.oklch.L) || titleCmp(a, b));
  }
  // Serpentine lightness within tight OKLCH hue bands keeps adjacent bars visually smooth.
  return entries.sort((a, b) => {
    if (a.meta.band !== b.meta.band) return a.meta.band - b.meta.band;
    const ld = a.meta.band % 2 === 0 ? (b.meta.oklch.L - a.meta.oklch.L) : (a.meta.oklch.L - b.meta.oklch.L);
    return ld || (a.meta.hueOrder - b.meta.hueOrder) || titleCmp(a, b);
  });
}

function fdEffectiveQty(item) {
  return (Number(item.sealed) || 0) + (Number(item.opened) || 0) + (Number(item.unlocated) || 0) + (Number(item.review) || 0);
}

function fdDominantUnit(items) {
  const counts = new Map();
  for (const item of items) {
    const unit = item.unit || 'kg';
    counts.set(unit, (counts.get(unit) || 0) + 1);
  }
  let best = 'kg';
  let bestCount = -1;
  for (const [unit, count] of counts) {
    if (count > bestCount || (count === bestCount && unit === 'kg')) {
      best = unit;
      bestCount = count;
    }
  }
  return best;
}

function fdSpoolRefillNote(spool, refill, unit) {
  const parts = [];
  if (Number(spool) > 0) parts.push(`${fdQty(spool, unit, 1)} spool`);
  if (Number(refill) > 0) parts.push(`${fdQty(refill, unit, 1)} refill`);
  return parts.join(' \u00b7 ');
}

function fdBarToneVars(meta) {
  if (!meta.colours.length) {
    return {
      edge: 'var(--mantine-color-default-border)',
      hatchA: 'rgba(128, 128, 128, 0.24)',
      hatchB: 'rgba(128, 128, 128, 0.08)',
    };
  }
  const avgLum = meta.colours.reduce((sum, hex) => sum + fdHexLuminance(hex), 0) / meta.colours.length;
  if (avgLum > 0.62) {
    return { edge: 'rgba(0, 0, 0, 0.18)', hatchA: 'rgba(0, 0, 0, 0.14)', hatchB: 'rgba(255, 255, 255, 0.14)' };
  }
  if (avgLum < 0.14) {
    return { edge: 'rgba(255, 255, 255, 0.24)', hatchA: 'rgba(255, 255, 255, 0.24)', hatchB: 'rgba(255, 255, 255, 0.02)' };
  }
  return { edge: 'rgba(0, 0, 0, 0.16)', hatchA: 'rgba(255, 255, 255, 0.28)', hatchB: 'rgba(0, 0, 0, 0.06)' };
}

const fdSpectrumPopover = {
  el: null,
  anchor: null,
  hideTimer: null,
  controller: null,
  ensure() {
    if (this.el) return this.el;
    const el = fdEl('div', 'fd-sp-pop fd-reel-pop');
    el.hidden = true;
    el.setAttribute('role', 'tooltip');
    if (typeof el.showPopover === 'function') el.popover = 'manual';
    document.body.appendChild(el);
    this.el = el;
    return el;
  },
  show(anchor, item, selected) {
    clearTimeout(this.hideTimer);
    const el = this.ensure();
    const wasHidden = el.hidden;
    this.anchor = anchor;
    this.render(el, item, selected);
    if (wasHidden) {
      el.classList.remove('fd-sp-pop-glide');
      el.hidden = false;
      if (el.popover) el.showPopover();
      this.controller = new AbortController();
      const { signal } = this.controller;
      window.addEventListener('scroll', () => this.hide(), { capture: true, passive: true, signal });
      window.addEventListener('resize', () => this.hide(), { signal });
      document.addEventListener('keydown', event => { if (event.key === 'Escape') this.hide(); }, { signal });
    } else {
      el.classList.add('fd-sp-pop-glide');
    }
    this.place(el, anchor);
  },
  place(el, anchor) {
    const rect = anchor.getBoundingClientRect();
    const width = el.offsetWidth;
    const height = el.offsetHeight;
    const gap = 8;
    const left = Math.max(8, Math.min(rect.left + rect.width / 2 - width / 2, window.innerWidth - width - 8));
    const above = rect.top - gap - height >= 8;
    const top = above ? rect.top - gap - height : Math.max(8, Math.min(rect.bottom + gap, window.innerHeight - height - 8));
    el.style.left = `${left}px`;
    el.style.top = `${top}px`;
  },
  render(el, item, selected) {
    const head = fdEl('div', 'fd-sp-pop-head');
    const swatch = fdColourSwatch(item.hex, item.colour) || fdEl('span', 'fd-colour fd-colour-empty');
    head.append(swatch, fdEl('strong', '', item.title || item.name));
    el.replaceChildren(head);
    const metaText = [item.type, item.brand, item.hex].filter(Boolean).join(' \u00b7 ');
    if (metaText) el.appendChild(fdEl('div', 'fd-dim fd-sp-pop-meta', metaText));

    const lines = fdEl('div', 'fd-sp-pop-rows');
    const row = (label, value, note) => {
      const line = fdEl('div', 'fd-sp-pop-row');
      line.append(fdEl('span', 'fd-dim', label), fdEl('span', 'fd-sp-pop-val', value));
      if (note) line.appendChild(fdEl('span', 'fd-dim fd-sp-pop-note', note));
      lines.appendChild(line);
    };
    if (!item.has_stock) {
      lines.appendChild(fdEl('div', 'fd-dim', 'Out of stock'));
    } else {
      const sealedNote = fdSpoolRefillNote(item.sealed_spool, item.sealed_refill, item.unit);
      if (Number(item.sealed) > 0) row('Sealed', fdQty(item.sealed, item.unit, 2), sealedNote);
      if (Number(item.opened_nominal) > 0 || item.open_reels > 0) {
        const notes = [];
        if (item.open_reels > 0) notes.push(fdPlural(item.open_reels, 'reel'));
        if (Number(item.opened_nominal) !== Number(item.opened)) notes.push(`of ${fdQty(item.opened_nominal, item.unit, 2)}`);
        row('Opened', `${fdQty(item.opened, item.unit, 2)} est. left`, notes.join(' \u00b7 '));
      }
      if (Number(item.unlocated) > 0) row('No location', fdQty(item.unlocated, item.unit, 2));
      if (Number(item.review) > 0) row('Needs review', fdQty(item.review, item.unit, 2));
    }
    if (Number(item.on_order) > 0) row('On order', fdQty(item.on_order, item.unit, 2));
    el.appendChild(lines);
    el.appendChild(fdEl('div', 'fd-dim fd-sp-pop-hint', selected ? 'Click to show all filaments' : 'Click to filter list'));
  },
  scheduleHide() {
    clearTimeout(this.hideTimer);
    this.hideTimer = setTimeout(() => this.hide(), 90);
  },
  hide() {
    clearTimeout(this.hideTimer);
    this.anchor = null;
    if (!this.el || this.el.hidden) return;
    this.controller?.abort();
    this.controller = null;
    if (this.el.popover && this.el.matches(':popover-open')) this.el.hidePopover();
    this.el.hidden = true;
    this.el.classList.remove('fd-sp-pop-glide');
  },
};
const fdStockUrl = pk => `/web/stock/item/${pk}/details`;

async function fdCopy(text, button) {
  try {
    await navigator.clipboard.writeText(text);
  } catch (_) {
    const area = document.createElement('textarea');
    area.value = text;
    area.setAttribute('readonly', '');
    area.style.position = 'fixed';
    area.style.opacity = '0';
    document.body.appendChild(area);
    area.select();
    document.execCommand('copy');
    area.remove();
  }
  if (!button) return;
  const original = button.textContent;
  button.textContent = 'Copied';
  setTimeout(() => { button.textContent = original; }, 1200);
}

function fdBadge(text, tone = '', title) {
  const badge = fdEl('span', `fd-badge ${tone}`.trim(), text);
  if (title) badge.title = title;
  return badge;
}

function fdThumb(src, alt, size = '') {
  const wrap = fdEl('div', `fd-thumb ${size}`.trim());
  if (src) {
    const img = document.createElement('img');
    img.src = src;
    img.alt = alt || '';
    img.loading = 'lazy';
    img.addEventListener('error', () => { img.replaceWith(fdIcon('spool', 28)); }, { once: true });
    wrap.appendChild(img);
  } else {
    wrap.appendChild(fdIcon('spool', 28));
  }
  return wrap;
}

function fdFilamentThumb(src, alt, {
  size = 'fd-thumb-md',
  hex = null,
  colour = null,
  showEmptySwatch = false,
  sealed = false,
  group = false,
  groupTitle = '',
  reel = null,
  onReelClick = null,
} = {}) {
  const wrap = fdEl('div', `fd-thumb fd-filament-thumb ${size}${reel ? ' fd-filament-thumb-reel' : ''}`.trim());
  const media = fdEl('div', 'fd-thumb-media');
  if (src) {
    const img = document.createElement('img');
    img.src = src;
    img.alt = alt || '';
    img.loading = 'lazy';
    img.addEventListener('error', () => { img.replaceWith(fdIcon('spool', 28)); }, { once: true });
    media.appendChild(img);
  } else {
    media.appendChild(fdIcon('spool', 28));
  }
  wrap.appendChild(media);

  const swatch = fdColourSwatch(hex, colour) || (showEmptySwatch ? fdEl('span', 'fd-colour fd-colour-empty') : null);
  if (swatch) wrap.appendChild(swatch);

  if (group) {
    const overlay = fdEl('span', 'fd-group-overlay');
    if (groupTitle) overlay.title = groupTitle;
    overlay.appendChild(fdIcon('layers', 14));
    wrap.appendChild(overlay);
  } else if (sealed) {
    const lock = fdEl('span', 'fd-thumb-sealed');
    lock.title = 'Sealed';
    lock.setAttribute('aria-label', 'Sealed');
    lock.appendChild(fdIcon('lock', 11));
    wrap.appendChild(lock);
  }

  if (reel) {
    const pill = fdReelPill(reel, { size: 'fd-code-thumb', onClick: onReelClick });
    wrap.appendChild(pill);
  }

  return wrap;
}

function fdReelPill(reel, { size = '', onClick, action = 'Show', within } = {}) {
  const { code } = reel;
  const pill = within
    ? fdEl('span', `fd-code ${size}`.trim(), code)
    : fdButton(code, null, { variant: `fd-code ${size}`.trim(), aria: `${onClick ? action : 'Summarize'} reel ${code}` });
  if (reel.status === 'retired' || reel.status === 'voided') {
    pill.classList.add('fd-code-retired');
    if (!within) pill.setAttribute('aria-label', `${pill.getAttribute('aria-label')} (${reel.status})`);
  } else if (reel.sealed) {
    pill.classList.add('fd-code-sealed');
    pill.prepend(fdIcon('lock', 12));
    if (!within) pill.setAttribute('aria-label', `${pill.getAttribute('aria-label')} (sealed)`);
  }
  if (reel.shelving?.needed) {
    pill.classList.add('fd-code-shelve');
    if (!within) pill.setAttribute('aria-label', `${pill.getAttribute('aria-label')} (needs shelving)`);
  }
  const trigger = within || pill;
  const show = () => fdReelPopover.schedule(pill, trigger, reel);
  pill.addEventListener('mouseenter', show);
  pill.addEventListener('mouseleave', () => fdReelPopover.scheduleHide(pill));
  trigger.addEventListener('focus', show);
  trigger.addEventListener('blur', () => fdReelPopover.scheduleHide(pill));
  trigger.addEventListener('click', event => {
    if (within || onClick) {
      fdReelPopover.hide();
      onClick?.(event);
    } else if (fdReelPopover.anchor === pill) {
      fdReelPopover.hide();
    } else {
      fdReelPopover.show(pill, trigger, reel);
    }
  });
  return pill;
}

/** "Sealed" or "Opened 12 Mar 2026" for a reel payload. */
function fdPackageText(reel) {
  if (reel.sealed) return 'Sealed (not opened yet)';
  return reel.opened_at ? `Opened ${fdDate(reel.opened_at)}` : 'Opened';
}

/** "Needs shelving · unloaded 3 h ago" for a reel's shelving payload. */
function fdShelvingText(shelving) {
  if (!shelving?.needed) return '';
  const since = shelving.unloaded_since ? ` \u00b7 unloaded ${fdAgo(shelving.unloaded_since)}` : '';
  const where = shelving.role === 'printer' ? ' (still in a printer location)' : '';
  return `Needs shelving${where}${since}`;
}

function fdAgo(iso) {
  const minutes = Math.max(0, Math.round((Date.now() - new Date(iso).getTime()) / 60000));
  if (minutes < 60) return `${minutes} min ago`;
  const hours = Math.round(minutes / 60);
  return hours < 48 ? `${hours} h ago` : `${Math.round(hours / 24)} days ago`;
}

function fdKindLabel(kind) {
  return kind === 'spool' ? 'Spool' : 'Refill';
}

/** Stock counted in packages: each-units or no unit (InvenTree's default of pieces). */
function fdCounted(bucket) {
  return bucket === 'count' || bucket === 'unspecified';
}

/** Slider + number for "how much is left": kg of the package, or percent. Returns { element, input }. */
function fdRemainingInput({ kg, max, value, label, required = true }) {
  const slider = fdInput('range', { min: 0, max, step: kg ? 0.01 : 1, value: value ?? max });
  slider.classList.add('fd-slider');
  slider.setAttribute('aria-label', label);
  const number = fdInput('number', { min: 0, max, step: kg ? 'any' : 1, value: value ?? max, required });
  number.classList.add('fd-number');
  if (!required && value == null) number.value = '';
  const row = fdEl('div', 'fd-slider-row');
  row.appendChild(slider);
  const wrap = fdEl('div', 'fd-number-wrap');
  wrap.appendChild(number);
  wrap.appendChild(fdEl('span', 'fd-dim', kg ? 'kg' : '%'));
  row.appendChild(wrap);
  slider.addEventListener('input', () => { number.value = slider.value; });
  number.addEventListener('input', () => { if (number.value !== '') slider.value = number.value; });
  const field = fdField(label, row);
  number.id = `${row.id}-value`;
  field.querySelector('label').htmlFor = number.id;
  return {
    element: field,
    input: number,
    setMax: next => { slider.max = next; number.max = next; },
    set: next => { slider.value = next; number.value = next; },
  };
}

/** Split is offered while a reel's stock could hold more than one package and nothing else needs review.
 * A recounted quantity does not block it: the split works from the live stock quantity. */
const FD_SPLITTABLE = new Set(['multiple', 'quantity_changed']);
function fdCanSplit(reel) {
  return reel.status === 'active' && reel.stock && Number(reel.stock.quantity) > 1
    && reel.exceptions.every(problem => FD_SPLITTABLE.has(problem.code));
}

/** Stock deleted, used up or recounted outside the dashboard: the reel can still be retired so it never stays orphaned. */
const FD_RETIRABLE = new Set(['missing', 'depleted', 'quantity_changed']);
function fdCanRetire(reel) {
  return reel.status === 'active' && reel.exceptions.every(problem => FD_RETIRABLE.has(problem.code));
}

/** The reel's stock entry no longer holds anything. */
function fdStockGone(reel) {
  return !reel.stock || !(Number(reel.stock.quantity) > 0);
}

/** A kg reel flagged as several packages can be split, or confirmed as one large reel. */
function fdCanConfirmSingle(reel) {
  return fdCanSplit(reel) && reel.unit_bucket === 'kg' && reel.exceptions.some(problem => problem.code === 'multiple');
}

/** A recounted stock entry that no longer needs splitting can accept the live quantity directly. */
function fdCanAcceptQuantity(reel) {
  const blocked = new Set(['multiple', 'part_changed', 'unit_changed', 'unavailable', 'depleted', 'missing']);
  return reel.status === 'active' && Boolean(reel.stock) && Number(reel.stock.quantity) > 0
    && reel.exceptions.some(problem => problem.code === 'quantity_changed')
    && !reel.exceptions.some(problem => blocked.has(problem.code));
}

/** Opened stock that probably holds several packages in one entry (more than 1 kg, or more than one counted package). */
function fdUnsplit(stock) {
  return Number(stock.quantity) > 1 && (stock.unit_bucket === 'kg' || fdCounted(stock.unit_bucket));
}

function fdInlineError(message) {
  const el = fdEl('div', 'fd-alert fd-alert-red', message);
  el.setAttribute('role', 'alert');
  return el;
}

function fdRemainingPercent(reel) {
  return reel.latest_reading ? Number(reel.latest_reading.percent) : 100;
}

const FD_REMAINING_REFRESH_MS = 5000;
const fdRemainingWidgets = new Map();
let fdRemainingTimer = null;

function fdScheduleRemainingRefresh() {
  if (fdRemainingTimer === null) fdRemainingTimer = setTimeout(fdRefreshRemaining, FD_REMAINING_REFRESH_MS);
}

async function fdRefreshRemaining() {
  const visible = new Map();
  const top = [...document.querySelectorAll('dialog.fd-modal[open]')].pop();
  for (const [element, widget] of fdRemainingWidgets) {
    if (!element.isConnected) {
      fdRemainingWidgets.delete(element);
    } else if (!document.hidden && (!top || top.contains(element))) {
      const rect = element.getBoundingClientRect();
      if (rect.height && rect.width && rect.bottom > 0 && rect.top < window.innerHeight) {
        if (!visible.has(widget.code)) visible.set(widget.code, []);
        visible.get(widget.code).push(widget);
      }
    }
  }
  const codes = [...visible.keys()];
  try {
    for (let offset = 0; offset < codes.length; offset += 100) {
      const batch = codes.slice(offset, offset + 100);
      const params = new URLSearchParams({ codes: batch.join(',') });
      try {
        const data = await fdFetch(`${FD_API}reels/live-remaining/?${params}`);
        for (const code of batch) for (const widget of visible.get(code)) widget.update(data[code]);
      } catch (error) {
        console.error('[FilamentDashboard] Could not refresh remaining filament:', error);
        for (const code of batch) for (const widget of visible.get(code)) widget.update(null);
      }
    }
  } finally {
    fdRemainingTimer = null;
    if (fdRemainingWidgets.size) fdScheduleRemainingRefresh();
  }
}

function fdWatchRemaining(widget, code, update) {
  if (!code) return;
  fdRemainingWidgets.set(widget, { code, update });
  fdScheduleRemainingRefresh();
}

function fdMeterWarnings(state, left) {
  const warnings = (state.warnings || []).slice();
  for (const problem of state.exceptions || []) {
    warnings.push({ label: problem.label, severity: ['missing', 'depleted'].includes(problem.code) ? 3 : 1 });
  }
  if (state.shelving?.needed) warnings.push({ label: fdShelvingText(state.shelving), severity: 1 });
  if (state.shelving?.slot_mismatch) warnings.push({ label: 'Stock location does not match the printer slot', severity: 1 });
  const { low_percent: low, retire_percent: retire } = state.remaining_thresholds || {};
  const warningPercent = state.warning_reading ? Number(state.warning_reading.percent) : left;
  if (state.low && warningPercent != null && low > 0) {
    const critical = warningPercent <= Math.min(low, retire);
    warnings.push({
      label: critical ? 'Filament nearly empty' : 'Low filament',
      severity: critical ? 3 : 2,
      intensity: Math.max(0, Math.min(1, 1 - warningPercent / low)),
    });
  }
  return warnings;
}

let fdOpenMeterPopover = null;
let fdMeterPopoverId = 0;

function fdMeterPopover(trigger, panel) {
  panel.id = `fd-meter-pop-${++fdMeterPopoverId}`;
  panel.hidden = true;
  panel.setAttribute('role', 'tooltip');
  if (typeof panel.showPopover === 'function') panel.popover = 'manual';
  trigger.setAttribute('aria-describedby', panel.id);
  let hideTimer, controller;
  const close = () => {
    clearTimeout(hideTimer);
    if (fdOpenMeterPopover !== close) return;
    fdOpenMeterPopover = null;
    controller.abort();
    if (panel.popover && panel.matches(':popover-open')) panel.hidePopover();
    panel.hidden = true;
  };
  const show = () => {
    clearTimeout(hideTimer);
    if (fdOpenMeterPopover === close || !trigger.isConnected) return;
    fdOpenMeterPopover?.();
    fdOpenMeterPopover = close;
    controller = new AbortController();
    const { signal } = controller;
    panel.hidden = false;
    if (panel.popover) panel.showPopover();
    fdPlacePopover(panel, trigger);
    document.addEventListener('keydown', event => {
      if (event.key !== 'Escape') return;
      event.preventDefault();
      event.stopImmediatePropagation();
      close();
    }, { capture: true, signal });
    document.addEventListener('pointerdown', event => {
      if (!trigger.contains(event.target) && !panel.contains(event.target)) close();
    }, { signal });
    trigger.closest('dialog')?.addEventListener('close', close, { signal });
    window.addEventListener('resize', close, { signal });
    window.addEventListener('scroll', event => {
      if (!panel.contains(event.target)) close();
    }, { capture: true, signal });
  };
  const leave = () => {
    clearTimeout(hideTimer);
    hideTimer = setTimeout(() => {
      if (!trigger.matches(':hover, :focus-visible') && !panel.matches(':hover')) close();
    }, 150);
  };
  trigger.addEventListener('pointerenter', event => { if (event.pointerType !== 'touch') show(); });
  trigger.addEventListener('pointerleave', leave);
  trigger.addEventListener('focus', show);
  trigger.addEventListener('blur', leave);
  trigger.addEventListener('click', show);
  panel.addEventListener('pointerenter', () => clearTimeout(hideTimer));
  panel.addEventListener('pointerleave', leave);
  return () => {
    if (!panel.hidden) fdPlacePopover(panel, trigger);
  };
}

function fdRemainingFilament(initial, { code, compact = false, nominal, background } = {}) {
  const widget = fdEl('div', 'fd-remaining-filament');
  const trigger = fdEl('button', 'fd-meter-trigger');
  trigger.type = 'button';
  trigger.setAttribute('aria-label', 'Remaining filament details');
  const meter = fdEl('span', 'fd-meter');
  meter.setAttribute('aria-valuemin', '0');
  meter.setAttribute('aria-valuemax', '100');
  meter.setAttribute('aria-label', 'Filament remaining');
  const fill = meter.appendChild(fdEl('span', 'fd-meter-fill'));
  const amount = fdEl('span', 'fd-remaining-amount');
  const slot = fdEl('div', 'fd-remaining-slot fd-dim');
  const panel = fdEl('div', 'fd-meter-pop fd-reel-pop');
  const face = fdEl('div', 'fd-meter-face');
  face.append(meter, amount, trigger);
  widget.append(face, slot, panel);
  const placePopover = fdMeterPopover(trigger, panel);

  let state = initial;
  function update(next, stale = !next, warningsStale = false) {
    if (next) state = next;
    const { status, consumed, latest_reading: reading, placement, low } = state;
    const loaded = Boolean(!stale && status === 'active' && placement?.seen);
    const isSealed = Boolean((state.sealed ?? initial?.sealed) && status === 'active');
    const percent = consumed ? 0 : (isSealed ? null : reading?.percent);
    const known = !isSealed && percent != null && Number.isFinite(Number(percent));
    const left = known ? Math.max(0, Math.min(100, Number(percent))) : null;
    meter.classList.toggle('fd-meter-loaded', loaded);
    const warnings = fdMeterWarnings(state, left);
    const strongest = warnings.reduce((best, warning) => !best || warning.severity > best.severity
      || (warning.severity === best.severity && (warning.intensity ?? 0) > (best.intensity ?? 0)) ? warning : best, null);
    if (strongest) {
      const intensity = strongest.intensity ?? 0;
      meter.dataset.warning = strongest.severity === 3 ? 'critical' : 'review';
      meter.style.setProperty('--fd-glow-radius', `${4 + strongest.severity * 2 + 5 * intensity}px`);
      meter.style.setProperty('--fd-glow-period', `${2.6 - strongest.severity * 0.3 - intensity * 0.5}s`);
    } else {
      delete meter.dataset.warning;
    }
    meter.classList.toggle('fd-meter-no-fill', !left);
    meter.hidden = !known && !loaded && !strongest;
    meter.style.setProperty('--fd-meter-width', `${left ?? 0}%`);
    fill.style.width = `${left ?? 0}%`;
    fill.style.background = state.background || background || '';
    if (known) {
      meter.setAttribute('role', 'meter');
      meter.setAttribute('aria-valuenow', String(left));
    } else {
      meter.removeAttribute('role');
      meter.removeAttribute('aria-valuenow');
    }
    amount.classList.toggle('fd-text-yellow', Boolean(low));
    const kg = known && !consumed && reading.mode === 'kg' ? ` \u00b7 ${fdQty(reading.value, 'kg')}` : '';
    const estimate = !consumed && reading?.source === 'printer' ? ' \u00b7 printer estimate' : '';
    amount.textContent = known
      ? `${status !== 'active' && !consumed ? 'Last estimate: ' : ''}${fdNumber(left, 1)}% left${kg}${estimate}`
      : status !== 'active'
        ? (status === 'voided' ? `${nominal ? `${nominal} \u00b7 ` : ''}Registration voided` : `${nominal ? `${nominal} \u00b7 ` : ''}Closed`)
        : isSealed
          ? `${nominal ? `${nominal} \u00b7 ` : ''}Full \u00b7 sealed`
          : `${nominal ? `${nominal} \u00b7 ` : ''}Unknown remaining`;
    slot.hidden = Boolean(!stale && status !== 'active' && !placement);
    slot.textContent = stale ? 'Live update unavailable' : warningsStale ? 'Live reel warnings unavailable' : loaded
      ? (compact ? 'Seen in printer slot' : `Printer slot: ${placement.label} (seen)`)
      : placement ? (compact ? 'Assigned, not currently seen' : `Printer slot: ${placement.label} (not currently seen)`)
      : 'Not seen in a printer slot';
    slot.title = placement?.label || '';
    const when = !consumed && (reading?.observed_at || reading?.recorded_at);
    const source = !consumed && reading && (reading.source === 'printer' ? 'Printer estimate'
      : reading.source === 'manual' ? 'Manual estimate' : 'Recorded estimate');
    panel.replaceChildren(
      fdEl('strong', '', state.identity || (code ? `Reel ${code}` : 'Filament remaining')),
      fdEl('div', '', amount.textContent),
    );
    if (source) panel.appendChild(fdEl('div', 'fd-dim', `${source}${when ? ` \u00b7 ${fdDate(when, true)}` : ''}`));
    if (placement?.label) panel.appendChild(fdEl('div', 'fd-dim', `Printer slot: ${placement.label}${placement.seen ? '' : ' (not currently seen)'}`));
    if (state.location) panel.appendChild(fdEl('div', 'fd-dim', `Stock location: ${state.location}`));
    if (stale) panel.appendChild(fdEl('div', 'fd-text-yellow', 'Live update unavailable; showing the last known information.'));
    if (warningsStale) panel.appendChild(fdEl('div', 'fd-text-yellow', 'Live reel warnings unavailable; showing the last known warnings.'));
    if (warnings.length) {
      const list = fdEl('ul', 'fd-meter-warnings');
      for (const warning of warnings) list.appendChild(fdEl('li', warning.severity === 3 ? 'fd-text-red' : 'fd-text-yellow', warning.label));
      panel.appendChild(list);
    }
    placePopover();
  }
  update(initial);
  return { widget, update };
}

function fdReelRemaining(reel, options) {
  const { widget, update } = fdRemainingFilament({
    status: reel.status,
    consumed: reel.status === 'retired' && reel.retirements?.find(record => !record.reversal)?.counts_as_usage,
    latest_reading: reel.latest_reading,
    placement: reel.printer?.placement,
    low: reel.alert === 'open',
    sealed: reel.sealed,
    exceptions: reel.exceptions,
    location: reel.stock?.location || reel.location,
    shelving: reel.shelving,
    remaining_thresholds: reel.remaining_thresholds,
  }, { code: reel.code, background: fdFilamentBackground(reel.hex || reel.filament?.hex, reel.filament?.colour), ...options });
  fdWatchRemaining(widget, reel.code, update);
  return widget;
}

function fdSlotMeterState(slot, thresholds, linked) {
  const percent = slot.remain != null && slot.remain >= 0 ? slot.remain : null;
  const warnings = [];
  if (slot.state === 'conflict') warnings.push({ label: 'Tag in two slots', severity: 3 });
  if (slot.state === 'retired_conflict') warnings.push({ label: 'Tag is linked to a retired reel', severity: 3 });
  if (slot.mismatch) warnings.push({ label: 'Printer reports a different filament colour or type', severity: 1 });
  if (slot.identity_pending) warnings.push({ label: 'Tag was not read in the last report', severity: 1 });
  if (slot.location_mismatch && !linked?.shelving?.slot_mismatch) warnings.push({ label: 'Stock is outside this printer slot', severity: 1 });
  if (slot.foreign_stock?.length) warnings.push({ label: `Other stock recorded here (${slot.foreign_stock.length})`, severity: 1 });
  const reel = slot.reel || slot.tag_reel;
  return {
    status: 'active',
    identity: reel ? `Reel ${reel.code}` : (slot.state === 'unlinked' ? 'Unlinked tag' : 'No reel linked'),
    latest_reading: percent != null ? { percent, source: 'printer', observed_at: slot.observed_at } : null,
    placement: { label: slot.label, seen: true },
    location: linked?.location,
    shelving: linked?.shelving,
    exceptions: linked?.exceptions,
    low: reel ? linked?.low : percent != null && percent <= thresholds?.low_percent,
    warning_reading: linked?.latest_reading,
    remaining_thresholds: linked?.remaining_thresholds || thresholds,
    background: fdFilamentBackground(fdSlotColors(slot)) || fdFilamentBackground(slot.filament?.hex || slot.suggestions?.[0]?.hex, slot.filament?.colour),
    warnings,
  };
}

const fdSlotMeters = new WeakMap();

function fdOverviewMeterShape(data) {
  const { printers, unlinked, health, auto_remaining, is_staff } = data;
  return JSON.stringify({ printers, unlinked, problems: health?.problems, auto_remaining, is_staff }, (key, value) => {
    if (['observed_at', 'remain', 'status_at', 'last_message_at', 'last_seen_at', 'humidity', 'temperature'].includes(key)) return undefined;
    return value;
  });
}

const fdReelRequests = new Map();

function fdFetchReel(code) {
  if (!fdReelRequests.has(code)) {
    const request = fdFetch(`${FD_API}reels/${encodeURIComponent(code)}/`).finally(() => fdReelRequests.delete(code));
    fdReelRequests.set(code, request);
  }
  return fdReelRequests.get(code);
}

function fdReelSummary(reel) {
  const box = fdEl('div', 'fd-reel-pop-body');
  const { type, colour, hex, brand } = reel.filament;
  box.appendChild(fdEl('strong', '', reel.part.name));
  const details = fdEl('dl', 'fd-reel-pop-details');
  const detail = (label, text, swatch) => {
    const value = fdEl('dd', '', text);
    if (swatch) value.prepend(swatch);
    details.append(fdEl('dt', 'fd-dim', label), value);
  };
  detail('Type', type || 'Not recorded');
  detail('Colour', colour || hex || 'Not recorded', fdColourSwatch(hex, colour));
  if (brand) detail('Brand', brand);
  detail('Reel', `${fdKindLabel(reel.kind)} \u00b7 ${reel.status_label}`);
  if (reel.sealed != null) detail('Package', fdPackageText(reel));
  const location = reel.stock?.location || reel.location;
  if (location) detail('Location', location);
  if (reel.shelving?.home) detail('Home shelf', reel.shelving.home.name);
  box.appendChild(details);
  if (reel.shelving?.needed) box.appendChild(fdEl('div', 'fd-shelve-note', fdShelvingText(reel.shelving)));
  box.appendChild(fdReelRemaining(reel));
  return box;
}

function fdPlacePopover(el, anchor, beside = false) {
  const rect = anchor.getBoundingClientRect();
  const gap = 6;
  const width = el.offsetWidth;
  const height = el.offsetHeight;
  if (beside) {
    const right = rect.right + gap;
    const left = rect.left - gap - width;
    if (right + width <= window.innerWidth - 8 || left >= 8) {
      el.style.left = `${right + width <= window.innerWidth - 8 ? right : left}px`;
      el.style.top = `${Math.max(8, Math.min(rect.top, window.innerHeight - height - 8))}px`;
      return;
    }
  }
  const left = Math.max(8, Math.min(rect.left, window.innerWidth - width - 8));
  const below = rect.bottom + gap + height <= window.innerHeight - 8 || rect.top - gap - height < 8;
  el.style.left = `${left}px`;
  el.style.top = `${below ? Math.max(8, Math.min(rect.bottom + gap, window.innerHeight - height - 8)) : rect.top - gap - height}px`;
}

const fdReelPopover = {
  anchor: null,
  pending: null,
  controller: null,
  showTimer: null,
  hideTimer: null,

  schedule(anchor, trigger, reel) {
    clearTimeout(this.hideTimer);
    if (this.anchor === anchor || this.pending === anchor) return;
    this.hide();
    this.pending = anchor;
    this.showTimer = setTimeout(() => this.show(anchor, trigger, reel), 250);
  },

  scheduleHide(anchor) {
    if (this.pending === anchor && !anchor.matches(':hover, :focus-visible')) {
      clearTimeout(this.showTimer);
      this.pending = null;
    }
    if (this.anchor !== anchor) return;
    clearTimeout(this.hideTimer);
    this.hideTimer = setTimeout(() => {
      if (!anchor.matches(':hover') && !this.trigger.matches(':focus-visible') && !this.el?.matches(':hover, :focus-within')) this.hide();
    }, 150);
  },

  async show(anchor, trigger, reel) {
    if (this.anchor === anchor || !anchor.isConnected) return;
    this.hide();
    this.anchor = anchor;
    this.trigger = trigger;
    const el = fdEl('div', 'fd-reel-pop');
    this.el = el;
    el.id = 'fd-reel-pop';
    el.setAttribute('role', 'tooltip');
    this.controller = new AbortController();
    const { signal } = this.controller;
    trigger.setAttribute('aria-describedby', el.id);
    trigger.after(el);
    if (typeof el.showPopover === 'function') {
      el.popover = 'manual';
      el.showPopover();
    }
    el.addEventListener('mouseenter', () => clearTimeout(this.hideTimer), { signal });
    el.addEventListener('mouseleave', () => this.scheduleHide(anchor), { signal });
    el.addEventListener('focusout', () => this.scheduleHide(anchor), { signal });
    document.addEventListener('keydown', event => {
      if (event.key !== 'Escape' || fdOpenMeterPopover) return;
      event.preventDefault();
      event.stopPropagation();
      this.hide();
    }, { capture: true, signal });
    document.addEventListener('pointerdown', event => {
      if (!trigger.contains(event.target) && !el.contains(event.target)) this.hide();
    }, { signal });
    window.addEventListener('scroll', event => {
      if (!el.contains(event.target)) this.hide();
    }, { capture: true, signal });
    window.addEventListener('resize', () => this.hide(), { signal });
    signal.addEventListener('abort', () => {
      if (el.querySelector('.fd-meter-pop:not([hidden])')) fdOpenMeterPopover?.();
      trigger.removeAttribute('aria-describedby');
      el.remove();
    }, { once: true });

    try {
      if (!reel.filament) {
        el.appendChild(fdEl('div', 'fd-dim', 'Loading reel summary\u2026'));
        fdPlacePopover(el, anchor, true);
        reel = await fdFetchReel(reel.code);
      }
      if (signal.aborted) return;
      if (!anchor.isConnected) { this.hide(); return; }
      el.replaceChildren(fdReelSummary(reel));
    } catch (error) {
      if (signal.aborted) return;
      if (!anchor.isConnected) { this.hide(); return; }
      el.replaceChildren(fdEl('div', 'fd-text-red', `Could not load reel summary: ${error.message}`));
    }
    fdPlacePopover(el, anchor, true);
  },

  hide() {
    clearTimeout(this.showTimer);
    clearTimeout(this.hideTimer);
    this.controller?.abort();
    this.anchor = this.trigger = this.pending = this.controller = this.el = null;
  },

  hideWithin(container) {
    if (container.contains(this.anchor) || container.contains(this.pending)) this.hide();
  },
};

// ── Modal ────────────────────────────────────────────────────────────────────

/**
 * A centred dialog styled like the Tile View settings dialog. Returns helpers to swap the body and footer,
 * so multi-step flows (form → success) stay in one window.
 */
function fdModal({ title, subtitle, thumbnail, width = 560, onClose } = {}) {
  const dialog = fdEl('dialog', 'fd-modal');
  dialog.style.width = `min(${width}px, calc(100vw - 32px))`;
  const header = fdEl('header', 'fd-modal-header');
  if (thumbnail !== undefined) header.appendChild(fdThumb(thumbnail, title, 'fd-thumb-sm'));
  const heading = fdEl('div', 'fd-modal-heading');
  const titleEl = fdEl('h2', 'fd-modal-title', title);
  titleEl.id = `fd-modal-${Math.random().toString(36).slice(2, 9)}`;
  dialog.setAttribute('aria-labelledby', titleEl.id);
  heading.appendChild(titleEl);
  const subtitleEl = fdEl('div', 'fd-modal-subtitle', subtitle || '');
  subtitleEl.hidden = !subtitle;
  heading.appendChild(subtitleEl);
  header.appendChild(heading);
  header.appendChild(fdButton('', () => dialog.close(), { variant: 'fd-btn-icon', icon: 'close', aria: 'Close' }));
  dialog.appendChild(header);
  const body = fdEl('div', 'fd-modal-body');
  dialog.appendChild(body);
  const footer = fdEl('footer', 'fd-modal-footer');
  dialog.appendChild(footer);
  dialog.addEventListener('click', event => {
    if (event.target === dialog) dialog.close();
  });
  dialog.addEventListener('close', () => {
    fdReelPopover.hideWithin(dialog);
    dialog.remove();
    onClose?.();
  });
  document.body.appendChild(dialog);
  dialog.showModal();
  return {
    dialog,
    body,
    footer,
    close: () => dialog.close(),
    setTitle(text, sub) {
      titleEl.textContent = text;
      if (sub !== undefined) {
        subtitleEl.textContent = sub || '';
        subtitleEl.hidden = !sub;
      }
    },
    setFooter(...buttons) {
      footer.replaceChildren(...buttons);
      footer.hidden = !buttons.length;
    },
  };
}

function fdField(label, control, help) {
  const field = fdEl('div', 'fd-field');
  const id = control.id || `fd-field-${Math.random().toString(36).slice(2, 9)}`;
  control.id = id;
  const labelEl = fdEl('label', 'fd-field-label', label);
  labelEl.htmlFor = id;
  field.appendChild(labelEl);
  field.appendChild(control);
  if (help) {
    const helpEl = fdEl('div', 'fd-field-help', help);
    helpEl.id = `${id}-help`;
    control.setAttribute('aria-describedby', helpEl.id);
    field.appendChild(helpEl);
  }
  return field;
}

function fdInput(type, { value, min, max, step, required, maxLength, placeholder, name } = {}) {
  const input = document.createElement(type === 'textarea' ? 'textarea' : 'input');
  if (type !== 'textarea') input.type = type;
  input.className = 'fd-input';
  if (name) input.name = name;
  if (value != null) input.value = value;
  if (min != null) input.min = min;
  if (max != null) input.max = max;
  if (step != null) input.step = step;
  if (maxLength) input.maxLength = maxLength;
  if (placeholder) input.placeholder = placeholder;
  input.required = Boolean(required);
  return input;
}

function fdSelect(options, value) {
  const select = document.createElement('select');
  select.className = 'fd-input';
  for (const [optionValue, text] of options) {
    select.appendChild(new Option(text, optionValue, false, String(value ?? '') === String(optionValue)));
  }
  return select;
}

/** Searchable location picker: live filter input paired with a native select for validation and keyboard use. */
function fdSearchableLocationPicker(options, value, { placeholder = 'Filter locations\u2026', required = false, onChange } = {}) {
  const wrap = fdEl('div', 'fd-loc-picker');
  const filter = fdInput('search', { placeholder });
  filter.className = 'fd-input fd-loc-filter';
  filter.setAttribute('aria-label', placeholder);
  const select = fdSelect(options, value);
  select.required = Boolean(required);

  const rebuild = (keepValue) => {
    const q = filter.value.trim().toLowerCase();
    const cur = keepValue ? select.value : '';
    const filtered = q
      ? options.filter(([v, label]) => v === '' || label.toLowerCase().includes(q) || v === cur)
      : options;
    select.replaceChildren();
    for (const [v, label] of filtered) {
      select.appendChild(new Option(label, v, false, String(cur) === String(v)));
    }
    if (q && filtered.length === 2 && filtered[0][0] === '' && !select.value) {
      select.value = filtered[1][0];
    }
    if (select.value !== cur) onChange?.(select.value);
  };
  filter.addEventListener('input', () => rebuild(true));
  if (onChange) select.addEventListener('change', () => onChange(select.value));
  wrap.append(filter, select);
  return { element: wrap, filter, select, rebuild };
}

/** Radio cards: one choice per card, with an optional description and leading visual. */
function fdChoices(name, items, value, onChange) {
  const group = fdEl('div', 'fd-choices');
  group.setAttribute('role', 'radiogroup');
  for (const item of items) {
    const card = fdEl('label', 'fd-choice');
    const radio = document.createElement('input');
    radio.type = 'radio';
    radio.name = name;
    radio.value = item.value;
    radio.checked = String(item.value) === String(value);
    radio.addEventListener('change', () => {
      group.querySelectorAll('.fd-choice').forEach(el => el.classList.toggle('fd-choice-on', el.contains(group.querySelector('input:checked'))));
      onChange?.(item.value);
    });
    card.classList.toggle('fd-choice-on', radio.checked);
    card.appendChild(radio);
    if (item.visual) card.appendChild(item.visual);
    const text = fdEl('div', 'fd-choice-text');
    const top = fdEl('div', 'fd-choice-label');
    top.appendChild(document.createTextNode(item.label));
    for (const badge of item.badges || []) top.appendChild(badge);
    text.appendChild(top);
    if (item.help) text.appendChild(fdEl('div', 'fd-choice-help', item.help));
    card.appendChild(text);
    if (item.aside) card.appendChild(fdEl('div', 'fd-choice-aside', item.aside));
    group.appendChild(card);
  }
  return group;
}

/** "Generate" vs "use my own label" reel ID picker. Returns { element, value() }. */
function fdCodePicker() {
  const wrap = fdEl('div', 'fd-code-picker');
  const input = fdInput('text', { maxLength: 4, placeholder: 'e.g. M2SX' });
  input.classList.add('fd-code-input');
  input.autocomplete = 'off';
  input.spellcheck = false;
  input.pattern = FD_CODE_PATTERN;
  input.setAttribute('aria-label', 'Reel ID from your label');
  input.addEventListener('input', () => { input.value = input.value.toUpperCase(); });
  const custom = fdEl('div', 'fd-code-custom');
  custom.appendChild(input);
  custom.appendChild(fdEl('div', 'fd-field-help', FD_CODE_HELP));
  custom.hidden = true;
  let mode = 'auto';
  wrap.appendChild(fdChoices(`fd-code-${Math.random().toString(36).slice(2, 7)}`, [
    { value: 'auto', label: 'Generate a new ID', help: 'Recommended. A unique ID is created for you.' },
    { value: 'custom', label: 'Use the ID on my label', help: 'For pre-printed labels.' },
  ], 'auto', next => {
    mode = next;
    custom.hidden = mode !== 'custom';
    input.required = mode === 'custom';
    if (mode === 'custom') input.focus();
  }));
  wrap.appendChild(custom);
  return {
    element: wrap,
    value: () => (mode === 'custom' ? input.value.trim().toUpperCase() : undefined),
    validate: () => mode !== 'custom' || input.reportValidity(),
  };
}

/** Footer button that disables itself while an async action runs and shows errors in the modal. */
function fdSubmit(label, modal, errorBox, action, variant = 'fd-btn-primary') {
  const button = fdButton(label, async () => {
    button.disabled = true;
    errorBox.hidden = true;
    try {
      await action();
    } catch (error) {
      errorBox.textContent = error.message;
      errorBox.hidden = false;
    } finally {
      if (button.isConnected) button.disabled = false;
    }
  }, { variant });
  return button;
}

function fdErrorBox() {
  const box = fdEl('div', 'fd-alert fd-alert-red');
  box.setAttribute('role', 'alert');
  box.hidden = true;
  return box;
}

/** Success screen: the new reel ID, big and copyable, with what to do next. */
function fdShowCode(modal, reel, message, extraButtons = []) {
  const success = fdEl('div', 'fd-success');
  success.appendChild(fdEl('div', 'fd-success-icon')).appendChild(fdIcon('check', 28));
  success.appendChild(fdEl('div', 'fd-success-label', 'Reel ID'));
  success.appendChild(fdReelPill(reel, { size: 'fd-code-xl' }));
  success.appendChild(fdEl('p', 'fd-success-text', message));
    const copy = fdButton('Copy ID', event => fdCopy(reel.code, event.currentTarget), { variant: 'fd-btn-subtle' });
  success.appendChild(copy);
  modal.body.replaceChildren(success);
  const done = fdButton('Done', () => modal.close(), { variant: 'fd-btn-primary' });
  modal.setFooter(...extraButtons, done);
  done.focus();
}

/** Button for a one-click async action; errors surface as a toast. Returning null from the action means cancelled. */
function fdAction(label, action, options = {}) {
  const button = fdButton(label, async () => {
    button.disabled = true;
    try {
      await action();
    } catch (error) {
      fdToast(error.message, true);
    } finally {
      if (button.isConnected) button.disabled = Boolean(options.disabled);
    }
  }, options);
  return button;
}

function fdReelCodeInput() {
  const input = fdInput('text', { required: true, maxLength: 4, placeholder: 'e.g. M2SX' });
  input.classList.add('fd-code-input');
  input.autocomplete = 'off';
  input.spellcheck = false;
  input.pattern = FD_CODE_PATTERN;
  input.addEventListener('input', () => { input.value = input.value.toUpperCase(); });
  return input;
}

function fdTagMaterial(info) {
  if (!info) return '';
  const material = info.material || '';
  const sub = info.sub_brand || '';
  return sub && sub.toUpperCase().includes(material.toUpperCase()) ? sub : [material, sub].filter(Boolean).join(' ');
}

function fdTagShort(identifier) {
  const text = String(identifier || '');
  return text.length > 8 ? `\u2026${text.slice(-8)}` : text;
}

function fdSlotName(slot) {
  if (slot.name) return slot.name;
  return slot.kind === 'external' ? 'External' : `Slot ${slot.tray + 1}`;
}

function fdFilamentLabel(match) {
  const name = [match.type, match.colour].filter(Boolean).join(' ') || match.name;
  return match.code ? `${name} (${match.code})` : name;
}

function fdFilamentItem(filament, { href, prefix = '', detail, badge } = {}) {
  const item = fdEl('div', 'fd-filament-item');
  item.appendChild(fdFilamentThumb(filament.thumbnail, '', { size: 'fd-thumb-sm', hex: filament.hex, showEmptySwatch: true }));
  const text = item.appendChild(fdEl('div', 'fd-filament-item-label'));
  const name = text.appendChild(fdEl(href ? 'a' : 'span', 'fd-filament-item-name', `${prefix}${fdFilamentLabel(filament)}`));
  if (href) {
    name.href = href;
    name.target = '_blank';
    name.rel = 'noopener';
  }
  if (detail) text.appendChild(fdEl('span', 'fd-dim', detail));
  if (badge) text.appendChild(badge);
  return item;
}

function fdLikely(suggestions) {
  const best = suggestions?.[0];
  if (!best) return null;
  const line = fdFilamentItem(best, { prefix: best.close ? 'Likely: ' : 'Closest: ' });
  line.classList.add('fd-slot-likely');
  line.title = 'Matched from the colour and material the printer reports';
  return line;
}

const FD_SLOT_STATES = {
  linked: ['Linked', 'fd-badge-green', 'The tag is linked to a reel ID.'],
  manual: ['Manual', 'fd-badge-blue', 'Assigned by hand because the spool has no readable tag.'],
  unlinked: ['Unlinked tag', 'fd-badge-yellow', 'Link this tag to the reel ID written on the spool.'],
  no_identity: ['No tag', 'fd-badge-variant', 'No Bambu RFID was read. Assign the reel by hand.'],
  conflict: ['Tag in two slots', 'fd-badge-red', 'The same tag is reported in more than one slot.'],
  retired_conflict: ['Retired reel', 'fd-badge-orange', 'This tag is linked to a reel that is no longer active.'],
  empty: ['Empty', 'fd-badge-variant'],
  stale: ['Not current', 'fd-badge-variant', 'The printer has not reported this slot recently.'],
  unknown: ['Unknown', 'fd-badge-variant', 'Waiting for the printer to report this slot.'],
  excluded: ['Not tracked', 'fd-badge-variant', 'Staff excluded this slot from tracking.'],
};

function fdSlotStateBadge(slot) {
  const [label, tone, help] = FD_SLOT_STATES[slot.state] || [slot.state, 'fd-badge-variant'];
  return fdBadge(label, tone, help);
}

// One printer overview request serves every slot-link hover for a short while.
const FD_PRINTERS_TTL = 15000;
let fdPrintersCache = null;

function fdPrinterOverview() {
  if (fdPrintersCache && Date.now() - fdPrintersCache.at < FD_PRINTERS_TTL) return fdPrintersCache.promise;
  const promise = fdFetch(`${FD_API}printers/`).catch(error => {
    if (fdPrintersCache?.promise === promise) fdPrintersCache = null;
    throw error;
  });
  fdPrintersCache = { at: Date.now(), promise };
  return promise;
}

function fdRememberPrinters(data) {
  fdPrintersCache = { at: Date.now(), promise: Promise.resolve(data) };
}

function fdFindSlot(data, pk) {
  for (const printer of data?.printers || []) {
    for (const unit of printer.ams) {
      const slot = unit.slots.find(candidate => candidate.pk === pk);
      if (slot) return { printer, unit, slot };
    }
    const slot = printer.external.find(candidate => candidate.pk === pk);
    if (slot) return { printer, unit: null, slot };
  }
  return null;
}

/** Hover card listing every slot of the printer that holds a placement; one is open at a time. */
const fdSlotPopover = {
  el: null,
  anchor: null,
  showTimer: null,
  hideTimer: null,

  /** actions: { statusBadge(printer), showReel(code) } supplied by the dashboard. */
  schedule(anchor, placement, actions) {
    clearTimeout(this.hideTimer);
    if (this.anchor === anchor) return;
    clearTimeout(this.showTimer);
    this.showTimer = setTimeout(() => this.show(anchor, placement, actions), 250);
  },

  scheduleHide() {
    clearTimeout(this.showTimer);
    clearTimeout(this.hideTimer);
    this.hideTimer = setTimeout(() => this.hide(), 150);
  },

  ensure() {
    if (this.el) return this.el;
    const el = fdEl('div', 'fd-slot-pop');
    el.setAttribute('role', 'tooltip');
    el.id = 'fd-slot-pop';
    if ('popover' in el) el.popover = 'manual';
    el.addEventListener('mouseenter', () => clearTimeout(this.hideTimer));
    el.addEventListener('mouseleave', () => this.scheduleHide());
    this.onKey = event => { if (event.key === 'Escape') this.hide(); };
    this.onScroll = event => { if (!el.contains(event.target)) this.hide(); };
    this.el = el;
    return el;
  },

  async show(anchor, placement, actions) {
    if (!anchor.isConnected) return;
    const el = this.ensure();
    this.hide();
    this.anchor = anchor;
    anchor.setAttribute('aria-describedby', el.id);
    el.replaceChildren(fdEl('div', 'fd-dim', 'Loading slots\u2026'));
    // Stay inside an open modal dialog: everything outside it is inert. The popover top layer keeps it above the dialog.
    (anchor.closest('dialog') || document.body).appendChild(el);
    if (el.popover) el.showPopover();
    this.place();
    document.addEventListener('keydown', this.onKey);
    window.addEventListener('scroll', this.onScroll, true);
    try {
      const data = await fdPrinterOverview();
      if (this.anchor !== anchor) return;
      el.replaceChildren(this.render(data, placement, actions));
    } catch (error) {
      if (this.anchor !== anchor) return;
      el.replaceChildren(fdEl('div', 'fd-text-red', `Could not load printer slots: ${error.message}`));
    }
    this.place();
  },

  hide() {
    clearTimeout(this.showTimer);
    clearTimeout(this.hideTimer);
    this.anchor?.removeAttribute('aria-describedby');
    this.anchor = null;
    if (!this.el) return;
    fdReelPopover.hideWithin(this.el);
    document.removeEventListener('keydown', this.onKey);
    window.removeEventListener('scroll', this.onScroll, true);
    if (this.el.popover && this.el.matches(':popover-open')) this.el.hidePopover();
    this.el.remove();
  },

  place() {
    const { el, anchor } = this;
    if (!el || !anchor?.isConnected) return;
    fdPlacePopover(el, anchor);
  },

  render(data, placement, actions) {
    const box = fdEl('div', 'fd-slot-pop-body');
    const found = fdFindSlot(data, placement.slot);
    if (!found) {
      box.appendChild(fdEl('div', 'fd-dim', `${placement.label} is no longer reported by a printer.`));
      return box;
    }
    const { printer } = found;
    const head = fdEl('div', 'fd-slot-pop-head');
    head.appendChild(fdEl('strong', '', printer.name));
    head.appendChild(actions.statusBadge(printer));
    box.appendChild(head);
    const unitBlock = (title, slots) => {
      const unit = fdEl('div', 'fd-slot-pop-unit');
      unit.appendChild(fdEl('div', 'fd-slot-pop-unit-title', title));
      for (const slot of slots) {
        const row = fdEl('div', `fd-slot-pop-row${slot.pk === placement.slot ? ' fd-slot-pop-current' : ''}`);
        const live = slot.present && !['stale', 'unknown', 'excluded'].includes(slot.state);
        row.appendChild((live && fdColourSwatch(fdSlotColors(slot))) || fdEl('span', 'fd-colour fd-colour-empty'));
        const name = fdEl('span', 'fd-slot-pop-name', fdSlotName(slot));
        name.title = slot.label;
        row.appendChild(name);
        const reel = slot.reel || (slot.state === 'retired_conflict' ? slot.tag_reel : null);
        const content = fdEl('div', 'fd-slot-pop-what');
        if (reel) {
          content.appendChild(fdReelPill(reel, { onClick: () => { this.hide(); actions.showReel(reel.code); } }));
        } else if (live) {
          const material = fdTagMaterial(slot) || 'Unknown filament';
          content.appendChild(fdEl('span', 'fd-dim fd-slot-pop-material', material)).title = material;
        }
        row.appendChild(content);
        if (live && slot.remain != null && slot.remain >= 0) row.appendChild(fdEl('span', 'fd-dim fd-slot-pop-remain', `${slot.remain}%`));
        row.appendChild(fdSlotStateBadge(slot));
        unit.appendChild(row);
      }
      box.appendChild(unit);
    };
    for (const unit of printer.ams) unitBlock(unit.label, unit.slots);
    if (printer.external.length) unitBlock('External spool', printer.external);
    box.appendChild(fdEl('div', 'fd-dim fd-slot-pop-hint', 'Click the link to open this slot in Printers, or a reel ID for its details'));
    return box;
  },
};

function fdFingerprint(hex) {
  return String(hex || '').toUpperCase().match(/.{1,4}/g)?.join(' ') || '';
}

// ── Dashboard ────────────────────────────────────────────────────────────────

class FilamentDashboard {
  constructor(target, category, context) {
    this.target = target;
    this.category = Number(category);
    this.isStaff = Boolean(context?.is_staff);
    this.state = {
      search: '',
      filters: {},
      categoryFilters: [],
      ordering: 'urgency',
      includeOnOrder: false,
      period: 90,
      start: '',
      end: '',
      offset: 0,
      selectedHead: null,
    };
    this.spectrum = { collapsed: false, mode: 'combined', showOutOfStock: true };
    try {
      this.spectrum.collapsed = localStorage.getItem(FD_SPECTRUM_COLLAPSED_KEY) === '1';
      this.spectrum.mode = localStorage.getItem(FD_SPECTRUM_MODE_KEY) === 'type' ? 'type' : 'combined';
      this.spectrum.showOutOfStock = localStorage.getItem(FD_SPECTRUM_OOS_KEY) !== '0';
    } catch { /* storage unavailable */ }
    this.variantModal = null;
    this.reels = {
      status: 'all', search: '', type: '', collapsed: new Set(), picked: new Set(), focusCode: null,
      lastShelf: '', shelvingData: null, request: 0, stale: true,
    };
    this.inventory = {
      location: 'all', includeChildren: true, gap: 'all', search: '',
      locations: [], items: [], progress: null, counts: {}, picked: new Set(),
      loading: false, request: 0, stale: true, highlightKey: null,
    };
    this.labelBundle = null;
    let savedPrintDefaults = {};
    try {
      const raw = localStorage.getItem(FD_PRINT_DEFAULTS_KEY);
      if (raw) savedPrintDefaults = JSON.parse(raw) || {};
    } catch { /* storage unavailable */ }
    this.labelPrintDefaults = savedPrintDefaults;
    let savedSection = 'collector';
    try {
      const candidate = localStorage.getItem(FD_SETTINGS_SECTION_KEY);
      if (FD_SETTINGS_SECTIONS.some(item => item.key === candidate)) savedSection = candidate;
    } catch { /* storage unavailable */ }
    this.settings = {
      section: savedSection, data: null, loading: false, version: 0, timer: null, error: '',
      draftNames: new Map(),
    };
    this.shelfLayouts = {
      data: null, loading: false, error: '', version: 0, filter: 'all', cacheBust: Date.now(),
    };
    this.attentionRequest = 0;
    this.details = new Map();
    this.locations = null;
    this.categories = null;
    this.attention = null;
    this.request = 0;
    this.disposed = false;
    this.closeMenus = this.closeMenus.bind(this);
    this.savePreferences = fdDebounce(() => this.persistPreferences(), FD_DEBOUNCE_MS);
  }

  dispose() {
    this.disposed = true;
    this.stopSettingsPoll();
    this.variantModal?.close();
    fdReelPopover.hideWithin(this.target);
    fdSpectrumPopover.hide();
    if (this.target.contains(fdSlotPopover.anchor)) fdSlotPopover.hide();
    document.removeEventListener('click', this.closeMenus);
  }

  // ── Preferences ────────────────────────────────────────────────────────────

  async loadPreferences() {
    try {
      const prefs = await fdFetch(`${FD_API}preferences/`);
      if (prefs && typeof prefs === 'object') {
        if (prefs.filters && typeof prefs.filters === 'object') this.state.filters = { ...prefs.filters };
        if (Array.isArray(prefs.categoryFilters)) this.state.categoryFilters = prefs.categoryFilters.map(Number);
        if (FD_ORDERINGS.some(([key]) => key === prefs.ordering)) this.state.ordering = prefs.ordering;
        if (typeof prefs.includeOnOrder === 'boolean') this.state.includeOnOrder = prefs.includeOnOrder;
        if (FD_PERIODS.includes(Number(prefs.period))) this.state.period = Number(prefs.period);
        if (prefs.labelPrintDefaults && typeof prefs.labelPrintDefaults === 'object') {
          this.labelPrintDefaults = { ...this.labelPrintDefaults, ...prefs.labelPrintDefaults };
          try { localStorage.setItem(FD_PRINT_DEFAULTS_KEY, JSON.stringify(this.labelPrintDefaults)); } catch { /* ignore */ }
        }
      }
    } catch (error) {
      if (error.status === 503) throw error;
      console.warn('[FilamentDashboard] Could not load preferences:', error);
    }
  }

  async persistPreferences() {
    const prefs = {
      filters: this.state.filters,
      categoryFilters: this.state.categoryFilters,
      ordering: this.state.ordering,
      includeOnOrder: this.state.includeOnOrder,
    };
    if (this.state.period !== 'custom') prefs.period = this.state.period;
    try {
      await fdSend(`${FD_API}preferences/`, 'PUT', prefs);
    } catch (error) {
      console.warn('[FilamentDashboard] Could not save preferences:', error);
    }
  }

  // ── Layout ─────────────────────────────────────────────────────────────────

  init() {
    fdInjectStyles();
    this.target.innerHTML = '';
    this.root = fdEl('div', 'fd-root');
    this.target.appendChild(this.root);

    this.tabsEl = fdEl('div', 'fd-tabs fd-page-tabs');
    this.tabsEl.setAttribute('role', 'tablist');
    this.tabsEl.setAttribute('aria-label', 'Filament dashboard pages');
    this.root.appendChild(this.tabsEl);
    this.filamentPage = fdEl('div', 'fd-page');
    this.reelsPage = fdEl('div', 'fd-page');
    this.inventoryPage = fdEl('div', 'fd-page');
    this.settingsPage = fdEl('div', 'fd-page');
    this.root.append(this.filamentPage, this.reelsPage, this.inventoryPage, this.settingsPage);
    this.tabButtons = {};
    const tabDefs = [['filament', 'Filament', this.filamentPage], ['reels', 'Reels', this.reelsPage], ['inventory', 'Inventory', this.inventoryPage]];
    if (this.isStaff) tabDefs.push(['settings', 'Settings', this.settingsPage]);
    for (const [key, label, page] of tabDefs) {
      const button = fdButton(label, () => this.showTab(key), { variant: 'fd-tab' });
      button.setAttribute('role', 'tab');
      button.id = `fd-tab-${key}`;
      page.setAttribute('role', 'tabpanel');
      page.setAttribute('aria-labelledby', button.id);
      this.tabButtons[key] = button;
      this.tabsEl.appendChild(button);
    }
    const tabSpacer = fdEl('span', 'fd-tabs-spacer');
    this.attentionBtn = fdButton('Attention', () => this.showAttention(), { variant: 'fd-btn-sm fd-tab-attention' });
    this.attentionBtn.hidden = false;
    this.tabsEl.append(tabSpacer, this.attentionBtn);

    this.buildToolbar();
    this.overviewEl = fdEl('div', 'fd-overview');
    this.overviewEl.setAttribute('role', 'status');
    this.overviewEl.setAttribute('aria-live', 'polite');
    this.filamentPage.appendChild(this.overviewEl);
    this.spectrumEl = fdEl('div', 'fd-spectrum-wrap');
    this.filamentPage.appendChild(this.spectrumEl);
    this.bannerEl = fdEl('div', 'fd-banner-slot');
    this.filamentPage.appendChild(this.bannerEl);

    this.errorEl = fdEl('div', 'fd-alert fd-alert-red fd-page-error');
    this.errorEl.setAttribute('role', 'alert');
    this.errorEl.hidden = true;
    this.filamentPage.appendChild(this.errorEl);

    this.listEl = fdEl('div', 'fd-list');
    this.listEl.setAttribute('aria-busy', 'false');
    this.listEl.appendChild(fdEl('div', 'fd-empty', 'Loading filament\u2026'));
    this.filamentPage.appendChild(this.listEl);
    this.pagerEl = fdEl('div', 'fd-pager');
    this.filamentPage.appendChild(this.pagerEl);
    this.buildReelsPage();
    this.buildInventoryPage();
    if (this.isStaff) this.buildSettingsPage();
    else this.settingsPage.hidden = true;

    document.addEventListener('click', this.closeMenus);
    let tab = 'filament';
    try {
      const saved = localStorage.getItem(FD_TAB_KEY);
      if (saved === 'reels') tab = 'reels';
      else if (saved === 'inventory') tab = 'inventory';
      else if (saved === 'settings' && this.isStaff) tab = 'settings';
    } catch { /* storage unavailable */ }
    this.showTab(tab);
    this.load();
    this.loadAttention();
  }

  showTab(key) {
    if (key === 'settings' && !this.isStaff) key = 'filament';
    this.tab = key;
    for (const [name, button] of Object.entries(this.tabButtons)) {
      const on = name === key;
      button.classList.toggle('fd-tab-on', on);
      button.setAttribute('aria-selected', String(on));
    }
    this.filamentPage.hidden = key !== 'filament';
    this.reelsPage.hidden = key !== 'reels';
    this.inventoryPage.hidden = key !== 'inventory';
    this.settingsPage.hidden = key !== 'settings';
    try { localStorage.setItem(FD_TAB_KEY, key); } catch { /* storage unavailable */ }
    if (key === 'reels' && this.reels.stale) this.loadReels();
    if (key === 'inventory' && this.inventory.stale) this.loadInventory();
    if (key === 'settings') this.loadSettings();
    else this.stopSettingsPoll();
  }

  openSettings(section = 'collector') {
    if (!this.isStaff) return;
    if (FD_SETTINGS_SECTIONS.some(item => item.key === section)) {
      this.settings.section = section;
      try { localStorage.setItem(FD_SETTINGS_SECTION_KEY, section); } catch { /* storage unavailable */ }
    }
    this.showTab('settings');
    if (this.settings.data) this.renderSettings();
  }

  closeMenus(event) {
    for (const menu of this.root?.querySelectorAll('.fd-menu:not([hidden])') || []) {
      if (!menu.parentElement.contains(event.target)) menu.hidden = true;
    }
  }

  buildToolbar() {
    const bar = fdEl('div', 'fd-toolbar');
    this.filamentPage.appendChild(bar);

    const search = fdInput('search', { placeholder: 'Search filament\u2026' });
    search.classList.add('fd-search');
    search.setAttribute('aria-label', 'Search filament');
    search.addEventListener('input', fdDebounce(() => {
      this.state.search = search.value.trim();
      this.reset();
    }, FD_DEBOUNCE_MS));
    bar.appendChild(search);

    bar.appendChild(this.buildFilterMenu());
    bar.appendChild(this.buildCategoryMenu());

    const ordering = fdSelect(FD_ORDERINGS, this.state.ordering);
    ordering.setAttribute('aria-label', 'Sort by');
    ordering.title = 'Sort by';
    ordering.addEventListener('change', () => {
      this.state.ordering = ordering.value;
      this.savePreferences();
      this.reset();
    });
    bar.appendChild(ordering);

    const period = fdSelect([
      ...FD_PERIODS.map(days => [String(days), `Last ${days} days`]),
      ['custom', 'Custom range\u2026'],
    ], this.state.period);
    period.setAttribute('aria-label', 'Usage period');
    period.title = 'Period used for burn rate and usage';
    bar.appendChild(period);

    const dates = fdEl('div', 'fd-dates');
    dates.hidden = true;
    for (const [key, label] of [['start', 'From'], ['end', 'to']]) {
      const input = fdInput('date');
      input.setAttribute('aria-label', `Usage period ${key === 'start' ? 'start' : 'end'} date`);
      input.addEventListener('change', () => {
        this.state[key] = input.value;
        this.reset();
      });
      this[`${key}Input`] = input;
      dates.appendChild(fdEl('span', 'fd-dim', label));
      dates.appendChild(input);
    }
    bar.appendChild(dates);
    period.addEventListener('change', () => {
      const custom = period.value === 'custom';
      dates.hidden = !custom;
      this.state.period = custom ? 'custom' : Number(period.value);
      if (custom) {
        this.state.start = this.startInput.value;
        this.state.end = this.endInput.value;
      } else {
        this.savePreferences();
      }
      this.reset();
    });

    const toggle = fdEl('label', 'fd-toggle');
    toggle.title = 'Count open purchase orders as available stock when working out days of cover and reorder status';
    const checkbox = document.createElement('input');
    checkbox.type = 'checkbox';
    checkbox.checked = this.state.includeOnOrder;
    checkbox.addEventListener('change', () => {
      this.state.includeOnOrder = checkbox.checked;
      this.savePreferences();
      this.reset();
    });
    toggle.appendChild(checkbox);
    toggle.appendChild(document.createTextNode('Count on-order'));
    bar.appendChild(toggle);

    bar.appendChild(fdEl('div', 'fd-spacer'));

    const lookup = fdEl('form', 'fd-lookup');
    lookup.setAttribute('role', 'search');
    const code = fdInput('text', { maxLength: 4, placeholder: 'Reel ID' });
    code.classList.add('fd-code-input');
    code.autocomplete = 'off';
    code.spellcheck = false;
    code.setAttribute('aria-label', 'Find a reel by its 4-character ID');
    code.title = 'Find a reel by its 4-character ID';
    code.addEventListener('input', () => { code.value = code.value.toUpperCase(); });
    lookup.appendChild(code);
    const find = fdButton('', null, { icon: 'search', aria: 'Find reel', variant: 'fd-btn-icon' });
    find.type = 'submit';
    lookup.appendChild(find);
    lookup.addEventListener('submit', event => {
      event.preventDefault();
      if (code.value.trim()) this.showReel(code.value.trim());
    });
    bar.appendChild(lookup);

    bar.appendChild(fdButton('', () => this.showPrinters(), { icon: 'printer', variant: 'fd-btn-icon', aria: 'Printers', title: 'Printers, AMS slots and RFID tags' }));
    bar.appendChild(fdButton('', () => this.showHelp(), { icon: 'help', variant: 'fd-btn-icon', aria: 'How the filament dashboard works', title: 'How it works' }));
    bar.appendChild(fdButton('', () => this.refresh(), { icon: 'refresh', variant: 'fd-btn-icon', aria: 'Refresh', title: 'Refresh' }));
  }

  menuButton(label, menu, onOpen) {
    const wrap = fdEl('div', 'fd-menu-wrap');
    const button = fdButton(label, async () => {
      const open = menu.hidden;
      this.root.querySelectorAll('.fd-menu').forEach(other => { if (other !== menu) other.hidden = true; });
      menu.hidden = !open;
      button.setAttribute('aria-expanded', String(open));
      if (open) await onOpen?.();
    });
    button.setAttribute('aria-haspopup', 'true');
    button.setAttribute('aria-expanded', 'false');
    wrap.appendChild(button);
    menu.hidden = true;
    wrap.appendChild(menu);
    return { wrap, button };
  }

  buildFilterMenu() {
    const menu = fdEl('div', 'fd-menu');
    for (const def of FD_FILTERS) {
      if (def.section) {
        menu.appendChild(fdEl('div', 'fd-menu-section', def.section));
        continue;
      }
      const row = fdEl('label', 'fd-menu-row');
      row.appendChild(fdEl('span', 'fd-menu-label', def.label));
      const options = [['', 'Any'], ['true', 'Yes']];
      if (!FD_DASHBOARD_FILTERS.includes(def.key)) options.push(['false', 'No']);
      const current = this.state.filters[def.key];
      const select = fdSelect(options, current === undefined ? '' : String(current));
      select.className = 'fd-menu-select';
      select.setAttribute('aria-label', def.label);
      (this.filterSelects ||= {})[def.key] = select;
      select.addEventListener('change', () => {
        if (select.value === '') delete this.state.filters[def.key];
        else this.state.filters[def.key] = select.value === 'true';
        this.updateMenuLabels();
        this.savePreferences();
        this.reset();
      });
      row.appendChild(select);
      menu.appendChild(row);
    }
    const { wrap, button } = this.menuButton('Filters', menu);
    this.filterButton = button;
    this.updateMenuLabels();
    return wrap;
  }

  showNeedsReview() {
    this.state.filters[FD_REVIEW_FILTER] = true;
    if (this.filterSelects?.[FD_REVIEW_FILTER]) this.filterSelects[FD_REVIEW_FILTER].value = 'true';
    this.updateMenuLabels();
    this.savePreferences();
    this.reset();
  }

  buildCategoryMenu() {
    const menu = fdEl('div', 'fd-menu fd-cat-menu');
    menu.appendChild(fdEl('div', 'fd-menu-empty', 'Loading\u2026'));
    this.categoryMenu = menu;
    const { wrap, button } = this.menuButton('Categories', menu, async () => {
      if (!this.categories) await this.renderCategories();
    });
    this.categoryButton = button;
    this.updateMenuLabels();
    return wrap;
  }

  updateMenuLabels() {
    const label = (button, text, count) => {
      if (!button) return;
      button.replaceChildren(document.createTextNode(text));
      if (count) button.appendChild(fdEl('span', 'fd-count', String(count)));
    };
    label(this.filterButton, 'Filters', Object.keys(this.state.filters).length);
    label(this.categoryButton, 'Categories', this.state.categoryFilters.length);
  }

  async renderCategories() {
    const menu = this.categoryMenu;
    try {
      const json = await fdFetch('/api/part/category/?limit=2000');
      const all = Array.isArray(json) ? json : (json?.results ?? []);
      const children = new Map();
      for (const category of all) {
        const list = children.get(category.parent) || [];
        list.push(category);
        children.set(category.parent, list);
      }
      const root = all.find(category => category.pk === this.category);
      const ordered = [];
      const walk = (node, depth) => {
        ordered.push({ ...node, depth });
        for (const child of (children.get(node.pk) || []).sort((a, b) => a.name.localeCompare(b.name))) walk(child, depth + 1);
      };
      if (root) walk(root, 0);
      this.categories = ordered;
    } catch (error) {
      this.categories = null;
      menu.replaceChildren(fdEl('div', 'fd-menu-empty', `Could not load categories: ${error.message}`));
      return;
    }
    const valid = new Set(this.categories.map(category => category.pk));
    this.state.categoryFilters = this.state.categoryFilters.filter(pk => valid.has(pk));
    menu.replaceChildren();
    const header = fdEl('div', 'fd-menu-section fd-menu-section-row');
    header.appendChild(fdEl('span', '', 'Limit to (includes subcategories)'));
    header.appendChild(fdButton('Clear', () => {
      this.state.categoryFilters = [];
      menu.querySelectorAll('input[type=checkbox]').forEach(box => { box.checked = false; });
      this.updateMenuLabels();
      this.savePreferences();
      this.reset();
    }, { variant: 'fd-btn-link' }));
    menu.appendChild(header);
    for (const category of this.categories) {
      const row = fdEl('label', 'fd-menu-row');
      row.style.paddingLeft = `${14 + category.depth * 14}px`;
      const box = document.createElement('input');
      box.type = 'checkbox';
      box.className = 'fd-check';
      box.checked = this.state.categoryFilters.includes(category.pk);
      box.addEventListener('change', () => {
        const set = new Set(this.state.categoryFilters);
        if (box.checked) set.add(category.pk); else set.delete(category.pk);
        this.state.categoryFilters = [...set];
        this.updateMenuLabels();
        this.savePreferences();
        this.reset();
      });
      row.appendChild(box);
      row.appendChild(fdEl('span', 'fd-menu-label', category.name));
      menu.appendChild(row);
    }
    this.updateMenuLabels();
  }

  // ── Data ───────────────────────────────────────────────────────────────────

  params() {
    const params = new URLSearchParams();
    params.set('category', this.category);
    params.set('ordering', this.state.ordering);
    params.set('include_on_order', String(this.state.includeOnOrder));
    params.set('limit', FD_PAGE_SIZE);
    params.set('offset', this.state.offset);
    if (this.state.search) params.set('search', this.state.search);
    if (this.state.period === 'custom') {
      if (this.state.start) params.set('start', this.state.start);
      if (this.state.end) params.set('end', this.state.end);
    } else {
      const end = new Date();
      const start = new Date();
      start.setDate(start.getDate() - (this.state.period - 1));
      params.set('start', fdIsoDate(start));
      params.set('end', fdIsoDate(end));
    }
    for (const pk of this.state.categoryFilters) params.append('categories', pk);
    for (const [key, value] of Object.entries(this.state.filters)) params.set(key, String(value));
    if (this.state.selectedHead != null) params.set('head', String(this.state.selectedHead));
    if (this.spectrum.showOutOfStock) params.set('include_zero_stock', 'true');
    return params;
  }

  reset() {
    this.state.selectedHead = null;
    this.state.offset = 0;
    this.load();
  }

  toggleSpectrumHead(key) {
    this.state.selectedHead = this.state.selectedHead === key ? null : key;
    this.state.offset = 0;
    this.load();
  }

  refresh() {
    this.details.clear();
    this.locations = null;
    this.reels.stale = true;
    return Promise.all([
      this.load(),
      this.loadAttention(),
      this.variantModal?.refresh(),
      this.tab === 'reels' ? this.loadReels() : null,
      this.tab === 'settings' && this.isStaff ? this.loadSettings() : null,
    ]);
  }

  showError(message) {
    this.errorEl.hidden = !message;
    this.errorEl.textContent = message || '';
  }

  async load() {
    const request = ++this.request;
    this.listEl.setAttribute('aria-busy', 'true');
    this.listEl.classList.add('fd-loading');
    try {
      const data = await fdFetch(`${FD_API}summary/?${this.params()}`);
      if (this.disposed || request !== this.request) return;
      this.showError('');
      this.data = data;
      if (this.state.selectedHead != null && !(data.spectrum || []).some(item => item.key === this.state.selectedHead)) {
        this.state.selectedHead = null;
      }
      this.renderOverview();
      this.renderSpectrum();
      this.renderList(data);
      this.renderPager(data);
    } catch (error) {
      if (this.disposed || request !== this.request) return;
      if (error.status === 503) {
        fdRenderUnavailable(this.target);
        return;
      }
      this.showError(`Could not load the filament dashboard: ${error.message}`);
    } finally {
      if (request === this.request) {
        this.listEl.setAttribute('aria-busy', 'false');
        this.listEl.classList.remove('fd-loading');
      }
    }
  }

  async loadAttention() {
    const request = ++this.attentionRequest;
    try {
      const data = await fdFetch(`${FD_API}attention/`);
      if (this.disposed || request !== this.attentionRequest) return;
      this.attention = data;
    } catch (error) {
      if (this.disposed || request !== this.attentionRequest) return;
      if (error.status !== 503) console.warn('[FilamentDashboard] Could not load reel alerts:', error);
    }
    const tab = this.tabButtons.reels;
    const count = this.attention?.reels_needing_attention;
    tab.textContent = 'Reels';
    tab.removeAttribute('aria-label');
    if (count > 0) {
      const badge = fdEl('span', 'fd-reels-attention', String(count));
      badge.setAttribute('aria-hidden', 'true');
      tab.appendChild(badge);
      tab.setAttribute('aria-label', `Reels, ${fdPlural(count, 'reel')} needing attention`);
    }
    const settingsTab = this.tabButtons.settings;
    if (settingsTab) {
      const settingsCount = this.attention?.settings_attention?.total || 0;
      settingsTab.textContent = 'Settings';
      settingsTab.removeAttribute('aria-label');
      if (settingsCount > 0) {
        const badge = fdEl('span', 'fd-reels-attention', String(settingsCount));
        badge.setAttribute('aria-hidden', 'true');
        settingsTab.appendChild(badge);
        settingsTab.setAttribute('aria-label', `Settings, ${fdPlural(settingsCount, 'item')} waiting for approval`);
      }
    }
    this.renderOverview();
  }

  async loadLocations() {
    if (!this.locations) this.locations = await fdFetch(`${FD_API}locations/`);
    return this.locations;
  }

  async loadDetail(head, force = false) {
    if (force || !this.details.has(head)) {
      this.details.set(head, fdFetch(`${FD_API}groups/${head}/`).catch(error => {
        this.details.delete(head);
        throw error;
      }));
    }
    return this.details.get(head);
  }

  async afterChange() {
    fdPrintersCache = null;
    this.inventory.stale = true;
    await this.refresh();
    if (this.tab === 'inventory') this.loadInventory();
  }

  // ── Overview strip ─────────────────────────────────────────────────────────

  renderOverview() {
    const el = this.overviewEl;
    const data = this.data;
    if (!el || !data) return;
    el.replaceChildren();
    const range = data.range;
    if (this.state.period === 'custom' || !this.startInput.value) {
      this.startInput.value = this.state.start || range.start;
      this.endInput.value = this.state.end || range.end;
    }

    const kpis = fdEl('div', 'fd-kpis');
    const kpi = (value, label, tone, onClick, title) => {
      const item = onClick ? fdButton('', onClick, { variant: `fd-kpi fd-kpi-btn ${tone}` }) : fdEl('div', `fd-kpi ${tone}`);
      item.appendChild(fdEl('span', 'fd-kpi-value', String(value)));
      item.appendChild(fdEl('span', 'fd-kpi-label', label));
      if (title) item.title = title;
      kpis.appendChild(item);
    };
    const totalFilaments = data.total_count ?? data.count;
    kpi(totalFilaments, totalFilaments === 1 ? 'filament' : 'filaments', '');
    kpi(data.reorder_count, 'to reorder', data.reorder_count ? 'fd-tone-red' : 'fd-tone-ok', null,
      `Days of cover below ${data.cover_threshold}, or stock below the part minimum`);
    const attention = this.attention;
    if (attention) {
      const low = attention.low_alerts.length;
      const unknown = attention.unknown_remaining?.length || 0;
      const review = attention.exceptions.length + (attention.unsplit?.length || 0);
      kpi(low, low === 1 ? 'reel almost empty' : 'reels almost empty', low ? 'fd-tone-yellow' : 'fd-tone-ok',
        low ? () => this.showAttention() : null, `Remaining estimate at or below ${attention.low_percent}%`);
      if (unknown) {
        kpi(unknown, unknown === 1 ? 'unknown remaining' : 'unknown remaining', 'fd-tone-orange',
          () => this.showAttention(), 'Opened reels with no remaining estimate yet');
      }
      kpi(review, 'to review', review ? 'fd-tone-orange' : 'fd-tone-ok',
        review ? () => this.showAttention() : null, 'Reels whose InvenTree stock changed outside the dashboard, and opened stock holding several packages in one entry');
      const shelve = attention.to_shelve || 0;
      if (shelve) {
        kpi(shelve, shelve === 1 ? 'reel to shelve' : 'reels to shelve', 'fd-tone-red', () => this.showReelInventory('shelving'),
          'Reels that left a printer and wait in the Unloaded location (or still sit in a printer location)');
      }
      const empty = attention.retire_suggestions?.length || 0;
      if (empty) {
        kpi(empty, empty === 1 ? 'reel to retire' : 'reels to retire', 'fd-tone-yellow', () => this.showAttention(),
          'Printers report these reels as nearly empty');
      }
      if (this.attentionBtn) {
        const total = low + unknown + review + shelve + empty;
        this.attentionBtn.textContent = total ? `Attention (${total})` : 'Attention';
        this.attentionBtn.classList.toggle('fd-btn-warn', total > 0);
      }
    }
    el.appendChild(kpis);

    const meta = fdEl('div', 'fd-meta');
    meta.appendChild(fdEl('span', '', `Usage ${fdDate(range.start)} \u2013 ${fdDate(range.end)} (${range.days} days)`));
    meta.appendChild(fdEl('span', '', data.include_on_order ? 'Cover includes on-order' : 'Cover uses stock on hand'));
    meta.appendChild(fdEl('span', '', `Reorder below ${data.cover_threshold} days of cover`));
    if (range.preliminary && range.tracking_start) {
      meta.appendChild(fdBadge('Preliminary', 'fd-badge-yellow',
        `Only ${range.covered_days} tracked day${range.covered_days === 1 ? '' : 's'} in this period; burn rates firm up after 30 days.`));
    }
    el.appendChild(meta);

    this.bannerEl.replaceChildren();
    if (!range.tracking_start) {
      const banner = fdEl('div', 'fd-banner');
      banner.appendChild(fdIcon('spool', 28));
      const text = fdEl('div', 'fd-banner-text');
      text.appendChild(fdEl('strong', '', 'Start tracking usage'));
      text.appendChild(fdEl('div', '', 'Select a variant to open a sealed spool or refill. It moves into your opened location and gets a new reel ID to write on the spool. Burn rates appear once reels are retired.'));
      banner.appendChild(text);
      banner.appendChild(fdButton('How it works', () => this.showHelp(), { variant: 'fd-btn-subtle' }));
      this.bannerEl.appendChild(banner);
    }
    const health = data.printer_health;
    if (health?.configured && health.problems.length) {
      const banner = fdEl('div', 'fd-alert fd-alert-orange fd-printer-banner');
      banner.setAttribute('role', 'status');
      const text = fdEl('div', 'fd-banner-text');
      text.appendChild(fdEl('strong', '', 'Printer tracking needs attention'));
      for (const problem of health.problems.slice(0, 4)) text.appendChild(fdEl('div', '', problem));
      if (health.problems.length > 4) text.appendChild(fdEl('div', 'fd-dim', `and ${health.problems.length - 4} more`));
      banner.appendChild(text);
      banner.appendChild(fdButton('Printers', () => this.showPrinters(), { variant: 'fd-btn-subtle fd-btn-sm' }));
      this.bannerEl.appendChild(banner);
    }
    const sa = this.isStaff ? this.attention?.settings_attention : null;
    if (sa?.pending_collector_key) {
      const banner = fdEl('div', 'fd-alert fd-alert-yellow fd-printer-banner');
      banner.setAttribute('role', 'status');
      const text = fdEl('div', 'fd-banner-text');
      text.appendChild(fdEl('strong', '', 'Bambu collector waiting for approval'));
      text.appendChild(fdEl('div', '', 'Verify its RSA key fingerprint in Settings before approving.'));
      banner.appendChild(text);
      banner.appendChild(fdButton('Review collector', () => this.openSettings('collector'), { variant: 'fd-btn-primary fd-btn-sm' }));
      this.bannerEl.appendChild(banner);
    }
    if (sa?.pending_readers > 0) {
      const banner = fdEl('div', 'fd-alert fd-alert-yellow fd-printer-banner');
      banner.setAttribute('role', 'status');
      const text = fdEl('div', 'fd-banner-text');
      text.appendChild(fdEl('strong', '', `${fdPlural(sa.pending_readers, 'Pi scanner')} waiting for approval`));
      text.appendChild(fdEl('div', '', 'Compare the pairing code shown on the scanner screen and approve it in Settings.'));
      banner.appendChild(text);
      banner.appendChild(fdButton('Approve scanners', () => this.openSettings('scanners'), { variant: 'fd-btn-primary fd-btn-sm' }));
      this.bannerEl.appendChild(banner);
    }
  }

  // ── Color spectrum ─────────────────────────────────────────────────────────

  renderSpectrum() {
    const host = this.spectrumEl;
    const raw = this.data?.spectrum;
    if (!host) return;
    if (!Array.isArray(raw) || !raw.length) {
      fdSpectrumPopover.hide();
      host.replaceChildren();
      return;
    }
    const { collapsed, mode, showOutOfStock } = this.spectrum;
    const items = showOutOfStock ? raw : raw.filter(item => item.has_stock);

    const card = fdEl('section', 'fd-spectrum');
    card.setAttribute('aria-label', 'Filament color spectrum');

    // Header
    const head = fdEl('div', 'fd-sp-head');
    const left = fdEl('div', 'fd-sp-head-left');
    const titleBtn = fdButton('', () => {
      this.spectrum.collapsed = !this.spectrum.collapsed;
      try { localStorage.setItem(FD_SPECTRUM_COLLAPSED_KEY, this.spectrum.collapsed ? '1' : '0'); } catch { /* ignore */ }
      if (this.spectrum.collapsed) fdSpectrumPopover.hide();
      this.renderSpectrum();
    }, { variant: 'fd-sp-title-btn', aria: collapsed ? 'Expand color spectrum' : 'Collapse color spectrum' });
    titleBtn.setAttribute('aria-expanded', String(!collapsed));
    const chev = fdIcon('chevron', 15);
    if (collapsed) chev.classList.add('fd-sp-chev-shut');
    titleBtn.append(chev, fdEl('span', '', 'Color spectrum'));
    left.appendChild(titleBtn);

    if (items.length) {
      const unit = fdDominantUnit(items);
      const sameUnit = items.filter(item => (item.unit || 'kg') === unit);
      const sealedSum = sameUnit.reduce((sum, item) => sum + (Number(item.sealed) || 0), 0);
      const openSum = sameUnit.reduce((sum, item) => sum + (Number(item.opened) || 0), 0);
      const onHandSum = sealedSum + openSum;
      const summaryParts = [`${fdQty(onHandSum, unit, 1)} on hand`];
      if (sealedSum > 0) summaryParts.push(`${fdNumber(sealedSum, 1)} sealed`);
      if (openSum > 0) summaryParts.push(`${fdNumber(openSum, 1)} open`);
      left.appendChild(fdEl('span', 'fd-sp-totals fd-dim', summaryParts.join(' \u00b7 ')));
    }

    if (this.state.selectedHead != null) {
      const selectedItem = raw.find(item => item.key === this.state.selectedHead);
      const chip = fdButton('', () => this.toggleSpectrumHead(this.state.selectedHead), {
        variant: 'fd-sp-filter-chip',
        title: 'Clear filament filter',
      });
      chip.append(fdEl('span', '', `Filtered: ${selectedItem?.title || 'Selected filament'}`), fdIcon('close', 12));
      left.appendChild(chip);
    }

    const right = fdEl('div', 'fd-sp-head-right');
    if (!collapsed) {
      const legend = fdEl('div', 'fd-sp-legend');
      const key = (cls, label) => {
        const entry = fdEl('span', 'fd-sp-legend-item');
        entry.append(fdEl('span', `fd-sp-key ${cls}`), fdEl('span', 'fd-dim', label));
        legend.appendChild(entry);
      };
      key('fd-sp-key-sealed', 'Sealed');
      key('fd-sp-key-open', 'Open');
      if (showOutOfStock && raw.some(item => !item.has_stock)) key('fd-sp-key-empty', 'Empty');
      right.appendChild(legend);
    }

    const seg = fdEl('div', 'fd-sp-seg');
    seg.setAttribute('role', 'group');
    seg.setAttribute('aria-label', 'Spectrum grouping');
    for (const [value, label] of [['combined', 'Combined'], ['type', 'By type']]) {
      const btn = fdButton(label, () => {
        if (this.spectrum.mode === value) return;
        this.spectrum.mode = value;
        try { localStorage.setItem(FD_SPECTRUM_MODE_KEY, value); } catch { /* ignore */ }
        this.renderSpectrum();
      }, { variant: `fd-sp-seg-btn${mode === value ? ' fd-sp-seg-on' : ''}` });
      btn.setAttribute('aria-pressed', String(mode === value));
      seg.appendChild(btn);
    }
    right.appendChild(seg);

    const oosBtn = fdButton('Out of stock', () => {
      this.spectrum.showOutOfStock = !this.spectrum.showOutOfStock;
      try { localStorage.setItem(FD_SPECTRUM_OOS_KEY, this.spectrum.showOutOfStock ? '1' : '0'); } catch { /* ignore */ }
      if (this.state.filters.has_stock) this.load();
      else this.renderSpectrum();
    }, { variant: `fd-sp-pill${showOutOfStock ? ' fd-sp-pill-on' : ''}` });
    oosBtn.setAttribute('aria-pressed', String(showOutOfStock));
    oosBtn.title = 'Show out-of-stock filaments as baseline markers';
    right.appendChild(oosBtn);

    head.append(left, right);
    card.appendChild(head);

    if (collapsed) {
      host.replaceChildren(card);
      return;
    }

    const body = fdEl('div', 'fd-sp-body');
    if (!items.length) {
      body.appendChild(fdEl('div', 'fd-sp-empty-msg fd-dim', 'No in-stock filaments match the current filters.'));
      card.appendChild(body);
      host.replaceChildren(card);
      return;
    }

    const classified = items.map(item => ({ item, meta: fdClassifySpectrum(item) }));
    const colDefs = [
      { key: 'rainbow', label: 'Rainbow', lineCls: 'fd-sp-line-rainbow' },
      { key: 'shades', label: 'Shades', lineCls: 'fd-sp-line-shades' },
      { key: 'multi', label: 'Multi', lineCls: 'fd-sp-line-multi' },
      { key: 'missing', label: 'No HEX', lineCls: 'fd-sp-line-missing' },
    ];
    const buckets = Object.fromEntries(colDefs.map(def => [def.key, []]));
    for (const entry of classified) buckets[entry.meta.group].push(entry);
    for (const def of colDefs) fdSortSpectrumGroup(buckets[def.key], def.key);

    const activeCols = colDefs.filter(def => buckets[def.key].length > 0);

    const renderBar = (entry, maxVal) => {
      const { item, meta } = entry;
      const selected = this.state.selectedHead === item.key;
      const dimmed = this.state.selectedHead != null && !selected;
      const bar = fdEl('button', `fd-sp-bar${selected ? ' fd-sp-bar-selected' : ''}${dimmed ? ' fd-sp-bar-dim' : ''}`);
      bar.type = 'button';
      bar.setAttribute('aria-label', `${item.title || item.name}: ${item.has_stock ? fdQty(fdEffectiveQty(item), item.unit, 2) : 'out of stock'}`);
      bar.setAttribute('aria-pressed', String(selected));

      const bg = fdFilamentBackground(item.hex, item.colour) || 'var(--mantine-color-gray-5, #adb5bd)';
      const tone = fdBarToneVars(meta);
      bar.style.setProperty('--fd-bar-edge', tone.edge);
      bar.style.setProperty('--fd-hatch-a', tone.hatchA);
      bar.style.setProperty('--fd-hatch-b', tone.hatchB);

      if (!item.has_stock) {
        const pill = fdEl('span', 'fd-sp-empty');
        pill.style.background = bg;
        bar.appendChild(pill);
      } else {
        const sealedQty = Number(item.sealed) || 0;
        const openedQty = (Number(item.opened) || 0) + (Number(item.unlocated) || 0) + (Number(item.review) || 0);
        const totalQty = sealedQty + openedQty;
        const heightPct = maxVal > 0 ? Math.max(5, (totalQty / maxVal) * 100) : 6;
        const stack = fdEl('span', 'fd-sp-stack');
        stack.style.height = `${heightPct}%`;
        const showOpen = openedQty > 0 || (totalQty === 0 && item.open_reels > 0);
        const showSealed = sealedQty > 0;
        if (showOpen) {
          const openSeg = fdEl('span', `fd-sp-seg-open${showSealed ? ' fd-sp-seg-gap' : ''}`);
          openSeg.style.flexGrow = String(totalQty > 0 ? Math.max(openedQty, totalQty * 0.06) : 1);
          openSeg.style.background = bg;
          stack.appendChild(openSeg);
        }
        if (showSealed) {
          const sealedSeg = fdEl('span', 'fd-sp-seg-sealed');
          sealedSeg.style.flexGrow = String(totalQty > 0 ? sealedQty : 1);
          sealedSeg.style.background = bg;
          stack.appendChild(sealedSeg);
        }
        bar.appendChild(stack);
      }

      bar.addEventListener('pointerenter', event => { if (event.pointerType !== 'touch') fdSpectrumPopover.show(bar, item, selected); });
      bar.addEventListener('pointerleave', () => fdSpectrumPopover.scheduleHide());
      bar.addEventListener('focus', () => fdSpectrumPopover.show(bar, item, selected));
      bar.addEventListener('blur', () => fdSpectrumPopover.scheduleHide());
      bar.addEventListener('click', () => {
        fdSpectrumPopover.hide();
        this.toggleSpectrumHead(item.key);
      });
      return bar;
    };

    const maxLabel = (entries, maxVal) => {
      if (!(maxVal > 0)) return 'empty';
      return `max ${fdQty(maxVal, fdDominantUnit(entries.map(e => e.item)), 1)}`;
    };

    const BAR_MIN_W = 5;
    const BAR_GAP = 2;
    const sectionMinWidth = count => Math.max(count * BAR_MIN_W + Math.max(count - 1, 0) * BAR_GAP, 56);

    if (mode === 'combined') {
      const row = fdEl('div', 'fd-sp-row');
      for (const def of activeCols) {
        const entries = buckets[def.key];
        const colMax = Math.max(...entries.map(e => fdEffectiveQty(e.item)), 0);
        const section = fdEl('div', 'fd-sp-section');
        section.style.flex = `${Math.max(entries.length, 2)} 1 0`;
        section.style.minWidth = `${sectionMinWidth(entries.length)}px`;

        const top = fdEl('div', 'fd-sp-top');
        top.appendChild(fdEl('span', 'fd-sp-max fd-dim', maxLabel(entries, colMax)));
        section.appendChild(top);

        const track = fdEl('div', 'fd-sp-track');
        for (const entry of entries) track.appendChild(renderBar(entry, colMax));
        section.appendChild(track);

        section.appendChild(fdEl('div', `fd-sp-line ${def.lineCls}`));
        const caption = fdEl('div', 'fd-sp-caption');
        caption.appendChild(fdEl('span', '', def.label));
        caption.appendChild(fdEl('span', 'fd-dim', String(entries.length)));
        section.appendChild(caption);
        row.appendChild(section);
      }
      body.appendChild(row);
    } else {
      const typeMap = new Map();
      for (const entry of classified) {
        const name = entry.item.type || 'Uncategorized';
        if (!typeMap.has(name)) typeMap.set(name, []);
        typeMap.get(name).push(entry);
      }
      const types = [...typeMap.keys()].sort((a, b) => a.localeCompare(b));
      const colMaxMap = {};
      const colCounts = {};
      for (const def of activeCols) {
        const colItems = buckets[def.key];
        colMaxMap[def.key] = Math.max(...colItems.map(e => fdEffectiveQty(e.item)), 0);
        colCounts[def.key] = Math.max(2, ...types.map(t => typeMap.get(t).filter(e => e.meta.group === def.key).length));
      }

      const matrix = fdEl('div', 'fd-sp-matrix');
      const headerRow = fdEl('div', 'fd-sp-type-row fd-sp-type-head');
      headerRow.appendChild(fdEl('div', 'fd-sp-type-label'));
      const headerCols = fdEl('div', 'fd-sp-type-cols');
      for (const def of activeCols) {
        const colHead = fdEl('div', 'fd-sp-col-head');
        colHead.style.flex = `${colCounts[def.key]} 1 0`;
        colHead.style.minWidth = `${sectionMinWidth(colCounts[def.key])}px`;
        const meta = fdEl('div', 'fd-sp-col-meta');
        meta.append(fdEl('span', '', def.label), fdEl('span', 'fd-dim', maxLabel(buckets[def.key], colMaxMap[def.key])));
        colHead.append(meta, fdEl('div', `fd-sp-line ${def.lineCls}`));
        headerCols.appendChild(colHead);
      }
      headerRow.appendChild(headerCols);
      matrix.appendChild(headerRow);

      for (const typeName of types) {
        const typeEntries = typeMap.get(typeName);
        const typeUnit = fdDominantUnit(typeEntries.map(e => e.item));
        const typeTotal = typeEntries.filter(e => (e.item.unit || 'kg') === typeUnit)
          .reduce((sum, e) => sum + fdEffectiveQty(e.item), 0);

        const row = fdEl('div', 'fd-sp-type-row');
        const label = fdEl('div', 'fd-sp-type-label');
        label.append(fdEl('span', 'fd-sp-type-name', typeName), fdEl('span', 'fd-dim fd-sp-type-qty', fdQty(typeTotal, typeUnit, 1)));
        row.appendChild(label);

        const cols = fdEl('div', 'fd-sp-type-cols');
        for (const def of activeCols) {
          const cellEntries = fdSortSpectrumGroup(typeEntries.filter(e => e.meta.group === def.key), def.key);
          const cell = fdEl('div', 'fd-sp-type-track');
          cell.style.flex = `${colCounts[def.key]} 1 0`;
          cell.style.minWidth = `${sectionMinWidth(colCounts[def.key])}px`;
          for (const entry of cellEntries) cell.appendChild(renderBar(entry, colMaxMap[def.key]));
          cols.appendChild(cell);
        }
        row.appendChild(cols);
        matrix.appendChild(row);
      }
      body.appendChild(matrix);
    }

    card.appendChild(body);
    host.replaceChildren(card);
  }

  renderPager(data) {
    this.pagerEl.replaceChildren();
    if (!data.count) return;
    const first = this.state.offset + 1;
    const last = Math.min(this.state.offset + FD_PAGE_SIZE, data.count);
    this.pagerEl.appendChild(fdEl('span', 'fd-dim', `${first}\u2013${last} of ${data.count}`));
    if (data.count <= FD_PAGE_SIZE) return;
    this.pagerEl.appendChild(fdButton('Previous', () => {
      this.state.offset = Math.max(0, this.state.offset - FD_PAGE_SIZE);
      this.load();
    }, { disabled: this.state.offset === 0, aria: 'Previous page' }));
    this.pagerEl.appendChild(fdButton('Next', () => {
      this.state.offset += FD_PAGE_SIZE;
      this.load();
    }, { disabled: last >= data.count, aria: 'Next page' }));
  }

  renderList(data) {
    this.listEl.replaceChildren();
    if (!data.results.length) {
      this.listEl.appendChild(fdEl('div', 'fd-empty', 'No filament matches the current search and filters.'));
      return;
    }
    for (const group of data.results) this.listEl.appendChild(this.renderGroup(group));
  }

  // ── Row card ───────────────────────────────────────────────────────────────

  renderGroup(group) {
    const card = fdEl('article', 'fd-card');
    card.setAttribute('aria-label', group.head.name);
    const tone = group.reorder ? 'fd-card-red' : (group.exception_reels ? 'fd-card-orange' : '');
    if (tone) card.classList.add(tone);

    const media = fdEl('div', 'fd-media');
    const imageLink = fdLink('', fdPartUrl(group.head.pk), 'fd-media-link');
    imageLink.setAttribute('aria-label', `Open ${group.head.name}`);
    imageLink.appendChild(fdFilamentThumb(group.head.thumbnail, group.head.name, {
      size: '',
      hex: group.filament?.hex,
      colour: group.filament?.colour,
      group: group.full_group,
      groupTitle: group.full_group ? `Template with ${fdPlural(group.variants, 'variant')}; totals include all of them` : '',
    }));
    media.appendChild(imageLink);
    media.appendChild(this.specs(group));
    card.appendChild(media);

    const main = fdEl('div', 'fd-main');
    card.appendChild(main);

    const header = fdEl('div', 'fd-card-header');
    const title = fdEl('div', 'fd-title');
    const heading = group.filament?.title || group.head.name;
    title.appendChild(fdLink(heading, fdPartUrl(group.head.pk), 'fd-name'));
    const sub = fdEl('div', 'fd-subtitle');
    if (heading !== group.head.name) sub.appendChild(fdEl('span', 'fd-partname', group.head.name));
    if (group.head.IPN) sub.appendChild(fdEl('span', '', group.head.IPN));
    if (group.full_group) sub.appendChild(fdBadge(`${fdPlural(group.variants, 'variant')}`, 'fd-badge-variant'));
    if (!group.head.active) sub.appendChild(fdBadge('Inactive', 'fd-badge-red'));
    if (sub.childNodes.length) title.appendChild(sub);
    header.appendChild(title);
    const headerRight = fdEl('div', 'fd-card-head-right');
    headerRight.appendChild(this.statusPills(group));
    const hasSealed = group.buckets.some(b => Number(b.sealed?.quantity || 0) > 0);
    if (hasSealed) {
      headerRight.appendChild(fdButton('Batch label sealed', () => this.batchLabelSealed(group.head.pk), {
        variant: 'fd-btn-subtle fd-btn-sm',
        icon: 'printer',
        title: 'Generate sealed reel IDs in a batch across Spool/Refill variants and print labels',
      }));
    }
    header.appendChild(headerRight);
    main.appendChild(header);

    if (!group.buckets.length) {
      main.appendChild(fdEl('div', 'fd-dim fd-none', 'No stock, orders or usage recorded yet.'));
    }
    for (const bucket of group.buckets) main.appendChild(this.renderBucket(bucket, group.buckets.length > 1));
    if (group.parts?.length) main.appendChild(this.renderVariants(group));

    const hints = this.hints(group);
    if (hints.length) {
      const list = fdEl('ul', 'fd-hints');
      for (const hint of hints) {
        const item = fdEl('li', `fd-hint ${hint.tone}`);
        item.appendChild(fdEl('span', 'fd-hint-dot'));
        item.appendChild(fdEl('span', '', hint.text));
        list.appendChild(item);
      }
      main.appendChild(list);
    }

    return card;
  }

  specs(group) {
    const info = group.filament || {};
    const list = fdEl('dl', 'fd-specs');
    const add = (label, value) => {
      const row = fdEl('div', 'fd-spec');
      row.appendChild(fdEl('dt', '', label));
      const dd = fdEl('dd');
      if (value instanceof Node) dd.appendChild(value);
      else dd.textContent = value || '\u2014';
      if (!value) dd.classList.add('fd-dim');
      row.appendChild(dd);
      list.appendChild(row);
    };
    add('Code', info.code ? fdEl('span', 'fd-mono', info.code) : '');
    add('Colour', info.colour);
    add('Brand', info.brand);
    const swatch = fdColourSwatch(info.hex, info.colour);
    if (swatch) {
      const hex = fdEl('span', 'fd-hex');
      hex.appendChild(swatch);
      hex.appendChild(fdEl('span', 'fd-mono', info.hex.toUpperCase()));
      add('HEX', hex);
    } else {
      add('HEX', info.hex);
    }
    const last = group.last_order;
    if (last) {
      const when = fdEl('span', 'fd-spec-order');
      when.appendChild(document.createTextNode(fdDate(last.date)));
      const ref = fdLink(last.reference, fdOrderUrl(last.order), 'fd-link fd-spec-ref');
      ref.title = `${last.reference} \u00b7 ${last.part_name}`;
      when.appendChild(ref);
      add('Last ordered', when);
    } else {
      add('Last ordered', '');
    }
    const prices = fdEl('span', 'fd-spec-prices');
    for (const kind of ['spool', 'refill']) {
      const latest = (group.parts || []).filter(part => part.kind === kind && part.last_order?.price != null)
        .sort((a, b) => String(b.last_order.date).localeCompare(String(a.last_order.date)))[0];
      if (!latest) continue;
      const line = fdEl('span', '', `${fdMoney(latest.last_order.price, latest.last_order.currency)} `);
      line.appendChild(fdEl('span', 'fd-dim', fdKindLabel(kind).toLowerCase()));
      line.title = `${latest.name} \u00b7 ${latest.last_order.reference} \u00b7 ${fdDate(latest.last_order.date)}`;
      prices.appendChild(line);
    }
    add('Last price', prices.childNodes.length ? prices : '');
    return list;
  }

  renderVariants(group) {
    const wrap = fdEl('section', 'fd-open-reels-section');
    wrap.appendChild(fdEl('h3', 'fd-section-title', `Open reels${group.open_reels?.length ? ` (${group.open_reels.length})` : ''}`));

    if (group.unidentified_entries) {
      const warn = fdEl('div', 'fd-reel-warning');
      warn.appendChild(fdEl('span', '', `\u26a0 ${fdPlural(group.unidentified_entries, 'opened stock entry has', 'opened stock entries have')} no reel ID.`));
      warn.appendChild(fdButton('Manage opened stock', () => this.showReelInventory('unidentified'), {
        variant: 'fd-btn-sm',
      }));
      for (const part of group.parts.filter(p => p.unidentified_entries)) {
        warn.appendChild(fdButton(`Assign ID \u00b7 ${part.name}`, () => this.showVariant(group, part), {
          variant: 'fd-btn-sm', title: 'Open this variant to assign reel IDs',
        }));
      }
      wrap.appendChild(warn);
    }

    if (group.open_reels?.length) {
      const list = fdEl('div', 'fd-open-reels-list');
      for (const reel of group.open_reels) list.appendChild(this.reelRow(reel));
      wrap.appendChild(list);
    } else {
      wrap.appendChild(fdEl('div', 'fd-dim fd-open-reels-empty', 'No open reels'));
    }
    return wrap;
  }

  statusPills(group) {
    const pills = fdEl('div', 'fd-pills');
    if (group.reorder) {
      const why = [group.reorder_cover && 'low days of cover', group.reorder_minimum && 'below minimum stock'].filter(Boolean).join(' and ');
      pills.appendChild(fdBadge('Reorder', 'fd-badge-red', `Reorder: ${why}`));
    }
    if (group.on_order_changed) {
      pills.appendChild(fdBadge(this.data?.include_on_order ? 'Covered by order' : 'Order would cover', 'fd-badge-violet',
        'Counting open purchase orders changes the reorder decision.'));
    }
    const review = (group.exception_reels || 0) + (group.unsplit_entries || 0);
    if (review) pills.appendChild(fdBadge(`${review} to review`, 'fd-badge-orange'));
    if (group.low_alerts) pills.appendChild(fdBadge(`${group.low_alerts} almost empty`, 'fd-badge-yellow'));
    const missing = group.filament?.missing || [];
    if (missing.length) {
      const labels = missing.map(key => ({ brand: 'Brand', colour: 'Colour', hex: 'HEX' }[key] || key));
      pills.appendChild(fdButton('Missing parameters', () => this.editFilamentParameters(group.head.pk), {
        variant: 'fd-badge fd-badge-yellow fd-badge-btn',
        title: `Missing: ${labels.join(', ')} \u2014 click to set`,
      }));
    }
    if (!pills.childNodes.length && group.buckets.length) pills.appendChild(fdBadge('Stock OK', 'fd-badge-green'));
    return pills;
  }

  hints(group) {
    const hints = [];
    const cover = this.data?.cover_threshold;
    for (const part of group.below_minimum) {
      hints.push({ tone: 'fd-hint-red', text: `${part.name} is below its minimum stock (${fdNumber(part.stock)} of ${fdNumber(part.minimum)}). Reorder.` });
    }
    if (group.reorder_cover) {
      const forecast = group.buckets.find(bucket => bucket.forecast?.reorder)?.forecast;
      const days = forecast?.cover_days;
      hints.push({ tone: 'fd-hint-red', text: days != null
        ? `About ${fdNumber(days, 0)} days of filament left at the current rate (target ${cover}). Reorder.`
        : `Less than ${cover} days of cover. Reorder.` });
    }
    if (group.exception_reels) {
      hints.push({ tone: 'fd-hint-orange', text: `${fdPlural(group.exception_reels, 'reel needs', 'reels need')} review (stock changed outside the dashboard, or several packages on one ID). Select the reel ID to review it.` });
    }
    if (group.unsplit_entries) {
      hints.push({ tone: 'fd-hint-orange', text: `${fdPlural(group.unsplit_entries, 'opened stock entry holds', 'opened stock entries hold')} several packages. Press Assign ID above to split it.` });
    }
    if (group.low_alerts) {
      hints.push({ tone: 'fd-hint-yellow', text: `${fdPlural(group.low_alerts, 'reel is', 'reels are')} almost empty. Retire when finished.` });
    }
    const unlocated = group.buckets.reduce((sum, bucket) => sum + bucket.unlocated.entries, 0);
    if (unlocated) {
      hints.push({ tone: 'fd-hint-yellow', text: `${fdPlural(unlocated, 'stock entry has', 'stock entries have')} no location. Set one in InvenTree.` });
    }
    return hints.slice(0, 2);
  }

  renderBucket(bucket, labelled) {
    const wrap = fdEl('div', 'fd-bucket');
    const unit = bucket.unit;
    if (labelled || !bucket.comparable) {
      wrap.appendChild(fdEl('div', 'fd-bucket-label', bucket.comparable
        ? `Tracked in ${bucket.label}`
        : `Tracked in ${bucket.label} \u00b7 burn rate needs kg or each`));
    }
    wrap.appendChild(this.renderMetrics(bucket));

    const values = {
      consumed: Number(bucket.consumed.quantity),
      opened: Number(bucket.opened.quantity),
      sealed: Number(bucket.sealed.quantity),
      unlocated: Number(bucket.unlocated.quantity),
      exceptions: Number(bucket.exceptions.quantity),
      on_order: Number(bucket.on_order),
    };
    const total = Object.values(values).reduce((a, b) => a + b, 0);
    const bar = fdEl('div', 'fd-bar');
    bar.setAttribute('role', 'img');
    const described = FD_SEGMENTS.filter(segment => values[segment.key] > 0).map(segment => `${segment.label} ${fdQty(values[segment.key], unit)}`);
    bar.setAttribute('aria-label', `Filament lifecycle: ${described.join(', ') || 'nothing recorded'}`);
    for (const segment of FD_SEGMENTS) {
      const value = values[segment.key];
      if (!(value > 0)) continue;
      const part = fdEl('div', 'fd-seg');
      part.style.flexGrow = String(value / (total || 1));
      part.style.background = segment.striped
        ? `repeating-linear-gradient(135deg, ${segment.color} 0 6px, transparent 6px 11px)`
        : segment.color;
      if (segment.striped) part.style.boxShadow = `inset 0 0 0 1.5px ${segment.color}`;
      part.title = `${segment.label}: ${fdQty(value, unit)} \u2014 ${segment.help}`;
      bar.appendChild(part);
    }
    if (!total) bar.appendChild(fdEl('div', 'fd-seg-empty'));
    wrap.appendChild(bar);

    const legend = fdEl('div', 'fd-legend');
    const kinds = segment => {
      const parts = [];
      if (Number(segment.spool)) parts.push(`${fdNumber(segment.spool)} spool`);
      if (Number(segment.refill)) parts.push(`${fdNumber(segment.refill)} refill`);
      return parts.join(' \u00b7 ');
    };
    const details = {
      consumed: `${fdPlural(bucket.consumed.reels, 'reel')} used up`,
      opened: bucket.opened.unidentified
        ? `${bucket.opened.identified} with ID \u00b7 ${bucket.opened.unidentified} without${bucket.opened.unsplit ? ` \u00b7 ${bucket.opened.unsplit} unsplit` : ''}`
        : kinds(bucket.opened),
      sealed: kinds(bucket.sealed),
      unlocated: fdPlural(bucket.unlocated.entries, 'entry', 'entries'),
      exceptions: fdPlural(bucket.exceptions.reels, 'reel'),
      on_order: 'open purchase orders',
    };
    for (const segment of FD_SEGMENTS) {
      const value = values[segment.key];
      if (!(value > 0) && !(segment.key === 'exceptions' && bucket.exceptions.reels)) continue;
      const item = fdEl('span', 'fd-legend-item');
      item.title = segment.help;
      const swatch = fdEl('span', 'fd-swatch');
      swatch.style.background = segment.striped
        ? `repeating-linear-gradient(135deg, ${segment.color} 0 3px, transparent 3px 5px)`
        : segment.color;
      if (segment.striped) swatch.style.boxShadow = `inset 0 0 0 1px ${segment.color}`;
      item.appendChild(swatch);
      item.appendChild(fdEl('span', 'fd-legend-name', segment.label));
      if (value > 0) item.appendChild(fdEl('strong', '', fdQty(value, unit)));
      if (details[segment.key]) item.appendChild(fdEl('span', 'fd-dim', details[segment.key]));
      legend.appendChild(item);
    }
    const other = bucket.retired_other.damaged + bucket.retired_other.other;
    if (other) {
      legend.appendChild(fdEl('span', 'fd-legend-item fd-dim', `${fdPlural(other, 'reel')} retired as damaged/other (not usage)`));
    }
    if (legend.childNodes.length) wrap.appendChild(legend);
    return wrap;
  }

  renderMetrics(bucket) {
    const unit = bucket.unit;
    const forecast = bucket.forecast;
    const grid = fdEl('div', 'fd-metrics');
    const metric = (label, value, note, tone = '', title) => {
      const tile = fdEl('div', `fd-metric ${tone}`.trim());
      tile.appendChild(fdEl('div', 'fd-metric-label', label));
      tile.appendChild(fdEl('div', 'fd-metric-value', value));
      if (note) tile.appendChild(fdEl('div', 'fd-metric-note', note));
      if (title) tile.title = title;
      grid.appendChild(tile);
    };
    const onHand = Number(bucket.sealed.quantity) + Number(bucket.opened.quantity)
      + Number(bucket.unlocated.quantity) + Number(bucket.exceptions.quantity);
    const sealedOpen = [];
    if (Number(bucket.sealed.quantity)) sealedOpen.push(`${fdNumber(bucket.sealed.quantity)} sealed`);
    if (Number(bucket.opened.quantity)) sealedOpen.push(`${fdNumber(bucket.opened.quantity)} open`);
    metric('On hand', fdQty(onHand, unit), sealedOpen.join(' \u00b7 '));
    metric('Used', fdQty(bucket.consumed.quantity, unit), fdPlural(bucket.consumed.reels, 'reel'), '', 'Fully consumed reels retired in this period');

    if (!forecast) {
      metric('Burn rate', '\u2014', 'kg or each only', 'fd-metric-muted');
      metric('Cover', '\u2014', '', 'fd-metric-muted');
    } else {
      if (forecast.state === 'rate') {
        metric('Burn rate', `${fdQty(forecast.burn_per_month, unit, 2)}/mo`, `${fdQty(forecast.burn_per_day, unit, 3)}/day`,
          forecast.preliminary ? 'fd-metric-prelim' : '', forecast.preliminary ? 'Preliminary: fewer than 30 tracked days' : undefined);
      } else {
        metric('Burn rate', '\u2014', forecast.state === 'no_history' ? 'not tracked yet' : 'no use this period', 'fd-metric-muted');
      }
      const threshold = this.data?.cover_threshold || 30;
      const days = forecast.cover_days;
      let tone = 'fd-metric-muted';
      let note = forecast.state === 'rate' ? '' : 'needs a burn rate';
      if (days != null) {
        tone = forecast.reorder ? 'fd-metric-red' : (days < threshold * 2 ? 'fd-metric-yellow' : 'fd-metric-green');
        note = days >= 365 ? 'over a year' : `until \u2248 ${fdDate(new Date(Date.now() + days * 86400000))}`;
      }
      const alt = this.data?.include_on_order ? forecast.cover_days_without_order : forecast.cover_days_with_order;
      if (alt != null && alt !== days) note = `${fdNumber(Math.min(alt, 9999), 0)} days ${this.data?.include_on_order ? 'without' : 'with'} order`;
      metric('Cover', days == null ? '\u2014' : `${fdNumber(Math.min(days, 9999), 0)} days`, note, tone,
        this.data?.include_on_order ? 'Days left counting stock on hand plus open orders' : 'Days left counting stock on hand');
    }
    metric('On order', Number(bucket.on_order) ? fdQty(bucket.on_order, unit) : '\u2014', Number(bucket.on_order) ? 'open POs' : '',
      Number(bucket.on_order) ? 'fd-metric-violet' : 'fd-metric-muted');
    return grid;
  }

  async editFilamentParameters(head) {
    const modal = fdModal({ title: 'Filament parameters', subtitle: 'Loading\u2026', width: 500 });
    modal.setFooter(fdButton('Cancel', () => modal.close(), { variant: 'fd-btn-subtle' }));
    modal.body.appendChild(fdEl('div', 'fd-dim', 'Loading parameters and suggestions\u2026'));
    let data;
    try {
      data = await fdFetch(`${FD_API}groups/${head}/parameters/`);
    } catch (error) {
      modal.setTitle('Filament parameters', '');
      modal.body.replaceChildren(fdInlineError(`Could not load parameters: ${error.message}`));
      return;
    }
    if (!modal.dialog.isConnected) return;
    modal.setTitle('Filament parameters', data.name);

    const preview = fdEl('div', 'fd-param-preview');
    const previewThumbSlot = fdEl('div');
    const previewText = fdEl('div', 'fd-param-preview-text');
    const previewTitle = fdEl('strong', '', data.name);
    const previewDesc = fdEl('div', 'fd-dim fd-param-preview-desc', data.description || '');
    previewDesc.hidden = !data.description;
    previewText.append(previewTitle, previewDesc);
    preview.append(previewThumbSlot, previewText);

    const form = fdEl('form', 'fd-form');
    const brandListId = `fd-brands-${Math.random().toString(36).slice(2, 8)}`;
    const brandList = fdEl('datalist');
    brandList.id = brandListId;
    for (const item of data.known_brands || []) brandList.appendChild(new Option('', item));

    const colourListId = `fd-colours-${Math.random().toString(36).slice(2, 8)}`;
    const colourList = fdEl('datalist');
    colourList.id = colourListId;
    const colourHexMap = new Map();
    for (const entry of data.known_colours || []) {
      colourList.appendChild(new Option('', entry.name));
      if (entry.hex) colourHexMap.set(entry.name.toLowerCase(), entry.hex);
    }

    const brandInit = data.values.brand || data.suggestions.brand || '';
    const colourInit = data.values.colour || data.suggestions.colour || '';
    const hexInit = data.values.hex || data.suggestions.hex || '';
    const codeInit = data.values.code || data.suggestions.code || '';

    const brand = fdInput('text', { value: brandInit, maxLength: 100, placeholder: 'e.g. Bambu Lab' });
    brand.setAttribute('list', brandListId);
    const colour = fdInput('text', { value: colourInit, maxLength: 100, placeholder: 'e.g. Green' });
    colour.setAttribute('list', colourListId);
    const hexInput = fdInput('text', { value: hexInit, maxLength: 100, placeholder: '#01963A or #7F3696 + #006EC9' });
    hexInput.classList.add('fd-mono');
    const picker = document.createElement('input');
    picker.type = 'color';
    picker.className = 'fd-color-picker';
    picker.setAttribute('aria-label', 'Pick HEX colour');
    const stopsWrap = fdEl('div', 'fd-hex-stops');
    const syncPickerFromText = () => {
      const list = fdParseHexColours(hexInput.value);
      if (list.length) picker.value = list[0].toLowerCase();
    };
    const renderStopChips = () => {
      const stops = fdParseHexColours(hexInput.value);
      stopsWrap.hidden = stops.length < 2;
      stopsWrap.replaceChildren();
      if (stops.length < 2) return;
      stops.forEach((stop, index) => {
        const chip = fdEl('span', 'fd-hex-stop');
        const chipPicker = document.createElement('input');
        chipPicker.type = 'color';
        chipPicker.className = 'fd-hex-stop-picker';
        chipPicker.value = stop.toLowerCase();
        chipPicker.setAttribute('aria-label', `Edit colour stop ${index + 1}`);
        chipPicker.addEventListener('input', () => {
          const next = fdParseHexColours(hexInput.value);
          next[index] = chipPicker.value.toUpperCase();
          hexInput.value = next.join(' + ');
          hexTouched = true;
          syncPickerFromText();
          updatePreview();
        });
        const remove = fdButton('', () => {
          const next = fdParseHexColours(hexInput.value).filter((_, i) => i !== index);
          hexInput.value = next.join(' + ');
          hexTouched = true;
          syncPickerFromText();
          renderStopChips();
          updatePreview();
        }, { icon: 'close', variant: 'fd-btn-icon fd-hex-stop-del', aria: `Remove colour stop ${index + 1}` });
        chip.append(chipPicker, fdEl('span', 'fd-mono', stop), remove);
        stopsWrap.appendChild(chip);
      });
    };
    syncPickerFromText();
    const code = fdInput('text', { value: codeInit, maxLength: 100, placeholder: 'Optional' });

    let hexTouched = Boolean(data.values.hex);
    const updatePreview = () => {
      const b = brand.value.trim();
      const c = colour.value.trim();
      const label = b || c ? [b, data.type, c].filter(Boolean).join(' - ') : data.name;
      previewTitle.textContent = label;
      previewThumbSlot.replaceChildren(fdFilamentThumb(data.thumbnail, label, {
        size: 'fd-thumb-md',
        hex: hexInput.value.trim() || null,
        colour: c || null,
      }));
    };
    updatePreview();
    renderStopChips();

    picker.addEventListener('input', () => {
      hexTouched = true;
      const stops = fdParseHexColours(hexInput.value);
      if (stops.length > 1) {
        stops[0] = picker.value.toUpperCase();
        hexInput.value = stops.join(' + ');
      } else {
        hexInput.value = picker.value.toUpperCase();
      }
      renderStopChips();
      updatePreview();
    });
    hexInput.addEventListener('input', () => {
      hexTouched = true;
      syncPickerFromText();
      renderStopChips();
      updatePreview();
    });
    brand.addEventListener('input', updatePreview);
    colour.addEventListener('input', () => {
      if (!hexTouched || !hexInput.value.trim()) {
        const match = colourHexMap.get(colour.value.trim().toLowerCase());
        if (match) {
          hexInput.value = match;
          syncPickerFromText();
          renderStopChips();
        }
      }
      updatePreview();
    });

    const addStop = fdButton('+ Colour', () => {
      hexTouched = true;
      const stops = fdParseHexColours(hexInput.value);
      const nextColor = stops.length ? '#228BE6' : picker.value.toUpperCase();
      if (stops.length >= 8) return;
      if (!stops.length) stops.push(nextColor);
      else stops.push(stops.includes(nextColor) ? '#006EC9' : nextColor);
      hexInput.value = stops.join(' + ');
      syncPickerFromText();
      renderStopChips();
      updatePreview();
    }, { variant: 'fd-btn-sm', title: 'Add another colour stop for gradient or dual-colour filaments' });

    const hexRow = fdEl('div', 'fd-hex-row');
    hexRow.append(picker, hexInput, addStop);
    const hexFieldWrap = fdEl('div', 'fd-hex-wrap');
    hexFieldWrap.append(hexRow, stopsWrap);

    const suggestHelp = key => (!data.values[key] && data.suggestions[key] ? 'Suggested from part metadata' : '');
    const error = fdErrorBox();
    form.append(
      preview,
      fdField('Brand', brand, suggestHelp('brand')),
      fdField('Colour', colour, suggestHelp('colour')),
      fdField('HEX code', hexFieldWrap, suggestHelp('hex')),
      fdField('Filament code', code, suggestHelp('code')),
      brandList,
      colourList,
    );
    if (data.variants > 1) {
      form.appendChild(fdEl('div', 'fd-dim fd-field-help', `Saved on template ${data.name}; applies to all ${data.variants} variants.`));
    }
    form.appendChild(error);
    modal.body.replaceChildren(form);

    const submit = fdSubmit('Save parameters', modal, error, async () => {
      await fdSend(`${FD_API}groups/${head}/parameters/`, 'POST', {
        brand: brand.value.trim(),
        colour: colour.value.trim(),
        hex: hexInput.value.trim(),
        code: code.value.trim(),
      });
      fdToast('Filament parameters saved');
      modal.close();
      await this.afterChange();
    });
    form.addEventListener('submit', event => { event.preventDefault(); submit.click(); });
    modal.setFooter(fdButton('Cancel', () => modal.close(), { variant: 'fd-btn-subtle' }), submit);
    requestAnimationFrame(() => (brand.value ? (colour.value ? hexInput : colour) : brand).focus());
  }

  // ── Variant management ─────────────────────────────────────────────────────

  showVariant(group, part) {
    const modal = fdModal({
      title: part.name, subtitle: `${fdKindLabel(part.kind)} \u00b7 Manage filament loads`, width: 880,
      onClose: () => {
        if (this.variantModal !== modal) return;
        this.variantModal = null;
        if (!this.disposed) this.listEl.querySelector(`[data-variant="${part.pk}"]`)?.focus();
      },
    });
    this.variantModal = modal;
    modal.setFooter(fdButton('Close', () => modal.close(), { variant: 'fd-btn-subtle' }));
    const toolbar = fdEl('div', 'fd-variant-tools');
    toolbar.appendChild(fdLink('View InvenTree part', fdPartUrl(part.pk)));
    const search = fdEl('form', 'fd-lookup');
    const code = fdInput('search', { required: true, maxLength: 4, placeholder: 'Reel ID' });
    code.setAttribute('aria-label', 'Reel ID in this variant');
    code.pattern = FD_CODE_PATTERN;
    code.title = FD_CODE_HELP;
    const find = fdButton('Find', null, { variant: 'fd-btn-sm' });
    find.type = 'submit';
    search.append(code, find);
    search.addEventListener('submit', event => {
      event.preventDefault();
      this.showReel(code.value, part.pk);
    });
    toolbar.appendChild(search);
    const showRetired = fdInput('checkbox');
    showRetired.className = 'fd-check';
    const label = fdEl('label', 'fd-variant-retired-toggle');
    label.append(showRetired, document.createTextNode('Show retired'));
    toolbar.appendChild(label);
    if (part.auto_remaining_excluded !== undefined) {
      const auto = fdInput('checkbox');
      auto.className = 'fd-check';
      auto.checked = !part.auto_remaining_excluded;
      const autoLabel = fdEl('label', 'fd-variant-retired-toggle');
      autoLabel.title = 'Save remaining estimates reported by Bambu printers for reels of this filament';
      autoLabel.append(auto, document.createTextNode('Printer estimates'));
      auto.addEventListener('change', async () => {
        auto.disabled = true;
        try {
          await fdSend(`${FD_API}parts/${part.pk}/auto-remaining/`, 'POST', { enabled: auto.checked });
          part.auto_remaining_excluded = !auto.checked;
          fdToast(auto.checked ? `Printer estimates on for ${part.name}` : `Printer estimates off for ${part.name}`);
          this.details.delete(group.key);
        } catch (error) {
          auto.checked = !auto.checked;
          fdToast(error.message, true);
        } finally {
          auto.disabled = false;
        }
      });
      toolbar.appendChild(autoLabel);
    }
    const stock = fdEl('div', 'fd-detail');
    const retired = fdEl('div');
    retired.hidden = true;
    modal.body.append(toolbar, stock, retired);

    let liveRequest = 0;
    let retiredRequest = 0;
    const renderRetired = async (offset = 0) => {
      const request = ++retiredRequest;
      retired.hidden = !showRetired.checked;
      if (retired.hidden || !modal.dialog.open) return;
      const status = fdEl('div', 'fd-dim fd-detail-loading', 'Loading retired loads\u2026');
      status.setAttribute('role', 'status');
      if (!offset) retired.replaceChildren(fdEl('h3', 'fd-section-title', 'Retired loads'), status);
      else retired.appendChild(status);
      try {
        const page = await fdFetch(`${FD_API}variants/${part.pk}/retirements/?offset=${offset}`);
        if (request !== retiredRequest || !modal.dialog.open) return;
        status.remove();
        if (page.results.length) retired.appendChild(this.retirementTable(page.results));
        else if (!offset) retired.appendChild(fdEl('div', 'fd-dim', 'No retired loads for this variant.'));
        if (page.next_offset != null) {
          const more = fdButton('Load more retired', () => {
            more.remove();
            renderRetired(page.next_offset);
          }, { variant: 'fd-btn-sm fd-btn-subtle' });
          retired.appendChild(more);
          if (offset) more.focus();
        }
      } catch (error) {
        if (request !== retiredRequest || !modal.dialog.open) return;
        status.replaceWith(fdInlineError(`Could not load retired loads: ${error.message}`));
        retired.appendChild(fdButton('Retry', event => {
          event.currentTarget.previousElementSibling?.remove();
          event.currentTarget.remove();
          renderRetired(offset);
        }, { variant: 'fd-btn-sm fd-btn-subtle' }));
      }
    };
    showRetired.addEventListener('change', () => renderRetired());
    modal.refresh = () => {
      if (!modal.dialog.open) return;
      const request = ++liveRequest;
      return Promise.all([
        this.renderVariantStock(group.key, part.pk, stock, () => modal.dialog.open && request === liveRequest),
        renderRetired(),
      ]);
    };
    modal.refresh();
  }

  async renderVariantStock(head, part, container, isCurrent) {
    container.replaceChildren(fdEl('div', 'fd-dim fd-detail-loading', 'Loading reels and stock\u2026'));
    let detail;
    try {
      detail = await this.loadDetail(head);
    } catch (error) {
      if (isCurrent()) container.replaceChildren(fdInlineError(`Could not load reels: ${error.message}`));
      return;
    }
    if (!isCurrent()) return;
    container.replaceChildren();
    const by = state => detail.stock.filter(stock => stock.part === part && stock.state === state);
    const inUse = by('opened').filter(stock => stock.reel && !stock.reel.exceptions.length);
    const unidentified = by('opened').filter(stock => !stock.reel);
    const sealed = by('sealed');
    const review = [...by('exception'), ...by('opened').filter(stock => stock.reel?.exceptions.length)];
    const unavailable = detail.unavailable_reels.filter(reel => (reel.stock?.part ?? reel.part.pk) === part);
    const unlocated = by('unlocated');

    const section = (title, count, help) => {
      const box = fdEl('section', 'fd-section');
      const head = fdEl('div', 'fd-section-head');
      head.appendChild(fdEl('h3', 'fd-section-title', title));
      if (count != null) head.appendChild(fdEl('span', 'fd-section-count', String(count)));
      if (help) head.appendChild(fdEl('span', 'fd-section-help', help));
      box.appendChild(head);
      container.appendChild(box);
      return box;
    };

    const activeBox = section('In use', inUse.length, 'Opened loads with an ID');
    for (const stock of inUse) activeBox.appendChild(this.reelRow(stock.reel));
    if (!inUse.length) activeBox.appendChild(fdEl('div', 'fd-dim fd-section-empty', 'No loads in use.'));
    const sealedBox = section('Sealed', sealed.length, 'Stock entries');
    for (const stock of sealed) sealedBox.appendChild(stock.reel ? this.reelRow(stock.reel) : this.stockRow(stock, detail));
    if (!sealed.length) sealedBox.appendChild(fdEl('div', 'fd-dim fd-section-empty', 'No sealed stock.'));
    if (review.length || unavailable.length) {
      const box = section('Needs review', review.length + unavailable.length, 'Stock changed outside the dashboard');
      for (const stock of review) box.appendChild(stock.reel ? this.reelRow(stock.reel) : this.stockRow(stock, detail));
      for (const reel of unavailable) box.appendChild(this.reelRow(reel));
    }
    if (unidentified.length) {
      const box = section('Opened without an ID', unidentified.length, 'Give each opened package a reel ID so it can be traced');
      for (const stock of unidentified) box.appendChild(this.stockRow(stock, detail));
    }
    if (unlocated.length) {
      const box = section('No location', unlocated.length, 'Set a location in InvenTree before opening');
      for (const stock of unlocated) box.appendChild(this.stockRow(stock, detail));
    }
  }

  // ── Reels page ─────────────────────────────────────────────────────────────

  showReelInventory(status = 'all', code = null) {
    this.reels.status = status;
    this.clearShelvingSelection();
    if (status === 'shelving') {
      this.reels.search = this.reelSearch.value = code || '';
      this.reels.type = this.reelTypeSelect.value = '';
      if (code) {
        this.reels.picked.add(`r:${code}`);
        this.reels.focusCode = code;
      }
    }
    this.reels.stale = true;
    this.renderReelChips(null);
    this.showTab('reels');
    this.reelsPage.scrollIntoView({ block: 'start', behavior: 'smooth' });
  }

  clearShelvingSelection() {
    this.reels.picked.clear();
    this.reels.focusCode = null;
  }

  buildReelsPage() {
    const page = this.reelsPage;
    const bar = fdEl('div', 'fd-toolbar');
    const search = this.reelSearch = fdInput('search', { placeholder: 'Reel ID, filament, code, stock # or location\u2026' });
    search.classList.add('fd-search');
    search.setAttribute('aria-label', 'Search reels and stock');
    search.addEventListener('input', fdDebounce(() => {
      const value = search.value.trim();
      if (value === this.reels.search) return;
      this.reels.search = value;
      this.clearShelvingSelection();
      this.loadReels();
    }, FD_DEBOUNCE_MS));
    this.reelTypeSelect = fdSelect([['', 'All filament types']], '');
    this.reelTypeSelect.setAttribute('aria-label', 'Filament type');
    this.reelTypeSelect.addEventListener('change', () => {
      this.reels.type = this.reelTypeSelect.value;
      this.clearShelvingSelection();
      this.loadReels();
    });
    const expand = open => {
      for (const details of this.reelsList.querySelectorAll('details.fd-reel-type')) details.open = open;
    };
    bar.append(
      search, this.reelTypeSelect, fdEl('div', 'fd-spacer'),
      fdButton('Expand all', () => expand(true), { variant: 'fd-btn-sm' }),
      fdButton('Collapse all', () => expand(false), { variant: 'fd-btn-sm' }),
      fdButton('', () => this.showPrinters(), { icon: 'printer', variant: 'fd-btn-icon', aria: 'Printers', title: 'Printers, AMS slots and RFID tags' }),
      fdButton('', () => this.refresh(), { icon: 'refresh', variant: 'fd-btn-icon', aria: 'Refresh', title: 'Refresh' }),
    );
    this.reelChips = fdEl('div', 'fd-chips fd-reel-filters');
    this.reelChips.setAttribute('role', 'group');
    this.reelChips.setAttribute('aria-label', 'Show');
    this.reelsError = fdEl('div', 'fd-alert fd-alert-red');
    this.reelsError.setAttribute('role', 'alert');
    this.reelsError.hidden = true;
    this.reelsList = fdEl('div', 'fd-reels');
    this.reelsList.setAttribute('aria-busy', 'false');
    this.reelsList.appendChild(fdEl('div', 'fd-empty', 'Loading reels\u2026'));
    this.shelvingTools = fdEl('div');
    this.shelvingTools.hidden = true;
    this.shelvingDock = fdEl('div', 'fd-shelving-dock');
    this.shelvingDock.setAttribute('role', 'region');
    this.shelvingDock.setAttribute('aria-label', 'Bulk shelving actions');
    this.shelvingDock.hidden = true;
    const body = this.reelsBody = fdEl('div', 'fd-reels-body');
    body.append(this.reelChips, this.reelsError, this.shelvingTools, this.reelsList, this.shelvingDock);
    page.append(bar, body);
    this.renderReelChips(null);
  }

  renderReelChips(counts) {
    this.reelChips.replaceChildren();
    for (const [key, label] of FD_REEL_FILTERS) {
      const on = this.reels.status === key;
      const chip = fdButton(label, () => {
        if (on) return;
        this.clearShelvingSelection();
        this.reels.status = key;
        this.renderReelChips(counts);
        this.loadReels();
      }, { variant: `fd-chip${on ? ' fd-chip-selected' : ''}` });
      chip.setAttribute('aria-pressed', String(on));
      if (counts) chip.appendChild(fdEl('span', 'fd-chip-count', String(counts[key] ?? 0)));
      this.reelChips.appendChild(chip);
    }
  }

  async loadReels() {
    const request = ++this.reels.request;
    this.reels.stale = false;
    this.reelsList.setAttribute('aria-busy', 'true');
    this.reelsList.classList.add('fd-loading');
    this.reelsList.inert = this.shelvingTools.inert = this.shelvingDock.inert = true;
    try {
      const { status, search, type } = this.reels;
      const params = new URLSearchParams({ status, search });
      if (type) params.set('type', type);
      const data = await fdFetch(`${FD_API}reel-inventory/?${params}`);
      if (this.disposed || request !== this.reels.request) return;
      this.reelsError.hidden = true;
      this.renderReels(data);
    } catch (error) {
      if (this.disposed || request !== this.reels.request) return;
      this.reels.stale = true;
      this.reelsError.hidden = false;
      this.reelsError.textContent = `Could not load reels: ${error.message}`;
      this.shelvingTools.hidden = true;
      this.shelvingDock.hidden = true;
      this.reelsBody.classList.remove('fd-has-dock');
      this.reelsList.replaceChildren();
    } finally {
      if (request === this.reels.request) {
        this.reelsList.setAttribute('aria-busy', 'false');
        this.reelsList.classList.remove('fd-loading');
        this.reelsList.inert = this.shelvingTools.inert = this.shelvingDock.inert = false;
      }
    }
  }

  renderReels(data) {
    this.renderReelChips(data.counts);
    const select = this.reelTypeSelect;
    const types = [['', 'All filament types'], ...data.types.map(type => [String(type.pk), `${type.name} (${type.entries})`])];
    if (this.reels.type && !types.some(([pk]) => pk === this.reels.type)) this.reels.type = '';
    select.replaceChildren(...types.map(([value, label]) => {
      const option = fdEl('option', '', label);
      option.value = value;
      return option;
    }));
    select.value = this.reels.type;

    const list = this.reelsList;
    list.replaceChildren();
    this.shelvingTools.replaceChildren();
    this.shelvingDock.replaceChildren();
    this.shelvingDock.hidden = true;
    this.reels.shelvingData = null;
    this.reelsBody.classList.remove('fd-has-dock');
    this.shelvingTools.hidden = !data.shelving || !data.groups.length;
    if (!data.groups.length) {
      const filtered = this.reels.status !== 'all' || this.reels.search || this.reels.type;
      const message = this.reels.status === 'shelving' && !this.reels.search && !this.reels.type
        ? 'Nothing waits to be shelved.' : filtered ? 'No stock matches these filters.' : 'No filament stock yet.';
      list.appendChild(fdEl('div', 'fd-empty', message));
      this.clearShelvingSelection();
      return;
    }
    let shelvingCtx;
    if (data.shelving) {
      const visible = new Set();
      for (const group of data.groups) {
        for (const section of group.sections) {
          for (const { stock } of section.rows) {
            visible.add(stock.reel ? `r:${stock.reel.code}` : `s:${stock.pk}`);
            if (this.reels.focusCode && stock.reel?.code === this.reels.focusCode) this.reels.collapsed.delete(group.type.pk);
          }
        }
      }
      for (const key of this.reels.picked) if (!visible.has(key)) this.reels.picked.delete(key);
      this.reels.shelvingData = { shelves: [...data.shelving.shelves], parents: [...data.shelving.parents] };
      shelvingCtx = this.renderShelvingTools(this.reels.shelvingData);
    }
    for (const group of data.groups) list.appendChild(this.reelTypeGroup(group, shelvingCtx));
    shelvingCtx?.sync();
    if (this.reels.focusCode) {
      const code = this.reels.focusCode;
      this.reels.focusCode = null;
      requestAnimationFrame(() => list.querySelector(`[data-shelving-reel="${code}"]`)?.focus());
    }
  }

  reelTypeGroup(group, shelvingCtx) {
    const details = fdEl('details', 'fd-reel-type');
    const key = group.type.pk;
    details.open = !this.reels.collapsed.has(key);
    details.addEventListener('toggle', () => {
      if (details.open) this.reels.collapsed.delete(key); else this.reels.collapsed.add(key);
    });
    const summary = fdEl('summary', 'fd-reel-type-head');
    if (shelvingCtx) {
      const groupCheck = fdInput('checkbox');
      groupCheck.className = 'fd-check fd-group-check';
      groupCheck.setAttribute('aria-label', `Select all ${group.type.name} for shelving`);
      groupCheck.addEventListener('click', event => event.stopPropagation());
      groupCheck.addEventListener('change', () => {
        shelvingCtx.toggleGroup(key, groupCheck.checked);
      });
      summary.appendChild(groupCheck);
      shelvingCtx.groupChecks.set(key, groupCheck);
    }
    summary.appendChild(fdEl('span', 'fd-reel-type-name', group.type.name));
    summary.appendChild(fdEl('span', 'fd-dim', fdPlural(group.entries, 'entry', 'entries')));
    const badges = fdEl('span', 'fd-reel-type-badges');
    const tones = {
      review: 'fd-badge-orange', unidentified: 'fd-badge-yellow', opened: 'fd-badge-blue',
      sealed_labelled: 'fd-badge-green', sealed: 'fd-badge-green', retired: 'fd-badge-red', voided: 'fd-badge-variant',
    };
    for (const section of group.sections) {
      badges.appendChild(fdBadge(`${section.rows.length} ${FD_REEL_SECTIONS[section.status][0].toLowerCase().replace(/\bid\b/, 'ID')}`, tones[section.status]));
    }
    summary.appendChild(badges);
    details.appendChild(summary);
    const body = fdEl('div', 'fd-reel-type-body');
    for (const section of group.sections) body.appendChild(this.reelSection(section, key, shelvingCtx));
    details.appendChild(body);
    return details;
  }

  reelSection({ status, rows }, groupKey, shelvingCtx) {
    const [title, help] = FD_REEL_SECTIONS[status];
    const box = fdEl('section', 'fd-section');
    const head = fdEl('div', 'fd-section-head');
    head.appendChild(fdEl('h3', 'fd-section-title', title));
    head.appendChild(fdEl('span', 'fd-section-count', String(rows.length)));
    const totals = new Map();
    for (const { stock } of rows) {
      if (stock) totals.set(stock.unit_bucket, (totals.get(stock.unit_bucket) || 0) + Number(stock.quantity));
    }
    if (totals.size) head.appendChild(fdEl('span', 'fd-dim fd-reel-total', [...totals].map(([unit, total]) => fdQty(total, unit)).join(' \u00b7 ')));
    head.appendChild(fdEl('span', 'fd-section-help', help));
    box.appendChild(head);
    for (const { head: group, part, thumbnail, hex, title, missing_params: missingParams, state, stock, unavailable_reel: missing, needs_shelving: needsShelving } of rows) {
      const reel = stock?.reel || missing;
      const shelving = Boolean(shelvingCtx && needsShelving);
      const row = reel
        ? this.reelRow(reel, {
          inventoryState: state,
          thumbnail,
          hex: reel.hex || hex,
          title,
          head: group,
          missingParams,
          shelving,
          onShelve: shelving ? () => shelvingCtx.openItemShelve({ reel, title }) : null,
        })
        : this.stockRow(stock, { head: group, parts: [{ pk: part, thumbnail, hex }] }, {
          inventory: true,
          title,
          head: group,
          missingParams,
          shelving,
          onShelve: shelving ? () => shelvingCtx.openItemShelve({ stock, title }) : null,
        });
      if (shelving) {
        const key = reel ? `r:${reel.code}` : `s:${stock.pk}`;
        const pick = fdInput('checkbox');
        pick.className = 'fd-check';
        pick.checked = this.reels.picked.has(key);
        pick.setAttribute('aria-label', reel ? `Select reel ${reel.code} for shelving` : `Select stock ${stock.pk} for shelving`);
        if (reel) pick.dataset.shelvingReel = reel.code;
        pick.addEventListener('change', () => {
          if (pick.checked) this.reels.picked.add(key); else this.reels.picked.delete(key);
          shelvingCtx.sync();
        });
        row.classList.add('fd-item-selectable');
        row.addEventListener('click', event => {
          if (event.target.closest('a, button, input, select, textarea, label, .fd-menu, .fd-menu-wrap')) return;
          if (window.getSelection?.().toString()) return;
          if (this.reels.picked.has(key)) this.reels.picked.delete(key); else this.reels.picked.add(key);
          shelvingCtx.sync();
        });
        row.prepend(pick);
        shelvingCtx.entries.push({ key, checkbox: pick, row, groupKey, reel });
      }
      box.appendChild(row);
    }
    return box;
  }

  stockRow(stock, detail, { inventory = false, needsReview = false, shelving = false, onShelve = null, title = '', head = null, missingParams = [] } = {}) {
    const row = fdEl('div', 'fd-item');
    const part = detail.parts.find(p => p.pk === stock.part);
    row.appendChild(fdFilamentThumb(part?.thumbnail ?? detail.thumbnail, stock.part_name, {
      size: 'fd-thumb-md',
      hex: part?.hex ?? detail.hex ?? stock.hex,
      sealed: stock.state === 'sealed',
    }));
    const info = fdEl('div', 'fd-item-info');
    const displayName = title || stock.part_name;
    const titleLink = fdLink(displayName, fdPartUrl(stock.part), 'fd-item-title');
    if (title && title !== stock.part_name) titleLink.title = stock.part_name;
    info.appendChild(titleLink);
    const meta = fdEl('div', 'fd-item-meta');
    meta.appendChild(fdBadge(fdKindLabel(stock.kind), stock.kind === 'spool' ? 'fd-badge-blue' : 'fd-badge-variant'));
    meta.appendChild(fdEl('span', '', stock.location || 'No location'));
    meta.appendChild(fdLink(`Stock #${stock.pk}`, fdStockUrl(stock.pk), 'fd-link fd-dim'));
    if (inventory) {
      const label = { opened: 'Opened', sealed: 'Sealed', unlocated: 'No location' }[stock.state];
      meta.appendChild(fdBadge(`${label} \u00b7 No ID`, stock.state === 'sealed' ? 'fd-badge-green' : 'fd-badge-yellow'));
      if (needsReview) meta.appendChild(fdBadge('Needs review', 'fd-badge-orange'));
    }
    if (stock.state === 'opened' && !stock.reel && fdUnsplit(stock)) {
      const label = fdCounted(stock.unit_bucket) ? `${fdNumber(stock.quantity, 0)} packages` : `${fdQty(stock.quantity, 'kg')} in one entry`;
      meta.appendChild(fdBadge(label, 'fd-badge-orange', 'Needs review: Assign ID splits it so each package gets its own ID and stock entry'));
    }
    if (head && missingParams?.length) {
      const labels = missingParams.map(key => ({ brand: 'Brand', colour: 'Colour', hex: 'HEX' }[key] || key));
      meta.appendChild(fdButton('Missing params', () => this.editFilamentParameters(head), {
        variant: 'fd-badge fd-badge-yellow fd-badge-btn',
        title: `Missing: ${labels.join(', ')} \u2014 click to set`,
      }));
    }
    info.appendChild(meta);
    if (shelving) info.appendChild(fdEl('div', 'fd-shelve-note', 'Needs shelving'));
    row.appendChild(info);
    row.appendChild(fdEl('div', 'fd-item-qty', fdQty(stock.quantity, stock.unit_bucket)));
    const actions = fdEl('div', 'fd-item-actions');
    if (shelving && onShelve) {
      actions.appendChild(fdButton('Shelve\u2026', onShelve, {
        variant: 'fd-btn-primary fd-btn-sm', title: 'Choose a shelf for this stock',
      }));
    }
    if (stock.state === 'sealed') {
      const noun = fdKindLabel(stock.kind).toLowerCase();
      actions.appendChild(fdButton('Assign ID', () => this.registerReel(stock, detail, { sealed: true }), {
        variant: 'fd-btn-sm', disabled: stock.serialized,
        title: stock.serialized ? 'Serialized stock cannot get a reel ID here' : 'Label sealed packages with reel IDs; they stay where they are',
      }));
      actions.appendChild(fdButton(`Open ${noun}`, () => this.openReel(detail.head, stock.pk, stock.part), {
        variant: 'fd-btn-primary fd-btn-sm', disabled: stock.serialized,
        title: stock.serialized ? 'Serialized stock cannot be opened here' : 'Open one package from this stock',
      }));
    } else if (stock.state === 'opened') {
      actions.appendChild(fdButton('Assign ID', () => this.registerReel(stock, detail), {
        variant: shelving ? 'fd-btn-sm' : 'fd-btn-primary fd-btn-sm', disabled: stock.serialized,
        title: stock.serialized ? 'Serialized stock cannot get a reel ID here' : 'Give this opened package a reel ID',
      }));
    }
    row.appendChild(actions);
    return row;
  }

  reelRow(reel, { inventoryState, needsReview = false, shelving = false, onShelve = null, thumbnail, hex, title = '', head = null, missingParams = [] } = {}) {
    const row = fdEl('div', `fd-item fd-item-reel${reel.exceptions.length ? ' fd-item-warn' : ''}`);
    const showThumb = thumbnail !== undefined;
    row.appendChild(showThumb
      ? fdFilamentThumb(thumbnail, reel.part.name, {
        size: 'fd-thumb-md',
        hex: reel.hex || hex,
        sealed: Boolean(reel.sealed && reel.status !== 'retired' && reel.status !== 'voided'),
        reel,
        onReelClick: () => this.showReel(reel.code),
      })
      : fdReelPill(reel, { onClick: () => this.showReel(reel.code) }));
    const info = fdEl('div', 'fd-item-info');
    const partPk = reel.part.pk;
    const displayName = title || reel.part.name;
    const titleEl = fdButton(
      reel.part.exists ? displayName : `${displayName} (deleted)`,
      () => this.showReel(reel.code),
      { variant: 'fd-item-title fd-btn-link fd-reel-row-title' },
    );
    if (title && title !== reel.part.name) titleEl.title = reel.part.name;
    info.appendChild(titleEl);
    row.style.cursor = 'pointer';
    row.addEventListener('click', event => {
      if (event.target.closest('button, a, input, label, select, .fd-menu, .fd-menu-wrap')) return;
      this.showReel(reel.code);
    });
    const meta = fdEl('div', 'fd-item-meta');
    meta.appendChild(fdBadge(fdKindLabel(reel.kind), reel.kind === 'spool' ? 'fd-badge-blue' : 'fd-badge-variant'));
    meta.appendChild(fdEl('span', '', reel.stock?.location || reel.location || 'No location'));
    if (reel.sealed) meta.appendChild(fdBadge('Sealed', 'fd-badge-green', 'Labelled while sealed; not opened yet'));
    else meta.appendChild(fdEl('span', 'fd-dim', `opened ${fdDate(reel.opened_at || reel.registered_at)}`));
    const placement = reel.printer?.placement;
    if (inventoryState) {
      const label = { opened: 'Opened location', sealed: 'Sealed location', unlocated: 'No location', unavailable: 'No current stock' }[inventoryState];
      meta.appendChild(fdBadge(label, 'fd-badge-variant'));
      if (reel.stock?.in_stock) meta.appendChild(fdLink(`Stock #${reel.stock.pk}`, fdStockUrl(reel.stock.pk), 'fd-link fd-dim'));
      if (needsReview) meta.appendChild(fdBadge('Needs review', 'fd-badge-orange'));
    }
    meta.appendChild(placement
      ? this.slotLink(placement, { className: 'fd-rfid' })
      : (!reel.rfid_uuid && reel.no_rfid_tag)
        ? fdBadge('No RFID tag', 'fd-badge-variant', `Marked no RFID tag${reel.no_rfid_tag_at ? ` ${fdDate(reel.no_rfid_tag_at)}` : ''}`)
        : fdEl('span', 'fd-rfid', reel.rfid_uuid ? `RFID ${fdTagShort(reel.rfid_uuid)}` : 'RFID not linked'));
    if (head && missingParams?.length) {
      const labels = missingParams.map(key => ({ brand: 'Brand', colour: 'Colour', hex: 'HEX' }[key] || key));
      meta.appendChild(fdButton('Missing params', () => this.editFilamentParameters(head), {
        variant: 'fd-badge fd-badge-yellow fd-badge-btn',
        title: `Missing: ${labels.join(', ')} \u2014 click to set`,
      }));
    }
    info.appendChild(meta);
    if (shelving) {
      const home = reel.shelving.home;
      info.appendChild(fdEl('div', 'fd-shelve-note', `${fdShelvingText(reel.shelving)} \u00b7 ${home ? `Home: ${home.name}` : 'No home shelf yet'}`));
    }
    if (reel.exceptions.length) {
      info.appendChild(fdEl('div', 'fd-item-warning', reel.exceptions.map(problem => problem.label).join(' \u00b7 ')));
    }
    row.appendChild(info);

    const remaining = fdEl('div', 'fd-item-remaining');
    remaining.appendChild(fdReelRemaining(reel, {
      compact: true, nominal: fdQty(reel.stock?.quantity ?? reel.registered_quantity, reel.unit_bucket),
    }));
    row.appendChild(remaining);

    const actions = fdEl('div', 'fd-item-actions');
    if (reel.part.exists) {
      actions.appendChild(fdLink('Part \u2197', fdPartUrl(partPk), 'fd-btn fd-btn-sm fd-btn-subtle'));
    }
    if (shelving) {
      if (reel.shelving.home) {
        const home = reel.shelving.home;
        actions.appendChild(fdAction('Shelve to home', () => this.shelve([reel.code], [], home.pk), {
          variant: 'fd-btn-sm fd-btn-primary', title: home.name,
        }));
      }
      if (onShelve) {
        actions.appendChild(fdButton('Shelve\u2026', onShelve, {
          variant: reel.shelving.home ? 'fd-btn-sm' : 'fd-btn-sm fd-btn-primary',
          title: reel.shelving.home ? 'Choose a different shelf' : 'Choose a shelf for this reel',
        }));
      }
    }
    if (reel.status === 'active' && reel.sealed && !reel.exceptions.length) {
      actions.appendChild(fdButton(`Open ${fdKindLabel(reel.kind).toLowerCase()}`, () => this.openSealed(reel), {
        variant: 'fd-btn-primary fd-btn-sm', title: 'Move this sealed package to opened filament',
      }));
    } else if (reel.status === 'active' && !reel.exceptions.length) {
      actions.appendChild(fdButton('Remaining', () => this.updateRemaining(reel), { variant: 'fd-btn-sm', title: 'Record how much is left' }));
      actions.appendChild(fdButton('Retire', () => this.retireReel(reel), { variant: 'fd-btn-sm fd-btn-danger-subtle', disabled: !reel.stock, title: 'The reel is finished or no longer usable' }));
    } else if (fdCanSplit(reel)) {
      if (fdCanAcceptQuantity(reel)) {
        actions.appendChild(fdButton('Accept qty', () => this.acceptQuantity(reel), {
          variant: 'fd-btn-sm fd-btn-warn',
          title: `Accept the current stock quantity (${fdQty(reel.stock?.quantity, reel.unit_bucket)})`,
        }));
      }
      actions.appendChild(fdButton('Split', () => this.splitReel(reel), { variant: fdCanAcceptQuantity(reel) ? 'fd-btn-sm' : 'fd-btn-sm fd-btn-warn', title: 'Keep one package on this reel; split the rest off without an ID' }));
      if (fdCanConfirmSingle(reel)) {
        actions.appendChild(fdButton('One reel', () => this.confirmSingle(reel), { variant: 'fd-btn-sm', title: 'This stock really is one large reel' }));
      }
    } else if (fdCanAcceptQuantity(reel)) {
      actions.appendChild(fdButton('Accept qty', () => this.acceptQuantity(reel), {
        variant: 'fd-btn-sm fd-btn-warn',
        title: `Accept the current stock quantity (${fdQty(reel.stock?.quantity, reel.unit_bucket)})`,
      }));
      if (fdCanRetire(reel)) {
        actions.appendChild(fdButton('Retire', () => this.retireReel(reel), { variant: 'fd-btn-sm fd-btn-danger-subtle', title: 'Close this reel ID' }));
      } else {
        actions.appendChild(fdButton('Review', () => this.showReel(reel.code), { variant: 'fd-btn-sm fd-btn-warn' }));
      }
    } else if (fdCanRetire(reel)) {
      actions.appendChild(fdButton('Review', () => this.showReel(reel.code), { variant: 'fd-btn-sm fd-btn-warn' }));
      actions.appendChild(fdButton('Retire', () => this.retireReel(reel), { variant: 'fd-btn-sm fd-btn-danger-subtle', title: 'Close this reel ID' }));
    } else if (reel.status === 'active') {
      actions.appendChild(fdButton('Review', () => this.showReel(reel.code), { variant: 'fd-btn-sm fd-btn-warn' }));
    }
    actions.appendChild(this.reelMenu(reel));
    row.appendChild(actions);
    return row;
  }

  reelMenu(reel) {
    const menu = fdEl('div', 'fd-menu fd-menu-right');
    const item = (label, action, danger = false) => {
      const button = fdButton(label, () => { close(); action(); }, { variant: `fd-menu-item${danger ? ' fd-text-red' : ''}` });
      menu.appendChild(button);
    };
    item('Details & history', () => this.showReel(reel.code));
    item('Print label\u2026', () => this.openPrintDialog([reel], { context: reel.sealed ? 'sealed' : 'opened' }));
    if (reel.status === 'active' && !reel.rfid_uuid) {
      item('Link RFID tag\u2026', () => this.linkRfidModal({ reelCode: reel.code }));
      item(reel.no_rfid_tag ? "Clear 'No RFID tag'" : 'Mark as no RFID tag', () => this.setNoRfid(reel, !reel.no_rfid_tag));
    }
    item('Copy reel ID', () => fdCopy(reel.code));
    if (reel.alert === 'open') item('Dismiss almost-empty alert', () => this.dismissAlert(reel));
    if (reel.unknown_remaining_alert === 'open') item('Clear unknown-remaining alert', () => this.dismissUnknownAlert(reel));
    if (fdCanSplit(reel)) item('Split reel\u2026', () => this.splitReel(reel));
    if (fdCanConfirmSingle(reel)) item('Confirm one reel\u2026', () => this.confirmSingle(reel));
    if (fdCanAcceptQuantity(reel)) item('Accept new quantity\u2026', () => this.acceptQuantity(reel));
    if (reel.status === 'active' && reel.sealed) item('Open\u2026', () => this.openSealed(reel));
    if (reel.status === 'active' && reel.sealed === false && !reel.printer?.placement) item('Mark as still sealed\u2026', () => this.markSealed(reel));
    if (this.isStaff && reel.status === 'active') {
      item('Relink to other stock\u2026', () => this.relinkReel(reel));
      item('Void reel ID\u2026', () => this.voidReel(reel), true);
    }
    const wrap = fdEl('div', 'fd-menu-wrap');
    // Fixed to the viewport so sections with overflow hidden (and the modal edge) cannot clip it
    menu.classList.add('fd-menu-fixed');
    const close = () => {
      menu.hidden = true;
      button.setAttribute('aria-expanded', 'false');
      window.removeEventListener('scroll', close, true);
      window.removeEventListener('resize', close);
    };
    const place = () => {
      const anchor = button.getBoundingClientRect();
      const gap = 6;
      menu.style.right = `${Math.max(8, window.innerWidth - anchor.right)}px`;
      const height = menu.offsetHeight;
      const below = window.innerHeight - anchor.bottom - gap;
      const top = below >= height || below >= anchor.top - gap ? anchor.bottom + gap : anchor.top - gap - height;
      menu.style.top = `${Math.max(8, top)}px`;
    };
    const button = fdButton('', () => {
      const open = menu.hidden;
      document.querySelectorAll('.fd-menu').forEach(other => { other.hidden = true; });
      if (!open) { close(); return; }
      menu.hidden = false;
      place();
      button.setAttribute('aria-expanded', 'true');
      window.addEventListener('scroll', close, true);
      window.addEventListener('resize', close);
    }, { variant: 'fd-btn-icon fd-btn-sm', icon: 'more', aria: `More actions for reel ${reel.code}` });
    button.setAttribute('aria-haspopup', 'true');
    menu.hidden = true;
    wrap.appendChild(button);
    wrap.appendChild(menu);
    return wrap;
  }

  retirementTable(retirements, onReverse = record => this.reverseRetirement(record)) {
    const table = fdEl('table', 'fd-table');
    table.innerHTML = '<thead><tr><th scope="col">Reel</th><th scope="col">Retired</th><th scope="col">Reason</th><th scope="col">Amount</th><th scope="col">Usage</th><th scope="col"><span class="fd-sr">Actions</span></th></tr></thead>';
    const body = fdEl('tbody');
    for (const record of retirements) {
      const row = fdEl('tr');
      const codeCell = fdEl('td');
      codeCell.appendChild(fdReelPill(record, { onClick: () => this.showReel(record.code) }));
      codeCell.appendChild(fdEl('div', 'fd-rfid', record.rfid_uuid ? `RFID ${record.rfid_uuid}` : 'RFID not linked'));
      row.appendChild(codeCell);
      const when = fdEl('td');
      when.appendChild(fdEl('div', '', fdDate(record.retired_at)));
      if (record.retired_by) when.appendChild(fdEl('div', 'fd-dim', record.retired_by));
      row.appendChild(when);
      const reason = fdEl('td');
      reason.appendChild(fdEl('div', '', record.reason_label));
      if (record.note) reason.appendChild(fdEl('div', 'fd-dim', record.note));
      row.appendChild(reason);
      row.appendChild(fdEl('td', '', `${fdQty(record.quantity, record.unit)} \u00b7 ${fdKindLabel(record.kind)}`));
      const usage = fdEl('td');
      if (record.reversal) {
        usage.appendChild(fdBadge('Reversed', 'fd-badge-variant', `${fdDate(record.reversal.reversed_at)} by ${record.reversal.reversed_by}: ${record.reversal.reason}`));
      } else {
        usage.appendChild(fdBadge(record.counts_as_usage ? 'Counted' : 'Not counted', record.counts_as_usage ? 'fd-badge-green' : 'fd-badge-variant'));
      }
      row.appendChild(usage);
      const actions = fdEl('td', 'fd-td-actions');
      if (this.isStaff && !record.reversal) {
        actions.appendChild(fdButton('Reverse', () => onReverse(record), { variant: 'fd-btn-sm', aria: `Reverse retirement of ${record.code}` }));
      }
      row.appendChild(actions);
      body.appendChild(row);
    }
    table.appendChild(body);
    const wrap = fdEl('div', 'fd-table-wrap');
    wrap.appendChild(table);
    return wrap;
  }

  // ── Open reel ──────────────────────────────────────────────────────────────

  // options.tag links a printer tag (or options.slot assigns a printer slot) to the new reel in the same request;
  // options.onDone runs after success.
  async openReel(head, stockPk, partPk, options = {}) {
    const tag = options.tag || null;
    const slot = options.slot || null;
    const modal = fdModal({ title: 'Open a reel', subtitle: 'Loading\u2026', thumbnail: null, width: 600 });
    modal.setFooter(fdButton('Cancel', () => modal.close(), { variant: 'fd-btn-subtle' }));
    modal.body.appendChild(fdEl('div', 'fd-dim', 'Loading sealed stock\u2026'));
    let detail;
    let locations;
    try {
      [detail, locations] = await Promise.all([this.loadDetail(head, true), this.loadLocations()]);
    } catch (error) {
      modal.body.replaceChildren(fdInlineError(error.message));
      return;
    }
    if (!modal.dialog.isConnected) return;
    modal.dialog.querySelector('.fd-modal-header .fd-thumb')?.replaceWith(fdFilamentThumb(detail.thumbnail, detail.name, { size: 'fd-thumb-sm', hex: detail.hex }));
    const variant = partPk ? detail.parts.find(part => part.pk === partPk) : null;
    const sealed = detail.stock.filter(stock => stock.state === 'sealed' && !stock.reel && !stock.serialized && (!variant || stock.part === variant.pk));
    const noun = variant ? fdKindLabel(variant.kind).toLowerCase() : 'reel';
    modal.setTitle(`Open a ${noun}`, variant ? variant.name : detail.name);
    if (variant) modal.dialog.querySelector('.fd-modal-header .fd-thumb')?.replaceWith(fdFilamentThumb(variant.thumbnail, variant.name, { size: 'fd-thumb-sm', hex: variant.hex ?? detail.hex }));
    if (!sealed.length) {
      modal.body.replaceChildren(fdEl('div', 'fd-alert', `There is no sealed ${variant ? noun : 'stock'} left for this filament.`));
      return;
    }
    if (!locations.length) {
      modal.body.replaceChildren(fdInlineError('No opened-filament location is set up. Ask an administrator to choose one in the Tile View plugin settings.'));
      return;
    }
    const thumbFor = stock => detail.parts.find(part => part.pk === stock.part)?.thumbnail ?? detail.thumbnail;
    let selected = stockPk == null ? sealed[0] : sealed.find(stock => stock.pk === stockPk);
    if (!selected) {
      modal.body.replaceChildren(fdInlineError('That stock entry is no longer available to open. Close this dialog and refresh the variant.'));
      return;
    }

    const form = fdEl('form', 'fd-form');
    form.appendChild(fdEl('p', 'fd-intro', variant?.kind === 'refill'
      ? 'Mount this refill on an empty spool. Opening moves one package to opened stock and gives the load a new reel ID to label the spool with.'
      : 'Opening moves one sealed spool into your opened location and gives the load a new reel ID to write on the spool.'));
    if (tag) {
      form.appendChild(fdEl('div', 'fd-alert', `The new reel is linked to printer tag ${fdTagShort(tag.identifier)}${tag.slot ? ` (${tag.slot})` : ''}. Choose the package that is on the spool in the printer.`));
    } else if (slot) {
      form.appendChild(fdEl('div', 'fd-alert', `The new reel is assigned to ${slot.label}. Choose the package that is on the spool in the printer.`));
    }

    form.appendChild(fdEl('div', 'fd-step', sealed.length > 1 ? '1 \u00b7 Which package are you opening?' : '1 \u00b7 Package'));
    form.appendChild(fdChoices('fd-open-stock', sealed.map(stock => ({
      value: stock.pk,
      label: stock.part_name,
      badges: [fdBadge(fdKindLabel(stock.kind), stock.kind === 'spool' ? 'fd-badge-blue' : 'fd-badge-variant')],
      help: `${stock.location || 'No location'} \u00b7 Stock #${stock.pk}`,
      aside: fdQty(stock.quantity, stock.unit_bucket),
      visual: fdFilamentThumb(thumbFor(stock), stock.part_name, {
        size: 'fd-thumb-md',
        hex: detail.parts.find(part => part.pk === stock.part)?.hex ?? detail.hex,
        sealed: true,
      }),
    })), selected.pk, pk => {
      selected = sealed.find(stock => stock.pk === Number(pk));
      syncAmount();
      updateSummary();
    }));

    form.appendChild(fdEl('div', 'fd-step', '2 \u00b7 Details'));
    const grid = fdEl('div', 'fd-field-grid');
    const amount = fdInput('number', { min: 0, step: 'any', required: true });
    const amountField = fdField('Amount in this package', amount, 'Bambu Lab spools and refills are normally 1 kg. Only this amount moves; the rest stays sealed.');
    const syncAmount = () => {
      const count = fdCounted(selected.unit_bucket);
      amountField.hidden = count;
      amount.required = !count;
      amount.max = selected.unallocated;
      amount.value = Math.min(Number(selected.unallocated), 1) || '';
      amountField.querySelector('label').textContent = `Amount in this package (${fdUnitLabel(selected.unit_bucket) || 'qty'})`;
    };
    grid.appendChild(amountField);
    const remembered = localStorage.getItem(FD_LAST_LOCATION_KEY);
    const locPicker = fdSearchableLocationPicker(
      locations.map(loc => [String(loc.pk), loc.name]),
      locations.some(loc => String(loc.pk) === remembered) ? remembered : String(locations[0].pk),
      { placeholder: 'Filter opened locations\u2026', required: true },
    );
    const location = locPicker.select;
    grid.appendChild(fdField('Move to', locPicker.element, 'Where you keep opened filament.'));
    form.appendChild(grid);
    const openLeft = fdRemainingInput({ kg: false, max: 100, label: 'How much is left? (optional)', required: false });
    form.appendChild(openLeft.element);
    form.appendChild(fdEl('div', 'fd-field-help', 'Leave empty for a full, unused package.'));

    form.appendChild(fdEl('div', 'fd-step', '3 \u00b7 Reel ID'));
    const picker = fdCodePicker();
    form.appendChild(picker.element);

    const summary = fdEl('div', 'fd-summary');
    form.appendChild(summary);
    const updateSummary = () => {
      const qty = fdCounted(selected.unit_bucket) ? `1 ${fdKindLabel(selected.kind).toLowerCase()}` : fdQty(amount.value || 0, selected.unit_bucket);
      const target = location.selectedOptions[0]?.text || 'the opened location';
      summary.textContent = `${qty} of ${selected.part_name} moves from ${selected.location || 'no location'} to ${target} and gets a reel ID.`;
    };
    amount.addEventListener('input', updateSummary);
    location.addEventListener('change', updateSummary);
    syncAmount();
    updateSummary();

    const error = fdErrorBox();
    form.appendChild(error);
    modal.body.replaceChildren(form);

    const submit = fdSubmit(`Open ${noun}`, modal, error, async () => {
      if (!form.reportValidity() || !picker.validate()) return;
      const payload = {
        stock_item: selected.pk,
        location: Number(location.value),
        expected_quantity: selected.quantity,
        confirm_single: true,
        code: picker.value(),
      };
      if (!fdCounted(selected.unit_bucket)) payload.quantity = amount.value;
      if (openLeft.input.value !== '') payload.remaining = selected.unit_bucket === 'kg' ? Math.round(Number(amount.value) * Number(openLeft.input.value) * 10) / 1000 : openLeft.input.value;
      if (tag) payload.tag = { namespace: tag.namespace, identifier: tag.identifier };
      if (slot) payload.slot = slot.pk;
      const reel = await fdSend(`${FD_API}reels/open/`, 'POST', payload);
      localStorage.setItem(FD_LAST_LOCATION_KEY, location.value);
      modal.setTitle(tag ? 'Reel opened and linked' : (slot ? 'Reel opened and assigned' : 'Reel opened'), `${reel.part.name} \u00b7 ${fdKindLabel(reel.kind)} \u00b7 ${reel.stock?.location || ''}`);
      const more = !tag && !slot && (sealed.length > 1 || Number(selected.quantity) - Number(payload.quantity || 1) > 0);
      let message = `Write ${reel.code} on the spool or its label. Use it later to record what\u2019s left and to retire the reel.`;
      if (tag) message = `Write ${reel.code} on the spool or its label. Tag ${fdTagShort(tag.identifier)} is linked to it, so the printer keeps its slot and remaining estimate up to date.`;
      else if (slot) message = `Write ${reel.code} on the spool or its label. It is assigned to ${slot.label} until you clear it or the printer reports the slot empty.`;
      fdShowCode(modal, reel, message,
        more ? [fdButton('Open another', () => { modal.close(); this.openReel(head, null, partPk); }, { variant: 'fd-btn-subtle' })] : []);
      options.onDone?.(reel);
      this.afterChange();
    });
    form.addEventListener('submit', event => { event.preventDefault(); submit.click(); });
    modal.setFooter(fdButton('Cancel', () => modal.close(), { variant: 'fd-btn-subtle' }), submit);
  }

  // Opened stock gets reel IDs one package at a time: each package is split off the stock entry so it can be
  // moved and retired on its own. A printer tag or slot can be linked to the new reel in the same request.
  async registerReel(stock, detail, options = {}) {
    const tag = options.tag || null;
    const slot = options.slot || null;
    const single = Boolean(tag || slot);
    const sealed = Boolean(options.sealed);
    const part = detail.parts.find(p => p.pk === stock.part);
    const modal = fdModal({ title: sealed ? 'Label sealed packages' : 'Assign a reel ID', subtitle: stock.part_name, thumbnail: part?.thumbnail ?? detail.thumbnail, width: 600 });
    modal.setFooter(fdButton('Cancel', () => modal.close(), { variant: 'fd-btn-subtle' }));
    let locations = [];
    try {
      locations = sealed ? [] : await this.loadLocations();
    } catch (error) {
      modal.body.replaceChildren(fdInlineError(error.message));
      return;
    }
    if (!modal.dialog.isConnected) return;
    const counted = fdCounted(stock.unit_bucket);
    const kg = stock.unit_bucket === 'kg';
    const total = Number(stock.quantity);
    const free = Number(stock.unallocated ?? stock.quantity);
    const noun = fdKindLabel(stock.kind).toLowerCase();

    const form = fdEl('form', 'fd-form');
    form.appendChild(fdEl('p', 'fd-intro', sealed
      ? 'Give unopened packages reel IDs so you can find and move them anywhere. They stay sealed where they are; each reel ID gets its own stock entry. Open them later from the dashboard, or load them in a printer.'
      : 'For packages that were opened before reel tracking. Each reel ID gets its own stock entry, so reels can be moved and retired independently. No stock is used up.'));
    const card = fdEl('div', 'fd-recap');
    card.appendChild(fdBadge(fdKindLabel(stock.kind), stock.kind === 'spool' ? 'fd-badge-blue' : 'fd-badge-variant'));
    card.appendChild(fdEl('strong', '', counted ? fdPlural(total, noun) : fdQty(stock.quantity, stock.unit_bucket)));
    card.appendChild(fdEl('span', 'fd-dim', `${stock.location || 'No location'} \u00b7 Stock #${stock.pk}`));
    form.appendChild(card);
    if (tag) form.appendChild(fdEl('div', 'fd-alert', `Tag ${fdTagShort(tag.identifier)} will be linked to the new reel ID.`));
    if (slot) form.appendChild(fdEl('div', 'fd-alert', `The new reel ID is assigned to ${slot.label}.`));
    const warning = fdEl('div', 'fd-alert fd-alert-yellow');
    warning.setAttribute('role', 'status');
    form.appendChild(warning);

    const grid = fdEl('div', 'fd-field-grid');
    const amount = fdInput('number', { min: 0, step: 'any', required: !counted, value: counted ? 1 : (Math.min(total, 1) || '') });
    const amountField = fdField(`Amount per package (${fdUnitLabel(stock.unit_bucket) || 'qty'})`, amount, 'Bambu Lab spools and refills are normally 1 kg.');
    amountField.hidden = counted;
    grid.appendChild(amountField);
    const count = fdInput('number', { min: 1, step: 1, value: 1, required: true });
    const countField = fdField('Reel IDs to assign now', count, 'One per physical spool or refill.');
    countField.hidden = single;
    grid.appendChild(countField);
    const locationOptions = locations.map(loc => [String(loc.pk), loc.name]);
    if (stock.location_pk && !locations.some(loc => loc.pk === stock.location_pk)) locationOptions.unshift([String(stock.location_pk), stock.location || 'Current location']);
    const locPicker = fdSearchableLocationPicker(
      locationOptions, stock.location_pk ?? locationOptions[0]?.[0],
      { placeholder: 'Filter locations\u2026', required: !sealed },
    );
    const location = locPicker.select;
    const locationField = fdField('Location', locPicker.element, 'Defaults to where this opened stock is now.');
    locationField.hidden = sealed;
    grid.appendChild(locationField);
    form.appendChild(grid);

    form.appendChild(fdEl('div', 'fd-step', 'Reel ID'));
    const picker = fdCodePicker();
    form.appendChild(picker.element);
    const autoNote = fdEl('div', 'fd-field-help', 'A new ID is generated for each reel.');
    form.appendChild(autoNote);

    const leftStep = form.appendChild(fdEl('div', 'fd-step', 'How much is left?'));
    const leftBox = fdEl('div', 'fd-left-list');
    form.appendChild(leftBox);
    leftStep.hidden = sealed;
    leftBox.hidden = sealed;
    let lefts = [];

    const per = () => (counted ? 1 : Number(amount.value) || 0);
    const maxCount = () => (per() > 0 ? Math.max(1, Math.floor((total + 1e-9) / per())) : 1);
    const sync = () => {
      count.max = maxCount();
      if (single) count.value = 1;
      const n = Math.max(1, Math.min(Number(count.value) || 1, maxCount()));
      const taken = n * per();
      const rest = Math.round((total - taken) * 100000) / 100000;
      picker.element.hidden = n !== 1;
      autoNote.hidden = n === 1;
      const amountText = counted ? fdPlural(n, noun) : `${fdPlural(n, 'package')} of ${fdQty(per(), stock.unit_bucket)}`;
      if (rest > 0) {
        warning.hidden = false;
        warning.textContent = `Assigning splits stock #${stock.pk} (${fdQty(stock.quantity, stock.unit_bucket)}): ${amountText} ${n === 1 ? 'gets' : 'get'} ${n === 1 ? 'a new stock entry and reel ID' : 'new stock entries and reel IDs'}. The other ${counted ? fdPlural(rest, noun) : fdQty(rest, stock.unit_bucket)} ${rest === 1 && counted ? 'stays' : 'stay'} in ${stock.location || 'its location'} without an ID.`;
      } else if (n > 1) {
        warning.hidden = false;
        warning.textContent = `Assigning splits stock #${stock.pk} into ${n} stock entries, one per reel ID.`;
      } else {
        warning.hidden = true;
      }
      const readings = lefts.map(entry => entry.input.value);
      lefts = [];
      leftBox.replaceChildren();
      for (let i = 0; i < n; i += 1) {
        const max = kg ? per() : 100;
        const value = readings[i] !== undefined && readings[i] !== '' ? Math.min(Number(readings[i]), max) : max;
        const entry = fdRemainingInput({ kg, max, value, label: n === 1 ? (kg ? `Left on this ${noun} (of ${fdQty(max, 'kg')})` : `Left on this ${noun}`) : `Reel ${i + 1}` });
        lefts.push(entry);
        leftBox.appendChild(entry.element);
      }
    };
    amount.addEventListener('input', sync);
    count.addEventListener('input', sync);
    sync();

    const error = fdErrorBox();
    form.appendChild(error);
    modal.body.replaceChildren(form);
    const submit = fdSubmit(tag ? 'Assign ID and link tag' : 'Assign ID', modal, error, async () => {
      if (!form.reportValidity()) return;
      const n = Number(count.value);
      if (n === 1 && !picker.validate()) return;
      if (!counted && per() * n > total) throw new Error(`Only ${fdQty(stock.quantity, stock.unit_bucket)} is in stock.`);
      if (per() * n < total && per() * n > free) throw new Error('Part of this stock is allocated. Only unallocated stock can be split off.');
      const payload = {
        stock_item: stock.pk,
        expected_quantity: stock.quantity,
        confirm_single: true,
        packages: lefts.map((entry, i) => ({ remaining: sealed ? '' : entry.input.value, ...(n === 1 && i === 0 ? { code: picker.value() } : {}) })),
      };
      if (sealed) payload.sealed = true;
      else payload.location = Number(location.value);
      if (!counted) payload.quantity = amount.value;
      if (tag) payload.tag = { namespace: tag.namespace, identifier: tag.identifier };
      if (slot) payload.slot = slot.pk;
      const result = await fdSend(`${FD_API}reels/register/`, 'POST', payload);
      const created = result.reels || [result];
      const rest = Math.round((total - per() * n) * 100000) / 100000;
      const again = rest > 0 && !single
        ? [fdButton('Assign another', () => {
          modal.close();
          this.registerReel({ ...stock, quantity: String(rest), unallocated: String(Math.max(0, free - per() * n)) }, detail, options);
        }, { variant: 'fd-btn-subtle' })]
        : [];
      if (created.length === 1) {
        const reel = created[0];
        modal.setTitle(tag ? 'Reel ID assigned and tag linked' : 'Reel ID assigned', `${reel.part.name} \u00b7 ${fdKindLabel(reel.kind)}`);
        fdShowCode(modal, reel, tag
          ? `Write ${reel.code} on the spool or its label. The tag is now linked to this reel.`
          : slot
          ? `Write ${reel.code} on the spool or its label. It is assigned to ${slot.label}.`
          : `Write ${reel.code} on the ${sealed ? 'package' : 'spool or its label'}.${sealed ? ' It stays sealed until you open it or load it in a printer.' : ''}${reel.stock && reel.stock.pk !== stock.pk ? ` It is now stock #${reel.stock.pk}.` : ''}`, again);
      } else {
        modal.setTitle(`${created.length} reel IDs assigned`, stock.part_name);
        const success = fdEl('div', 'fd-success');
        success.appendChild(fdEl('div', 'fd-success-icon')).appendChild(fdIcon('check', 28));
        success.appendChild(fdEl('p', 'fd-success-text', 'Write each ID on its spool or label.'));
        const list = fdEl('div', 'fd-code-list');
        for (const reel of created) {
          const line = fdEl('div', 'fd-code-line');
          line.appendChild(fdReelPill(reel, { size: 'fd-code-lg' }));
          line.appendChild(fdEl('span', 'fd-dim', `Stock #${reel.stock?.pk} \u00b7 ${reel.stock?.location || ''}`));
          line.appendChild(fdButton('Copy', event => fdCopy(reel.code, event.currentTarget), { variant: 'fd-btn-subtle fd-btn-sm' }));
          list.appendChild(line);
        }
        success.appendChild(list);
        modal.body.replaceChildren(success);
        const done = fdButton('Done', () => modal.close(), { variant: 'fd-btn-primary' });
        modal.setFooter(...again, done);
        done.focus();
      }
      options.onDone?.(created[0]);
      this.afterChange();
    });
    form.addEventListener('submit', event => { event.preventDefault(); submit.click(); });
    modal.setFooter(fdButton('Cancel', () => modal.close(), { variant: 'fd-btn-subtle' }), submit);
  }

  // A reel whose stock entry holds several packages keeps one; the rest becomes opened stock without an ID.
  splitReel(reel, onDone) {
    const counted = fdCounted(reel.unit_bucket);
    const kg = reel.unit_bucket === 'kg';
    const total = Number(reel.stock?.quantity ?? reel.registered_quantity);
    const noun = fdKindLabel(reel.kind).toLowerCase();
    const modal = this.reelModal(reel, 'Split reel', 560);
    const form = fdEl('form', 'fd-form');
    form.appendChild(fdEl('p', 'fd-intro', `Reel ${reel.code} keeps one ${noun}. The rest is split off into a new stock entry in the same location, without an ID, ready for Assign ID. Nothing is counted as used.`));
    const amount = fdInput('number', { min: 0, step: 'any', required: !counted, value: counted ? 1 : Math.min(total, 1) });
    const amountField = fdField(`Amount that stays on ${reel.code} (${fdUnitLabel(reel.unit_bucket) || 'qty'})`, amount);
    amountField.hidden = counted;
    form.appendChild(amountField);
    const summary = fdEl('div', 'fd-alert fd-alert-yellow');
    form.appendChild(summary);
    const percent = fdRemainingPercent(reel);
    const portion = keep => Math.round(keep * percent * 10) / 1000;
    const left = fdRemainingInput({ kg, max: kg ? Number(amount.value) : 100, value: kg ? portion(Number(amount.value) || 0) : percent, label: `How much is left on ${reel.code}?` });
    form.appendChild(left.element);
    if (reel.latest_reading) {
      const source = reel.latest_reading.source === 'printer' ? 'printer estimate' : 'last reading';
      form.appendChild(fdEl('div', 'fd-field-help', `Starts at the ${source} (${fdNumber(percent, 0)}%). Adjust it if needed. Packages split off start at 100% when you assign their IDs.`));
    }
    let edited = false;
    left.element.addEventListener('input', event => { if (event.target !== amount) edited = true; });
    const sync = () => {
      const keep = counted ? 1 : Number(amount.value) || 0;
      const rest = Math.round((total - keep) * 100000) / 100000;
      summary.textContent = `Stock #${reel.stock?.pk} (${counted ? fdPlural(total, noun) : fdQty(total, reel.unit_bucket)}) is split: ${counted ? `1 ${noun}` : fdQty(keep, reel.unit_bucket)} stays on ${reel.code}, ${counted ? fdPlural(rest, noun) : fdQty(rest, reel.unit_bucket)} ${rest === 1 && counted ? 'moves' : 'move'} to a new stock entry without an ID.`;
      if (kg) {
        left.setMax(keep);
        if (!edited) left.set(portion(keep));
        else if (Number(left.input.value) > keep) left.set(keep);
      }
    };
    amount.addEventListener('input', sync);
    sync();
    const error = fdErrorBox();
    form.appendChild(error);
    modal.body.appendChild(form);
    const submit = fdSubmit('Split reel', modal, error, async () => {
      if (!form.reportValidity()) return;
      const payload = { expected_quantity: reel.stock?.quantity, remaining: left.input.value };
      if (!counted) payload.quantity = amount.value;
      const result = await fdSend(`${FD_API}reels/${reel.code}/split/`, 'POST', payload);
      await this.done(modal, `Split ${reel.code}: stock #${result.split_stock.pk} now holds the rest without an ID`, onDone);
    });
    form.addEventListener('submit', event => { event.preventDefault(); submit.click(); });
    modal.setFooter(fdButton('Cancel', () => modal.close(), { variant: 'fd-btn-subtle' }), submit);
  }

  confirmSingle(reel, onDone) {
    const modal = this.reelModal(reel, 'Confirm one reel', 520);
    const quantity = fdQty(reel.stock?.quantity, 'kg');
    modal.body.appendChild(fdEl('p', 'fd-intro', `Stock entries above 1 kg are flagged because they often hold several spools or refills. Confirm that ${reel.code} really is one ${fdKindLabel(reel.kind).toLowerCase()} of ${quantity}. If it is several, use Split reel instead.`));
    const error = fdErrorBox();
    modal.body.appendChild(error);
    const submit = fdSubmit(`It is one ${quantity} reel`, modal, error, async () => {
      await fdSend(`${FD_API}reels/${reel.code}/one-package/`, 'POST', { expected_quantity: reel.stock?.quantity });
      await this.done(modal, `${reel.code} confirmed as one reel`, onDone);
    });
    modal.setFooter(fdButton('Cancel', () => modal.close(), { variant: 'fd-btn-subtle' }), submit);
  }

  acceptQuantity(reel, onDone) {
    const modal = this.reelModal(reel, 'Accept new quantity', 520);
    const recorded = fdQty(reel.registered_quantity, reel.unit_bucket);
    const live = fdQty(reel.stock?.quantity, reel.unit_bucket);
    const form = fdEl('form', 'fd-form');
    form.appendChild(fdEl('p', 'fd-intro', `InvenTree stock for ${reel.code} changed from ${recorded} to ${live}. Accept ${live} as this reel's recorded quantity? No stock is changed in InvenTree.`));
    const reason = fdInput('textarea', { placeholder: 'Optional; recorded in the reel history' });
    reason.rows = 2;
    form.appendChild(fdField('Note', reason));
    const error = fdErrorBox();
    form.appendChild(error);
    modal.body.appendChild(form);
    const submit = fdSubmit(`Accept ${live}`, modal, error, async () => {
      await fdSend(`${FD_API}reels/${reel.code}/accept-quantity/`, 'POST', {
        expected_quantity: reel.stock?.quantity,
        reason: reason.value.trim(),
      });
      await this.done(modal, `Accepted ${live} for ${reel.code}`, onDone);
    });
    form.addEventListener('submit', event => { event.preventDefault(); submit.click(); });
    modal.setFooter(fdButton('Cancel', () => modal.close(), { variant: 'fd-btn-subtle' }), submit);
  }

  // ── Reel actions ───────────────────────────────────────────────────────────

  reelModal(reel, title, width) {
    const modal = fdModal({ title, subtitle: `${reel.part.name} \u00b7 ${fdKindLabel(reel.kind)}`, width });
    const ident = fdEl('div', 'fd-recap');
    ident.appendChild(fdReelPill(reel));
    ident.appendChild(fdEl('span', '', reel.stock ? fdQty(reel.stock.quantity, reel.unit_bucket) : 'No stock'));
    ident.appendChild(fdEl('span', 'fd-dim', reel.stock?.location || reel.location || 'No location'));
    modal.body.appendChild(ident);
    return modal;
  }

  async done(modal, message, onDone) {
    modal.close();
    fdToast(message);
    await this.afterChange();
    await onDone?.();
  }

  updateRemaining(reel, onDone) {
    const modal = this.reelModal(reel, 'How much is left?');
    const kg = reel.reading_mode === 'kg';
    const max = kg ? Number(reel.registered_quantity) : 100;
    const form = fdEl('form', 'fd-form');
    form.appendChild(fdEl('p', 'fd-intro', `An estimate for planning and the almost-empty alert. InvenTree stock changes only when you retire the reel.`));
    const current = reel.latest_reading ? Number(reel.latest_reading.value) : max;
    const left = fdRemainingInput({ kg, max, value: current, label: kg ? `Remaining (of ${fdQty(max, 'kg')})` : 'Remaining' });
    const number = left.input;
    form.appendChild(left.element);
    const chips = fdEl('div', 'fd-chips');
    for (const pct of [75, 50, 25, 10]) {
      chips.appendChild(fdButton(`${pct}%`, () => left.set(kg ? Math.round(max * pct) / 100 : pct), { variant: 'fd-chip' }));
    }
    form.appendChild(chips);
    if (this.attention) {
      form.appendChild(fdEl('div', 'fd-field-help', `At ${this.attention.low_percent}% or less the reel is flagged as almost empty.`));
    }
    const error = fdErrorBox();
    form.appendChild(error);
    modal.body.appendChild(form);
    const submit = fdSubmit('Save', modal, error, async () => {
      if (!form.reportValidity()) return;
      await fdSend(`${FD_API}reels/${reel.code}/remaining/`, 'POST', { value: number.value });
      await this.done(modal, `Saved remaining estimate for ${reel.code}`, onDone);
    });
    form.addEventListener('submit', event => { event.preventDefault(); submit.click(); });
    modal.setFooter(fdButton('Cancel', () => modal.close(), { variant: 'fd-btn-subtle' }), submit);
    setTimeout(() => number.focus(), 0);
  }

  retireReel(reel, onDone) {
    const modal = this.reelModal(reel, 'Retire reel');
    if (!fdCanRetire(reel)) {
      modal.body.appendChild(fdEl('div', 'fd-alert fd-alert-yellow',
        `This reel needs review first: ${reel.exceptions.map(problem => problem.label).join('; ')}. Fix the stock in InvenTree or ask staff to relink the reel.`));
      modal.setFooter(fdButton('Close', () => modal.close(), { variant: 'fd-btn-primary' }));
      return;
    }
    const form = fdEl('form', 'fd-form');
    let reason = 'consumed';
    const note = fdInput('textarea', { placeholder: 'Optional' });
    note.rows = 2;
    const noteField = fdField('Note', note);
    form.appendChild(fdEl('div', 'fd-step', 'Why is it being retired?'));
    form.appendChild(fdChoices('fd-retire-reason', FD_REASONS, reason, value => {
      reason = value;
      note.required = value === 'other';
      note.placeholder = value === 'other' ? 'Required: what happened?' : 'Optional';
    }));
    form.appendChild(noteField);
    const qty = fdQty(reel.stock?.quantity, reel.unit_bucket);
    form.appendChild(fdEl('div', 'fd-summary fd-summary-red', fdStockGone(reel)
      ? `The stock for this reel is already gone from InvenTree (deleted or used up outside the dashboard). Nothing is removed; this records the last known ${fdQty(reel.registered_quantity, reel.unit_bucket)} and closes reel ID ${reel.code}. IDs are never reused.`
      : `Removes the remaining ${qty} from InvenTree stock #${reel.stock?.pk} and closes reel ID ${reel.code}. IDs are never reused.`));
    const error = fdErrorBox();
    form.appendChild(error);
    modal.body.appendChild(form);
    const submit = fdSubmit('Retire reel', modal, error, async () => {
      if (!form.reportValidity()) return;
      await fdSend(`${FD_API}reels/${reel.code}/retire/`, 'POST', {
        reason,
        note: note.value.trim(),
        expected_quantity: reel.stock?.quantity,
        expected_location: reel.stock?.location_pk,
      });
      await this.done(modal, `Retired ${reel.code}`, onDone);
    }, 'fd-btn-danger');
    form.addEventListener('submit', event => { event.preventDefault(); submit.click(); });
    modal.setFooter(fdButton('Cancel', () => modal.close(), { variant: 'fd-btn-subtle' }), submit);
  }

  async dismissAlert(reel, onDone) {
    try {
      await fdSend(`${FD_API}reels/${reel.code}/dismiss/`, 'POST', {});
      fdToast(`Dismissed the almost-empty alert for ${reel.code}`);
      await this.afterChange();
      await onDone?.();
    } catch (error) {
      fdToast(error.message, true);
    }
  }

  async dismissUnknownAlert(reel, onDone) {
    try {
      await fdSend(`${FD_API}reels/${reel.code}/dismiss-unknown/`, 'POST', {});
      fdToast(`Cleared the unknown-remaining alert for ${reel.code}`);
      await this.afterChange();
      await onDone?.();
    } catch (error) {
      fdToast(error.message, true);
    }
  }

  async setNoRfid(reel, noRfid, onDone) {
    try {
      await fdSend(`${FD_API}reels/${reel.code}/no-rfid/`, 'POST', {
        no_rfid: Boolean(noRfid),
        reason: noRfid ? 'manual_dashboard' : 'manual_clear_dashboard',
      });
      fdToast(noRfid ? `Marked ${reel.code} as no RFID tag` : `Cleared 'No RFID tag' for ${reel.code}`);
      await this.afterChange();
      await onDone?.();
    } catch (error) {
      fdToast(error.message, true);
    }
  }

  reasonModal(reel, { title, intro, fields = [], submitLabel, danger, url, payload, message, onDone }) {
    const modal = this.reelModal(reel, title);
    const form = fdEl('form', 'fd-form');
    form.appendChild(fdEl('p', 'fd-intro', intro));
    for (const field of fields) form.appendChild(field.element);
    const reason = fdInput('textarea', { required: true, placeholder: 'Recorded in the reel history' });
    reason.rows = 2;
    form.appendChild(fdField('Reason', reason));
    const error = fdErrorBox();
    form.appendChild(error);
    modal.body.appendChild(form);
    const submit = fdSubmit(submitLabel, modal, error, async () => {
      if (!form.reportValidity()) return;
      await fdSend(url, 'POST', { ...payload(), reason: reason.value.trim() });
      await this.done(modal, message, onDone);
    }, danger ? 'fd-btn-danger' : 'fd-btn-primary');
    form.addEventListener('submit', event => { event.preventDefault(); submit.click(); });
    modal.setFooter(fdButton('Cancel', () => modal.close(), { variant: 'fd-btn-subtle' }), submit);
  }

  relinkReel(reel, onDone) {
    const stock = fdInput('number', { min: 1, step: 1, required: true });
    this.reasonModal(reel, {
      title: 'Relink reel',
      intro: 'Points this reel ID at a different stock entry, for example after the original entry was merged or replaced in InvenTree.',
      fields: [{ element: fdField('New stock item ID', stock, 'The number shown as Stock #\u2026 in InvenTree.') }],
      submitLabel: 'Relink',
      url: `${FD_API}reels/${reel.code}/relink/`,
      payload: () => ({ stock_item: Number(stock.value) }),
      message: `Relinked ${reel.code}`,
      onDone,
    });
  }

  async openSealed(reel, onDone) {
    const modal = this.reelModal(reel, `Open ${fdKindLabel(reel.kind).toLowerCase()}`);
    let locations;
    try {
      locations = await this.loadLocations();
    } catch (error) {
      modal.body.appendChild(fdInlineError(error.message));
      return;
    }
    if (!modal.dialog.isConnected) return;
    if (!locations.length) {
      modal.body.appendChild(fdInlineError('No opened-filament location is set up. Ask an administrator to choose one in the Tile View plugin settings.'));
      return;
    }
    const form = fdEl('form', 'fd-form');
    form.appendChild(fdEl('p', 'fd-intro', `Opening moves ${reel.code} into your opened location. It keeps its reel ID.`));
    const remembered = localStorage.getItem(FD_LAST_LOCATION_KEY);
    const current = reel.stock?.location_pk;
    const initial = locations.some(loc => loc.pk === current) ? String(current)
      : (locations.some(loc => String(loc.pk) === remembered) ? remembered : String(locations[0].pk));
    const locPicker = fdSearchableLocationPicker(
      locations.map(loc => [String(loc.pk), loc.name]), initial,
      { placeholder: 'Filter opened locations\u2026', required: true },
    );
    const location = locPicker.select;
    form.appendChild(fdField('Move to', locPicker.element, 'Where you keep opened filament.'));
    const left = fdRemainingInput({ kg: false, max: 100, label: 'How much is left? (optional)', required: false });
    form.appendChild(left.element);
    form.appendChild(fdEl('div', 'fd-field-help', 'Leave empty for a full, unused package.'));
    const error = fdErrorBox();
    form.appendChild(error);
    modal.body.appendChild(form);
    const submit = fdSubmit('Open', modal, error, async () => {
      if (!form.reportValidity()) return;
      const payload = { location: Number(location.value) };
      if (left.input.value !== '') {
        payload.remaining = reel.reading_mode === 'kg'
          ? Math.round(Number(reel.registered_quantity) * Number(left.input.value) * 10) / 1000 : left.input.value;
      }
      await fdSend(`${FD_API}reels/${reel.code}/open/`, 'POST', payload);
      localStorage.setItem(FD_LAST_LOCATION_KEY, location.value);
      await this.done(modal, `Opened ${reel.code}`, onDone);
    });
    form.addEventListener('submit', event => { event.preventDefault(); submit.click(); });
    modal.setFooter(fdButton('Cancel', () => modal.close(), { variant: 'fd-btn-subtle' }), submit);
  }

  async loadSealedLocations() {
    if (!this.sealedLocations) this.sealedLocations = await fdFetch(`${FD_API}locations/?sealed=1`);
    return this.sealedLocations;
  }

  async markSealed(reel, onDone) {
    const modal = this.reelModal(reel, 'Mark as still sealed');
    let locations;
    let full = reel;
    try {
      [locations, full] = await Promise.all([this.loadSealedLocations(), reel.events ? reel : fdFetchReel(reel.code)]);
    } catch (error) {
      modal.body.appendChild(fdInlineError(error.message));
      return;
    }
    if (!modal.dialog.isConnected) return;
    const form = fdEl('form', 'fd-form');
    form.appendChild(fdEl('p', 'fd-intro', `For a package that was recorded as opened but is still sealed. ${reel.code} keeps its ID and its stock moves out of the opened location, back to where sealed filament is stored.`));
    if (full.mark_sealed_warning?.warn) {
      const warn = fdEl('div', 'fd-alert fd-alert-yellow');
      warn.appendChild(fdEl('strong', '', 'May have already been used'));
      warn.appendChild(fdEl('div', '', full.mark_sealed_warning.reasons.join(' ')));
      form.appendChild(warn);
    }
    const suggested = full.sealed_from?.pk;
    const options = locations.map(loc => [String(loc.pk), loc.name]);
    const locPicker = fdSearchableLocationPicker(
      [['', 'Choose a location\u2026'], ...options],
      suggested && locations.some(loc => loc.pk === suggested) ? String(suggested) : '',
      { placeholder: 'Filter sealed locations\u2026', required: true },
    );
    const location = locPicker.select;
    form.appendChild(fdField('Store at', locPicker.element, full.sealed_from ? `It came from ${full.sealed_from.name} when it was opened.` : 'Any location outside the opened filament location.'));
    const reason = fdInput('textarea', { placeholder: 'Optional; recorded in the reel history' });
    form.appendChild(fdField('Note', reason));
    const error = fdErrorBox();
    form.appendChild(error);
    modal.body.appendChild(form);
    const submit = fdSubmit('Mark sealed', modal, error, async () => {
      if (!form.reportValidity()) return;
      await fdSend(`${FD_API}reels/${reel.code}/mark-sealed/`, 'POST', { location: Number(location.value), reason: reason.value.trim() });
      await this.done(modal, `${reel.code} is marked sealed`, onDone);
    });
    form.addEventListener('submit', event => { event.preventDefault(); submit.click(); });
    modal.setFooter(fdButton('Cancel', () => modal.close(), { variant: 'fd-btn-subtle' }), submit);
  }

  async voidReel(reel, onDone) {
    const modal = this.reelModal(reel, 'Void reel ID');
    let full = reel;
    let opened = [];
    let sealed = [];
    try {
      [full, opened, sealed] = await Promise.all([
        reel.void_info ? reel : fdFetchReel(reel.code),
        this.loadLocations(),
        this.loadSealedLocations(),
      ]);
    } catch (error) {
      modal.body.appendChild(fdInlineError(error.message));
      return;
    }
    if (!modal.dialog.isConnected) return;
    const info = full.void_info || {};
    if (info.in_slot) {
      modal.body.appendChild(fdEl('div', 'fd-alert fd-alert-red', `${reel.code} is currently loaded in a printer slot. Unload it first before voiding its reel ID.`));
      modal.setFooter(fdButton('Close', () => modal.close(), { variant: 'fd-btn-subtle' }));
      return;
    }
    const form = fdEl('form', 'fd-form');
    form.appendChild(fdEl('p', 'fd-intro', 'Cancels an ID that was assigned by mistake. The ID stays reserved and is never reused, and total stock quantity is never removed.'));
    const sealedIds = new Set(sealed.map(loc => String(loc.pk)));
    const allOptions = [
      ...sealed.map(loc => [String(loc.pk), `Sealed \u00b7 ${loc.name}`]),
      ...opened.map(loc => [String(loc.pk), `Opened \u00b7 ${loc.name}`]),
    ];
    let location = null;
    let mergeCheck = null;
    let outcomeNote = null;
    if (info.has_live_stock) {
      const def = info.suggested_location?.pk ? String(info.suggested_location.pk) : '';
      const locPicker = fdSearchableLocationPicker(
        [['', 'Choose where the stock goes\u2026'], ...allOptions],
        allOptions.some(([v]) => v === def) ? def : '',
        { placeholder: 'Filter locations\u2026', required: true },
      );
      location = locPicker.select;
      outcomeNote = fdEl('div', 'fd-dim');
      const updateOutcome = () => {
        const val = location.value;
        if (!val) { outcomeNote.textContent = 'Select a destination for the unlabelled stock.'; return; }
        outcomeNote.textContent = sealedIds.has(val)
          ? 'The unlabelled stock will be placed in Sealed storage.'
          : 'The unlabelled stock will remain in Opened without ID for review.';
        if (mergeCheck && info.split_origin) {
          const canMerge = val === String(info.split_origin.location_pk);
          mergeCheck.disabled = !canMerge;
          if (!canMerge) mergeCheck.checked = false;
        }
      };
      location.addEventListener('change', updateOutcome);
      form.appendChild(fdField('Move stock to', locPicker.element, info.suggested_location ? `Defaults to ${info.suggested_location.name}.` : 'Choose Sealed or Opened storage.'));
      form.appendChild(outcomeNote);
      if (info.split_origin) {
        const wrap = fdEl('label', 'fd-check-row');
        mergeCheck = fdEl('input', 'fd-check');
        mergeCheck.type = 'checkbox';
        mergeCheck.checked = location.value === String(info.split_origin.location_pk);
        const span = fdEl('span', '', `Merge back into original unlabelled sealed stock #${info.split_origin.pk} (${info.split_origin.quantity} ${full.unit || ''}) at ${info.split_origin.location_name}`);
        wrap.append(mergeCheck, span);
        form.appendChild(wrap);
      }
      updateOutcome();
    } else {
      form.appendChild(fdEl('div', 'fd-dim', 'No live stock is attached to this reel ID.'));
    }
    const reason = fdInput('textarea', { required: true, placeholder: 'Recorded in the reel history' });
    reason.rows = 2;
    form.appendChild(fdField('Reason', reason));
    const error = fdErrorBox();
    form.appendChild(error);
    modal.body.appendChild(form);
    const submit = fdSubmit('Void ID', modal, error, async () => {
      if (!form.reportValidity()) return;
      const body = { reason: reason.value.trim() };
      if (location?.value) body.location = Number(location.value);
      if (mergeCheck?.checked && info.split_origin) body.merge_into = Number(info.split_origin.pk);
      await fdSend(`${FD_API}reels/${reel.code}/void/`, 'POST', body);
      await this.done(modal, `Voided ${reel.code}`, onDone);
    }, 'fd-btn-danger');
    form.addEventListener('submit', event => { event.preventDefault(); submit.click(); });
    modal.setFooter(fdButton('Cancel', () => modal.close(), { variant: 'fd-btn-subtle' }), submit);
  }

  async reverseRetirement(record, onDone) {
    const modal = fdModal({ title: 'Reverse retirement', subtitle: record.part.name });
    const form = fdEl('form', 'fd-form');
    form.appendChild(fdEl('div')).appendChild(fdReelPill(record));
    form.appendChild(fdEl('p', 'fd-intro', record.stock_exists
      ? `Adds ${fdQty(record.quantity, record.unit)} back to stock #${record.stock_item} and reactivates reel ${record.code}.`
      : `The original stock entry was deleted, so a new entry with ${fdQty(record.quantity, record.unit)} is created for reel ${record.code}.`));
    let location = null;
    if (!record.stock_exists) {
      try {
        const locations = await this.loadLocations();
        const locPicker = fdSearchableLocationPicker(
          [['', `Original location${record.location ? ` (${record.location})` : ''}`], ...locations.map(loc => [String(loc.pk), loc.name])],
          '',
          { placeholder: 'Filter restore locations\u2026' },
        );
        location = locPicker.select;
        form.appendChild(fdField('Restore to', locPicker.element));
      } catch (error) {
        form.appendChild(fdInlineError(error.message));
      }
    }
    const reason = fdInput('textarea', { required: true, placeholder: 'Recorded in the reel history' });
    reason.rows = 2;
    form.appendChild(fdField('Reason', reason));
    const error = fdErrorBox();
    form.appendChild(error);
    modal.body.appendChild(form);
    const submit = fdSubmit('Reverse retirement', modal, error, async () => {
      if (!form.reportValidity()) return;
      await fdSend(`${FD_API}retirements/${record.id}/reverse/`, 'POST', {
        reason: reason.value.trim(),
        ...(location?.value ? { location: Number(location.value) } : {}),
      });
      await this.done(modal, `Reactivated ${record.code}`, onDone);
    });
    form.addEventListener('submit', event => { event.preventDefault(); submit.click(); });
    modal.setFooter(fdButton('Cancel', () => modal.close(), { variant: 'fd-btn-subtle' }), submit);
  }

  // ── Reel details (lookup) ──────────────────────────────────────────────────

  async showReel(rawCode, variantPk) {
    const code = rawCode.trim().toUpperCase();
    const modal = fdModal({ title: `Reel ${code}`, subtitle: 'Loading\u2026', thumbnail: null, width: 640 });
    modal.setFooter(fdButton('Close', () => modal.close(), { variant: 'fd-btn-subtle' }));
    let reel;
    try {
      reel = await fdFetchReel(code);
    } catch (error) {
      modal.setTitle(`Reel ${code}`, '');
      const hint = /[IO01]/i.test(code) ? ' Reel IDs never contain I, O, 0 or 1.' : ' Check the label and try again.';
      modal.body.replaceChildren(fdInlineError(error.status === 404 ? `No filament reel has ID ${String(code).toUpperCase()}.${hint}` : error.message));
      return;
    }
    if (!modal.dialog.open) return;
    if (variantPk != null && (reel.status === 'active' ? reel.stock?.part ?? reel.part.pk : reel.part.pk) !== variantPk) {
      modal.setTitle(`Reel ${code}`, '');
      modal.body.replaceChildren(fdInlineError(`No reel has ID ${code} in this variant.`));
      return;
    }
    modal.dialog.querySelector('.fd-modal-header .fd-thumb')?.replaceWith(fdFilamentThumb(reel.thumbnail, reel.part.name, {
      size: 'fd-thumb-sm',
      hex: reel.hex || reel.filament?.hex,
      sealed: Boolean(reel.sealed && reel.status !== 'retired' && reel.status !== 'voided'),
    }));
    const isClosed = reel.status === 'retired' || reel.status === 'voided';
    modal.setTitle(isClosed ? `Reel details \u00b7 ${reel.status.toUpperCase()}` : 'Reel details', reel.part.name);
    this.renderReelDetails(reel, modal);
  }

  renderReelDetails(reel, modal) {
    const body = fdEl('div', 'fd-reel-details');
    const isClosed = reel.status === 'retired' || reel.status === 'voided';
    const hero = fdEl('div', isClosed ? 'fd-hero fd-hero-retired' : 'fd-hero');
    hero.appendChild(fdReelPill(reel, { size: 'fd-code-lg' }));
    const heroInfo = fdEl('div', 'fd-hero-info');
    const status = fdEl('div', 'fd-pills fd-pills-left');
    const statusTone = { active: 'fd-badge-green', retired: 'fd-badge-red', voided: 'fd-badge-red' }[reel.status] || 'fd-badge-variant';
    status.appendChild(fdBadge(isClosed ? reel.status_label.toUpperCase() : reel.status_label, statusTone));
    status.appendChild(fdBadge(fdKindLabel(reel.kind), reel.kind === 'spool' ? 'fd-badge-blue' : 'fd-badge-variant'));
    if (reel.status === 'active') status.appendChild(fdBadge(reel.sealed ? 'Sealed' : 'Opened', reel.sealed ? 'fd-badge-green' : 'fd-badge-variant', fdPackageText(reel)));
    if (reel.alert === 'open') status.appendChild(fdBadge('Almost empty', 'fd-badge-yellow'));
    if (reel.exceptions.length) status.appendChild(fdBadge('Needs review', 'fd-badge-orange'));
    heroInfo.appendChild(status);
    heroInfo.appendChild(fdReelRemaining(reel));
    hero.appendChild(heroInfo);
    hero.appendChild(fdButton('Copy ID', event => fdCopy(reel.code, event.currentTarget), { variant: 'fd-btn-subtle fd-btn-sm' }));
    body.appendChild(hero);

    if (isClosed) {
      const banner = fdEl('div', 'fd-alert fd-alert-red fd-retired-banner');
      banner.setAttribute('role', 'status');
      banner.appendChild(fdEl('strong', '', reel.status === 'voided'
        ? 'VOIDED REEL \u2014 Registration cancelled'
        : 'RETIRED REEL \u2014 Removed from active inventory'));
      const latest = (reel.retirements || []).find(record => !record.reversal);
      if (reel.status === 'retired' && latest) {
        const parts = [
          latest.reason_label || latest.reason,
          fdQty(latest.quantity, reel.unit_bucket),
          latest.retired_at ? fdDate(latest.retired_at, true) : '',
          latest.retired_by ? `by ${latest.retired_by}` : '',
        ].filter(Boolean);
        banner.appendChild(fdEl('div', '', parts.join(' \u00b7 ')));
        if (latest.note) banner.appendChild(fdEl('div', 'fd-dim', latest.note));
      }
      body.appendChild(banner);
    }

    if (reel.exceptions.length) {
      const alert = fdEl('div', 'fd-alert fd-alert-orange');
      alert.appendChild(fdEl('strong', '', 'Needs review'));
      const list = fdEl('ul', 'fd-plain-list');
      for (const problem of reel.exceptions) {
        const extra = problem.recorded != null || problem.live != null ? ` (recorded ${problem.recorded ?? '\u2014'}, now ${problem.live ?? '\u2014'})` : '';
        list.appendChild(fdEl('li', '', `${problem.label}${extra}`));
      }
      alert.appendChild(list);
      const fixes = [];
      if (fdCanSplit(reel)) {
        fixes.push(`Split the reel so each package gets its own ID${fdCanConfirmSingle(reel) ? ', or confirm it is one reel' : ''}; this accepts the current stock quantity.`);
      }
      if (fdCanAcceptQuantity(reel)) {
        fixes.push(`Accept the current stock quantity (${fdQty(reel.stock?.quantity, reel.unit_bucket)}) if the recount in InvenTree is correct.`);
      }
      if (!fdCanSplit(reel) && fdCanRetire(reel)) {
        fixes.push('Retire the reel if it is finished.');
      }
      if (reel.exceptions.some(problem => problem.code === 'sealed_opened')) {
        fixes.push('If the package was opened, open it here; otherwise move it back to where sealed filament is stored.');
      } else if (reel.exceptions.some(problem => problem.code === 'moved') && !reel.printer?.placement) {
        fixes.push('If the package is still sealed, mark it as sealed.');
      }
      fixes.push(this.isStaff
        ? 'Otherwise fix the stock in InvenTree, or relink the reel to the correct stock entry.'
        : 'Otherwise fix the stock in InvenTree, or ask staff to relink the reel.');
      alert.appendChild(fdEl('div', '', fixes.join(' ')));
      body.appendChild(alert);
    }
    const shelvingAlert = this.shelvingAlert(reel, modal);
    if (shelvingAlert) body.appendChild(shelvingAlert);

    const facts = fdEl('dl', 'fd-facts');
    const fact = (label, value) => {
      facts.appendChild(fdEl('dt', '', label));
      const dd = fdEl('dd');
      if (value instanceof Node) dd.appendChild(value); else dd.textContent = value;
      facts.appendChild(dd);
    };
    fact('Filament', reel.part.exists ? fdLink(reel.part.name, fdPartUrl(reel.part.pk)) : `${reel.part.name} (deleted)`);
    fact('Location', reel.stock?.location || reel.location || '\u2014');
    if (reel.shelving?.home) fact('Home shelf', reel.shelving.home.name);
    fact('In stock', reel.stock ? (() => {
      const span = fdEl('span');
      span.appendChild(document.createTextNode(`${fdQty(reel.stock.quantity, reel.unit_bucket)} \u00b7 `));
      span.appendChild(fdLink(`Stock #${reel.stock.pk}`, fdStockUrl(reel.stock.pk)));
      return span;
    })() : 'Not linked to stock');
    fact('Package', fdPackageText(reel));
    fact('ID assigned', `${fdDate(reel.registered_at)}${reel.registered_by ? ` by ${reel.registered_by}` : ''}${reel.sealed && reel.origin !== 'Labelled while sealed' ? '' : ` \u00b7 ${reel.origin}`}`);
    fact('Started with', fdQty(reel.registered_quantity, reel.unit_bucket));
    const printerInfo = reel.printer || { tags: [], placement: null, auto_remaining: {} };
    const reopen = async () => { modal.close(); await this.showReel(reel.code); };
    const placement = printerInfo.placement;
    fact('Printer slot', placement
      ? (() => {
        const span = fdEl('span');
        span.appendChild(this.slotLink(placement, { prefix: '' }));
        span.appendChild(document.createTextNode(` \u00b7 ${placement.source === 'manual' ? 'assigned by hand' : 'read from tag'} ${fdDate(placement.since, true)}`));
        return span;
      })()
      : 'Not in a printer');
    const tags = fdEl('div', 'fd-tag-list');
    for (const tag of printerInfo.tags) {
      const line = fdEl('div', 'fd-tag-line');
      const id = fdEl('span', 'fd-mono', tag.identifier);
      id.title = `${tag.namespace}, linked ${fdDate(tag.linked_at, true)}${tag.linked_by ? ` by ${tag.linked_by}` : ''}`;
      line.appendChild(id);
      line.appendChild(fdButton('Unlink\u2026', () => this.unlinkTagDialog(tag, reel.code, async (path, body, message) => {
        await fdSend(`${FD_API}printers/${path}`, 'POST', body);
        if (message) fdToast(message);
        await this.afterChange();
        await reopen();
      }), { variant: 'fd-btn-link fd-btn-sm' }));
      tags.appendChild(line);
    }
    if (!printerInfo.tags.length) {
      if (reel.status === 'active') {
        tags.appendChild(document.createTextNode('Not linked. Load the spool in an AMS, then link it under '));
        tags.appendChild(fdButton('Printers \u203a Unlinked tags', () => { modal.close(); this.showPrinters(); }, { variant: 'fd-btn-link' }));
      } else {
        tags.appendChild(fdEl('span', 'fd-dim', 'None'));
      }
    }
    fact('Bambu RFID', tags);
    if (reel.status === 'active') {
      const auto = printerInfo.auto_remaining || {};
      const estimates = fdEl('div', 'fd-tag-line');
      const state = auto.part_excluded ? 'Off for this filament' : (auto.reel_excluded ? 'Off for this reel' : 'On');
      estimates.appendChild(document.createTextNode(state));
      if (!auto.part_excluded) {
        estimates.appendChild(fdButton(auto.reel_excluded ? 'Turn on' : 'Turn off', () => this.setReelAuto(reel, Boolean(auto.reel_excluded), reopen), {
          variant: 'fd-btn-link fd-btn-sm',
          title: auto.reel_excluded ? 'Save remaining estimates reported by the printer' : 'Ignore printer estimates; only manual updates count',
        }));
      }
      fact('Printer estimates', estimates);
    }
    body.appendChild(facts);

    const refresh = async () => { modal.close(); await this.showReel(reel.code); };
    if (reel.status === 'active') {
      const actions = fdEl('div', 'fd-modal-actions');
      if (reel.sealed && (!reel.exceptions.length || reel.exceptions.some(problem => problem.code === 'sealed_opened'))) {
        actions.appendChild(fdButton(`Open ${fdKindLabel(reel.kind).toLowerCase()}\u2026`, () => { modal.close(); this.openSealed(reel, () => this.showReel(reel.code)); }, { variant: 'fd-btn-primary' }));
      } else if (!reel.sealed && !reel.printer?.placement) {
        actions.appendChild(fdButton('Mark as still sealed\u2026', () => { modal.close(); this.markSealed(reel, () => this.showReel(reel.code)); }, { variant: reel.exceptions.some(problem => problem.code === 'moved') ? 'fd-btn-warn' : 'fd-btn-subtle' }));
      }
      if (!reel.exceptions.length && !reel.sealed) {
        actions.appendChild(fdButton('Update remaining', () => { modal.close(); this.updateRemaining(reel, () => this.showReel(reel.code)); }));
      }
      if (fdCanRetire(reel)) {
        actions.appendChild(fdButton('Retire', () => { modal.close(); this.retireReel(reel, () => this.showReel(reel.code)); }, { variant: 'fd-btn-danger-subtle' }));
      }
      if (reel.alert === 'open') actions.appendChild(fdButton('Dismiss alert', () => this.dismissAlert(reel, refresh), { variant: 'fd-btn-subtle' }));
      if (reel.unknown_remaining_alert === 'open') actions.appendChild(fdButton('Clear unknown alert', () => this.dismissUnknownAlert(reel, refresh), { variant: 'fd-btn-subtle' }));
      if (!reel.rfid_uuid) actions.appendChild(fdButton(reel.no_rfid_tag ? "Clear 'No RFID tag'" : 'Mark no RFID', () => this.setNoRfid(reel, !reel.no_rfid_tag, refresh), { variant: 'fd-btn-subtle' }));
      if (fdCanSplit(reel)) actions.appendChild(fdButton('Split reel\u2026', () => { modal.close(); this.splitReel(reel, () => this.showReel(reel.code)); }, { variant: reel.exceptions.length ? 'fd-btn-warn' : 'fd-btn-subtle' }));
      if (fdCanConfirmSingle(reel)) actions.appendChild(fdButton('Confirm one reel\u2026', () => { modal.close(); this.confirmSingle(reel, () => this.showReel(reel.code)); }, { variant: 'fd-btn-subtle' }));
      if (fdCanAcceptQuantity(reel)) actions.appendChild(fdButton('Accept quantity\u2026', () => { modal.close(); this.acceptQuantity(reel, () => this.showReel(reel.code)); }, { variant: 'fd-btn-warn' }));
      if (this.isStaff) {
        actions.appendChild(fdButton('Relink\u2026', () => { modal.close(); this.relinkReel(reel, () => this.showReel(reel.code)); }, { variant: 'fd-btn-subtle' }));
        actions.appendChild(fdButton('Void ID\u2026', () => { modal.close(); this.voidReel(reel, () => this.showReel(reel.code)); }, { variant: 'fd-btn-subtle fd-text-red' }));
      }
      body.appendChild(actions);
    }

    if (reel.retirements?.length) {
      body.appendChild(fdEl('div', 'fd-step', 'Retirements'));
      body.appendChild(this.retirementTable(reel.retirements, record => {
        modal.close();
        this.reverseRetirement(record, () => this.showReel(reel.code));
      }));
    }
    if (reel.events?.length) {
      body.appendChild(fdEl('div', 'fd-step', 'History'));
      const list = fdEl('ol', 'fd-timeline');
      for (const event of reel.events) {
        const item = fdEl('li');
        item.appendChild(fdEl('div', 'fd-timeline-title', event.label));
        item.appendChild(fdEl('div', 'fd-dim', `${fdDate(event.at, true)}${event.by ? ` \u00b7 ${event.by}` : ''}${event.reason ? ` \u00b7 ${event.reason}` : ''}`));
        list.appendChild(item);
      }
      body.appendChild(list);
    }
    modal.body.replaceChildren(body);
  }

  // ── Printers ───────────────────────────────────────────────────────────────

  /** Live AMS slots and unlinked tags; staff can jump directly to the Settings tab. */
  async showPrinters(initialTab = 'live', focusSlot = null) {
    if (initialTab === 'settings' && this.isStaff) {
      this.openSettings('printers');
      return;
    }
    let timer = null;
    const modal = fdModal({
      title: 'Printers', subtitle: 'Bambu Lab printers, AMS slots and RFID tags', width: 1000,
      onClose: () => clearInterval(timer),
    });
    const footerButtons = [fdButton('Close', () => modal.close(), { variant: 'fd-btn-subtle' })];
    if (this.isStaff) {
      footerButtons.unshift(fdButton('Settings\u2026', () => {
        modal.close();
        this.openSettings('printers');
      }, { icon: 'settings', variant: 'fd-btn-subtle' }));
    }
    modal.setFooter(...footerButtons);
    const content = fdEl('div', 'fd-printers');
    content.appendChild(fdEl('div', 'fd-dim fd-detail-loading', 'Loading printers\u2026'));
    modal.body.append(content);
    let data = null;
    let version = 0;
    let loading = false;

    const patchMeters = (overview, stale = false) => {
      const slots = new Map(overview.printers.flatMap(printer => [
        ...printer.external, ...printer.ams.flatMap(unit => unit.slots),
      ]).map(slot => [slot.pk, slot]));
      for (const card of content.querySelectorAll('[data-slot-pk]')) {
        fdSlotMeters.get(card)?.(slots.get(Number(card.dataset.slotPk)), overview.remaining_thresholds, stale);
      }
      const printers = new Map(overview.printers.map(printer => [printer.serial, printer]));
      for (const heading of content.querySelectorAll('[data-printer-observation]')) {
        const printer = printers.get(heading.dataset.printerObservation);
        if (printer) heading.textContent = this.printerObservation(printer);
      }
      const units = new Map(overview.printers.flatMap(printer => printer.ams).map(unit => [String(unit.pk), unit]));
      for (const note of content.querySelectorAll('[data-ams-observation]')) {
        const unit = units.get(note.dataset.amsObservation);
        if (unit) note.textContent = this.amsObservation(unit);
      }
      const tags = new Map(overview.unlinked.map(tag => [`${tag.namespace}:${tag.identifier}`, tag]));
      for (const note of content.querySelectorAll('[data-tag-observation]')) {
        const tag = tags.get(note.dataset.tagObservation);
        if (tag) note.textContent = this.tagObservation(tag);
      }
    };

    const render = () => {
      if (!modal.dialog.open || !data) return;
      if (content.querySelector('.fd-meter-pop:not([hidden])')) fdOpenMeterPopover?.();
      content.replaceChildren(this.printerLive(data, send));
      if (focusSlot != null) {
        const card = content.querySelector(`[data-slot-pk="${Number(focusSlot)}"]`);
        if (card) {
          card.classList.add('fd-slot-focus');
          card.scrollIntoView({ block: 'center' });
          card.focus({ preventScroll: true });
        } else {
          content.prepend(fdEl('div', 'fd-alert', 'That slot is no longer reported by a printer.'));
        }
        focusSlot = null;
      }
    };
    const load = async () => {
      const requestVersion = ++version;
      loading = true;
      try {
        const next = await fdFetch(`${FD_API}printers/`);
        if (requestVersion !== version || !modal.dialog.open) return;
        const meterOnly = data && fdOverviewMeterShape(data) === fdOverviewMeterShape(next);
        data = next;
        fdRememberPrinters(data);
        if (meterOnly) patchMeters(data);
        else render();
      } catch (error) {
        if (requestVersion !== version || !modal.dialog.open) return;
        if (!data) content.replaceChildren(fdInlineError(`Could not load printers: ${error.message}`));
        else {
          console.error('[FilamentDashboard] Could not refresh printer slots:', error);
          patchMeters(data, true);
        }
      } finally {
        if (requestVersion === version) loading = false;
      }
    };
    // Every printer change endpoint answers with the refreshed overview.
    const send = async (path, body, message) => {
      const next = await fdSend(`${FD_API}printers/${path}`, 'POST', body);
      version++;
      loading = false;
      data = next;
      fdRememberPrinters(data);
      render();
      if (message) fdToast(message);
      this.afterChange();
    };
    send.reload = load;
    await load();
    if (!modal.dialog.open) return;
    timer = setInterval(() => {
      const top = [...document.querySelectorAll('dialog.fd-modal[open]')].pop();
      if (!document.hidden && !loading && top === modal.dialog) load();
    }, 20000);
  }

  printerAlerts(container, data) {
    for (const problem of data.health?.problems || []) container.appendChild(fdEl('div', 'fd-alert fd-alert-orange', problem));
    if (data.printers.length && !data.auto_remaining) {
      container.appendChild(fdEl('div', 'fd-alert', 'Printer remaining estimates are off (plugin setting "Printer remaining estimates"). Slots and tags are still tracked.'));
    }
  }

  printerStatusBadge(printer) {
    const tones = { connected: 'fd-badge-green', connecting: 'fd-badge-blue', disabled: 'fd-badge-variant', unknown: 'fd-badge-variant' };
    const label = printer.enabled ? (printer.status || 'unknown').replace(/_/g, ' ') : 'disabled';
    return fdBadge(label, tones[printer.enabled ? printer.status : 'disabled'] || 'fd-badge-orange', printer.status_detail || undefined);
  }

  /**
   * Link for any reel placement ({slot, label}) that opens Printers on that slot.
   * Hovering or focusing it shows the printer's slots and their status.
   */
  slotLink(placement, { prefix = 'In ', className = '' } = {}) {
    const link = fdEl('button', `fd-slot-link ${className}`.trim(), `${prefix}${placement.label}`);
    link.type = 'button';
    link.setAttribute('aria-label', `Open ${placement.label} in Printers`);
    const actions = { statusBadge: printer => this.printerStatusBadge(printer), showReel: code => this.showReel(code) };
    link.addEventListener('mouseenter', () => fdSlotPopover.schedule(link, placement, actions));
    link.addEventListener('focus', () => fdSlotPopover.schedule(link, placement, actions));
    link.addEventListener('mouseleave', () => fdSlotPopover.scheduleHide());
    link.addEventListener('blur', () => fdSlotPopover.scheduleHide());
    link.addEventListener('click', event => {
      event.stopPropagation();
      fdSlotPopover.hide();
      this.showPrinters('live', placement.slot);
    });
    return link;
  }

  printerObservation(printer) {
    return [printer.model_label, printer.observed_at ? `updated ${fdDate(printer.observed_at, true)}` : 'no filament data yet']
      .filter(Boolean).join(' \u00b7 ');
  }

  amsObservation(unit) {
    return [
      unit.missing_since ? `not reporting since ${fdDate(unit.missing_since, true)}` : null,
      unit.name ? unit.kind_label : null,
      unit.humidity != null ? `${unit.humidity}% humidity` : null,
      unit.temperature != null ? `${fdNumber(unit.temperature, 1)} \u00b0C` : null,
    ].filter(Boolean).join(' \u00b7 ');
  }

  tagObservation(tag) {
    return [
      `Tag ${fdTagShort(tag.identifier)}`,
      tag.slot ? `${tag.in_slot ? 'in' : 'last seen in'} ${tag.slot}` : null,
      `seen ${fdDate(tag.last_seen_at, true)}`,
    ].filter(Boolean).join(' \u00b7 ');
  }

  printerLive(data, send) {
    const wrap = fdEl('div', 'fd-printer-live');
    this.printerAlerts(wrap, data);
    if (!data.printers.length) {
      wrap.appendChild(fdEl('div', 'fd-alert', data.is_staff
        ? 'No printers yet. Open Settings to approve the collector and add your printers.'
        : 'No printers have been set up yet. Ask staff to add them.'));
    }
    for (const printer of data.printers) {
      const card = fdEl('section', 'fd-section fd-printer');
      const head = fdEl('div', 'fd-section-head');
      head.appendChild(fdEl('h3', 'fd-section-title', printer.name));
      head.appendChild(this.printerStatusBadge(printer));
      const observation = fdEl('span', 'fd-section-help', this.printerObservation(printer));
      observation.dataset.printerObservation = printer.serial;
      head.appendChild(observation);
      card.appendChild(head);
      const units = fdEl('div', 'fd-ams-list');
      const unitBox = (title, slots, unit) => {
        const box = fdEl('div', 'fd-ams');
        const heading = fdEl('div', 'fd-ams-title');
        heading.appendChild(fdEl('strong', '', title));
        if (unit) {
          const note = fdEl('span', 'fd-dim', this.amsObservation(unit));
          note.dataset.amsObservation = unit.pk;
          heading.appendChild(note);
        }
        box.appendChild(heading);
        const grid = fdEl('div', 'fd-slots');
        for (const slot of slots) grid.appendChild(this.slotCard(slot, send, data.remaining_thresholds));
        box.appendChild(grid);
        units.appendChild(box);
      };
      for (const unit of printer.ams) {
        unitBox(unit.label, unit.slots, unit);
      }
      if (printer.external.length) unitBox('External spool', printer.external);
      if (!printer.ams.length && !printer.external.length) units.appendChild(fdEl('div', 'fd-dim fd-section-empty', 'No filament data reported yet.'));
      card.appendChild(units);
      wrap.appendChild(card);
    }

    if (data.unlinked.length) {
      const box = fdEl('section', 'fd-section');
      const head = fdEl('div', 'fd-section-head');
      head.appendChild(fdEl('h3', 'fd-section-title', 'Unlinked tags'));
      head.appendChild(fdEl('span', 'fd-section-count', String(data.unlinked.length)));
      head.appendChild(fdEl('span', 'fd-section-help', 'Bambu RFID tags seen in a printer but not linked to a reel ID'));
      box.appendChild(head);
      for (const tag of data.unlinked) {
        const row = fdEl('div', 'fd-item');
        row.appendChild(fdColourSwatch(fdSlotColors(tag.metadata)) || fdEl('span', 'fd-colour fd-colour-empty'));
        const info = fdEl('div', 'fd-item-info');
        info.appendChild(fdEl('div', 'fd-item-title', fdTagMaterial(tag.metadata) || 'Unknown filament'));
        const likely = fdLikely(tag.suggestions);
        if (likely) info.appendChild(likely);
        const observation = fdEl('div', 'fd-item-meta', this.tagObservation(tag));
        observation.dataset.tagObservation = `${tag.namespace}:${tag.identifier}`;
        info.appendChild(observation);
        row.appendChild(info);
        const actions = fdEl('div', 'fd-item-actions');
        actions.appendChild(fdButton('Link to reel\u2026', () => this.linkTagDialog(tag, send), { variant: 'fd-btn-sm fd-btn-primary' }));
        row.appendChild(actions);
        box.appendChild(row);
      }
      wrap.appendChild(box);
    }
    return wrap;
  }

  slotCard(slot, send, thresholds) {
    const card = fdEl('div', `fd-slot fd-slot-${slot.state}`);
    card.dataset.slotPk = slot.pk;
    card.tabIndex = -1;
    const top = fdEl('div', 'fd-slot-top');
    const live = slot.present && !['stale', 'unknown', 'excluded'].includes(slot.state);
    const reel = slot.reel || (slot.state === 'retired_conflict' ? slot.tag_reel : null);
    const reportedColour = live ? fdSlotHeaderColour(fdSlotColors(slot)) : null;
    const header = live && (reportedColour || fdSlotHeaderColour(slot.filament?.hex || slot.suggestions?.[0]?.hex));
    if (header) {
      top.style.background = header.background;
      top.style.color = header.foreground;
    }
    top.appendChild(fdEl('span', 'fd-slot-name', fdSlotName(slot)));
    if (slot.verified) top.appendChild(fdBadge('\u2713', 'fd-badge-green', 'Position verified by staff'));
    card.appendChild(top);
    card.appendChild(fdSlotStateBadge(slot));
    if (live) {
      card.appendChild(fdEl('div', 'fd-slot-material', fdTagMaterial(slot) || 'Unknown filament'));
      const likely = !reel && ['unlinked', 'no_identity'].includes(slot.state) ? fdLikely(slot.suggestions) : null;
      if (likely) card.appendChild(likely);
      let current = slot;
      let linked;
      let slotStale = false;
      let reelStale = false;
      const { widget, update } = fdRemainingFilament(fdSlotMeterState(slot, thresholds), { compact: true });
      card.appendChild(widget);
      const refresh = () => update(fdSlotMeterState(current, thresholds, linked), slotStale, reelStale);
      fdSlotMeters.set(card, (next, nextThresholds, stale) => {
        current = next;
        thresholds = nextThresholds;
        slotStale = stale;
        refresh();
      });
      const knownReel = slot.reel || slot.tag_reel;
      fdWatchRemaining(widget, knownReel?.status === 'active' ? knownReel.code : null, next => {
        if (next) linked = next;
        reelStale = !next;
        refresh();
      });
    }
    if (reel) {
      const filament = slot.filament || { name: reel.part_name };
      card.appendChild(fdFilamentItem({ ...filament, hex: filament.hex || fdParseHexColours(fdSlotColors(slot)).join(' + ') }));
      card.appendChild(fdReelPill(reel, { onClick: () => this.showReel(reel.code) }));
      if (slot.mismatch && live) {
        card.appendChild(fdBadge('Check reel', 'fd-badge-orange',
          `The printer reports ${fdTagMaterial(slot) || 'a filament'} in a different colour or type than ${reel.code} (${fdFilamentLabel(slot.mismatch)}). Check the label on the spool.`));
      }
    }
    if (slot.identity_pending) {
      card.appendChild(fdBadge('Tag not read', 'fd-badge-variant', 'The printer did not read the tag in the last report. The reel stays here unless the tag stays unreadable.'));
    }
    if (slot.reel && slot.location_mismatch) {
      card.appendChild(fdBadge('Stock elsewhere', 'fd-badge-orange',
        `${slot.reel.code}'s InvenTree stock is not in this slot's location (${slot.location?.path || ''}). Use "Move stock here" or move it in InvenTree.`));
    }
    if (slot.foreign_stock?.length) {
      const names = slot.foreign_stock.map(item => `${item.reel || `Stock #${item.pk}`} ${item.part_name}`).join('\n');
      card.appendChild(fdBadge(`${slot.foreign_stock.length} other stock here`, 'fd-badge-orange',
        `This slot's location also holds stock the printer does not report here:\n${names}\nUse the Needs shelving filter on the Reels tab for eligible stock.`));
    }
    const actions = fdEl('div', 'fd-slot-actions');
    if (slot.state === 'unlinked') {
      actions.appendChild(fdButton('Link\u2026', () => this.linkTagDialog({
        namespace: slot.identity.namespace, identifier: slot.identity.identifier, metadata: slot, slot: slot.label,
        suggestions: slot.suggestions,
      }, send), { variant: 'fd-btn-sm fd-btn-primary' }));
    } else if (slot.state === 'no_identity') {
      actions.appendChild(fdButton('Assign\u2026', () => this.assignSlotDialog(slot, send), { variant: 'fd-btn-sm' }));
    } else if (slot.state === 'retired_conflict' && slot.identity) {
      actions.appendChild(fdButton('Unlink tag\u2026', () => this.unlinkTagDialog(slot.identity, slot.tag_reel?.code, send), { variant: 'fd-btn-sm' }));
    }
    if (slot.reel_source === 'manual' && slot.reel) {
      actions.appendChild(fdAction('Clear', () => send(`slots/${slot.pk}/clear/`, {}, `Cleared ${slot.reel.code} from the slot`), { variant: 'fd-btn-sm fd-btn-subtle' }));
    }
    if (slot.reel && slot.location_mismatch) {
      actions.appendChild(fdAction('Move stock here', async () => {
        await fdSend(`${FD_API}reels/${encodeURIComponent(slot.reel.code)}/to-slot/`, 'POST', {});
        fdToast(`${slot.reel.code} moved into ${fdSlotName(slot)}`);
        await send.reload();
        this.afterChange();
      }, { variant: 'fd-btn-sm' }));
    }
    if (actions.childElementCount) card.appendChild(actions);
    return card;
  }

  suggestionPicker(suggestions, code, { onOpen, onRegister }) {
    if (!suggestions?.length) return null;
    const box = fdEl('div', 'fd-suggest');
    box.appendChild(fdEl('div', 'fd-suggest-title', 'Matching filaments'));
    box.appendChild(fdEl('div', 'fd-dim', 'From the colour and material the printer reports. Pick a reel ID or the stock the spool came from.'));
    const chips = [];
    const openedChoices = new Map();
    for (const match of suggestions) {
      const row = fdEl('div', 'fd-suggest-row');
      row.appendChild(fdFilamentItem(match, {
        href: `/web/part/${match.part}/details`,
        badge: fdBadge(match.close ? 'Close match' : 'Possible match', match.close ? 'fd-badge-green' : 'fd-badge-variant',
          `Colour difference ${match.distance} (ΔE; under 6 looks the same)`),
      }));
      const reels = fdEl('div', 'fd-suggest-reels');
      for (const reel of match.reels) {
        const chip = fdReelPill(reel, { action: 'Select', onClick: () => {
          code.value = reel.code;
          chips.forEach(other => other.classList.toggle('fd-chip-selected', other === chip));
          code.focus();
        } });
        chips.push(chip);
        reels.appendChild(chip);
      }
      reels.appendChild(fdButton('Open new reel\u2026', () => onOpen(match), {
        variant: 'fd-btn-sm fd-btn-subtle', title: `Open a sealed spool or refill of ${fdFilamentLabel(match)}, give it a new reel ID and link this tag to it`,
      }));
      row.appendChild(reels);
      openedChoices.set(match.part, row.appendChild(fdEl('div', 'fd-pick-variant')));
      box.appendChild(row);
    }
    const status = box.appendChild(fdEl('div', 'fd-dim', 'Checking for opened stock without a reel ID\u2026'));
    status.setAttribute('role', 'status');
    fdFetch(`${FD_API}reels/choices/`).then(({ groups }) => {
      if (!box.isConnected) return;
      for (const group of groups) {
        const choices = openedChoices.get(group.head);
        if (!choices) continue;
        for (const variant of group.variants) {
          for (const stock of variant.stock) {
            if (stock.state !== 'opened') continue;
            const button = fdButton('', () => onRegister(stock, group), { variant: 'fd-pick-item fd-suggest-stock' });
            const text = button.appendChild(fdEl('span', 'fd-suggest-stock-text'));
            text.appendChild(fdEl('span', '', `Assign ID to ${stock.part_name}\u2026`));
            text.appendChild(fdEl('span', 'fd-pick-meta', `${stock.location} \u00b7 Stock #${stock.pk}`));
            button.appendChild(fdEl('span', 'fd-pick-qty', fdQty(stock.quantity, stock.unit_bucket)));
            choices.appendChild(button);
          }
        }
        if (choices.childElementCount) choices.prepend(fdEl('div', 'fd-pick-vname', 'Opened stock without a reel ID'));
      }
      status.remove();
    }).catch(error => {
      status.replaceWith(fdInlineError(`Could not load opened stock: ${error.message}`));
    });
    return box;
  }

  linkTagDialog(tag, send) {
    const modal = fdModal({ title: 'Link tag to reel', subtitle: [fdTagMaterial(tag.metadata), `Tag ${fdTagShort(tag.identifier)}`].filter(Boolean).join(' \u00b7 ') });
    const form = fdEl('form', 'fd-form');
    form.appendChild(fdEl('p', 'fd-intro', `Enter the reel ID written on this spool${tag.slot ? ` (${tag.slot})` : ''}, or assign an ID to matching opened stock or a new spool or refill. From then on the printer keeps that reel's slot and remaining estimate up to date.`));
    const code = fdReelCodeInput();
    const onDone = (reel, action) => {
      modal.close();
      fdToast(`${action} ${reel.code} and linked the tag`);
      send.reload?.();
    };
    const picker = this.suggestionPicker(tag.suggestions, code, {
      onOpen: match => this.openReel(match.part, null, null, { tag, onDone: reel => onDone(reel, 'Opened') }),
      onRegister: (stock, group) => this.registerReel(stock, { parts: [], thumbnail: group.thumbnail }, {
        tag,
        onDone: reel => onDone(reel, 'Assigned'),
      }),
    });
    if (picker) form.appendChild(picker);
    else form.appendChild(fdEl('p', 'fd-dim', 'No filament matches the colour the printer reports. Assign a reel ID from the filament’s dashboard card, then enter it here.'));
    form.appendChild(fdField('Reel ID', code, FD_CODE_HELP));
    const error = fdErrorBox();
    form.appendChild(error);
    modal.body.appendChild(form);
    const submit = fdSubmit('Link', modal, error, async () => {
      if (!form.reportValidity()) return;
      const value = code.value.trim().toUpperCase();
      await send('tags/link/', { namespace: tag.namespace, identifier: tag.identifier, code: value }, `Linked tag to ${value}`);
      modal.close();
    });
    form.addEventListener('submit', event => { event.preventDefault(); submit.click(); });
    modal.setFooter(fdButton('Cancel', () => modal.close(), { variant: 'fd-btn-subtle' }), submit);
    code.focus();
  }

  assignSlotDialog(slot, send) {
    const modal = fdModal({ title: 'Assign reel to slot', subtitle: slot.label, width: 640 });
    const form = fdEl('form', 'fd-form');
    form.appendChild(fdEl('p', 'fd-intro', 'For spools without a Bambu RFID tag. The assignment stays until you clear it or the printer reports the slot empty. Remaining estimates are not taken from untagged spools.'));
    let mode = 'existing';
    let groups = null;
    let selectedStock = null;
    form.appendChild(fdEl('div', 'fd-code-picker')).appendChild(fdChoices(`fd-assign-${slot.pk}`, [
      { value: 'existing', label: 'Use an open reel', help: 'The spool already has a reel ID.' },
      { value: 'new', label: 'Generate a new reel ID', help: 'Choose the stock the spool came from.' },
    ], mode, next => {
      mode = next;
      sync();
      search.focus();
    }));

    const search = fdInput('search', { placeholder: 'Name, filament code, type or reel ID' });
    search.autocomplete = 'off';
    search.setAttribute('aria-label', 'Search filament');
    form.appendChild(search);
    const list = fdEl('div', 'fd-pick-list');
    list.appendChild(fdEl('div', 'fd-dim fd-pick-empty', 'Loading reels and stock\u2026'));
    form.appendChild(list);
    const code = fdReelCodeInput();
    const codeField = fdField('Reel ID', code, `Pick a reel above or type the ID on the spool. ${FD_CODE_HELP}`);
    form.appendChild(codeField);
    const error = fdErrorBox();
    form.appendChild(error);
    modal.body.appendChild(form);

    const rank = new Map((slot.suggestions || []).map((match, index) => [match.part, { index, match }]));
    const render = () => {
      if (!groups) return;
      const terms = search.value.toLowerCase().split(/\s+/).filter(Boolean);
      const view = this.slotChoiceList(groups, terms, mode, rank, slot, {
        code: code.value,
        stock: selectedStock?.stock.pk,
        onReel: reel => {
          code.value = reel.code;
          error.hidden = true;
          render();
        },
        onStock: (stock, group) => {
          selectedStock = { stock, group };
          error.hidden = true;
          render();
        },
      });
      list.replaceChildren(...view);
    };
    const sync = () => {
      codeField.hidden = mode !== 'existing';
      code.required = mode === 'existing';
      submit.textContent = mode === 'existing' ? 'Assign' : 'Continue\u2026';
      error.hidden = true;
      render();
    };
    search.addEventListener('input', fdDebounce(render, 150));
    search.addEventListener('keydown', event => {
      if (event.key !== 'Enter') return;
      event.preventDefault();
      const only = list.querySelectorAll('.fd-pick-item:not(:disabled, [aria-disabled="true"])');
      if (only.length === 1) only[0].click();
    });
    code.addEventListener('input', () => render());

    const submit = fdSubmit('Assign', modal, error, async () => {
      if (mode === 'existing') {
        if (!form.reportValidity()) return;
        const value = code.value.trim().toUpperCase();
        await send(`slots/${slot.pk}/assign/`, { code: value }, `Assigned ${value} to ${fdSlotName(slot)}`);
        modal.close();
        return;
      }
      if (!selectedStock) throw new Error('Choose the stock the new reel comes from.');
      const { stock, group } = selectedStock;
      const options = {
        slot,
        onDone: reel => {
          fdToast(`${stock.state === 'sealed' ? 'Opened' : 'Registered'} ${reel.code} and assigned it to ${fdSlotName(slot)}`);
          send.reload?.();
        },
      };
      modal.close();
      if (stock.state === 'sealed') this.openReel(group.head, stock.pk, stock.part, options);
      else this.registerReel(stock, { parts: [], thumbnail: group.thumbnail }, options);
    });
    form.addEventListener('submit', event => { event.preventDefault(); submit.click(); });
    modal.setFooter(fdButton('Cancel', () => modal.close(), { variant: 'fd-btn-subtle' }), submit);
    sync();
    search.focus();

    fdFetch(`${FD_API}reels/choices/`).then(data => {
      groups = data.groups;
      render();
    }).catch(err => {
      list.replaceChildren(fdInlineError(`Could not load reels: ${err.message}`));
    });
  }

  /**
   * Filament groups with their variants, filtered by every search term. In "existing" mode each variant lists its
   * open reels; in "new" mode it lists the sealed stock and opened stock without an ID that a new reel can come from.
   */
  slotChoiceList(groups, terms, mode, rank, slot, { code, stock: stockPk, onReel, onStock }) {
    const limit = 60;
    let shown = 0;
    let hidden = 0;
    const ordered = [...groups].sort((a, b) => (rank.get(a.head)?.index ?? Infinity) - (rank.get(b.head)?.index ?? Infinity));
    const blocks = [];
    for (const group of ordered) {
      const filament = group.filament || {};
      const label = fdFilamentLabel({ ...filament, name: group.name });
      const groupText = [label, group.name, group.IPN, filament.code, filament.type, filament.colour, filament.brand].join(' ');
      const variants = [];
      for (const variant of group.variants) {
        const variantText = `${groupText} ${variant.name} ${variant.IPN} ${fdKindLabel(variant.kind)}`.toLowerCase();
        const entries = mode === 'existing' ? variant.reels : variant.stock;
        const matches = entries.filter(entry => {
          const own = mode === 'existing' ? `${entry.code} ${entry.location}` : `${entry.location} stock #${entry.pk} ${entry.state}`;
          return terms.every(term => `${variantText} ${own.toLowerCase()}`.includes(term));
        });
        if (!matches.length) continue;
        const box = fdEl('div', 'fd-pick-variant');
        const head = fdEl('div', 'fd-pick-vname');
        head.appendChild(fdBadge(fdKindLabel(variant.kind), variant.kind === 'spool' ? 'fd-badge-blue' : 'fd-badge-variant'));
        head.appendChild(fdEl('span', '', variant.name));
        box.appendChild(head);
        const items = fdEl('div', 'fd-pick-items');
        for (const entry of matches) {
          if (shown >= limit) {
            hidden += 1;
            continue;
          }
          shown += 1;
          items.appendChild(mode === 'existing'
            ? this.slotReelItem(entry, slot, code, onReel)
            : this.slotStockItem(entry, stockPk, () => onStock(entry, group)));
        }
        if (items.childElementCount) {
          box.appendChild(items);
          variants.push(box);
        }
      }
      if (!variants.length) continue;
      const block = fdEl('div', 'fd-pick-group');
      const match = rank.get(group.head)?.match;
      block.appendChild(fdFilamentItem({ ...filament, name: group.name, thumbnail: group.thumbnail }, {
        detail: label !== group.name ? group.name : null,
        badge: match && fdBadge(match.close ? 'Close match' : 'Possible match', match.close ? 'fd-badge-green' : 'fd-badge-variant',
          'Matches the colour and material the printer reports'),
      }));
      block.append(...variants);
      blocks.push(block);
    }
    if (!blocks.length) {
      const what = mode === 'existing' ? 'open reels' : 'sealed or unidentified stock';
      blocks.push(fdEl('div', 'fd-dim fd-pick-empty', terms.length ? `No ${what} match \u201c${terms.join(' ')}\u201d.` : `There are no ${what} in the filament category.`));
    }
    if (hidden) blocks.push(fdEl('div', 'fd-dim fd-pick-empty', `${hidden} more not shown. Refine the search.`));
    return blocks;
  }

  slotReelItem(reel, slot, code, onPick) {
    const elsewhere = reel.placement && reel.placement.slot !== slot.pk ? reel.placement : null;
    const blocked = elsewhere?.source === 'rfid';
    const selected = reel.code === String(code || '').trim().toUpperCase();
    const button = fdButton('', () => { if (!blocked) onPick(reel); }, {
      variant: `fd-pick-item${selected ? ' fd-pick-on' : ''}`,
    });
    if (blocked) button.setAttribute('aria-disabled', 'true');
    button.setAttribute('aria-pressed', String(selected));
    button.appendChild(fdReelPill(reel, { within: button }));
    const remaining = reel.remaining != null ? `${fdNumber(reel.remaining, 0)}% left` : null;
    const where = elsewhere ? `${elsewhere.source === 'rfid' ? 'In' : 'Assigned to'} ${elsewhere.label}` : (reel.tagged ? 'RFID linked' : null);
    button.appendChild(fdEl('span', 'fd-pick-meta', [reel.location || 'No location', remaining, where].filter(Boolean).join(' \u00b7 ')));
    return button;
  }

  slotStockItem(stock, selectedPk, onPick) {
    const selected = stock.pk === selectedPk;
    const button = fdButton('', onPick, { variant: `fd-pick-item${selected ? ' fd-pick-on' : ''}` });
    button.type = 'button';
    button.setAttribute('role', 'radio');
    button.setAttribute('aria-checked', String(selected));
    button.appendChild(fdBadge(stock.state === 'sealed' ? 'Sealed' : 'Opened, no ID', stock.state === 'sealed' ? 'fd-badge-green' : 'fd-badge-yellow',
      stock.state === 'sealed' ? 'Opens one package and gives it a new reel ID' : 'Gives one opened package a new reel ID, splitting it off when the entry holds more'));
    button.appendChild(fdEl('span', 'fd-pick-meta', `${stock.location || 'No location'} \u00b7 Stock #${stock.pk}`));
    button.appendChild(fdEl('span', 'fd-pick-qty', fdQty(stock.quantity, stock.unit_bucket)));
    return button;
  }

  unlinkTagDialog(tag, code, send) {
    const modal = fdModal({ title: 'Unlink tag', subtitle: `Tag ${fdTagShort(tag.identifier)}` });
    const form = fdEl('form', 'fd-form');
    if (code) form.appendChild(fdEl('div')).appendChild(fdReelPill({ code }));
    form.appendChild(fdEl('p', 'fd-intro', `The tag stops updating ${code || 'the reel'} and appears under Unlinked tags the next time a printer reads it, so it can be linked to another reel.`));
    const reason = fdInput('textarea', { required: true, maxLength: 500, placeholder: 'e.g. Refill reused on an old spool' });
    reason.rows = 2;
    form.appendChild(fdField('Reason', reason));
    const error = fdErrorBox();
    form.appendChild(error);
    modal.body.appendChild(form);
    const submit = fdSubmit('Unlink', modal, error, async () => {
      if (!form.reportValidity()) return;
      await send('tags/unlink/', { namespace: tag.namespace, identifier: tag.identifier, reason: reason.value.trim() }, 'Tag unlinked');
      modal.close();
    }, 'fd-btn-danger');
    form.addEventListener('submit', event => { event.preventDefault(); submit.click(); });
    modal.setFooter(fdButton('Cancel', () => modal.close(), { variant: 'fd-btn-subtle' }), submit);
    reason.focus();
  }

  printerSettings(data, send, { includeCollector = true, includeEvents = true } = {}) {
    const wrap = fdEl('div', 'fd-printer-settings');
    const section = (title, help, ...headButtons) => {
      const box = fdEl('section', 'fd-section');
      const head = fdEl('div', 'fd-section-head');
      head.appendChild(fdEl('h3', 'fd-section-title', title));
      if (help) head.appendChild(fdEl('span', 'fd-section-help', help));
      for (const button of headButtons) head.appendChild(button);
      box.appendChild(head);
      wrap.appendChild(box);
      return box;
    };
    const padded = (box, ...children) => {
      const inner = fdEl('div', 'fd-section-body');
      inner.append(...children);
      box.appendChild(inner);
      return inner;
    };

    if (includeCollector) {
      const collector = data.collector;
      const cbox = section('Collector', 'The collector container keeps the printer connections');
      const cbody = padded(cbox);
      if (!collector.user_configured) {
        cbody.appendChild(fdEl('div', 'fd-alert fd-alert-yellow', 'Choose the "Printer collector user" in the plugin settings, create an API token for that user and give it to the collector container (see the README).'));
      }
      if (collector.pending) {
        const alert = fdEl('div', 'fd-alert fd-alert-yellow');
        alert.appendChild(fdEl('strong', '', 'A collector is waiting for approval'));
        alert.appendChild(fdEl('div', '', `Compare this fingerprint with the one in the collector log before approving${collector.pending.version ? ` (collector ${collector.pending.version})` : ''}:`));
        alert.appendChild(fdEl('code', 'fd-mono fd-fingerprint', fdFingerprint(collector.pending.fingerprint)));
        const buttons = fdEl('div', 'fd-modal-actions');
        buttons.appendChild(fdAction('Approve', () => send('collector/approve/', { fingerprint: collector.pending.fingerprint }, 'Collector approved'), { variant: 'fd-btn-primary fd-btn-sm' }));
        buttons.appendChild(fdAction('Reject', () => {
          if (!window.confirm('Reject this collector key?')) return null;
          return send('collector/revoke/', { fingerprint: collector.pending.fingerprint }, 'Collector key rejected');
        }, { variant: 'fd-btn-subtle fd-btn-sm' }));
        alert.appendChild(buttons);
        cbody.appendChild(alert);
      }
      if (collector.approved) {
        const key = collector.approved;
        const facts = fdEl('dl', 'fd-facts');
        const fact = (label, value) => { facts.append(fdEl('dt', '', label), fdEl('dd', '', value)); };
        fact('Fingerprint', fdFingerprint(key.fingerprint));
        fact('Approved', `${fdDate(key.approved_at, true)}${key.by ? ` by ${key.by}` : ''}`);
        fact('Last contact', key.last_seen_at ? fdDate(key.last_seen_at, true) : 'Never');
        fact('Version', key.version || '\u2014');
        fact('Undelivered updates', String(key.heartbeat?.queue_depth ?? 0));
        if (key.heartbeat?.discovery) fact('Discovery', String(key.heartbeat.discovery));
        cbody.appendChild(facts);
        cbody.appendChild(fdAction('Revoke key\u2026', () => {
          if (!window.confirm('Revoke the collector key? Printer connections stop and every access code must be entered again after a new key is approved.')) return null;
          return send('collector/revoke/', { fingerprint: key.fingerprint }, 'Collector key revoked');
        }, { variant: 'fd-btn-sm fd-btn-danger-subtle' }));
      } else if (!collector.pending) {
        cbody.appendChild(fdEl('div', 'fd-dim', 'No collector has enrolled yet. Start it with: docker compose --profile bambu up -d bambu-collector'));
      }
    }

    if (data.discovered.length) {
      const box = section('Found on the network', 'Printers announcing themselves to the collector');
      for (const found of data.discovered) {
        const row = fdEl('div', 'fd-item');
        const info = fdEl('div', 'fd-item-info');
        info.appendChild(fdEl('div', 'fd-item-title', found.name || found.serial));
        info.appendChild(fdEl('div', 'fd-item-meta', [found.model_label, found.host, found.serial, found.firmware && `firmware ${found.firmware}`, `seen ${fdDate(found.last_seen_at, true)}`].filter(Boolean).join(' \u00b7 ')));
        row.appendChild(info);
        const actions = fdEl('div', 'fd-item-actions');
        actions.appendChild(fdButton('Add\u2026', () => this.printerDialog(send, null, found), { variant: 'fd-btn-sm fd-btn-primary' }));
        actions.appendChild(fdAction('Dismiss', () => send(`discovered/${encodeURIComponent(found.serial)}/dismiss/`, {}), { variant: 'fd-btn-sm fd-btn-subtle' }));
        row.appendChild(actions);
        box.appendChild(row);
      }
    }

    if (data.slot_locations) {
      const box = section('Stock locations', 'Printer, AMS and slot locations under the opened filament location');
      const lbody = padded(box);
      lbody.appendChild(fdEl('p', 'fd-intro', 'Sync creates any missing printer locations, moves loaded reels into their slots, and moves loose opened stock and reels no longer in a printer to the Unloaded location. Preview first to see what would change.'));
      const result = fdEl('div');
      const run = dryRun => async () => {
        const out = await fdSend(`${FD_API}printers/locations/sync/`, 'POST', { dry_run: dryRun });
        result.replaceChildren();
        const list = fdEl('ul', 'fd-plain-list');
        for (const action of out.actions) list.appendChild(fdEl('li', '', action.text));
        if (!out.actions.length) list.appendChild(fdEl('li', 'fd-dim', 'Everything is already in place.'));
        result.append(fdEl('strong', '', dryRun ? 'Sync would:' : 'Sync done:'), list);
        if (!dryRun) {
          fdToast(`Locations synced (${fdPlural(out.actions.length, 'change')})`);
          this.locations = null;
          await send.reload();
          this.afterChange();
        }
      };
      const buttons = fdEl('div', 'fd-modal-actions');
      buttons.appendChild(fdAction('Preview sync', run(true), { variant: 'fd-btn-sm' }));
      buttons.appendChild(fdAction('Sync now', run(false), { variant: 'fd-btn-sm fd-btn-primary' }));
      lbody.append(buttons, result);
    }

    const pbox = section('Printers', null, fdButton('Add printer\u2026', () => this.printerDialog(send), { variant: 'fd-btn-sm' }));
    if (!data.printers.length) padded(pbox, fdEl('div', 'fd-dim', 'No printers yet. Add one from the discovered list or by serial number.'));
    for (const printer of data.printers) pbox.appendChild(this.printerSettingsRow(printer, send));

    if (data.detached_ams?.length) {
      const box = section('Other AMS units', 'Retired units, or units last seen on a removed printer');
      for (const unit of data.detached_ams) box.appendChild(this.amsSettingsRow(unit, send));
    }

    if (includeEvents && data.events?.length) {
      const box = section('Recent printer activity');
      const list = fdEl('ol', 'fd-timeline');
      for (const item of data.events) {
        const entry = fdEl('li');
        entry.appendChild(fdEl('div', 'fd-timeline-title', item.message || item.kind));
        entry.appendChild(fdEl('div', 'fd-dim', `${fdDate(item.at, true)}${item.by ? ` \u00b7 ${item.by}` : ''}${item.audit ? ' \u00b7 audit' : ''}`));
        list.appendChild(entry);
      }
      padded(box, list);
    }
    return wrap;
  }

  printerSettingsRow(printer, send) {
    const row = fdEl('div', 'fd-printer-row');
    const top = fdEl('div', 'fd-item');
    const info = fdEl('div', 'fd-item-info');
    const title = fdEl('div', 'fd-item-title', printer.name);
    title.appendChild(this.printerStatusBadge(printer));
    info.appendChild(title);
    info.appendChild(fdEl('div', 'fd-item-meta', [printer.model_label, printer.host || 'no address', printer.serial, printer.firmware && `firmware ${printer.firmware}`].filter(Boolean).join(' \u00b7 ')));
    if (printer.location) info.appendChild(fdEl('div', 'fd-item-meta', `Stock location: ${printer.location.path}${printer.location.managed ? '' : ' (set by hand)'}`));
    const badges = fdEl('div', 'fd-pills fd-pills-left');
    const code = { set: ['Access code set', 'fd-badge-green'], stale: ['Access code needs re-entering', 'fd-badge-orange'], missing: ['No access code', 'fd-badge-orange'] }[printer.access_code];
    if (code) badges.appendChild(fdBadge(code[0], code[1], printer.access_code_set_at ? `Set ${fdDate(printer.access_code_set_at, true)}` : undefined));
    if (printer.tls?.pinned) badges.appendChild(fdBadge('Certificate trusted', 'fd-badge-green', `SHA-256 ${printer.tls.pinned.sha256}`));
    else if (!printer.tls?.offered) badges.appendChild(fdBadge('Certificate not seen yet', 'fd-badge-variant'));
    info.appendChild(badges);
    top.appendChild(info);
    const actions = fdEl('div', 'fd-item-actions');
    actions.appendChild(fdButton('Edit\u2026', () => this.printerDialog(send, printer), { variant: 'fd-btn-sm' }));
    actions.appendChild(fdAction('Test', () => send(`${encodeURIComponent(printer.serial)}/test/`, {}, 'Connection test requested'), {
      variant: 'fd-btn-sm', disabled: !printer.enabled, title: 'Ask the collector to reconnect and report the result',
    }));
    actions.appendChild(fdAction('Remove', () => {
      if (!window.confirm(`Remove ${printer.name}? Its slots stop updating reels. Linked tags are kept.`)) return null;
      return send(`${encodeURIComponent(printer.serial)}/delete/`, {}, `Removed ${printer.name}`);
    }, { variant: 'fd-btn-sm fd-btn-danger-subtle' }));
    top.appendChild(actions);
    row.appendChild(top);

    const offered = printer.tls?.offered;
    if (offered) {
      const alert = fdEl('div', `fd-alert ${offered.subject_matches ? 'fd-alert-yellow' : 'fd-alert-red'} fd-cert`);
      alert.appendChild(fdEl('strong', '', printer.tls.pinned ? 'The printer presented a different certificate' : 'Trust this printer\u2019s certificate?'));
      alert.appendChild(fdEl('div', '', printer.tls.pinned
        ? 'This happens after a factory reset or board replacement, but can also mean another device is answering at this address. Only trust it if you expected the change.'
        : 'The collector reads the certificate before sending the access code. Trusting it pins this exact certificate.'));
      const facts = fdEl('dl', 'fd-facts');
      facts.append(fdEl('dt', '', 'Subject'), fdEl('dd', '', offered.subject || '\u2014'));
      facts.append(fdEl('dt', '', 'Issuer'), fdEl('dd', '', offered.issuer || '\u2014'));
      facts.append(fdEl('dt', '', 'SHA-256'), fdEl('dd', 'fd-mono fd-fingerprint', fdFingerprint(offered.sha256)));
      facts.append(fdEl('dt', '', 'Seen'), fdEl('dd', '', fdDate(offered.at, true)));
      alert.appendChild(facts);
      if (!offered.subject_matches) alert.appendChild(fdEl('div', '', `Warning: the certificate subject does not match the serial number ${printer.serial}.`));
      alert.appendChild(fdAction('Trust certificate', () => send(`${encodeURIComponent(printer.serial)}/certificate/`, { sha256: offered.sha256 }, 'Certificate trusted'), { variant: 'fd-btn-sm fd-btn-primary' }));
      row.appendChild(alert);
    }
    for (const unit of printer.ams) row.appendChild(this.amsSettingsRow(unit, send));
    if (printer.external.length) {
      const ext = fdEl('div', 'fd-ams-settings');
      ext.appendChild(fdEl('div', 'fd-ams-title', 'External spool'));
      const chips = fdEl('div', 'fd-chips');
      for (const slot of printer.external) chips.appendChild(this.slotSettingsChip(slot, send));
      ext.appendChild(chips);
      row.appendChild(ext);
    }
    return row;
  }

  amsSettingsRow(unit, send) {
    const box = fdEl('div', 'fd-ams-settings');
    const head = fdEl('div', 'fd-ams-title');
    head.appendChild(fdEl('strong', '', unit.label));
    head.appendChild(fdEl('span', 'fd-dim', [
      unit.kind_label, unit.serial ? `S/N ${unit.serial}` : 'no serial reported',
      unit.printer_name && unit.retired ? `on ${unit.printer_name}` : null,
      unit.retired ? 'retired' : null, unit.position_identified ? null : 'position not identified',
      unit.missing_since ? `not reporting since ${fdDate(unit.missing_since, true)}` : null,
    ].filter(Boolean).join(' \u00b7 ')));
    head.appendChild(fdButton('Edit\u2026', () => this.amsDialog(unit, send), { variant: 'fd-btn-sm fd-btn-subtle' }));
    box.appendChild(head);
    if (unit.slots.length) {
      const chips = fdEl('div', 'fd-chips');
      for (const slot of unit.slots) chips.appendChild(this.slotSettingsChip(slot, send));
      box.appendChild(chips);
    }
    return box;
  }

  slotSettingsChip(slot, send) {
    const chip = fdButton(fdSlotName(slot), () => this.slotDialog(slot, send), { variant: 'fd-chip', title: `${slot.label} \u2013 rename, verify or exclude` });
    if (slot.verified) chip.appendChild(fdEl('span', 'fd-text-green', ' \u2713'));
    if (slot.excluded) chip.appendChild(fdEl('span', 'fd-dim', ' (not tracked)'));
    return chip;
  }

  printerDialog(send, printer = null, found = null) {
    const editing = Boolean(printer);
    const modal = fdModal({ title: editing ? `Edit ${printer.name}` : 'Add printer', subtitle: editing ? printer.serial : (found ? `${found.model_label || ''} ${found.serial}`.trim() : '') });
    const form = fdEl('form', 'fd-form');
    const serial = fdInput('text', { required: true, maxLength: 40, value: found?.serial || '', placeholder: 'e.g. 00M09A123456789' });
    serial.autocomplete = 'off';
    if (!editing) form.appendChild(fdField('Serial number', serial, 'Shown on the printer under Settings \u203a Device.'));
    const name = fdInput('text', { maxLength: 100, value: printer?.name || found?.name || '', placeholder: 'e.g. X1C bay 1' });
    form.appendChild(fdField('Name', name));
    const host = fdInput('text', { required: true, maxLength: 255, value: printer?.host || found?.host || '', placeholder: 'IP address or host name' });
    form.appendChild(fdField('Address', host, 'Give the printer a fixed IP (DHCP reservation). The collector needs TCP 8883 to it.'));
    const access = fdInput('password', { maxLength: 32, required: !editing, placeholder: editing ? 'Leave blank to keep the current code' : '8-character code' });
    access.autocomplete = 'new-password';
    form.appendChild(fdField('Access code', access, 'Shown on the printer\u2019s network/LAN settings screen. It is encrypted for the collector and cannot be read back.'));
    let enabled = null;
    if (editing) {
      enabled = fdInput('checkbox');
      enabled.className = 'fd-check';
      enabled.checked = printer.enabled;
      const toggle = fdEl('label', 'fd-toggle');
      toggle.append(enabled, document.createTextNode('Connect to this printer'));
      form.appendChild(toggle);
    }
    const error = fdErrorBox();
    form.appendChild(error);
    modal.body.appendChild(form);
    const submit = fdSubmit(editing ? 'Save' : 'Add printer', modal, error, async () => {
      if (!form.reportValidity()) return;
      const body = { name: name.value.trim(), host: host.value.trim() };
      if (access.value) body.access_code = access.value;
      if (editing) {
        body.enabled = enabled.checked;
        await send(`${encodeURIComponent(printer.serial)}/`, body, 'Printer saved');
      } else {
        body.serial = serial.value.trim().toUpperCase();
        if (found?.model) body.model = found.model;
        await send('add/', body, 'Printer added. Trust its certificate once the collector has read it.');
      }
      modal.close();
    });
    form.addEventListener('submit', event => { event.preventDefault(); submit.click(); });
    modal.setFooter(fdButton('Cancel', () => modal.close(), { variant: 'fd-btn-subtle' }), submit);
    (editing ? name : (found ? access : serial)).focus();
  }

  amsDialog(unit, send) {
    const modal = fdModal({ title: `Edit ${unit.label}`, subtitle: [unit.kind_label, unit.serial].filter(Boolean).join(' \u00b7 ') });
    const form = fdEl('form', 'fd-form');
    const name = fdInput('text', { maxLength: 100, value: unit.name || '', placeholder: unit.kind_label });
    form.appendChild(fdField('Name', name, 'Shown in slot labels, e.g. "Left AMS".'));
    const retired = fdInput('checkbox');
    retired.className = 'fd-check';
    retired.checked = unit.retired;
    const toggle = fdEl('label', 'fd-toggle');
    toggle.append(retired, document.createTextNode('Retired (hide it; it comes back if a printer reports it again)'));
    form.appendChild(toggle);
    const error = fdErrorBox();
    form.appendChild(error);
    modal.body.appendChild(form);
    const submit = fdSubmit('Save', modal, error, async () => {
      await send(`ams/${unit.pk}/`, { name: name.value.trim(), retired: retired.checked }, 'AMS saved');
      modal.close();
    });
    form.addEventListener('submit', event => { event.preventDefault(); submit.click(); });
    modal.setFooter(fdButton('Cancel', () => modal.close(), { variant: 'fd-btn-subtle' }), submit);
  }

  slotDialog(slot, send) {
    const modal = fdModal({ title: `Edit ${fdSlotName(slot)}`, subtitle: slot.label });
    const form = fdEl('form', 'fd-form');
    const name = fdInput('text', { maxLength: 100, value: slot.name || '' });
    form.appendChild(fdField('Name', name, 'Optional, e.g. "Support material".'));
    const check = (label, value) => {
      const box = fdInput('checkbox');
      box.className = 'fd-check';
      box.checked = value;
      const toggle = fdEl('label', 'fd-toggle');
      toggle.append(box, document.createTextNode(label));
      form.appendChild(toggle);
      return box;
    };
    const verified = check('Position verified (I checked this slot number matches the physical slot)', slot.verified);
    const excluded = check('Do not track this slot (ignore its tags and estimates)', slot.excluded);
    const AUTO = 'auto';
    const location = fdSelect([[AUTO, slot.location?.managed !== false && slot.location
      ? `Automatic (${slot.location.path})` : 'Automatic']], slot.location?.managed === false ? String(slot.location.pk) : AUTO);
    form.appendChild(fdField('Stock location', location, 'Where InvenTree keeps the stock of the reel loaded here. Automatic keeps it under Printers.'));
    this.loadLocations().then(rows => {
      for (const row of rows) {
        const option = document.createElement('option');
        option.value = String(row.pk);
        option.textContent = row.name;
        location.appendChild(option);
      }
      if (slot.location?.managed === false) location.value = String(slot.location.pk);
    }).catch(() => {});
    const error = fdErrorBox();
    form.appendChild(error);
    modal.body.appendChild(form);
    const submit = fdSubmit('Save', modal, error, async () => {
      const body = { name: name.value.trim(), verified: verified.checked, excluded: excluded.checked };
      const wasManual = slot.location?.managed === false;
      if (location.value === AUTO) {
        if (wasManual) body.location_reset = true;
      } else if (!wasManual || String(slot.location.pk) !== location.value) {
        body.location = Number(location.value);
      }
      await send(`slots/${slot.pk}/`, body, 'Slot saved');
      modal.close();
    });
    form.addEventListener('submit', event => { event.preventDefault(); submit.click(); });
    modal.setFooter(fdButton('Cancel', () => modal.close(), { variant: 'fd-btn-subtle' }), submit);
  }

  // ── Shelving ───────────────────────────────────────────────────────────────

  /** Reel dialog alert: shelve a reel that left its printer, or move stock back into its slot. */
  shelvingAlert(reel, modal) {
    const shelving = reel.shelving;
    if (!shelving || reel.status !== 'active') return null;
    const reopen = async () => { modal.close(); await this.showReel(reel.code); };
    if (shelving.slot_mismatch) {
      const alert = fdEl('div', 'fd-alert fd-alert-orange');
      alert.appendChild(fdEl('strong', '', 'Stock is not in its printer slot'));
      alert.appendChild(fdEl('div', '', `The printer reports this reel in a slot, but its InvenTree stock is in ${reel.stock?.location || 'another location'}.`));
      alert.appendChild(fdAction('Move stock to the slot', async () => {
        await fdSend(`${FD_API}reels/${encodeURIComponent(reel.code)}/to-slot/`, 'POST', {});
        fdToast(`${reel.code} moved back to its slot`);
        await this.afterChange();
        await reopen();
      }, { variant: 'fd-btn-sm' }));
      return alert;
    }
    if (!shelving.needed) return null;
    const alert = fdEl('div', 'fd-alert fd-alert-red');
    alert.appendChild(fdEl('strong', '', 'Needs shelving'));
    alert.appendChild(fdEl('div', '', `${fdShelvingText(shelving)}. Put the spool on a shelf and record where.`));
    const buttons = fdEl('div', 'fd-modal-actions');
    if (shelving.home) {
      buttons.appendChild(fdAction(`Shelve to ${shelving.home.name}`, () => {
        if (!reel.has_telemetry) return this.shelveWithRemainingPrompt(reel, shelving.home, reopen);
        return this.shelve([reel.code], [], shelving.home.pk, reopen);
      }, { variant: 'fd-btn-sm fd-btn-primary' }));
    }
    buttons.appendChild(fdButton('Choose shelf\u2026', () => {
      for (const dialog of [...document.querySelectorAll('dialog.fd-modal[open]')].reverse()) dialog.close();
      this.showReelInventory('shelving', reel.code);
    }, { variant: 'fd-btn-sm' }));
    alert.appendChild(buttons);
    return alert;
  }

  async shelve(codes, stockItems, location, onDone) {
    const result = await fdSend(`${FD_API}shelving/shelve/`, 'POST', { reels: codes, stock_items: stockItems, location });
    fdToast(`Shelved ${fdPlural(result.moved.length + result.unchanged.length, 'item')} in ${result.location.name}`);
    await this.afterChange();
    await onDone?.();
  }

  shelveWithRemainingPrompt(reel, destination, onDone) {
    const modal = this.reelModal(reel, 'Shelve reel (confirm remaining)');
    const form = fdEl('form', 'fd-form');
    form.appendChild(fdEl('p', 'fd-intro', `This reel has no live printer telemetry. Confirm how much is left before shelving to ${destination.name}, retire it if empty, or skip to leave remaining unknown.`));
    const isKg = reel.reading_mode === 'kg';
    const input = fdInput('number', {
      step: isKg ? '0.01' : '1',
      min: '0',
      max: isKg ? String(reel.registered_quantity) : '100',
      placeholder: isKg ? `0\u2013${fdNumber(reel.registered_quantity)} kg` : '0\u2013100%',
    });
    form.appendChild(fdField(isKg ? 'Remaining kg' : 'Remaining %', input, 'Leave blank to skip without changing remaining.'));
    const error = fdErrorBox();
    form.appendChild(error);
    modal.body.appendChild(form);
    const submit = fdSubmit('Save & shelve', modal, error, async () => {
      if (input.value !== '') {
        await fdSend(`${FD_API}reels/${reel.code}/remaining/`, 'POST', { value: input.value });
      }
      await this.shelve([reel.code], [], destination.pk, onDone);
      modal.close();
    });
    const retireBtn = fdButton('Retire (depleted)', () => { modal.close(); this.retireReel(reel, onDone); }, { variant: 'fd-btn-danger-subtle' });
    const skipBtn = fdButton('Skip / leave unknown', async () => {
      try {
        await this.shelve([reel.code], [], destination.pk, onDone);
        modal.close();
      } catch (err) {
        error.textContent = err.message;
        error.hidden = false;
      }
    }, { variant: 'fd-btn-subtle' });
    form.addEventListener('submit', event => { event.preventDefault(); submit.click(); });
    modal.setFooter(retireBtn, skipBtn, submit);
  }

  getLastShelf(shelves) {
    let value = this.reels.lastShelf;
    if (!value) {
      try { value = sessionStorage.getItem(FD_LAST_SHELF_KEY) || ''; } catch { value = ''; }
      if (value) this.reels.lastShelf = value;
    }
    return value && shelves.some(row => String(row.pk) === value) ? value : '';
  }

  setLastShelf(value) {
    const next = value ? String(value) : '';
    this.reels.lastShelf = next;
    try {
      if (next) sessionStorage.setItem(FD_LAST_SHELF_KEY, next);
      else sessionStorage.removeItem(FD_LAST_SHELF_KEY);
    } catch { /* storage unavailable */ }
  }

  renderShelvingTools(shelvingData) {
    const tools = this.shelvingTools;
    const dock = this.shelvingDock;
    const picked = this.reels.picked;
    const entries = [];
    const groupChecks = new Map();
    let saving = false;

    if (!shelvingData.shelves.length) {
      tools.appendChild(fdEl('div', 'fd-alert fd-alert-yellow', 'No shelves yet. Create a shelf inside the opened filament location, outside Printers and Unloaded.'));
    }

    const bar = fdEl('div', 'fd-shelving-bar');
    const selectAllWrap = fdEl('label', 'fd-shelving-select-all');
    const selectAll = fdInput('checkbox');
    selectAll.className = 'fd-check';
    const selectAllLabel = fdEl('span', '', 'Select all');
    selectAllWrap.append(selectAll, selectAllLabel);
    selectAll.addEventListener('change', () => {
      if (selectAll.checked) {
        for (const entry of entries) picked.add(entry.key);
      } else {
        picked.clear();
      }
      sync();
    });
    bar.append(
      selectAllWrap,
      fdEl('span', 'fd-dim fd-shelving-hint', 'Select items to shelve together, or use Shelve\u2026 on any row'),
    );
    const onShelfCreated = made => {
      if (!shelvingData.shelves.some(row => row.pk === made.pk)) {
        shelvingData.shelves.push({ pk: made.pk, name: made.name, path: made.path });
      }
      if (!shelvingData.parents.some(row => row.pk === made.pk)) {
        shelvingData.parents.push({ pk: made.pk, name: made.name, path: made.path });
      }
      this.setLastShelf(String(made.pk));
      if (!shelf.isConnected) {
        if (this.tab === 'reels' && this.reels.status === 'shelving') this.loadReels();
        return;
      }
      if (![...shelf.options].some(option => option.value === String(made.pk))) {
        shelf.add(new Option(made.path, String(made.pk)));
      }
      shelf.value = String(made.pk);
      tools.querySelector('.fd-alert-yellow')?.remove();
      sync();
    };
    if (shelvingData.parents.length) {
      bar.appendChild(fdButton('+ New shelf', () => this.newShelfModal(shelvingData, onShelfCreated), { variant: 'fd-btn-sm' }));
    }
    tools.appendChild(bar);

    const form = fdEl('form', 'fd-shelving-dock-inner');
    const selection = fdEl('div', 'fd-dock-selection');
    const countEl = fdEl('span', 'fd-dock-count', '0 selected');
    const clearBtn = fdButton('Clear', () => { picked.clear(); sync(); }, { variant: 'fd-btn-sm fd-btn-subtle' });
    selection.append(countEl, clearBtn);

    const shelf = fdSelect(
      [['', 'Choose a shelf\u2026'], ...shelvingData.shelves.map(row => [String(row.pk), row.path])],
      this.getLastShelf(shelvingData.shelves),
    );
    shelf.classList.add('fd-dock-select');
    shelf.setAttribute('aria-label', 'Shelve selected in');
    shelf.addEventListener('change', () => {
      this.setLastShelf(shelf.value);
      sync();
    });

    const submit = fdEl('button', 'fd-btn fd-btn-primary', 'Shelve selected');
    submit.type = 'submit';

    const error = fdErrorBox();
    error.classList.add('fd-dock-error');

    const sync = () => {
      for (const { key, checkbox, row } of entries) {
        const on = picked.has(key);
        checkbox.checked = on;
        row.classList.toggle('fd-item-selected', on);
      }
      for (const [groupKey, gCheck] of groupChecks) {
        const groupEntries = entries.filter(entry => entry.groupKey === groupKey);
        const checkedCount = groupEntries.filter(entry => picked.has(entry.key)).length;
        gCheck.disabled = groupEntries.length === 0;
        gCheck.checked = groupEntries.length > 0 && checkedCount === groupEntries.length;
        gCheck.indeterminate = checkedCount > 0 && checkedCount < groupEntries.length;
      }
      const total = entries.length;
      const count = picked.size;
      selectAll.disabled = total === 0;
      selectAll.checked = total > 0 && count === total;
      selectAll.indeterminate = count > 0 && count < total;
      selectAllLabel.textContent = count ? `${count} of ${total} selected` : `Select all (${total})`;

      const showDock = count > 0;
      dock.hidden = !showDock;
      this.reelsBody.classList.toggle('fd-has-dock', showDock);
      if (!showDock) {
        error.hidden = true;
        error.textContent = '';
      }
      countEl.textContent = `${count} selected`;
      submit.disabled = saving || !count || !shelf.value;
      submit.textContent = count ? `Shelve ${fdPlural(count, 'item')}` : 'Shelve selected';
    };

    form.addEventListener('submit', async event => {
      event.preventDefault();
      if (submit.disabled) return;
      saving = true;
      sync();
      error.hidden = true;
      try {
        const codes = [...picked].filter(key => key.startsWith('r:')).map(key => key.slice(2));
        const items = [...picked].filter(key => key.startsWith('s:')).map(key => Number(key.slice(2)));
        const shelfPk = Number(shelf.value);
        const shelfLabel = shelf.selectedOptions?.[0]?.textContent || 'selected shelf';
        this.setLastShelf(shelf.value);
        // When shelving a single reel without live printer telemetry, prompt for remaining first
        if (codes.length === 1 && items.length === 0) {
          const entry = entries.find(e => e.key === `r:${codes[0]}`);
          const reel = entry?.reel;
          if (reel && (!reel.has_telemetry || reel.unknown_remaining_alert === 'open')) {
            saving = false;
            sync();
            this.shelveWithRemainingPrompt(reel, { pk: shelfPk, name: shelfLabel });
            return;
          }
        }
        await this.shelve(codes, items, shelfPk);
      } catch (failure) {
        error.textContent = failure.message;
        error.hidden = false;
      } finally {
        saving = false;
        sync();
      }
    });

    form.append(selection, shelf);
    if (shelvingData.parents.length) {
      form.appendChild(fdButton('+ New shelf', () => this.newShelfModal(shelvingData, onShelfCreated), { variant: 'fd-btn-sm' }));
    }
    form.appendChild(submit);
    dock.append(form, error);
    sync();

    return {
      entries,
      groupChecks,
      sync,
      toggleGroup(groupKey, checked) {
        for (const entry of entries) {
          if (entry.groupKey !== groupKey) continue;
          if (checked) picked.add(entry.key); else picked.delete(entry.key);
        }
        sync();
      },
      openItemShelve(target) {
        this.shelveItemModal(target, shelvingData, onShelfCreated);
      },
    };
  }

  newShelfModal(shelvingData, onCreated) {
    const modal = fdModal({
      title: 'New shelf',
      subtitle: 'Create a shelf location inside the opened filament location',
      width: 440,
    });
    const form = fdEl('form', 'fd-form');
    const name = fdInput('text', { required: true, maxLength: 100, placeholder: 'e.g. Rack A \u2013 shelf 2' });
    const parent = fdSelect(
      shelvingData.parents.map(row => [String(row.pk), row.path]),
      String(shelvingData.parents[0].pk),
    );
    const error = fdErrorBox();
    form.append(fdField('Name', name), fdField('Inside', parent), error);
    modal.body.appendChild(form);
    const submit = fdSubmit('Create shelf', modal, error, async () => {
      if (!form.reportValidity()) return;
      const made = await fdSend(`${FD_API}shelving/shelves/`, 'POST', {
        name: name.value.trim(),
        parent: Number(parent.value),
      });
      this.locations = null;
      fdToast(`Created ${made.path}`);
      onCreated?.(made);
      modal.close();
    });
    form.addEventListener('submit', event => { event.preventDefault(); submit.click(); });
    modal.setFooter(fdButton('Cancel', () => modal.close(), { variant: 'fd-btn-subtle' }), submit);
    requestAnimationFrame(() => name.focus());
  }

  shelveItemModal({ reel, stock, title = '' }, shelvingData, onShelfCreated) {
    const modalTitle = reel ? `Shelve reel ${reel.code}` : `Shelve stock #${stock.pk}`;
    const subtitle = title || (reel ? reel.part.name : stock.part_name);
    const modal = fdModal({ title: modalTitle, subtitle, width: 460 });

    const currentLoc = reel ? (reel.stock?.location || reel.location || 'No location') : (stock.location || 'No location');
    const recap = fdEl('div', 'fd-recap');
    recap.appendChild(fdEl('span', 'fd-dim', 'Current location:'));
    recap.appendChild(fdEl('strong', '', currentLoc));
    if (reel?.shelving?.home) {
      recap.appendChild(fdBadge(`Home: ${reel.shelving.home.name}`, 'fd-badge-blue'));
    }
    modal.body.appendChild(recap);

    if (!shelvingData.shelves.length) {
      modal.body.appendChild(fdEl('div', 'fd-alert fd-alert-yellow', 'No shelves yet. Create one to shelve this item.'));
    }

    const homePk = reel?.shelving?.home ? String(reel.shelving.home.pk) : '';
    const initialShelf = homePk && shelvingData.shelves.some(row => String(row.pk) === homePk)
      ? homePk
      : this.getLastShelf(shelvingData.shelves);

    const form = fdEl('form', 'fd-form');
    const shelf = fdSelect(
      [['', 'Choose a shelf\u2026'], ...shelvingData.shelves.map(row => [String(row.pk), row.path])],
      initialShelf,
    );
    const error = fdErrorBox();
    const submit = fdEl('button', 'fd-btn fd-btn-primary', 'Shelve');
    submit.type = 'submit';
    let saving = false;
    const update = () => {
      submit.disabled = saving || !shelf.value;
    };
    shelf.addEventListener('change', update);

    const shelfRow = fdEl('div', 'fd-shelf-modal-row');
    shelfRow.appendChild(shelf);
    if (shelvingData.parents.length) {
      shelfRow.appendChild(fdButton('+ New shelf', () => this.newShelfModal(shelvingData, made => {
        onShelfCreated?.(made);
        if (![...shelf.options].some(option => option.value === String(made.pk))) {
          shelf.add(new Option(made.path, String(made.pk)));
        }
        shelf.value = String(made.pk);
        modal.body.querySelector('.fd-alert-yellow')?.remove();
        update();
      }), { variant: 'fd-btn-sm' }));
    }

    form.append(fdField('Shelf', shelfRow), error);
    modal.body.appendChild(form);

    form.addEventListener('submit', async event => {
      event.preventDefault();
      if (submit.disabled) return;
      saving = true;
      update();
      error.hidden = true;
      try {
        const codes = reel ? [reel.code] : [];
        const items = stock ? [stock.pk] : [];
        this.setLastShelf(shelf.value);
        await this.shelve(codes, items, Number(shelf.value), () => modal.close());
      } catch (failure) {
        error.textContent = failure.message;
        error.hidden = false;
      } finally {
        saving = false;
        if (submit.isConnected) update();
      }
    });

    submit.addEventListener('click', event => {
      event.preventDefault();
      form.requestSubmit();
    });

    modal.setFooter(fdButton('Cancel', () => modal.close(), { variant: 'fd-btn-subtle' }), submit);
    update();
    requestAnimationFrame(() => shelf.focus());
  }

  async setReelAuto(reel, enabled, onDone) {
    try {
      await fdSend(`${FD_API}reels/${reel.code}/auto-remaining/`, 'POST', { enabled });
      fdToast(enabled ? `Printer estimates on for ${reel.code}` : `Printer estimates off for ${reel.code}`);
      await this.afterChange();
      await onDone?.();
    } catch (error) {
      fdToast(error.message, true);
    }
  }

  // ── Settings (staff) ───────────────────────────────────────────────────────

  buildSettingsPage() {
    this.settingsPage.replaceChildren();
    const layout = fdEl('div', 'fd-settings-layout');
    const nav = fdEl('nav', 'fd-settings-nav');
    nav.setAttribute('aria-label', 'Settings sections');
    this.settingsNavButtons = {};
    for (const def of FD_SETTINGS_SECTIONS) {
      const btn = fdButton('', () => {
        this.settings.section = def.key;
        try { localStorage.setItem(FD_SETTINGS_SECTION_KEY, def.key); } catch { /* storage unavailable */ }
        this.renderSettings();
      }, { variant: 'fd-settings-nav-btn' });
      btn.appendChild(fdIcon(def.icon, 16));
      const labelWrap = fdEl('span', 'fd-settings-nav-text');
      const titleRow = fdEl('span', 'fd-settings-nav-title', def.label);
      const badge = fdEl('span', 'fd-reels-attention fd-settings-nav-badge');
      badge.hidden = true;
      titleRow.appendChild(badge);
      labelWrap.appendChild(titleRow);
      labelWrap.appendChild(fdEl('span', 'fd-settings-nav-help', def.help));
      btn.appendChild(labelWrap);
      this.settingsNavButtons[def.key] = { btn, badge };
      nav.appendChild(btn);
    }
    this.settingsContentEl = fdEl('div', 'fd-settings-content');
    this.settingsContentEl.appendChild(fdEl('div', 'fd-dim fd-detail-loading', 'Loading settings\u2026'));
    layout.append(nav, this.settingsContentEl);
    this.settingsPage.appendChild(layout);
  }

  stopSettingsPoll() {
    if (this.settings.timer) {
      clearTimeout(this.settings.timer);
      this.settings.timer = null;
    }
  }

  scheduleSettingsPoll() {
    this.stopSettingsPoll();
    if (this.disposed || this.tab !== 'settings' || !this.isStaff) return;
    const data = this.settings.data;
    const urgent = Boolean(
      data?.has_active_commands
      || (data?.readers || []).some(row => row.status === 'pending'),
    );
    const delay = urgent ? 3000 : 15000;
    this.settings.timer = setTimeout(() => {
      if (!document.hidden && this.tab === 'settings' && !this.settings.loading) {
        this.loadSettings({ silent: true });
      } else {
        this.scheduleSettingsPoll();
      }
    }, delay);
  }

  async loadSettings({ silent = false } = {}) {
    if (!this.isStaff) return;
    const version = ++this.settings.version;
    this.settings.loading = true;
    try {
      const next = await fdFetch(`${FD_API}settings/`);
      if (this.disposed || version !== this.settings.version) return;
      this.settings.data = next;
      this.settings.error = '';
      fdRememberPrinters(next);
      this.updateSettingsBadges(next.settings_attention);
      if (!silent || !this.settingsContentEl.querySelector('input:focus, textarea:focus, select:focus')) {
        this.renderSettings();
      }
    } catch (error) {
      if (this.disposed || version !== this.settings.version) return;
      this.settings.error = error.message;
      if (!this.settings.data) {
        this.settingsContentEl.replaceChildren(fdInlineError(`Could not load settings: ${error.message}`));
      }
    } finally {
      if (version === this.settings.version) {
        this.settings.loading = false;
        this.scheduleSettingsPoll();
      }
    }
  }

  updateSettingsBadges(sa) {
    if (!this.settingsNavButtons) return;
    const counts = {
      collector: sa?.pending_collector_key ? 1 : 0,
      scanners: sa?.pending_readers || 0,
      printers: sa?.pending_tls || 0,
    };
    for (const [key, { badge }] of Object.entries(this.settingsNavButtons)) {
      const count = counts[key] || 0;
      badge.hidden = count < 1;
      badge.textContent = String(count);
    }
    const tabBtn = this.tabButtons?.settings;
    if (tabBtn && sa) {
      const total = sa.total || 0;
      tabBtn.textContent = 'Settings';
      tabBtn.removeAttribute('aria-label');
      if (total > 0) {
        const b = fdEl('span', 'fd-reels-attention', String(total));
        b.setAttribute('aria-hidden', 'true');
        tabBtn.appendChild(b);
        tabBtn.setAttribute('aria-label', `Settings, ${fdPlural(total, 'item')} waiting for approval`);
      }
    }
  }

  settingsActionSend() {
    const send = async (path, body, message, { base = 'settings/' } = {}) => {
      const next = await fdSend(`${FD_API}${base}${path}`, 'POST', body);
      this.settings.version++;
      this.settings.loading = false;
      if (Array.isArray(next?.readers)) {
        this.settings.data = next;
        fdRememberPrinters(next);
        this.updateSettingsBadges(next.settings_attention);
        this.renderSettings();
      } else {
        await this.loadSettings();
      }
      if (message) fdToast(message);
      this.loadAttention();
      this.scheduleSettingsPoll();
      return next;
    };
    send.reload = () => this.loadSettings();
    return send;
  }

  renderSettings() {
    if (!this.isStaff || !this.settingsContentEl) return;
    const data = this.settings.data;
    for (const [key, { btn }] of Object.entries(this.settingsNavButtons || {})) {
      const on = key === this.settings.section;
      btn.classList.toggle('fd-settings-nav-on', on);
      btn.setAttribute('aria-current', on ? 'page' : 'false');
    }
    if (!data) {
      if (this.settings.error) {
        this.settingsContentEl.replaceChildren(fdInlineError(`Could not load settings: ${this.settings.error}`));
      } else {
        this.settingsContentEl.replaceChildren(fdEl('div', 'fd-dim fd-detail-loading', 'Loading settings\u2026'));
      }
      return;
    }
    const send = this.settingsActionSend();
    const printerSend = async (path, body, message) => send(path, body, message, { base: 'printers/' });
    printerSend.reload = () => this.loadSettings();

    let view;
    if (this.settings.section === 'scanners') view = this.renderScannerSettings(data, send);
    else if (this.settings.section === 'printers') view = this.renderPrintersSettings(data, printerSend);
    else if (this.settings.section === 'label_printers') view = this.renderLabelPrintersSettings(data, send);
    else if (this.settings.section === 'shelves') view = this.renderShelvesSettings();
    else view = this.renderCollectorSettings(data, send, printerSend);
    this.settingsContentEl.replaceChildren(view);
  }

  // ── Label Print Defaults & Unified Print Dialog ────────────────────────────

  async loadLabelBundle(force = false) {
    if (!force && this.labelBundle) return this.labelBundle;
    this.labelBundle = await fdFetch(`${FD_API}labels/bundle/`);
    return this.labelBundle;
  }

  async saveLabelPrintDefault(contextKey, qty) {
    const next = { ...this.labelPrintDefaults };
    if (qty === null || qty === undefined) delete next[contextKey];
    else next[contextKey] = Math.max(1, Math.min(99, Number(qty) || 1));
    this.labelPrintDefaults = next;
    try { localStorage.setItem(FD_PRINT_DEFAULTS_KEY, JSON.stringify(next)); } catch { /* ignore */ }
    try {
      await fdSend(`${FD_API}preferences/`, 'PATCH', {
        labelPrintDefaults: { [contextKey]: qty === null || qty === undefined ? null : next[contextKey] },
      });
    } catch (error) {
      console.warn('[FilamentDashboard] Could not persist label print default:', error);
    }
  }

  async openPrintDialog(reels, { context } = {}) {
    const list = (Array.isArray(reels) ? reels : [reels]).filter(Boolean);
    if (!list.length) return;
    const inferredCtx = context || (list.every(r => Boolean(r.sealed)) ? 'sealed' : 'opened');
    const modal = fdModal({
      title: list.length === 1 ? `Print label · ${list[0].code}` : `Print ${list.length} reel labels`,
      subtitle: inferredCtx === 'sealed' ? 'Sealed package labels' : 'Opened reel labels',
      width: 680,
    });
    modal.body.replaceChildren(fdEl('div', 'fd-dim fd-detail-loading', 'Loading label printers & layout\u2026'));
    modal.setFooter(fdButton('Close', () => modal.close(), { variant: 'fd-btn-subtle' }));
    let bundle;
    try {
      bundle = await this.loadLabelBundle(true);
    } catch (error) {
      modal.body.replaceChildren(fdInlineError(`Could not load label printers: ${error.message}`));
      return;
    }
    if (!modal.dialog.isConnected) return;

    const printers = (bundle.printers || []).filter(p => p.enabled !== false);
    const profiles = bundle.profiles || {};
    const bFormats = bundle.barcode_formats || [{ id: 'reel_prefix', label: 'REEL:CODE' }, { id: 'reel_code', label: 'CODE Only' }];
    const defaultPrinter = printers.find(p => p.is_default) || printers[0];

    const wrap = fdEl('div', 'fd-form');
    const grid = fdEl('div', 'fd-field-grid');
    const printerSel = fdSelect(printers.map(p => [String(p.slug), `${p.name} (${p.transport})`]), String(defaultPrinter?.slug || ''));
    grid.appendChild(fdField('Printer', printerSel));

    const labelSel = fdSelect([], '');
    grid.appendChild(fdField('Label size', labelSel));

    const rollSel = fdSelect([['left', 'Left roll'], ['right', 'Right roll']], defaultPrinter?.roll || 'left');
    const rollField = fdField('Dymo Twin Turbo roll', rollSel);
    grid.appendChild(rollField);

    const fmtSel = fdSelect(bFormats.map(f => [f.id, f.label]), defaultPrinter?.barcode_format || 'reel_prefix');
    grid.appendChild(fdField('Barcode format', fmtSel));

    const pairSel = fdSelect([
      ['duplicate', 'Same label on both halves (qty 2 per row)'],
      ['sequential', 'Sequential different labels side-by-side'],
    ], 'duplicate');
    const pairField = fdField('2-Up layout (30333)', pairSel);
    pairField.hidden = true;
    grid.appendChild(pairField);
    wrap.appendChild(grid);

    const previewBox = fdEl('div', 'fd-print-preview');
    previewBox.appendChild(fdEl('span', 'fd-dim', 'Rendering 1-bit preview\u2026'));
    wrap.appendChild(previewBox);

    const pager = fdEl('div', 'fd-print-pager');
    const prevBtn = fdButton('\u25c0 Prev', () => { pageIdx = Math.max(0, pageIdx - 1); drawPreviewPage(); }, { variant: 'fd-btn-subtle fd-btn-sm' });
    const pageLabel = fdEl('span', 'fd-dim', '');
    const nextBtn = fdButton('Next \u25b6', () => { pageIdx = Math.min(Math.max(0, previews.length - 1), pageIdx + 1); drawPreviewPage(); }, { variant: 'fd-btn-subtle fd-btn-sm' });
    pager.append(prevBtn, pageLabel, nextBtn);
    pager.hidden = list.length <= 1;
    wrap.appendChild(pager);

    const warningsEl = fdEl('div', 'fd-alert fd-alert-yellow');
    warningsEl.hidden = true;
    wrap.appendChild(warningsEl);

    const qtyRow = fdEl('div', 'fd-print-qty-row');
    const qtyInput = fdInput('number', { min: 1, max: 99, step: 1, value: 1 });
    const qtyField = fdEl('label', 'fd-inline-check');
    qtyField.append(fdEl('span', '', 'Copies per label: '), qtyInput);
    const retainCb = document.createElement('input');
    retainCb.type = 'checkbox';
    const retainLabel = fdEl('label', 'fd-inline-check');
    const retainText = fdEl('span', '', '');
    retainLabel.append(retainCb, retainText);
    qtyRow.append(qtyField, retainLabel);
    wrap.appendChild(qtyRow);

    const statusEl = fdEl('div', 'fd-alert fd-alert-blue');
    statusEl.hidden = true;
    wrap.appendChild(statusEl);
    const errorBox = fdErrorBox();
    wrap.appendChild(errorBox);
    modal.body.replaceChildren(wrap);

    let previews = [];
    let pageIdx = 0;
    let renderToken = 0;

    const currentPrinter = () => printers.find(p => String(p.slug) === printerSel.value) || defaultPrinter;
    const currentProfile = () => {
      const p = currentPrinter();
      return profiles[p?.profile_id] || Object.values(profiles)[0] || null;
    };
    const contextKey = () => `${inferredCtx}:${currentProfile()?.id || 'default'}:${labelSel.value || 'default'}`;

    const syncQtyDefault = () => {
      const ck = contextKey();
      const hasSaved = Object.prototype.hasOwnProperty.call(this.labelPrintDefaults, ck);
      qtyInput.value = hasSaved ? String(this.labelPrintDefaults[ck]) : '1';
      retainCb.checked = hasSaved;
      retainText.textContent = `Retain as default for ${inferredCtx === 'sealed' ? 'Sealed' : 'Opened'} \u00b7 ${labelSel.value || 'label'}`;
      syncPrintButton();
    };

    const populateLabels = () => {
      const printer = currentPrinter();
      const profile = currentProfile();
      rollField.hidden = !(profile?.rolls?.length);
      rollSel.value = printer?.roll || 'left';
      fmtSel.value = printer?.barcode_format || 'reel_prefix';
      const labels = profile?.labels || [];
      labelSel.replaceChildren();
      for (const lbl of labels) {
        const opt = document.createElement('option');
        opt.value = lbl.id;
        opt.textContent = lbl.name || lbl.id;
        labelSel.appendChild(opt);
      }
      const assigned = printer?.label_assignments?.[inferredCtx]?.label_id || printer?.label_assignments?.reel?.label_id || profile?.default_label_id;
      if (assigned && labels.some(l => l.id === assigned)) labelSel.value = assigned;
      sync2UpUi();
      syncQtyDefault();
    };

    const currentLabelSpec = () => (currentProfile()?.labels || []).find(l => l.id === labelSel.value) || null;
    const is2Up = () => Number(currentLabelSpec()?.up || 1) === 2;
    const sync2UpUi = () => {
      pairField.hidden = !is2Up();
      pager.hidden = !is2Up() && list.length <= 1;
    };

    const drawPreviewPage = () => {
      const item = previews[pageIdx];
      if (!item) return;
      const img = document.createElement('img');
      img.src = item.data_url;
      img.alt = `Label preview for ${item.code}`;
      previewBox.replaceChildren(img);
      pageLabel.textContent = `${pageIdx + 1} / ${previews.length} \u00b7 ${item.code} (${item.width_px}\u00d7${item.height_px} px @ ${item.dpi} DPI)`;
      prevBtn.disabled = pageIdx === 0;
      nextBtn.disabled = pageIdx >= previews.length - 1;
      if (item.warnings?.length) {
        warningsEl.textContent = item.warnings.join(' \u00b7 ');
        warningsEl.hidden = false;
      } else {
        warningsEl.hidden = true;
      }
    };

    const refreshPreview = async () => {
      const token = ++renderToken;
      previewBox.replaceChildren(fdEl('span', 'fd-dim', 'Rendering 1-bit preview\u2026'));
      errorBox.hidden = true;
      try {
        const codes = list.map(r => r.code).filter(Boolean);
        const res = await fdSend(`${FD_API}labels/render/`, 'POST', {
          printer: printerSel.value,
          profile_id: currentProfile()?.id,
          label_id: labelSel.value,
          barcode_format: fmtSel.value,
          roll: rollSel.value,
          context: inferredCtx,
          copies: Math.max(1, Math.min(99, Number(qtyInput.value) || 1)),
          pair_mode: pairSel.value,
          codes: codes.length ? codes : undefined,
          items: codes.length ? undefined : list.map(r => ({ reel: r, filament: {} })),
        });
        if (token !== renderToken) return;
        previews = res.previews || [];
        pageIdx = Math.min(pageIdx, Math.max(0, previews.length - 1));
        drawPreviewPage();
      } catch (error) {
        if (token !== renderToken) return;
        previewBox.replaceChildren(fdEl('span', 'fd-dim', 'Preview unavailable'));
        errorBox.textContent = error.message;
        errorBox.hidden = false;
      }
    };

    const printBtn = fdSubmit('Print', modal, errorBox, async () => {
      const copies = Math.max(1, Math.min(99, Number(qtyInput.value) || 1));
      qtyInput.value = String(copies);
      const ck = contextKey();
      if (retainCb.checked) await this.saveLabelPrintDefault(ck, copies);
      else if (Object.prototype.hasOwnProperty.call(this.labelPrintDefaults, ck)) await this.saveLabelPrintDefault(ck, null);

      const codes = list.map(r => r.code).filter(Boolean);
      const job = await fdSend(`${FD_API}labels/print/`, 'POST', {
        printer: printerSel.value,
        profile_id: currentProfile()?.id,
        label_id: labelSel.value,
        barcode_format: fmtSel.value,
        roll: rollSel.value,
        context: inferredCtx,
        copies,
        pair_mode: pairSel.value,
        codes: codes.length ? codes : undefined,
        items: codes.length ? undefined : list.map(r => ({ reel: r, filament: {} })),
      });
      statusEl.hidden = false;
      statusEl.textContent = `Queued print job #${job.command_id} (${job.item_count}\u00d7${job.copies}) on ${job.printer_name}\u2026`;
      // Poll briefly for collector completion
      for (let i = 0; i < 12; i += 1) {
        await new Promise(resolve => setTimeout(resolve, 1000));
        if (!modal.dialog.isConnected) return;
        try {
          const st = await fdFetch(`${FD_API}labels/jobs/${job.command_id}/`);
          if (st.status === 'done') {
            const detail = st.result?.detail || 'Print job completed.';
            statusEl.textContent = detail;
            fdToast(detail);
            return;
          }
          if (st.status === 'failed') {
            throw new Error(st.error || 'Print job failed on collector.');
          }
        } catch (pollErr) {
          if (i === 11) throw pollErr;
        }
      }
      statusEl.textContent = `Print job #${job.command_id} is still queued on the collector.`;
    });

    const syncPrintButton = () => {
      const copies = Math.max(1, Math.min(99, Number(qtyInput.value) || 1));
      if (is2Up()) {
        const rows = pairSel.value === 'sequential'
          ? Math.ceil((list.length * copies) / 2)
          : list.length * Math.ceil(copies / 2);
        const physical = rows * 2;
        printBtn.textContent = `Print ${rows} 2-up row${rows === 1 ? '' : 's'} (qty ${physical})`;
        return;
      }
      const total = list.length * copies;
      printBtn.textContent = list.length === 1
        ? `Print (${copies})`
        : `Print ${list.length} \u00d7 ${copies} (${total})`;
    };

    const downloadBtn = fdButton('Download PNG', () => {
      const item = previews[pageIdx];
      if (!item?.data_url) return;
      const a = document.createElement('a');
      a.href = item.data_url;
      a.download = `label-${item.code || 'reel'}.png`;
      a.click();
    }, { variant: 'fd-btn-subtle' });

    printerSel.addEventListener('change', () => { populateLabels(); refreshPreview(); });
    labelSel.addEventListener('change', () => { sync2UpUi(); syncQtyDefault(); refreshPreview(); });
    pairSel.addEventListener('change', () => { pageIdx = 0; syncPrintButton(); refreshPreview(); });
    fmtSel.addEventListener('change', refreshPreview);
    rollSel.addEventListener('change', refreshPreview);
    qtyInput.addEventListener('input', () => { syncPrintButton(); if (is2Up()) refreshPreview(); });
    retainCb.addEventListener('change', async () => {
      if (!retainCb.checked) await this.saveLabelPrintDefault(contextKey(), null);
    });

    modal.setFooter(fdButton('Close', () => modal.close(), { variant: 'fd-btn-subtle' }), downloadBtn, printBtn);
    populateLabels();
    refreshPreview();
  }

  // ── Multi-Variant Batch Sealed Reel Creation ───────────────────────────────

  async batchLabelSealed(head) {
    const modal = fdModal({ title: 'Batch label sealed stock', subtitle: 'Generate IDs without opening packages', width: 680 });
    modal.body.replaceChildren(fdEl('div', 'fd-dim fd-detail-loading', 'Loading sealed stock entries\u2026'));
    modal.setFooter(fdButton('Cancel', () => modal.close(), { variant: 'fd-btn-subtle' }));
    let detail;
    try {
      detail = await this.loadDetail(head, true);
    } catch (error) {
      modal.body.replaceChildren(fdInlineError(error.message));
      return;
    }
    if (!modal.dialog.isConnected) return;
    const eligible = (detail.stock || []).filter(s => s.state === 'sealed' && !s.reel && !s.serialized && Number(s.quantity) > 0);
    if (!eligible.length) {
      modal.body.replaceChildren(fdEl('div', 'fd-empty', 'No unlabelled sealed stock is available for this filament.'));
      return;
    }
    modal.setTitle('Batch label sealed stock', detail.name);
    const form = fdEl('form', 'fd-form');
    form.appendChild(fdEl('p', 'fd-intro', 'Choose how many sealed reel IDs to generate for each variant. You can tag fewer than the total on hand (the rest stays unlabelled in storage).'));
    const listWrap = fdEl('div', 'fd-form');
    const rowControls = [];
    for (const stock of eligible) {
      const counted = fdCounted(stock.unit_bucket);
      const total = Number(stock.quantity);
      const row = fdEl('div', 'fd-batch-row');
      const info = fdEl('div', '');
      const titleLine = fdEl('div', 'fd-item-meta');
      titleLine.appendChild(fdBadge(fdKindLabel(stock.kind), stock.kind === 'spool' ? 'fd-badge-blue' : 'fd-badge-variant'));
      titleLine.appendChild(fdEl('strong', '', stock.part_name));
      info.appendChild(titleLine);
      info.appendChild(fdEl('div', 'fd-dim', `${stock.location || 'No location'} \u00b7 Stock #${stock.pk} \u00b7 ${fdQty(stock.quantity, stock.unit_bucket)} available`));
      const perInput = fdInput('number', { min: 0.001, step: 'any', value: counted ? 1 : Math.min(total, 1) });
      perInput.disabled = counted;
      const perField = fdField(counted ? 'Per package' : `Per reel (${fdUnitLabel(stock.unit_bucket)})`, perInput);
      const maxCount = () => {
        const per = counted ? 1 : Number(perInput.value) || 0;
        return per > 0 ? Math.max(0, Math.floor((total + 1e-9) / per)) : 0;
      };
      const countInput = fdInput('number', { min: 0, max: maxCount(), step: 1, value: 0 });
      const countField = fdField(`Labels (0\u2013${maxCount()})`, countInput);
      perInput.addEventListener('input', () => {
        const m = maxCount();
        countInput.max = m;
        if (Number(countInput.value) > m) countInput.value = m;
        countField.querySelector('label').textContent = `Labels (0\u2013${m})`;
        syncTotal();
      });
      countInput.addEventListener('input', syncTotal);
      row.append(info, perField, countField);
      listWrap.appendChild(row);
      rowControls.push({ stock, counted, perInput, countInput });
    }
    form.appendChild(listWrap);
    const errorBox = fdErrorBox();
    form.appendChild(errorBox);
    modal.body.replaceChildren(form);

    const submit = fdSubmit('Generate 0 sealed IDs', modal, errorBox, async () => {
      const batches = rowControls
        .map(({ stock, counted, perInput, countInput }) => {
          const count = Math.max(0, parseInt(countInput.value || '0', 10) || 0);
          if (!count) return null;
          const entry = { stock_item: stock.pk, expected_quantity: stock.quantity, count };
          if (!counted) entry.quantity = perInput.value;
          return entry;
        })
        .filter(Boolean);
      if (!batches.length) throw new Error('Enter at least 1 label to generate.');
      const res = await fdSend(`${FD_API}reels/batch-register-sealed/`, 'POST', { batches });
      const created = res.reels || [];
      this.afterChange();
      modal.close();
      fdToast(`Generated ${created.length} sealed reel ID${created.length === 1 ? '' : 's'}`);
      this.openPrintDialog(created, { context: 'sealed' });
    });

    function syncTotal() {
      const total = rowControls.reduce((sum, r) => sum + (parseInt(r.countInput.value || '0', 10) || 0), 0);
      submit.textContent = `Generate ${total} sealed ID${total === 1 ? '' : 's'}`;
    }
    syncTotal();
    modal.setFooter(fdButton('Cancel', () => modal.close(), { variant: 'fd-btn-subtle' }), submit);
  }

  // ── Dual-Action RFID Link Modal ────────────────────────────────────────────

  async linkRfidModal({ reelCode = '', tag = null } = {}) {
    const modal = fdModal({ title: 'Link RFID tag to reel', subtitle: 'Verify reel ID, Spool/Refill kind & variant before linking', width: 700 });
    modal.body.replaceChildren(fdEl('div', 'fd-dim fd-detail-loading', 'Loading unlinked tags and reels\u2026'));
    modal.setFooter(fdButton('Cancel', () => modal.close(), { variant: 'fd-btn-subtle' }));
    let printersData;
    let reelsData;
    try {
      [printersData, reelsData] = await Promise.all([
        fdFetch(`${FD_API}printers/`),
        fdFetch(`${FD_API}reels/unlinked-rfid/`),
      ]);
    } catch (error) {
      modal.body.replaceChildren(fdInlineError(error.message));
      return;
    }
    if (!modal.dialog.isConnected) return;

    const tags = printersData.unlinked_tags || [];
    const reels = reelsData.reels || [];
    let selectedTag = tag || tags[0] || null;
    let selectedReel = reels.find(r => r.code === reelCode) || null;

    const wrap = fdEl('div', 'fd-form');
    const grid = fdEl('div', 'fd-rfid-grid');

    const tagCol = fdEl('div', 'fd-form');
    tagCol.appendChild(fdEl('div', 'fd-step', '1. Observed unlinked RFID tag'));
    const tagList = fdEl('div', 'fd-rfid-pick');
    grid.appendChild(tagCol);
    tagCol.appendChild(tagList);

    const reelCol = fdEl('div', 'fd-form');
    reelCol.appendChild(fdEl('div', 'fd-step', '2. Active reel (sealed first)'));
    const reelFilter = fdInput('search', { placeholder: 'Filter code, variant, spool/refill\u2026' });
    const reelList = fdEl('div', 'fd-rfid-pick');
    reelCol.append(reelFilter, reelList);
    grid.appendChild(reelCol);
    wrap.appendChild(grid);

    const confirmCard = fdEl('div', 'fd-recap');
    wrap.appendChild(confirmCard);
    const errorBox = fdErrorBox();
    wrap.appendChild(errorBox);
    modal.body.replaceChildren(wrap);

    const renderTags = () => {
      tagList.replaceChildren();
      if (!tags.length && !tag) {
        tagList.appendChild(fdEl('div', 'fd-empty', 'No unlinked RFID tags observed yet. Tap a spool on a Pi Reader or load one in a printer.'));
        return;
      }
      const list = tag && !tags.some(t => t.identifier === tag.identifier) ? [tag, ...tags] : tags;
      for (const t of list) {
        const on = selectedTag && selectedTag.identifier === t.identifier && selectedTag.namespace === t.namespace;
        const btn = fdButton('', () => { selectedTag = t; renderTags(); renderConfirm(); }, { variant: `fd-rfid-opt${on ? ' is-selected' : ''}` });
        btn.appendChild(fdEl('strong', '', `${fdTagShort(t.identifier)}`));
        const meta = [t.sub_brand || t.material || t.metadata?.sub_brand || t.metadata?.material, t.color || t.metadata?.color].filter(Boolean).join(' \u00b7 ');
        btn.appendChild(fdEl('span', 'fd-dim', meta || t.namespace));
        tagList.appendChild(btn);
      }
    };

    const renderReelOptions = () => {
      reelList.replaceChildren();
      const q = reelFilter.value.trim().toLowerCase();
      const shown = q ? reels.filter(r => `${r.code} ${r.part_name} ${r.kind_label} ${r.colour} ${r.location}`.toLowerCase().includes(q)) : reels;
      if (!shown.length) {
        reelList.appendChild(fdEl('div', 'fd-empty', 'No matching unlinked reels found.'));
        return;
      }
      for (const r of shown.slice(0, 60)) {
        const on = selectedReel && selectedReel.code === r.code;
        const btn = fdButton('', () => { selectedReel = r; renderReelOptions(); renderConfirm(); }, { variant: `fd-rfid-opt${on ? ' is-selected' : ''}` });
        const top = fdEl('div', 'fd-item-meta');
        top.append(fdEl('strong', '', r.code), fdBadge(r.kind_label, r.kind === 'spool' ? 'fd-badge-blue' : 'fd-badge-variant'), fdBadge(r.sealed ? 'Sealed' : 'Opened', r.sealed ? 'fd-badge-green' : 'fd-badge-variant'));
        btn.appendChild(top);
        btn.appendChild(fdEl('span', 'fd-dim', `${r.part_name} \u00b7 ${fdQty(r.quantity, r.unit)} \u00b7 ${r.location}`));
        reelList.appendChild(btn);
      }
    };

    const renderConfirm = () => {
      confirmCard.replaceChildren();
      if (!selectedTag || !selectedReel) {
        confirmCard.appendChild(fdEl('span', 'fd-dim', 'Select both an RFID tag and a Reel ID to confirm variant match.'));
        submit.disabled = true;
        return;
      }
      submit.disabled = false;
      confirmCard.appendChild(fdEl('strong', '', `Confirm: Link ${fdTagShort(selectedTag.identifier)} \u2192 ${selectedReel.code}`));
      confirmCard.appendChild(fdBadge(selectedReel.kind_label, selectedReel.kind === 'spool' ? 'fd-badge-blue' : 'fd-badge-variant'));
      confirmCard.appendChild(fdBadge(selectedReel.sealed ? 'Sealed' : 'Opened', selectedReel.sealed ? 'fd-badge-green' : 'fd-badge-variant'));
      if (selectedReel.hex) confirmCard.appendChild(fdColourSwatch(selectedReel.hex, selectedReel.colour || ''));
      confirmCard.appendChild(fdEl('span', '', `${selectedReel.part_name} (${fdQty(selectedReel.quantity, selectedReel.unit)}) \u00b7 ${selectedReel.location}`));
    };

    reelFilter.addEventListener('input', renderReelOptions);
    const submit = fdSubmit('Confirm & link RFID', modal, errorBox, async () => {
      if (!selectedTag || !selectedReel) throw new Error('Choose both a tag and a reel.');
      await fdSend(`${FD_API}printers/tags/link/`, 'POST', {
        namespace: selectedTag.namespace,
        identifier: selectedTag.identifier,
        code: selectedReel.code,
      });
      await this.done(modal, `Linked RFID tag ${fdTagShort(selectedTag.identifier)} to ${selectedReel.code}`);
    });
    modal.setFooter(fdButton('Cancel', () => modal.close(), { variant: 'fd-btn-subtle' }), submit);
    renderTags();
    renderReelOptions();
    renderConfirm();
  }

  // ── Stock Count & Move Modals (with Boundary Guard) ────────────────────────

  countInventoryModal(row) {
    const isReel = Boolean(row.reel_code);
    const modal = fdModal({
      title: isReel ? `Count reel ${row.reel_code}` : `Count stock #${row.stock_pk}`,
      subtitle: `${row.part_name} \u00b7 ${row.location}`,
      width: 520,
    });
    const form = fdEl('form', 'fd-form');
    const lastText = row.stocktake_date ? `Last counted: ${row.stocktake_date}` : 'Never counted yet';
    form.appendChild(fdEl('p', 'fd-intro', `InvenTree shows ${fdQty(row.quantity, row.unit_bucket)} (${lastText}). Enter the physical count on hand:`));
    const qtyInput = fdInput('number', { min: 0, step: 'any', required: true, value: row.quantity });
    form.appendChild(fdField(`Counted quantity (${fdUnitLabel(row.unit_bucket) || 'qty'})`, qtyInput));
    const noteInput = fdInput('text', { placeholder: 'Optional note' });
    form.appendChild(fdField('Note', noteInput));
    const resolveWrap = fdEl('div', 'fd-form');
    resolveWrap.hidden = true;
    form.appendChild(resolveWrap);
    const errorBox = fdErrorBox();
    form.appendChild(errorBox);
    modal.body.replaceChildren(form);

    const runCount = async extra => {
      const payload = {
        expected_quantity: row.quantity,
        counted_quantity: qtyInput.value,
        note: noteInput.value.trim(),
        ...(isReel ? { reel_code: row.reel_code } : { stock_item: row.stock_pk }),
        ...(extra || {}),
      };
      const res = await fdSend(`${FD_API}inventory/count/`, 'POST', payload);
      if (res.needs_resolution) {
        resolveWrap.hidden = false;
        resolveWrap.replaceChildren(
          fdEl('div', 'fd-alert fd-alert-yellow', `Reel ${row.reel_code} shows ${fdQty(res.live_quantity, res.unit)} but you counted ${fdQty(res.counted_quantity, res.unit)}. Choose how to reconcile:`),
        );
        const btns = fdEl('div', 'fd-item-actions');
        if (res.options.includes('accept_quantity')) {
          btns.appendChild(fdButton('Accept new qty', async () => {
            try { await runCount({ resolution: 'accept_quantity' }); } catch (e) { errorBox.textContent = e.message; errorBox.hidden = false; }
          }, { variant: 'fd-btn-warn fd-btn-sm' }));
        }
        if (res.options.includes('split')) {
          btns.appendChild(fdButton('Keep 1 & split extra', async () => {
            try { await runCount({ resolution: 'split' }); } catch (e) { errorBox.textContent = e.message; errorBox.hidden = false; }
          }, { variant: 'fd-btn-sm' }));
        }
        if (res.options.includes('retire')) {
          btns.appendChild(fdButton('Retire (empty)', async () => {
            try { await runCount({ resolution: 'retire', retire_reason: 'consumed' }); } catch (e) { errorBox.textContent = e.message; errorBox.hidden = false; }
          }, { variant: 'fd-btn-danger-subtle fd-btn-sm' }));
        }
        resolveWrap.appendChild(btns);
        return;
      }
      await this.done(modal, res.message || 'Stock count recorded');
    };

    const submit = fdSubmit('Record count', modal, errorBox, () => {
      if (!form.reportValidity()) return;
      return runCount();
    });
    modal.setFooter(fdButton('Cancel', () => modal.close(), { variant: 'fd-btn-subtle' }), submit);
  }

  async moveInventoryModal(rows) {
    const items = (Array.isArray(rows) ? rows : [rows]).filter(Boolean);
    if (!items.length) return;
    const modal = fdModal({
      title: items.length === 1 ? `Move ${items[0].reel_code || `stock #${items[0].stock_pk}`}` : `Move ${items.length} items`,
      subtitle: 'Choose any storage or opened shelf location',
      width: 560,
    });
    modal.body.replaceChildren(fdEl('div', 'fd-dim fd-detail-loading', 'Loading locations\u2026'));
    modal.setFooter(fdButton('Cancel', () => modal.close(), { variant: 'fd-btn-subtle' }));
    let locRes;
    try {
      locRes = await fdFetch(`${FD_API}inventory/locations/`);
    } catch (error) {
      modal.body.replaceChildren(fdInlineError(error.message));
      return;
    }
    if (!modal.dialog.isConnected) return;
    const validLocs = (locRes.locations || []).filter(l => l.pk > 0 && !l.is_printer);
    const options = validLocs.map(l => [String(l.pk), `${l.name}${l.is_opened ? ' (Opened)' : ' (Sealed)'}`]);
    const picker = fdSearchableLocationPicker(options, options[0]?.[0], { placeholder: 'Filter destination\u2026', required: true });

    const form = fdEl('form', 'fd-form');
    const scanInput = fdInput('text', { placeholder: 'Optional: scan destination location barcode\u2026' });
    scanInput.addEventListener('keydown', async event => {
      if (event.key !== 'Enter') return;
      event.preventDefault();
      if (!scanInput.value.trim()) return;
      try {
        const res = await fdSend(`${FD_API}inventory/resolve-barcode/`, 'POST', { barcode: scanInput.value.trim() });
        if (res.kind === 'location' && res.location?.pk) {
          picker.select.value = String(res.location.pk);
          picker.select.dispatchEvent(new Event('change'));
          fdToast(`Selected ${res.location.name}`);
          scanInput.value = '';
        } else {
          fdToast('Scanned barcode is not a location', true);
        }
      } catch (e) {
        fdToast(e.message, true);
      }
    });
    form.appendChild(fdField('Scan destination barcode', scanInput));
    form.appendChild(fdField('Destination location', picker.element));
    const boundaryBox = fdEl('div', 'fd-form');
    boundaryBox.hidden = true;
    form.appendChild(boundaryBox);
    const errorBox = fdErrorBox();
    form.appendChild(errorBox);
    modal.body.replaceChildren(form);

    const reelCodes = items.filter(r => r.reel_code).map(r => r.reel_code);
    const stockIds = items.filter(r => !r.reel_code).map(r => r.stock_pk);

    const doMove = async transition => {
      const payload = { reels: reelCodes, stock_items: stockIds, location: Number(picker.select.value) };
      if (transition) payload.transition = transition;
      const res = await fdSend(`${FD_API}inventory/move/`, 'POST', payload);
      this.inventory.picked.clear();
      await this.done(modal, `Moved ${res.moved.length} item(s) to ${res.location.name}`);
    };

    const submit = fdSubmit('Move', modal, errorBox, async () => {
      try {
        await doMove();
      } catch (error) {
        const msg = error.message || '';
        const crossing = error.body?.code === 'boundary_crossing' && error.body?.crossing
          ? error.body.crossing
          : (msg.includes('will open it') || msg.includes('into opened filament') ? 'seal_to_open'
            : (msg.includes('still sealed') || msg.includes('back into sealed') ? 'open_to_seal' : ''));
        if (error.status === 409 && crossing) {
          boundaryBox.hidden = false;
          boundaryBox.replaceChildren(
            fdEl('div', 'fd-alert fd-alert-yellow', msg),
            fdButton(crossing === 'seal_to_open' ? 'Confirm & open into shelf' : 'Confirm & mark sealed', async () => {
              try { await doMove(crossing === 'seal_to_open' ? 'open' : 'mark_sealed'); }
              catch (e2) { errorBox.textContent = e2.message; errorBox.hidden = false; }
            }, { variant: 'fd-btn-warn fd-btn-sm' }),
          );
          return;
        }
        throw error;
      }
    });
    modal.setFooter(fdButton('Cancel', () => modal.close(), { variant: 'fd-btn-subtle' }), submit);
  }

  // ── Top-Level Inventory Walk-Through Tab ───────────────────────────────────

  buildInventoryPage() {
    this.inventoryPage.replaceChildren();
    const toolbar = fdEl('div', 'fd-inv-toolbar');
    this.invLocationSelect = fdSelect([['all', 'All locations']], 'all');
    this.invLocationSelect.addEventListener('change', () => {
      this.inventory.location = this.invLocationSelect.value;
      this.inventory.picked.clear();
      this.loadInventory();
    });
    const locWrap = fdEl('div', 'fd-inv-loc-wrap');
    locWrap.appendChild(this.invLocationSelect);

    const childrenCb = document.createElement('input');
    childrenCb.type = 'checkbox';
    childrenCb.checked = true;
    childrenCb.addEventListener('change', () => {
      this.inventory.includeChildren = childrenCb.checked;
      this.loadInventory();
    });
    const childrenLbl = fdEl('label', 'fd-inline-check');
    childrenLbl.append(childrenCb, fdEl('span', '', 'Sub-locations'));

    this.invSearchInput = fdInput('search', { placeholder: 'Search filament, reel, #stock\u2026' });
    this.invSearchInput.addEventListener('input', fdDebounce(() => {
      this.inventory.search = this.invSearchInput.value.trim();
      this.loadInventory();
    }, FD_DEBOUNCE_MS));

    this.invBarcodeInput = fdInput('text', { placeholder: 'Scan location / reel / stock barcode\u2026' });
    this.invBarcodeInput.addEventListener('keydown', event => {
      if (event.key !== 'Enter') return;
      event.preventDefault();
      this.handleInventoryBarcodeScan(this.invBarcodeInput.value.trim());
    });
    const scanWrap = fdEl('div', 'fd-inv-barcode-wrap');
    scanWrap.append(this.invBarcodeInput, fdButton('Go', () => this.handleInventoryBarcodeScan(this.invBarcodeInput.value.trim()), { variant: 'fd-btn-sm' }));
    const refreshBtn = fdButton('', () => this.loadInventory(true), { variant: 'fd-btn-icon', icon: 'refresh', aria: 'Refresh inventory' });
    toolbar.append(locWrap, childrenLbl, this.invSearchInput, scanWrap, refreshBtn);
    this.inventoryPage.appendChild(toolbar);

    this.invChipsEl = fdEl('div', 'fd-chips');
    this.inventoryPage.appendChild(this.invChipsEl);
    this.invProgressEl = fdEl('div', 'fd-inv-progress');
    this.inventoryPage.appendChild(this.invProgressEl);
    this.invBulkEl = fdEl('div', 'fd-inv-bulk');
    this.invBulkEl.hidden = true;
    this.inventoryPage.appendChild(this.invBulkEl);
    this.invListEl = fdEl('div', 'fd-list');
    this.inventoryPage.appendChild(this.invListEl);
  }

  async handleInventoryBarcodeScan(raw) {
    if (!raw) return;
    try {
      const res = await fdSend(`${FD_API}inventory/resolve-barcode/`, 'POST', { barcode: raw });
      this.invBarcodeInput.value = '';
      if (res.kind === 'location') {
        this.inventory.location = String(res.location.pk);
        this.invLocationSelect.value = String(res.location.pk);
        this.loadInventory();
        fdToast(`Jumped to ${res.location.name}`);
      } else if (res.kind === 'reel') {
        this.inventory.highlightKey = `reel:${res.code}`;
        this.inventory.search = res.code;
        this.invSearchInput.value = res.code;
        await this.loadInventory();
        fdToast(`Found reel ${res.code}`);
      } else if (res.kind === 'stock_item') {
        this.inventory.highlightKey = `stock:${res.stock.pk}`;
        this.inventory.search = `#${res.stock.pk}`;
        this.invSearchInput.value = `#${res.stock.pk}`;
        await this.loadInventory();
        fdToast(`Found stock #${res.stock.pk}`);
      } else if (res.kind === 'part') {
        this.inventory.search = res.part_name || '';
        this.invSearchInput.value = this.inventory.search;
        await this.loadInventory();
        fdToast(`Filtered to ${res.part_name}`);
      } else {
        fdToast(`No match for barcode "${raw}"`, true);
      }
    } catch (error) {
      fdToast(error.message, true);
    }
  }

  async loadInventory(forceLocs = false) {
    const req = ++this.inventory.request;
    this.inventory.stale = false;
    this.invListEl.replaceChildren(fdEl('div', 'fd-empty', 'Loading inventory\u2026'));
    try {
      if (forceLocs || !this.inventory.locations.length) {
        const locData = await fdFetch(`${FD_API}inventory/locations/`);
        this.inventory.locations = locData.locations || [];
        const cur = this.inventory.location;
        this.invLocationSelect.replaceChildren();
        const allOpt = document.createElement('option');
        allOpt.value = 'all';
        allOpt.textContent = `All locations (${locData.totals?.total_items ?? 0})`;
        this.invLocationSelect.appendChild(allOpt);
        for (const loc of this.inventory.locations) {
          const opt = document.createElement('option');
          opt.value = String(loc.pk);
          opt.textContent = `${loc.name} (${loc.total_items})`;
          this.invLocationSelect.appendChild(opt);
        }
        this.invLocationSelect.value = cur;
      }
      const qs = new URLSearchParams({
        location: this.inventory.location,
        include_children: String(this.inventory.includeChildren),
        gap: this.inventory.gap,
      });
      if (this.inventory.search) qs.set('search', this.inventory.search);
      const data = await fdFetch(`${FD_API}inventory/items/?${qs}`);
      if (req !== this.inventory.request) return;
      this.inventory.items = data.items || [];
      this.inventory.progress = data.progress || null;
      this.inventory.counts = data.counts || {};
      this.renderInventory();
    } catch (error) {
      if (req !== this.inventory.request) return;
      this.invListEl.replaceChildren(fdInlineError(`Could not load inventory: ${error.message}`));
    }
  }

  renderInventory() {
    // Chips
    const chipDefs = [
      ['all', 'All'], ['unlabelled', 'Unlabelled'], ['no_rfid', 'No RFID'],
      ['uncounted', 'Uncounted'], ['review', 'Needs review'], ['sealed', 'Sealed'], ['opened', 'Opened'],
    ];
    this.invChipsEl.replaceChildren();
    for (const [key, label] of chipDefs) {
      const btn = fdButton(`${label} (${this.inventory.counts[key] ?? 0})`, () => {
        this.inventory.gap = key;
        this.loadInventory();
      }, { variant: `fd-chip${this.inventory.gap === key ? ' fd-chip-on' : ''}` });
      this.invChipsEl.appendChild(btn);
    }

    // Progress
    const p = this.inventory.progress || { total: 0, counted: 0, labelled: 0, rfid_linked: 0 };
    const stat = (label, a, b) => {
      const el = fdEl('span', 'fd-inv-stat');
      el.append(fdEl('span', 'fd-dim', label), fdEl('strong', '', `${a} / ${b}`));
      return el;
    };
    this.invProgressEl.replaceChildren(
      stat('Counted', p.counted, p.total),
      stat('Labelled', p.labelled, p.total),
      stat('RFID linked', p.rfid_linked, p.total),
    );

    const renderBulk = () => {
      const pickedRows = this.inventory.items.filter(r => this.inventory.picked.has(r.row_key));
      if (!pickedRows.length) {
        this.invBulkEl.hidden = true;
        return;
      }
      this.invBulkEl.hidden = false;
      const pickedReels = pickedRows.filter(r => r.reel_code).map(r => ({ code: r.reel_code, sealed: r.sealed, part: { name: r.part_name } }));
      this.invBulkEl.replaceChildren(
        fdEl('strong', '', `${pickedRows.length} selected`),
        fdButton('Move selected\u2026', () => this.moveInventoryModal(pickedRows), { variant: 'fd-btn-primary fd-btn-sm' }),
      );
      if (pickedReels.length) {
        this.invBulkEl.appendChild(fdButton(`Print ${pickedReels.length} label${pickedReels.length === 1 ? '' : 's'}\u2026`, () => {
          this.openPrintDialog(pickedReels, { context: pickedReels.every(r => r.sealed) ? 'sealed' : 'opened' });
        }, { variant: 'fd-btn-sm' }));
      }
      this.invBulkEl.appendChild(fdButton('Clear', () => { this.inventory.picked.clear(); this.renderInventory(); }, { variant: 'fd-btn-subtle fd-btn-sm' }));
    };
    renderBulk();

    this.invListEl.replaceChildren();
    if (!this.inventory.items.length) {
      this.invListEl.appendChild(fdEl('div', 'fd-empty', 'No filament stock matches this location and filter.'));
      return;
    }
    for (const row of this.inventory.items) {
      const card = fdEl('div', `fd-item${this.inventory.highlightKey === row.row_key ? ' fd-inv-row-highlight' : ''}${row.needs_review ? ' fd-item-warn' : ''}`);
      const cb = document.createElement('input');
      cb.type = 'checkbox';
      cb.checked = this.inventory.picked.has(row.row_key);
      cb.addEventListener('change', () => {
        if (cb.checked) this.inventory.picked.add(row.row_key);
        else this.inventory.picked.delete(row.row_key);
        renderBulk();
      });
      card.appendChild(cb);
      card.appendChild(fdFilamentThumb(row.thumbnail, row.part_name, { size: 'fd-thumb-md', hex: row.hex, sealed: row.sealed }));
      const info = fdEl('div', 'fd-item-info');
      const titleLine = fdEl('div', 'fd-item-title');
      if (row.reel_code) titleLine.append(fdEl('strong', '', `${row.reel_code} \u00b7 `));
      titleLine.appendChild(document.createTextNode(row.part_name));
      info.appendChild(titleLine);
      const meta = fdEl('div', 'fd-item-meta');
      meta.appendChild(fdBadge(fdKindLabel(row.kind), row.kind === 'spool' ? 'fd-badge-blue' : 'fd-badge-variant'));
      meta.appendChild(fdBadge(row.sealed ? 'Sealed' : (row.state === 'unlocated' ? 'No location' : 'Opened'), row.sealed ? 'fd-badge-green' : 'fd-badge-variant'));
      meta.appendChild(fdEl('span', '', row.location));
      meta.appendChild(fdEl('span', 'fd-dim', `Stock #${row.stock_pk}`));
      meta.appendChild(row.counted
        ? fdBadge(`Counted ${row.stocktake_date}`, 'fd-badge-green')
        : fdBadge('Uncounted', 'fd-badge-yellow'));
      if (row.reel_code) {
        meta.appendChild(row.has_rfid
          ? fdBadge(`RFID ${fdTagShort(row.rfid_uuid)}`, 'fd-badge-blue')
          : fdBadge('No RFID', 'fd-badge-orange'));
      } else {
        meta.appendChild(fdBadge('No Reel ID', 'fd-badge-yellow'));
      }
      info.appendChild(meta);
      card.appendChild(info);
      card.appendChild(fdEl('div', 'fd-item-qty', fdQty(row.quantity, row.unit_bucket)));

      const actions = fdEl('div', 'fd-item-actions');
      actions.appendChild(fdButton('Count', () => this.countInventoryModal(row), { variant: 'fd-btn-sm' }));
      if (row.reel_code) {
        if (!row.has_rfid) actions.appendChild(fdButton('Link RFID', () => this.linkRfidModal({ reelCode: row.reel_code }), { variant: 'fd-btn-sm' }));
        actions.appendChild(fdButton('Print', () => this.openPrintDialog([{ code: row.reel_code, sealed: row.sealed, part: { name: row.part_name } }], { context: row.sealed ? 'sealed' : 'opened' }), { variant: 'fd-btn-sm' }));
      } else if (row.sealed && !row.serialized) {
        actions.appendChild(fdButton('Batch label', () => this.batchLabelSealed(row.head), { variant: 'fd-btn-primary fd-btn-sm' }));
      }
      actions.appendChild(fdButton('Move', () => this.moveInventoryModal([row]), { variant: 'fd-btn-subtle fd-btn-sm' }));
      card.appendChild(actions);
      this.invListEl.appendChild(card);
    }
  }

  // ── Settings: Shelf & Geometry Manager ────────────────────────────────────

  async loadShelfLayouts({ silent = false } = {}) {
    if (!this.isStaff) return;
    const version = ++this.shelfLayouts.version;
    this.shelfLayouts.loading = true;
    if (!silent && this.settings.section === 'shelves') this.renderSettings();
    try {
      const next = await fdFetch(`${FD_API}inventory/location-layouts/`);
      if (this.disposed || version !== this.shelfLayouts.version) return;
      this.shelfLayouts.data = next;
      this.shelfLayouts.error = '';
      this.shelfLayouts.cacheBust = Date.now();
    } catch (error) {
      if (this.disposed || version !== this.shelfLayouts.version) return;
      this.shelfLayouts.error = error.message || 'Could not load shelf layouts.';
    } finally {
      if (version === this.shelfLayouts.version) {
        this.shelfLayouts.loading = false;
        if (this.settings.section === 'shelves') this.renderSettings();
      }
    }
  }

  async _moveShelfItems(payload, { onDone } = {}) {
    try {
      const res = await fdSend(`${FD_API}inventory/move/`, 'POST', payload);
      fdToast(`Moved ${res.moved?.length || 0} item(s) to ${res.location?.name || 'destination'}`);
      this.inventory.stale = true;
      await this.loadShelfLayouts({ silent: true });
      if (onDone) await onDone(res);
      return res;
    } catch (error) {
      if (error.status === 409 && error.body?.code === 'boundary_crossing') {
        const crossing = error.body.crossing;
        const transition = crossing === 'seal_to_open' ? 'open' : 'mark_sealed';
        const ok = window.confirm(`${error.body.detail || error.message}\n\nProceed with "${transition}" transition?`);
        if (!ok) return null;
        const res = await fdSend(`${FD_API}inventory/move/`, 'POST', { ...payload, transition });
        fdToast(`Moved ${res.moved?.length || 0} item(s) to ${res.location?.name || 'destination'}`);
        this.inventory.stale = true;
        await this.loadShelfLayouts({ silent: true });
        if (onDone) await onDone(res);
        return res;
      }
      fdToast(error.message || 'Move failed', 'error');
      throw error;
    }
  }

  _buildShelfSvg(shelfMap, items, { onHover, onSelect, selectedKey } = {}) {
    const SVG_NS = 'http://www.w3.org/2000/svg';
    const svgEl = (tag, attrs = {}, text = null) => {
      const el = document.createElementNS(SVG_NS, tag);
      for (const [k, v] of Object.entries(attrs)) {
        if (v !== undefined && v !== null) el.setAttribute(k, String(v));
      }
      if (text !== null) el.textContent = text;
      return el;
    };

    const ISO_KX = 0.45;
    const ISO_KY = 0.35;
    const dims = shelfMap.dimensions || {};
    const configured = Boolean(shelfMap.dimensions_configured);
    const shelfW = Number(dims.render_width_in || dims.width_in || 48);
    const shelfD = Number(dims.render_depth_in || dims.depth_in || 24);
    const shelfH = Number(dims.render_height_in || dims.usable_height_in || 12);

    const boxDims = shelfMap.box_dimensions || {};
    const spoolD = Array.isArray(boxDims.spool_in) ? boxDims.spool_in : [8.5, 8.5, 2.75];
    const refillD = Array.isArray(boxDims.refill_in) ? boxDims.refill_in : [7.25, 7.25, 2.5];
    const rowByKey = new Map((items || []).map(r => [r.row_key, r]));

    const overflowUnits = Array.isArray(shelfMap.unplaced_overflow) ? shelfMap.unplaced_overflow : [];
    const ovfGap = overflowUnits.length ? Math.max(3.5, shelfW * 0.07) : 0;
    const ovfBoxes = [];
    let ovfZoneW = 0;
    if (overflowUnits.length) {
      let ox = shelfW + ovfGap;
      let oy = 0;
      let colW = 0;
      for (const u of overflowUnits.slice(0, 24)) {
        const bd = u.kind === 'refill' ? refillD : spoolD;
        const [bLen, bH, bThick] = [Number(bd[0]), Number(bd[1]), Number(bd[2])];
        if (oy > 0 && oy + bLen > shelfD + 0.01) {
          ox += colW + 0.35;
          oy = 0;
          colW = 0;
        }
        ovfBoxes.push({
          ...u,
          x: ox,
          y: oy,
          z: 0,
          w: bThick,
          d: Math.min(bLen, shelfD),
          h: Math.min(bH, Math.max(shelfH, bH)),
          _isOverflowZone: true,
        });
        oy += bLen;
        colW = Math.max(colW, bThick);
      }
      if (ovfBoxes.length) {
        ovfZoneW = Math.max(6.0, Math.max(...ovfBoxes.map(b => b.x + b.w)) - (shelfW + ovfGap) + 1.0);
      }
    }

    const totalW = shelfW + (ovfBoxes.length ? (ovfGap + ovfZoneW) : 0);
    const maxH = Math.max(shelfH, ...ovfBoxes.map(b => b.z + b.h));

    const W = 960;
    const H = 450;
    const padL = 62;
    const padR = 66;
    const padT = 36;
    const padB = 56;
    const projW = totalW + shelfD * ISO_KX;
    const projH = maxH + shelfD * ISO_KY;
    const scale = Math.min((W - padL - padR) / Math.max(projW, 1), (H - padT - padB) / Math.max(projH, 1));
    const drawW = projW * scale;
    const drawH = projH * scale;
    const originX = padL + ((W - padL - padR) - drawW) / 2;
    const originY = padT + ((H - padT - padB) - drawH) / 2 + drawH;

    const pt = (x, y, z) => [originX + (x + y * ISO_KX) * scale, originY - (z + y * ISO_KY) * scale];
    const ptsStr = pts => pts.map(p => `${p[0].toFixed(1)},${p[1].toFixed(1)}`).join(' ');

    const parseHex = raw => {
      let s = String(raw || '').replace('#', '').trim();
      if (s.length === 3) s = s[0] + s[0] + s[1] + s[1] + s[2] + s[2];
      if (s.length === 8) s = s.slice(0, 6);
      if (!/^[0-9a-fA-F]{6}$/.test(s)) return [100, 116, 139];
      return [parseInt(s.slice(0, 2), 16), parseInt(s.slice(2, 4), 16), parseInt(s.slice(4, 6), 16)];
    };
    const shade = (rgb, factor) => {
      if (factor >= 1) {
        const t = Math.min(1, factor - 1);
        return `rgb(${Math.round(rgb[0] + (255 - rgb[0]) * t)},${Math.round(rgb[1] + (255 - rgb[1]) * t)},${Math.round(rgb[2] + (255 - rgb[2]) * t)})`;
      }
      return `rgb(${Math.round(rgb[0] * factor)},${Math.round(rgb[1] * factor)},${Math.round(rgb[2] * factor)})`;
    };
    const inkFor = rgb => ((0.299 * rgb[0] + 0.587 * rgb[1] + 0.114 * rgb[2]) / 255 >= 0.58 ? '#0f172a' : '#f8fafc');

    const svg = svgEl('svg', {
      viewBox: `0 0 ${W} ${H}`,
      class: 'fd-shelf-svg',
      role: 'img',
      'aria-label': 'Interactive 3D shelf map',
    });

    // Background + subtle gradient
    svg.appendChild(svgEl('rect', { x: 0, y: 0, width: W, height: H, rx: 10, fill: '#0f172a' }));

    // Shelf deck & back/left enclosure
    const fl0 = pt(0, 0, 0), fr0 = pt(shelfW, 0, 0), br0 = pt(shelfW, shelfD, 0), bl0 = pt(0, shelfD, 0);
    const fl1 = pt(0, 0, shelfH), fr1 = pt(shelfW, 0, shelfH), br1 = pt(shelfW, shelfD, shelfH), bl1 = pt(0, shelfD, shelfH);
    svg.appendChild(svgEl('polygon', { points: ptsStr([bl0, br0, br1, bl1]), fill: '#162032', stroke: '#475569', 'stroke-width': 1 }));
    svg.appendChild(svgEl('polygon', { points: ptsStr([fl0, bl0, bl1, fl1]), fill: '#141d2e', stroke: '#475569', 'stroke-width': 1 }));
    svg.appendChild(svgEl('polygon', { points: ptsStr([fl0, fr0, br0, bl0]), fill: '#1e293b', stroke: '#94a3b8', 'stroke-width': 1.2 }));

    const stepY = shelfD >= 16 ? 8.5 : Math.max(4, shelfD / 2);
    for (let gy = stepY; gy < shelfD - 0.5; gy += stepY) {
      const a = pt(0, gy, 0), b = pt(shelfW, gy, 0);
      svg.appendChild(svgEl('line', { x1: a[0], y1: a[1], x2: b[0], y2: b[1], stroke: '#2d3a4e', 'stroke-width': 1 }));
    }

    // Highlighted red dashed OVERFLOW ZONE floor pad
    if (ovfBoxes.length) {
      const zx0 = shelfW + ovfGap - 0.6;
      const zx1 = shelfW + ovfGap + ovfZoneW;
      const zfl = pt(zx0, 0, 0), zfr = pt(zx1, 0, 0), zbr = pt(zx1, shelfD, 0), zbl = pt(zx0, shelfD, 0);
      svg.appendChild(svgEl('polygon', {
        points: ptsStr([zfl, zfr, zbr, zbl]),
        fill: 'rgba(185, 28, 28, 0.24)',
        stroke: '#ef4444',
        'stroke-width': 2,
        'stroke-dasharray': '7 4',
      }));
    }

    const drawBox = box => {
      const isOvf = Boolean(box._isOverflowZone);
      const isSel = selectedKey && box.row_key === selectedKey;
      const rgb = parseHex(box.hex);
      const frontFill = `rgb(${rgb[0]},${rgb[1]},${rgb[2]})`;
      const topFill = shade(rgb, 1.24);
      const sideFill = shade(rgb, 0.72);
      const isFlat = box.orientation === 'flat_top' || box.orientation === 'flat_stack' || box.orientation === 'flat';
      let stroke = shade(rgb, 0.45);
      let sw = 1;
      if (isSel) { stroke = '#22c55e'; sw = 2.6; }
      else if (isOvf) { stroke = '#f87171'; sw = 2; }
      else if (box.needs_review) { stroke = '#f87171'; sw = 2; }
      else if (isFlat) { stroke = '#fbbf24'; sw = 1.8; }
      else if (box.is_overflow_col) { stroke = '#38bdf8'; sw = 1.8; }

      const { x, y, z, w, d, h } = box;
      const p000 = pt(x, y, z), p100 = pt(x + w, y, z), p101 = pt(x + w, y, z + h), p001 = pt(x, y, z + h);
      const p110 = pt(x + w, y + d, z), p111 = pt(x + w, y + d, z + h), p011 = pt(x, y + d, z + h);

      const g = svgEl('g', { class: `fd-shelf-box${isSel ? ' is-selected' : ''}${isOvf ? ' is-overflow' : ''}` });
      g.appendChild(svgEl('polygon', { points: ptsStr([p100, p110, p111, p101]), fill: sideFill, stroke, 'stroke-width': sw }));
      g.appendChild(svgEl('polygon', { points: ptsStr([p001, p101, p111, p011]), fill: topFill, stroke, 'stroke-width': sw }));
      g.appendChild(svgEl('polygon', { points: ptsStr([p000, p100, p101, p001]), fill: frontFill, stroke, 'stroke-width': sw }));

      // Facing Reel ID or S/R badge directly on front face
      const fw = p100[0] - p000[0];
      const fh = p000[1] - p001[1];
      const cx = (p000[0] + p100[0]) / 2;
      const cy = (p001[1] + p000[1]) / 2;
      const ink = inkFor(rgb);
      const code = String(box.reel_code || '').trim();
      const kindCh = box.kind === 'refill' ? 'R' : 'S';

      if (code && fw >= 10 && fh >= 12) {
        if (fh > fw * 1.4 && fh >= 32) {
          const fs = Math.max(9, Math.min(fw * 0.62, fh * 0.24, 15));
          g.appendChild(svgEl('text', {
            x: cx.toFixed(1),
            y: cy.toFixed(1),
            fill: ink,
            'font-size': fs.toFixed(1),
            'font-weight': 700,
            'text-anchor': 'middle',
            'dominant-baseline': 'central',
            transform: `rotate(-90 ${cx.toFixed(1)} ${cy.toFixed(1)})`,
            'pointer-events': 'none',
          }, code));
        } else {
          const fs = Math.max(8, Math.min(fw * 0.34, fh * 0.48, 14));
          g.appendChild(svgEl('text', {
            x: cx.toFixed(1),
            y: cy.toFixed(1),
            fill: ink,
            'font-size': fs.toFixed(1),
            'font-weight': 700,
            'text-anchor': 'middle',
            'dominant-baseline': 'central',
            'pointer-events': 'none',
          }, code));
        }
      } else if (fw >= 10 && fh >= 10) {
        const r = Math.max(4.5, Math.min(7.5, fw * 0.28, fh * 0.28));
        g.appendChild(svgEl('circle', { cx: cx.toFixed(1), cy: cy.toFixed(1), r: r.toFixed(1), fill: 'none', stroke: ink, 'stroke-width': 1.2, 'pointer-events': 'none' }));
        g.appendChild(svgEl('text', {
          x: cx.toFixed(1),
          y: (cy + 0.5).toFixed(1),
          fill: ink,
          'font-size': Math.max(7, r * 1.25).toFixed(1),
          'font-weight': 700,
          'text-anchor': 'middle',
          'dominant-baseline': 'central',
          'pointer-events': 'none',
        }, kindCh));
      }

      // Micro RFID dot near top of front face for labelled reels
      if (code && fw >= 10 && fh >= 26) {
        const rState = String(box.rfid_state || 'missing');
        const dotCol = rState === 'linked' ? '#22c55e' : rState === 'deferred' ? '#38bdf8' : rState === 'no_tag' ? '#94a3b8' : '#f59e0b';
        g.appendChild(svgEl('circle', {
          cx: cx.toFixed(1),
          cy: (p001[1] + 6).toFixed(1),
          r: 2.8,
          fill: dotCol,
          stroke: '#0f172a',
          'stroke-width': 0.8,
          'pointer-events': 'none',
        }));
      }

      const fullRow = rowByKey.get(box.row_key) || null;
      const tip = `${code || `Unlabelled #${box.stock_pk || '?'}`} · ${box.brand ? `${box.brand} ` : ''}${box.type || ''} ${box.colour || ''} (${box.kind === 'refill' ? 'Refill' : 'Spool'})${isOvf ? ' [OVERFLOW]' : ''}`;
      g.appendChild(svgEl('title', {}, tip));
      g.addEventListener('mouseenter', () => { if (onHover) onHover(box, fullRow); });
      g.addEventListener('mouseleave', () => { if (onHover) onHover(null, null); });
      g.addEventListener('click', () => { if (onSelect) onSelect(box, fullRow); });
      svg.appendChild(g);
    };

    const placedSorted = [...(shelfMap.placements || [])].sort(
      (a, b) => (a.z - b.z) || (b.y - a.y) || (a.x - b.x),
    );
    for (const box of placedSorted) drawBox(box);

    // Front shelf wireframe ceiling + right physical boundary highlight
    const boundCol = ovfBoxes.length ? '#f87171' : '#475569';
    svg.appendChild(svgEl('line', { x1: fl1[0], y1: fl1[1], x2: fr1[0], y2: fr1[1], stroke: '#475569', 'stroke-width': 1 }));
    svg.appendChild(svgEl('line', { x1: fl0[0], y1: fl0[1], x2: fl1[0], y2: fl1[1], stroke: '#475569', 'stroke-width': 1 }));
    svg.appendChild(svgEl('line', { x1: fr0[0], y1: fr0[1], x2: fr1[0], y2: fr1[1], stroke: boundCol, 'stroke-width': ovfBoxes.length ? 2.2 : 1 }));
    svg.appendChild(svgEl('line', { x1: fr1[0], y1: fr1[1], x2: br1[0], y2: br1[1], stroke: boundCol, 'stroke-width': ovfBoxes.length ? 1.8 : 1 }));

    // Draw overflow boxes + OVERFLOW banner pill
    if (ovfBoxes.length) {
      const ovfSorted = [...ovfBoxes].sort((a, b) => (b.y - a.y) || (a.x - b.x));
      for (const ob of ovfSorted) drawBox(ob);
      const zTop = pt(shelfW + ovfGap + ovfZoneW / 2, shelfD, maxH);
      const lx = Math.min(W - 86, zTop[0]);
      const ly = Math.max(20, zTop[1] - 18);
      const txt = `OVERFLOW (+${overflowUnits.length})`;
      const pw = txt.length * 7.4 + 18;
      svg.appendChild(svgEl('rect', { x: lx - pw / 2, y: ly - 11, width: pw, height: 22, rx: 6, fill: '#7f1d1d', stroke: '#f87171', 'stroke-width': 1.4 }));
      svg.appendChild(svgEl('text', { x: lx, y: ly, fill: '#fecaca', 'font-size': 11, 'font-weight': 700, 'text-anchor': 'middle', 'dominant-baseline': 'central' }, txt));
    }

    // Crisp vector dimension rulers (Width, Height, Depth)
    const rulerCol = configured ? '#94a3b8' : '#fbbf24';
    const pillBg = configured ? '#162234' : '#422a0a';
    const pillFg = configured ? '#e2e8f0' : '#fde047';
    const drawPill = (cx, cy, label) => {
      const pw = label.length * 6.8 + 16;
      svg.appendChild(svgEl('rect', { x: cx - pw / 2, y: cy - 10, width: pw, height: 20, rx: 5, fill: pillBg, stroke: rulerCol, 'stroke-width': 1 }));
      svg.appendChild(svgEl('text', { x: cx, y: cy, fill: pillFg, 'font-size': 11, 'font-weight': 700, 'text-anchor': 'middle', 'dominant-baseline': 'central' }, label));
    };

    // Width ruler (bottom front)
    const wy = fl0[1] + 22;
    svg.appendChild(svgEl('line', { x1: fl0[0], y1: fl0[1] + 4, x2: fl0[0], y2: wy + 5, stroke: rulerCol, 'stroke-width': 1.2 }));
    svg.appendChild(svgEl('line', { x1: fr0[0], y1: fr0[1] + 4, x2: fr0[0], y2: wy + 5, stroke: rulerCol, 'stroke-width': 1.2 }));
    svg.appendChild(svgEl('line', { x1: fl0[0], y1: wy, x2: fr0[0], y2: wy, stroke: rulerCol, 'stroke-width': 1.2 }));
    drawPill((fl0[0] + fr0[0]) / 2, wy, configured ? `W: ${shelfW}"` : `W: ~${shelfW}" (unset)`);

    // Height ruler (left front)
    const hx = fl0[0] - 18;
    svg.appendChild(svgEl('line', { x1: fl0[0] - 4, y1: fl0[1], x2: hx - 5, y2: fl0[1], stroke: rulerCol, 'stroke-width': 1.2 }));
    svg.appendChild(svgEl('line', { x1: fl1[0] - 4, y1: fl1[1], x2: hx - 5, y2: fl1[1], stroke: rulerCol, 'stroke-width': 1.2 }));
    svg.appendChild(svgEl('line', { x1: hx, y1: fl0[1], x2: hx, y2: fl1[1], stroke: rulerCol, 'stroke-width': 1.2 }));
    drawPill(Math.max(34, hx - 12), (fl0[1] + fl1[1]) / 2, configured ? `H: ${shelfH}"` : `H: ~${shelfH}"`);

    // Depth ruler (right side)
    const dAnchorX = ovfBoxes.length ? (shelfW + ovfGap + ovfZoneW) : shelfW;
    const df0 = pt(dAnchorX, 0, 0), db0 = pt(dAnchorX, shelfD, 0);
    svg.appendChild(svgEl('line', { x1: df0[0] + 12, y1: df0[1] + 6, x2: db0[0] + 12, y2: db0[1] + 6, stroke: rulerCol, 'stroke-width': 1.2 }));
    drawPill(Math.min(W - 36, (df0[0] + db0[0]) / 2 + 24), (df0[1] + db0[1]) / 2 + 6, configured ? `D: ${shelfD}"` : `D: ~${shelfD}"`);

    return svg;
  }

  _buildShelf2DSpine(shelfMap, items, { onSelect, selectedKey } = {}) {
    const rowByKey = new Map((items || []).map(r => [r.row_key, r]));
    const wrap = fdEl('div', 'fd-shelf-2d-wrap');
    const sections = shelfMap.sections || [];
    if (!sections.length) {
      wrap.appendChild(fdEl('div', 'fd-empty', 'No filament boxes currently placed on this shelf.'));
      return wrap;
    }
    for (const sec of sections) {
      const secBox = fdEl('div', 'fd-shelf-2d-sec');
      secBox.appendChild(fdEl('div', 'fd-shelf-2d-sec-title', sec.type || 'Other'));
      const strip = fdEl('div', 'fd-shelf-2d-strip');
      for (const col of (sec.columns || [])) {
        const card = fdEl('div', `fd-shelf-2d-col${col.is_overflow_col ? ' is-ovf-col' : ''}`);
        const sw = fdEl('div', 'fd-shelf-2d-swatch', `${col.spool_count ? `${col.spool_count}S` : ''}${col.spool_count && col.refill_count ? '+' : ''}${col.refill_count ? `${col.refill_count}R` : ''}` || '0');
        sw.style.background = col.hex || '#475569';
        card.appendChild(sw);
        card.appendChild(fdEl('div', 'fd-shelf-2d-colour', col.colour || 'Unknown'));
        const pills = fdEl('div', 'fd-shelf-2d-codes');
        for (const rk of (col.row_keys || [])) {
          const row = rowByKey.get(rk);
          const lbl = row?.reel_code || (row ? `#${row.stock_pk} ×${row.quantity}` : rk);
          const pBtn = fdButton(lbl, () => { if (onSelect && row) onSelect(row, row); }, {
            variant: `fd-btn-xs ${selectedKey === rk ? 'fd-btn-primary' : 'fd-btn-subtle'}`,
          });
          pills.appendChild(pBtn);
        }
        card.appendChild(pills);
        strip.appendChild(card);
      }
      secBox.appendChild(strip);
      wrap.appendChild(secBox);
    }
    return wrap;
  }

  _buildOverflowActionPanel(loc, shelfMap, allLocations, { onMoved } = {}) {
    const ovfUnits = shelfMap?.unplaced_overflow || shelfMap?.overflow_items || [];
    const ovfCount = ovfUnits.length || Number(loc.fit_summary?.overflow_count || 0);
    if (!ovfCount) return null;

    const suggestions = shelfMap?.overflow_suggestions || loc.overflow_suggestions || [];
    const panel = fdEl('div', 'fd-shelf-ovf-panel');
    const head = fdEl('div', 'fd-shelf-ovf-head');
    head.appendChild(fdEl('strong', '', `⚠ ${fdPlural(ovfCount, 'overflowing box', 'overflowing boxes')} exceed this shelf's dimensions`));
    head.appendChild(fdEl('span', 'fd-dim', 'Relocate overflow to a shelf with available space and matching materials:'));
    panel.appendChild(head);

    if (suggestions.length) {
      const sugList = fdEl('div', 'fd-shelf-ovf-list');
      for (const s of suggestions) {
        const row = fdEl('div', 'fd-shelf-ovf-row');
        const info = fdEl('div', 'fd-shelf-ovf-info');
        const top = fdEl('div', 'fd-item-meta');
        top.appendChild(fdEl('strong', '', s.target_short_name));
        if (s.target_name && s.target_name !== s.target_short_name) {
          top.appendChild(fdEl('span', 'fd-dim', s.target_name));
        }
        top.appendChild(fdBadge(s.fits_all ? 'Fits All' : `Fits ${s.fits_count}/${s.total_overflow}`, s.fits_all ? 'fd-badge-green' : 'fd-badge-amber'));
        info.appendChild(top);
        info.appendChild(fdEl('div', 'fd-dim', s.reason));
        const btn = fdButton(`Move Overflow → ${s.target_short_name}`, async () => {
          btn.disabled = true;
          try {
            await this._moveShelfItems(s.move_payload, { onDone: onMoved });
          } finally {
            btn.disabled = false;
          }
        }, { variant: 'fd-btn-primary fd-btn-sm' });
        row.append(info, btn);
        sugList.appendChild(row);
      }
      panel.appendChild(sugList);
    }

    // Fallback manual destination picker for any other same-class location
    const sameClassOthers = (allLocations || []).filter(
      c => c.pk !== loc.pk && Boolean(c.is_opened) === Boolean(loc.is_opened),
    );
    const defaultMovePayload = suggestions[0]?.move_payload || (() => {
      const reels = [];
      const stocks = [];
      const seen = new Set();
      for (const u of ovfUnits) {
        const k = u.row_key || (u.reel_code ? `reel:${u.reel_code}` : `stock:${u.stock_pk}`);
        if (seen.has(k)) continue;
        seen.add(k);
        if (u.reel_code) reels.push(u.reel_code);
        else if (u.stock_pk) stocks.push(Number(u.stock_pk));
      }
      return (reels.length || stocks.length) ? { reels, stock_items: stocks } : null;
    })();

    if (sameClassOthers.length && defaultMovePayload) {
      const customRow = fdEl('div', 'fd-shelf-ovf-custom');
      const sel = fdSelect(
        [['', 'Or move overflow to another shelf\u2026'], ...sameClassOthers.map(c => [String(c.pk), `${c.name}${c.fit_summary?.headline ? ` (${c.fit_summary.headline})` : ''}`])],
        '',
      );
      const goBtn = fdButton('Move', async () => {
        if (!sel.value) return;
        goBtn.disabled = true;
        try {
          await this._moveShelfItems({
            reels: defaultMovePayload.reels || [],
            stock_items: defaultMovePayload.stock_items || [],
            location: Number(sel.value),
          }, { onDone: onMoved });
        } finally {
          goBtn.disabled = false;
        }
      }, { variant: 'fd-btn-sm' });
      customRow.append(sel, goBtn);
      panel.appendChild(customRow);
    }

    return panel;
  }

  openShelfPreviewModal(loc) {
    const modal = fdModal({
      title: `Virtual Shelf Viewer · ${loc.short_name}`,
      subtitle: `${loc.name}${loc.fit_summary?.headline ? ` · ${loc.fit_summary.headline}` : ''}`,
      width: 1020,
    });
    const wrap = fdEl('div', 'fd-shelf-modal-wrap');
    modal.body.replaceChildren(wrap);
    modal.setFooter(fdButton('Close', () => modal.close(), { variant: 'fd-btn-subtle' }));

    let mode = '3d';
    let selectedBox = null;
    let selectedRow = null;
    let latestResp = null;

    const allLocations = this.shelfLayouts.data?.locations || [];

    const renderBody = () => {
      wrap.replaceChildren();
      if (!latestResp) {
        wrap.appendChild(fdEl('div', 'fd-dim fd-detail-loading', 'Loading live 3D shelf map & Reel IDs\u2026'));
        return;
      }
      const sm = latestResp.shelf_map;
      const items = latestResp.items || [];
      const dims = sm?.dimensions || {};
      const fit = sm?.fit || loc.fit_summary || {};

      // Top bar: view mode switcher + dimension/volume badges
      const topBar = fdEl('div', 'fd-shelf-modal-bar');
      const seg = fdEl('div', 'fd-shelf-seg');
      for (const [k, label] of [['3d', 'Interactive 3D'], ['2d', '2D Front-Spine'], ['png', 'Static PNG']]) {
        if (k === 'png' && !loc.preview_url) continue;
        seg.appendChild(fdButton(label, () => {
          mode = k;
          renderBody();
        }, { variant: `fd-btn-sm ${mode === k ? 'fd-btn-primary' : 'fd-btn-subtle'}` }));
      }
      topBar.appendChild(seg);

      const metaBadges = fdEl('div', 'fd-shelf-modal-badges');
      if (dims.width_in && dims.depth_in && dims.usable_height_in) {
        const vol = dims.volume_in3 ? ` · ${Math.round(dims.volume_in3).toLocaleString()} in\u00b3 (${(dims.volume_in3 / 1728).toFixed(1)} ft\u00b3)` : '';
        metaBadges.appendChild(fdBadge(`${dims.width_in}" × ${dims.depth_in}" × ${dims.usable_height_in}"${vol}`, 'fd-badge-variant'));
      } else {
        metaBadges.appendChild(fdBadge('Dimensions unset — configure W×D×H', 'fd-badge-amber'));
      }
      if (fit.headline) {
        const tone = fit.status === 'overflow' ? 'fd-badge-red' : (fit.status === 'tight' || fit.status === 'unconfigured') ? 'fd-badge-amber' : 'fd-badge-green';
        metaBadges.appendChild(fdBadge(fit.headline, tone));
      }
      topBar.appendChild(metaBadges);
      wrap.appendChild(topBar);

      // Legend + live hover readout (for 3D view)
      const hoverBar = fdEl('div', 'fd-shelf-hover-bar', 'Hover any filament box to inspect its Reel ID, colour, material & RFID · Click a box to select or move it');
      const updateHover = (box, row) => {
        if (!box) {
          hoverBar.textContent = 'Hover any filament box to inspect its Reel ID, colour, material & RFID · Click a box to select or move it';
          return;
        }
        hoverBar.replaceChildren();
        const sw = fdEl('span', 'fd-shelf-mini-swatch');
        sw.style.background = box.hex || '#64748b';
        const code = box.reel_code || `Unlabelled #${box.stock_pk || '?'}`;
        const parts = [
          code,
          box.brand || '',
          box.type || '',
          box.colour || '',
          box.kind === 'refill' ? 'Refill' : 'Spool',
          row ? `${row.quantity} ${row.unit || ''}`.trim() : '',
          `RFID: ${box.rfid_state || 'missing'}`,
          box._isOverflowZone ? '⚠ OVERFLOW (does not fit)' : (box.orientation || 'on_edge'),
        ].filter(Boolean);
        hoverBar.append(sw, fdEl('strong', '', parts[0]), fdEl('span', 'fd-dim', ` · ${parts.slice(1).join(' · ')}`));
      };

      if (mode === '3d' && sm && sm.layout_type !== 'rack') {
        wrap.appendChild(this._buildShelfSvg(sm, items, {
          selectedKey: selectedBox?.row_key || null,
          onHover: updateHover,
          onSelect: (box, row) => {
            selectedBox = box;
            selectedRow = row;
            renderBody();
          },
        }));
        wrap.appendChild(hoverBar);
        const legend = fdEl('div', 'fd-shelf-legend');
        legend.append(
          fdBadge('On-edge', 'fd-badge-variant'),
          fdBadge('Sky border = Overflow col', 'fd-badge-blue'),
          fdBadge('Amber = Flat-stacked', 'fd-badge-amber'),
          fdBadge('Red zone = Does not fit', 'fd-badge-red'),
          fdEl('span', 'fd-dim', 'Top dot: Green=RFID linked · Blue=Deferred · Amber=Missing RFID'),
        );
        wrap.appendChild(legend);
      } else if (mode === '2d' && sm) {
        wrap.appendChild(this._buildShelf2DSpine(sm, items, {
          selectedKey: selectedBox?.row_key || null,
          onSelect: (box, row) => {
            selectedBox = box;
            selectedRow = row;
            renderBody();
          },
        }));
      } else if (loc.preview_url) {
        const img = document.createElement('img');
        img.className = 'fd-shelf-modal-img';
        img.alt = `Isometric 3D shelf preview of ${loc.short_name}`;
        img.src = `${loc.preview_url}&width=940&height=500&_t=${this.shelfLayouts.cacheBust}`;
        wrap.appendChild(img);
      }

      // Selected box quick-inspector & move bar
      if (selectedBox) {
        const row = selectedRow || items.find(r => r.row_key === selectedBox.row_key);
        const insp = fdEl('div', 'fd-shelf-inspector');
        const left = fdEl('div', 'fd-shelf-insp-info');
        const sw = fdEl('span', 'fd-shelf-mini-swatch');
        sw.style.background = selectedBox.hex || '#64748b';
        const titleTxt = `${selectedBox.reel_code || `Unlabelled Stock #${selectedBox.stock_pk || '?'}`} · ${selectedBox.title || `${selectedBox.brand || ''} ${selectedBox.type || ''} ${selectedBox.colour || ''}`.trim()}`;
        left.append(sw, fdEl('strong', '', titleTxt));
        const subParts = [
          selectedBox.kind === 'refill' ? 'Refill' : 'Spool',
          row ? `${row.quantity} ${row.unit || ''}`.trim() : '',
          `RFID: ${selectedBox.rfid_state || 'missing'}`,
          selectedBox.counted ? 'Counted' : 'Uncounted',
          selectedBox._isOverflowZone ? 'OVERFLOW' : (selectedBox.orientation || 'on_edge'),
        ].filter(Boolean);
        left.appendChild(fdEl('span', 'fd-dim', subParts.join(' · ')));

        const right = fdEl('div', 'fd-shelf-insp-actions');
        const otherLocs = allLocations.filter(c => c.pk !== loc.pk);
        if (otherLocs.length && (selectedBox.reel_code || selectedBox.stock_pk)) {
          const moveSel = fdSelect(
            [['', 'Move this item to\u2026'], ...otherLocs.map(c => [String(c.pk), `${c.short_name}${c.is_opened ? ' (Opened)' : ' (Sealed)'}`])],
            '',
          );
          const moveBtn = fdButton('Move', async () => {
            if (!moveSel.value) return;
            moveBtn.disabled = true;
            try {
              await this._moveShelfItems({
                reels: selectedBox.reel_code ? [selectedBox.reel_code] : [],
                stock_items: !selectedBox.reel_code && selectedBox.stock_pk ? [Number(selectedBox.stock_pk)] : [],
                location: Number(moveSel.value),
              }, {
                onDone: async () => {
                  selectedBox = null;
                  selectedRow = null;
                  await fetchLive();
                },
              });
            } finally {
              moveBtn.disabled = false;
            }
          }, { variant: 'fd-btn-primary fd-btn-sm' });
          right.append(moveSel, moveBtn);
        }
        right.appendChild(fdButton('Clear', () => { selectedBox = null; selectedRow = null; renderBody(); }, { variant: 'fd-btn-subtle fd-btn-sm' }));
        insp.append(left, right);
        wrap.appendChild(insp);
      }

      // Actionable Overflow Relocation Panel
      const ovfPanel = this._buildOverflowActionPanel(loc, sm, allLocations, {
        onMoved: async () => {
          selectedBox = null;
          selectedRow = null;
          await fetchLive();
        },
      });
      if (ovfPanel) wrap.appendChild(ovfPanel);
    };

    const fetchLive = async () => {
      try {
        latestResp = await fdFetch(`${FD_API}inventory/items/?location=${encodeURIComponent(loc.pk)}&limit=500`);
        renderBody();
      } catch (e) {
        wrap.replaceChildren(fdInlineError(`Could not load interactive shelf map: ${e.message}`));
      }
    };
    renderBody();
    fetchLive();
  }

  renderShelvesSettings() {
    const wrap = fdEl('div', 'fd-settings-pane');
    const st = this.shelfLayouts;
    if (!st.data && !st.loading && !st.error) {
      this.loadShelfLayouts({ silent: true });
    }
    if (st.loading && !st.data) {
      wrap.appendChild(fdEl('div', 'fd-dim fd-detail-loading', 'Loading shelf geometry & layouts\u2026'));
      return wrap;
    }
    if (st.error && !st.data) {
      wrap.appendChild(fdInlineError(`Could not load shelf geometry: ${st.error}`));
      wrap.appendChild(fdButton('Retry', () => this.loadShelfLayouts(), { variant: 'fd-btn-sm' }));
      return wrap;
    }
    const data = st.data;
    if (!data) {
      wrap.appendChild(fdEl('div', 'fd-dim fd-detail-loading', 'Loading shelf geometry\u2026'));
      return wrap;
    }

    // 1. Default Spool & Refill Box Dimensions
    const boxSec = fdEl('section', 'fd-section');
    const boxHead = fdEl('div', 'fd-section-head');
    boxHead.appendChild(fdEl('h3', 'fd-section-title', 'Default Filament Box Dimensions'));
    boxHead.appendChild(fdEl('span', 'fd-section-help', 'Used by the 3D shelf packing solver & isometric previews (inches: Length × Height × Thickness)'));
    boxSec.appendChild(boxHead);

    const spoolDims = data.box_dims?.spool || [8.5, 8.5, 2.75];
    const refillDims = data.box_dims?.refill || [7.25, 7.25, 2.5];
    const makeDimInput = (val, placeholder) => {
      const inp = document.createElement('input');
      inp.type = 'number';
      inp.step = '0.05';
      inp.min = '0.25';
      inp.max = '48';
      inp.value = val ?? '';
      inp.placeholder = placeholder;
      inp.className = 'fd-input fd-shelf-num';
      return inp;
    };
    const spL = makeDimInput(spoolDims[0], '8.5');
    const spH = makeDimInput(spoolDims[1], '8.5');
    const spT = makeDimInput(spoolDims[2], '2.75');
    const rfL = makeDimInput(refillDims[0], '7.25');
    const rfH = makeDimInput(refillDims[1], '7.25');
    const rfT = makeDimInput(refillDims[2], '2.5');
    const spVol = fdEl('span', 'fd-dim fd-shelf-vol-inline');
    const rfVol = fdEl('span', 'fd-dim fd-shelf-vol-inline');
    const updateBoxVols = () => {
      const sv = Number(spL.value) * Number(spH.value) * Number(spT.value);
      const rv = Number(rfL.value) * Number(rfH.value) * Number(rfT.value);
      spVol.textContent = sv > 0 ? `${sv.toFixed(1)} in\u00b3 / box` : '';
      rfVol.textContent = rv > 0 ? `${rv.toFixed(1)} in\u00b3 / box` : '';
    };
    for (const inp of [spL, spH, spT, rfL, rfH, rfT]) inp.addEventListener('input', updateBoxVols);
    updateBoxVols();

    const boxGrid = fdEl('div', 'fd-shelf-box-grid');
    const spRow = fdEl('div', 'fd-shelf-box-row');
    spRow.append(fdEl('strong', '', 'Spool box (in):'), spL, fdEl('span', 'fd-dim', '×'), spH, fdEl('span', 'fd-dim', '×'), spT, spVol);
    const rfRow = fdEl('div', 'fd-shelf-box-row');
    rfRow.append(fdEl('strong', '', 'Refill box (in):'), rfL, fdEl('span', 'fd-dim', '×'), rfH, fdEl('span', 'fd-dim', '×'), rfT, rfVol);
    boxGrid.append(spRow, rfRow);
    const boxErr = fdErrorBox();
    const boxActions = fdEl('div', 'fd-item-actions');
    const saveBoxBtn = fdButton('Save box dimensions', async () => {
      boxErr.hidden = true;
      saveBoxBtn.disabled = true;
      try {
        const next = await fdSend(`${FD_API}inventory/location-layouts/`, 'PUT', {
          box_dims: {
            spool: `${spL.value},${spH.value},${spT.value}`,
            refill: `${rfL.value},${rfH.value},${rfT.value}`,
          },
        });
        this.shelfLayouts.data = next;
        this.shelfLayouts.cacheBust = Date.now();
        this.inventory.stale = true;
        fdToast('Saved default filament box dimensions');
        this.renderSettings();
      } catch (e) {
        boxErr.textContent = e.message;
        boxErr.hidden = false;
      } finally {
        saveBoxBtn.disabled = false;
      }
    }, { variant: 'fd-btn-primary fd-btn-sm' });
    boxActions.appendChild(saveBoxBtn);
    boxSec.append(boxGrid, boxErr, boxActions);
    wrap.appendChild(boxSec);

    // 2. Storage Locations & Shelf Geometry
    const locSec = fdEl('section', 'fd-section');
    const locHead = fdEl('div', 'fd-section-head');
    locHead.appendChild(fdEl('h3', 'fd-section-title', 'Storage Locations & Shelf Geometry'));
    locHead.appendChild(fdEl('span', 'fd-section-help', `Sealed / Opened syncs directly with InvenTree's "${data.opened_root?.name || 'Opened'}" location tree · Printer slots excluded`));
    locHead.appendChild(fdButton('Refresh', () => this.loadShelfLayouts(), { variant: 'fd-btn-subtle fd-btn-sm' }));
    locSec.appendChild(locHead);

    // Filter pills + Add Location picker
    const toolbar = fdEl('div', 'fd-shelf-toolbar');
    const pills = fdEl('div', 'fd-shelf-filter-pills');
    const allLocs = data.locations || [];
    const filterDefs = [
      ['all', `All (${allLocs.length})`],
      ['sealed', `Sealed (${allLocs.filter(l => !l.is_opened).length})`],
      ['opened', `Opened (${allLocs.filter(l => l.is_opened).length})`],
    ];
    for (const [key, label] of filterDefs) {
      const btn = fdButton(label, () => {
        this.shelfLayouts.filter = key;
        this.renderSettings();
      }, { variant: `fd-btn-sm ${st.filter === key ? 'fd-btn-primary' : 'fd-btn-subtle'}` });
      pills.appendChild(btn);
    }
    toolbar.appendChild(pills);

    const avail = data.available_locations || [];
    if (avail.length) {
      const addWrap = fdEl('div', 'fd-shelf-add-wrap');
      const addSel = fdSelect(
        [['', 'Add / configure another location\u2026'], ...avail.map(l => [String(l.pk), `${l.name}${l.is_opened ? ' (Opened)' : ' (Sealed)'}`])],
        '',
      );
      const addBtn = fdButton('Add location', async () => {
        if (!addSel.value) return;
        const chosen = avail.find(l => String(l.pk) === addSel.value);
        addBtn.disabled = true;
        try {
          const next = await fdSend(`${FD_API}inventory/location-layouts/`, 'PUT', {
            location_pk: Number(addSel.value),
            layout_type: chosen?.is_opened ? 'rack' : 'shelf',
            orientation_mode: 'auto',
          });
          this.shelfLayouts.data = next;
          this.shelfLayouts.cacheBust = Date.now();
          this.inventory.stale = true;
          fdToast(`Added ${chosen?.short_name || 'location'} to Shelf Manager`);
          this.renderSettings();
        } catch (e) {
          fdToast(e.message, 'error');
        } finally {
          addBtn.disabled = false;
        }
      }, { variant: 'fd-btn-sm' });
      addWrap.append(addSel, addBtn);
      toolbar.appendChild(addWrap);
    }
    locSec.appendChild(toolbar);

    const visibleLocs = allLocs.filter(loc => {
      if (st.filter === 'sealed') return !loc.is_opened;
      if (st.filter === 'opened') return loc.is_opened;
      return true;
    });

    if (!visibleLocs.length) {
      locSec.appendChild(fdEl('div', 'fd-empty', 'No storage locations match this filter.'));
    } else {
      const list = fdEl('div', 'fd-shelf-list');
      for (const loc of visibleLocs) {
        list.appendChild(this._renderShelfLocationCard(loc, data));
      }
      locSec.appendChild(list);
    }
    wrap.appendChild(locSec);
    return wrap;
  }

  _renderShelfLocationCard(loc, data) {
    const card = fdEl('div', 'fd-shelf-card');
    const layout = loc.layout || {};
    const fit = loc.fit_summary || {};
    let draftOpened = Boolean(loc.is_opened);

    // Header: location name, badges, Sealed/Opened toggle
    const head = fdEl('div', 'fd-shelf-card-head');
    const titleWrap = fdEl('div', 'fd-shelf-card-title');
    titleWrap.appendChild(fdEl('strong', '', loc.short_name));
    if (loc.name !== loc.short_name) {
      titleWrap.appendChild(fdEl('span', 'fd-dim', loc.name));
    }
    titleWrap.appendChild(fdBadge(fdPlural(loc.total_items || 0, 'item'), 'fd-badge-variant'));
    const fitBadgeTone = fit.status === 'overflow' ? 'fd-badge-red'
      : (fit.status === 'tight' || fit.status === 'unconfigured') ? 'fd-badge-amber'
        : 'fd-badge-green';
    if (fit.headline) {
      titleWrap.appendChild(fdBadge(fit.headline, fitBadgeTone));
    }
    head.appendChild(titleWrap);

    // Sealed / Opened class switcher
    const classWrap = fdEl('div', 'fd-shelf-class-wrap');
    const sealedParentRow = fdEl('div', 'fd-shelf-parent-row');
    sealedParentRow.hidden = true;
    const defaultSealedParent = data.opened_root?.parent_pk == null ? '' : String(data.opened_root.parent_pk);
    const parentOpts = (data.sealed_parents || []).map(p => [p.pk == null ? '' : String(p.pk), p.name]);
    const sealedParentSel = fdSelect(parentOpts, defaultSealedParent);
    sealedParentRow.append(fdEl('span', 'fd-dim', 'Move under sealed parent:'), sealedParentSel);

    if (loc.can_toggle_class) {
      const seg = fdEl('div', 'fd-shelf-seg');
      const btnSealed = fdButton('Sealed', () => {
        draftOpened = false;
        syncClassUi();
      }, { variant: 'fd-btn-sm' });
      const btnOpened = fdButton('Opened', () => {
        draftOpened = true;
        syncClassUi();
      }, { variant: 'fd-btn-sm' });
      const syncClassUi = () => {
        btnSealed.className = `fd-btn fd-btn-sm ${!draftOpened ? 'fd-btn-primary' : 'fd-btn-subtle'}`;
        btnOpened.className = `fd-btn fd-btn-sm ${draftOpened ? 'fd-btn-primary' : 'fd-btn-subtle'}`;
        sealedParentRow.hidden = !(loc.is_opened && !draftOpened);
      };
      syncClassUi();
      seg.append(btnSealed, btnOpened);
      classWrap.appendChild(seg);
    } else {
      classWrap.appendChild(fdBadge(
        loc.is_opened ? 'Opened (locked)' : 'Sealed (locked)',
        'fd-badge-variant',
        loc.toggle_block_reason || '',
      ));
    }
    head.appendChild(classWrap);
    card.append(head, sealedParentRow);

    // Body: left form + right isometric preview
    const body = fdEl('div', 'fd-shelf-card-body');
    const form = fdEl('div', 'fd-shelf-form');

    const typeSel = fdSelect([
      ['shelf', 'Shelf (3D Isometric + 2D Spine)'],
      ['rack', 'Rack (Variable-Row Columns)'],
      ['bin', 'Bin (3D Box Container)'],
    ], layout.layout_type || (loc.is_opened ? 'rack' : 'shelf'));

    const orientSel = fdSelect([
      ['auto', 'Auto (on-edge → flat)'],
      ['on_edge', 'On-edge only'],
      ['flat', 'Flat stacks'],
      ['mixed', 'Mixed (spine + flat)'],
    ], layout.orientation_mode || 'auto');

    const makeNum = (val, placeholder) => {
      const inp = document.createElement('input');
      inp.type = 'number';
      inp.step = '0.25';
      inp.min = '0.5';
      inp.max = '9999';
      inp.value = val ?? '';
      inp.placeholder = placeholder;
      inp.className = 'fd-input fd-shelf-num';
      return inp;
    };
    const wInp = makeNum(layout.width_in, '48');
    const dInp = makeNum(layout.depth_in, '24');
    const hInp = makeNum(layout.usable_height_in, '12');
    const volText = fdEl('div', 'fd-dim fd-shelf-vol-readout');

    const rackInp = document.createElement('input');
    rackInp.type = 'text';
    rackInp.className = 'fd-input';
    rackInp.placeholder = 'e.g. 10, 8, 5';
    rackInp.value = Array.isArray(layout.rack_column_rows) && layout.rack_column_rows.length
      ? layout.rack_column_rows.join(', ')
      : '';
    const rackHelp = fdEl('div', 'fd-dim fd-shelf-vol-readout');

    const notesInp = document.createElement('input');
    notesInp.type = 'text';
    notesInp.className = 'fd-input';
    notesInp.maxLength = 200;
    notesInp.placeholder = 'Optional shelf notes (e.g. Top steel shelf, Spools front)';
    notesInp.value = layout.notes || '';

    const updateReadouts = () => {
      const w = Number(wInp.value);
      const d = Number(dInp.value);
      const h = Number(hInp.value);
      if (w > 0 && d > 0 && h > 0) {
        const in3 = w * d * h;
        const ft3 = in3 / 1728;
        volText.textContent = `Volume: ${in3.toLocaleString(undefined, { maximumFractionDigits: 1 })} in\u00b3 (${ft3.toFixed(2)} ft\u00b3)`;
      } else {
        volText.textContent = 'Enter Width, Depth & Usable Height to calculate cubic volume';
      }
      const nums = rackInp.value.split(/[,\s]+/).map(s => parseInt(s, 10)).filter(n => Number.isFinite(n) && n > 0);
      if (nums.length) {
        const total = nums.reduce((a, b) => a + b, 0);
        rackHelp.textContent = `${total} total slots across ${fdPlural(nums.length, 'column')} ([${nums.join(', ')}])`;
      } else {
        rackHelp.textContent = 'Comma-separated row counts per column (empty defaults to [10])';
      }
    };
    for (const inp of [wInp, dInp, hInp, rackInp]) inp.addEventListener('input', updateReadouts);

    const row1 = fdEl('div', 'fd-shelf-row-grid');
    const typeField = fdField('Layout type', typeSel);
    const orientField = fdField('Orientation mode', orientSel);
    row1.append(typeField, orientField);

    const dimsRow = fdEl('div', 'fd-shelf-dims-grid');
    dimsRow.append(
      fdField('Width (in)', wInp),
      fdField('Depth (in)', dInp),
      fdField('Usable height (in)', hInp),
    );
    const rackField = fdField('Rack column rows', rackInp);
    const notesField = fdField('Notes', notesInp);

    const syncModeVisibility = () => {
      const isRack = typeSel.value === 'rack';
      orientField.hidden = isRack;
      rackField.hidden = !isRack;
      rackHelp.hidden = !isRack;
      volText.hidden = isRack && !(Number(wInp.value) > 0 && Number(dInp.value) > 0 && Number(hInp.value) > 0);
    };
    typeSel.addEventListener('change', syncModeVisibility);
    updateReadouts();
    syncModeVisibility();

    const errBox = fdErrorBox();
    const actions = fdEl('div', 'fd-item-actions');
    const saveBtn = fdButton('Save shelf layout', async () => {
      errBox.hidden = true;
      saveBtn.disabled = true;
      try {
        const payload = {
          location_pk: loc.pk,
          layout_type: typeSel.value,
          orientation_mode: orientSel.value,
          width_in: wInp.value === '' ? null : wInp.value,
          depth_in: dInp.value === '' ? null : dInp.value,
          usable_height_in: hInp.value === '' ? null : hInp.value,
          rack_column_rows: rackInp.value,
          notes: notesInp.value,
        };
        if (loc.can_toggle_class && draftOpened !== Boolean(loc.is_opened)) {
          payload.is_opened = draftOpened;
          if (!draftOpened) {
            payload.sealed_parent_pk = sealedParentSel.value === '' ? null : Number(sealedParentSel.value);
          }
        }
        const next = await fdSend(`${FD_API}inventory/location-layouts/`, 'PUT', payload);
        this.shelfLayouts.data = next;
        this.shelfLayouts.cacheBust = Date.now();
        this.inventory.stale = true;
        this.locations = null;
        fdToast(`Saved geometry for ${loc.short_name}`);
        this.renderSettings();
      } catch (e) {
        errBox.textContent = e.message;
        errBox.hidden = false;
      } finally {
        saveBtn.disabled = false;
      }
    }, { variant: 'fd-btn-primary fd-btn-sm' });
    actions.appendChild(saveBtn);
    if (loc.preview_url || layout.layout_type !== 'rack') {
      actions.appendChild(fdButton('Interactive 3D view', () => this.openShelfPreviewModal(loc), { variant: 'fd-btn-subtle fd-btn-sm' }));
    }

    form.append(row1, dimsRow, volText, rackField, rackHelp, notesField, errBox, actions);
    body.appendChild(form);

    // Right column: cached isometric PNG preview thumbnail (click opens interactive 3D SVG viewer)
    if (loc.preview_url) {
      const prevBox = fdEl('div', 'fd-shelf-preview-box');
      const img = document.createElement('img');
      img.className = 'fd-shelf-preview-img';
      img.loading = 'lazy';
      img.alt = `Isometric preview of ${loc.short_name}`;
      img.src = `${loc.preview_url}&width=560&height=300&_t=${this.shelfLayouts.cacheBust}`;
      img.addEventListener('click', () => this.openShelfPreviewModal(loc));
      prevBox.appendChild(img);
      prevBox.appendChild(fdEl('div', 'fd-dim fd-shelf-preview-cap', 'Click for interactive 3D viewer & Reel IDs'));
      body.appendChild(prevBox);
    }

    card.appendChild(body);

    // Inline actionable Overflow Relocation banner directly on the Shelf Manager card
    if (Number(fit.overflow_count || 0) > 0) {
      const cardOvf = this._buildOverflowActionPanel(loc, null, data.locations || [], {
        onMoved: () => this.renderSettings(),
      });
      if (cardOvf) card.appendChild(cardOvf);
    }

    return card;
  }

  // ── Settings: Label Printers & Layouts ─────────────────────────────────────

  renderLabelPrintersSettings(data, send) {
    const wrap = fdEl('div', 'fd-settings-pane');
    const bundle = data.labels || {};
    const printers = bundle.printers || [];
    const profiles = bundle.profiles || {};
    const policy = bundle.policy || {};

    const headBox = fdEl('section', 'fd-section');
    const headRow = fdEl('div', 'fd-section-head');
    headRow.appendChild(fdEl('h3', 'fd-section-title', 'Label Printers & Centralized Layouts'));
    headRow.appendChild(fdEl('span', 'fd-section-help', `Bundle version: ${bundle.layout_version || '—'} · Synced to Pi Readers via SSE & ETag`));
    headRow.appendChild(fdButton('Add printer', () => this.editLabelPrinterModal(null, profiles, () => send.reload()), { variant: 'fd-btn-primary fd-btn-sm' }));
    headBox.appendChild(headRow);

    if (!printers.length) {
      headBox.appendChild(fdEl('div', 'fd-empty', 'No label printers configured yet.'));
    } else {
      const list = fdEl('div', 'fd-form');
      for (const p of printers) {
        const card = fdEl('div', 'fd-lp-card');
        const top = fdEl('div', 'fd-item-meta');
        top.appendChild(fdEl('strong', '', p.name));
        if (p.is_default) top.appendChild(fdBadge('Default', 'fd-badge-green'));
        top.appendChild(fdBadge(p.profile_id, 'fd-badge-blue'));
        top.appendChild(fdBadge(p.transport, 'fd-badge-variant'));
        if (p.roll && p.profile_id === 'dymo_lw450_twin_turbo') top.appendChild(fdBadge(`Roll: ${p.roll}`, 'fd-badge-variant'));
        card.appendChild(top);
        card.appendChild(fdEl('div', 'fd-dim', p.address ? `Target: ${p.address}` : 'Deferred preview mode (no hardware target set)'));
        const btns = fdEl('div', 'fd-item-actions');
        btns.appendChild(fdButton('Edit', () => this.editLabelPrinterModal(p, profiles, () => send.reload()), { variant: 'fd-btn-sm' }));
        btns.appendChild(fdButton('Test preview', () => this.openPrintDialog([{ code: 'M2SX', sealed: true, kind: 'spool', part: { name: 'Sample Filament' } }], { context: 'sealed' }), { variant: 'fd-btn-subtle fd-btn-sm' }));
        if (p.id) {
          btns.appendChild(fdButton('Delete', async () => {
            if (!window.confirm(`Delete label printer "${p.name}"?`)) return;
            await fdSend(`${FD_API}settings/label-printers/${p.id}/delete/`, 'POST', {});
            this.labelBundle = null;
            send.reload();
          }, { variant: 'fd-btn-danger-subtle fd-btn-sm' }));
        }
        card.appendChild(btns);
        list.appendChild(card);
      }
      headBox.appendChild(list);
    }
    wrap.appendChild(headBox);

    // Policy card
    const polBox = fdEl('section', 'fd-section');
    const polHead = fdEl('div', 'fd-section-head');
    polHead.appendChild(fdEl('h3', 'fd-section-title', 'Verification & Stock Protection Policy'));
    polBox.appendChild(polHead);
    polBox.appendChild(fdEl('div', 'fd-dim', `Pi Reader Scan-to-Verify: single=${policy.scan_verify_single ? 'ON' : 'OFF'}, batch=${policy.scan_verify_batch ? 'ON' : 'OFF'}. Adjust toggles under Settings → Bambu Collector.`));
    wrap.appendChild(polBox);

    // Layout JSON editor
    const layoutBox = fdEl('section', 'fd-section');
    const lHead = fdEl('div', 'fd-section-head');
    lHead.appendChild(fdEl('h3', 'fd-section-title', 'Declarative Label Layout Overrides'));
    lHead.appendChild(fdEl('span', 'fd-section-help', 'Changes push live to Dashboard, collector & Pi Readers'));
    layoutBox.appendChild(lHead);
    const profSel = fdSelect(Object.keys(profiles).map(id => [id, profiles[id].name || id]), Object.keys(profiles)[0] || '');
    const lblSel = fdSelect([], '');
    const editor = document.createElement('textarea');
    editor.className = 'fd-layout-editor';
    const lGrid = fdEl('div', 'fd-field-grid');
    lGrid.append(fdField('Profile', profSel), fdField('Label size', lblSel));
    layoutBox.append(lGrid, editor);
    const errBox = fdErrorBox();
    layoutBox.appendChild(errBox);
    const syncLayoutEditor = () => {
      const prof = profiles[profSel.value];
      const labels = prof?.labels || [];
      lblSel.replaceChildren();
      for (const l of labels) {
        const opt = document.createElement('option');
        opt.value = l.id;
        opt.textContent = l.name || l.id;
        lblSel.appendChild(opt);
      }
      if (labels[0]) editor.value = JSON.stringify(labels[0], null, 2);
    };
    const loadSelectedLayout = () => {
      const prof = profiles[profSel.value];
      const lbl = (prof?.labels || []).find(l => l.id === lblSel.value);
      editor.value = lbl ? JSON.stringify(lbl, null, 2) : '{}';
    };
    profSel.addEventListener('change', syncLayoutEditor);
    lblSel.addEventListener('change', loadSelectedLayout);
    syncLayoutEditor();
    const lBtns = fdEl('div', 'fd-item-actions');
    lBtns.appendChild(fdButton('Save layout override', async () => {
      errBox.hidden = true;
      try {
        const definition = JSON.parse(editor.value);
        await fdSend(`${FD_API}settings/label-layouts/`, 'POST', {
          profile_id: profSel.value,
          label_id: lblSel.value,
          definition,
        });
        this.labelBundle = null;
        fdToast('Layout saved & syncing to Pi Readers');
        send.reload();
      } catch (e) {
        errBox.textContent = e.message;
        errBox.hidden = false;
      }
    }, { variant: 'fd-btn-primary fd-btn-sm' }));
    lBtns.appendChild(fdButton('Reset to built-in', async () => {
      errBox.hidden = true;
      try {
        await fdSend(`${FD_API}settings/label-layouts/reset/`, 'POST', {
          profile_id: profSel.value,
          label_id: lblSel.value,
        });
        this.labelBundle = null;
        fdToast('Reset to built-in layout');
        send.reload();
      } catch (e) {
        errBox.textContent = e.message;
        errBox.hidden = false;
      }
    }, { variant: 'fd-btn-subtle fd-btn-sm' }));
    layoutBox.appendChild(lBtns);
    wrap.appendChild(layoutBox);
    return wrap;
  }

  editLabelPrinterModal(printer, profiles, onDone) {
    const modal = fdModal({ title: printer ? `Edit ${printer.name}` : 'Add label printer', width: 560 });
    const form = fdEl('form', 'fd-form');
    const nameIn = fdInput('text', { required: true, value: printer?.name || '', placeholder: 'Workshop Dymo 450' });
    const slugIn = fdInput('text', { value: printer?.slug || '', placeholder: 'auto-generated if empty' });
    const profSel = fdSelect(Object.keys(profiles).map(id => [id, profiles[id].name || id]), printer?.profile_id || 'dymo_lw450_twin_turbo');
    const transSel = fdSelect([
      ['dymo_usb_pi', 'Dymo USB (Pi Reader — USB only)'],
      ['dymo_usb', 'Dymo USB (collector host /dev/usb/lp*)'],
      ['brother_ql_net', 'Brother QL Network (TCP/9100)'],
      ['ipp_cups', 'IPP / CUPS Queue'],
      ['deferred', 'Deferred (preview only)'],
    ], printer?.transport || 'dymo_usb_pi');
    const addrIn = fdInput('text', { value: printer?.address || '', placeholder: '/dev/dymo-450-twin-turbo or /dev/usb/lp0' });
    const rollSel = fdSelect([['', '— Select roll (required) —'], ['left', 'Left roll'], ['right', 'Right roll']], printer?.roll || '');
    const rollField = fdField('Dymo Twin Turbo roll (required)', rollSel);
    const syncProfileConstraints = () => {
      const isDymo = profSel.value === 'dymo_lw450_twin_turbo';
      for (const opt of transSel.options) {
        opt.hidden = isDymo && !['dymo_usb_pi', 'dymo_usb'].includes(opt.value);
        opt.disabled = opt.hidden;
      }
      if (isDymo && !['dymo_usb_pi', 'dymo_usb'].includes(transSel.value)) transSel.value = 'dymo_usb_pi';
      if (isDymo && !addrIn.value.trim()) addrIn.value = '/dev/dymo-450-twin-turbo';
      rollField.hidden = !isDymo;
      rollSel.required = isDymo;
    };
    profSel.addEventListener('change', syncProfileConstraints);
    syncProfileConstraints();
    const fmtSel = fdSelect([['reel_prefix', 'REEL:CODE'], ['reel_code', 'CODE Only'], ['stock_id', 'Stock ID'], ['inventree_json', 'InvenTree JSON']], printer?.barcode_format || 'reel_prefix');
    const defCb = document.createElement('input');
    defCb.type = 'checkbox';
    defCb.checked = Boolean(printer?.is_default);
    const defLbl = fdEl('label', 'fd-inline-check');
    defLbl.append(defCb, fdEl('span', '', 'Set as default printer'));
    form.append(
      fdField('Name', nameIn),
      fdField('Slug', slugIn),
      fdField('Profile', profSel),
      fdField('Transport', transSel),
      fdField('Device path / host / IPP URI', addrIn),
      rollField,
      fdField('Default barcode format', fmtSel),
      defLbl,
    );
    const errBox = fdErrorBox();
    form.appendChild(errBox);
    modal.body.replaceChildren(form);
    const submit = fdSubmit('Save printer', modal, errBox, async () => {
      if (!form.reportValidity()) return;
      await fdSend(`${FD_API}settings/label-printers/`, 'POST', {
        ...(printer?.id ? { id: printer.id } : {}),
        name: nameIn.value.trim(),
        slug: slugIn.value.trim(),
        profile_id: profSel.value,
        transport: transSel.value,
        address: addrIn.value.trim(),
        roll: rollSel.value,
        barcode_format: fmtSel.value,
        is_default: defCb.checked,
      });
      this.labelBundle = null;
      modal.close();
      fdToast('Label printer saved & syncing');
      onDone?.();
    });
    modal.setFooter(fdButton('Cancel', () => modal.close(), { variant: 'fd-btn-subtle' }), submit);
  }

  renderCollectorSettings(data, send, printerSend) {
    const wrap = fdEl('div', 'fd-settings-pane');
    const collector = data.collector || {};
    const section = (title, help, ...buttons) => {
      const box = fdEl('section', 'fd-section');
      const head = fdEl('div', 'fd-section-head');
      head.appendChild(fdEl('h3', 'fd-section-title', title));
      if (help) head.appendChild(fdEl('span', 'fd-section-help', help));
      for (const b of buttons) head.appendChild(b);
      box.appendChild(head);
      wrap.appendChild(box);
      return box;
    };
    const padded = (box, ...children) => {
      const inner = fdEl('div', 'fd-section-body');
      inner.append(...children);
      box.appendChild(inner);
      return inner;
    };

    const statusBadge = !collector.user_configured
      ? fdBadge('User not configured', 'fd-badge-yellow')
      : collector.pending && !collector.approved
        ? fdBadge('Pending approval', 'fd-badge-yellow')
        : !collector.approved
          ? fdBadge('Not enrolled', 'fd-badge-variant')
          : collector.online
            ? fdBadge('Online', 'fd-badge-green')
            : fdBadge('Offline', 'fd-badge-orange');

    const headBox = section(
      'Bambu Collector service',
      'Maintains printer MQTT links and proxies Pi RFID scanners',
      statusBadge,
      fdButton('Refresh', () => this.loadSettings(), { icon: 'refresh', variant: 'fd-btn-sm fd-btn-subtle' }),
    );
    const body = padded(headBox);

    if (!collector.user_configured) {
      body.appendChild(fdEl('div', 'fd-alert fd-alert-yellow',
        'Select the "Printer collector user" in InvenTree Admin > Plugins > Part Tile View, create an API token for that user, and pass it to the bambu-collector container.'));
    }
    if (collector.pending) {
      const alert = fdEl('div', 'fd-alert fd-alert-yellow');
      alert.appendChild(fdEl('strong', '', 'A collector key is waiting for approval'));
      alert.appendChild(fdEl('div', '', `Compare this fingerprint with the collector log before approving${collector.pending.version ? ` (collector ${collector.pending.version})` : ''}:`));
      alert.appendChild(fdEl('code', 'fd-mono fd-fingerprint', fdFingerprint(collector.pending.fingerprint)));
      const btns = fdEl('div', 'fd-modal-actions');
      btns.appendChild(fdAction('Approve key', () => printerSend('collector/approve/', { fingerprint: collector.pending.fingerprint }, 'Collector key approved'), { variant: 'fd-btn-primary fd-btn-sm' }));
      btns.appendChild(fdAction('Reject', () => {
        if (!window.confirm('Reject this collector key?')) return null;
        return printerSend('collector/revoke/', { fingerprint: collector.pending.fingerprint }, 'Collector key rejected');
      }, { variant: 'fd-btn-subtle fd-btn-sm' }));
      alert.appendChild(btns);
      body.appendChild(alert);
    }

    if (collector.approved) {
      const key = collector.approved;
      const facts = fdEl('dl', 'fd-facts');
      const fact = (label, value) => { facts.append(fdEl('dt', '', label), fdEl('dd', '', value)); };
      fact('Fingerprint', fdFingerprint(key.fingerprint));
      fact('Approved', `${fdDate(key.approved_at, true)}${key.by ? ` by ${key.by}` : ''}`);
      fact('Last contact', key.last_seen_at ? `${fdDate(key.last_seen_at, true)} (${fdAgo(key.last_seen_at)})` : 'Never');
      fact('Version', key.version || '\u2014');
      fact('Started', key.heartbeat?.started_at ? fdDate(key.heartbeat.started_at, true) : '\u2014');
      fact('Undelivered updates', String(key.heartbeat?.queue_depth ?? 0));
      fact('Discovery', key.heartbeat?.discovery || 'off');
      fact('Pi scanners', `${(data.readers || []).filter(r => r.status === 'approved').length} approved`
        + `${(data.readers || []).some(r => r.status === 'pending') ? ` \u00b7 ${(data.readers || []).filter(r => r.status === 'pending').length} pending` : ''}`);
      body.appendChild(facts);

      const actions = fdEl('div', 'fd-modal-actions fd-settings-actions');
      actions.appendChild(fdAction('Sync scanners now', () => send('collector/command/', { kind: 'readers_sync' }, 'Requested scanner inventory sync'), { variant: 'fd-btn-sm' }));
      actions.appendChild(fdAction('Reconnect all printers', () => send('collector/command/', { kind: 'printers_reconnect' }, 'Queued reconnect for all printers'), { variant: 'fd-btn-sm' }));
      actions.appendChild(fdAction('Revoke key\u2026', () => {
        if (!window.confirm('Revoke the collector key? Printer connections stop and every access code must be entered again after a new key is approved.')) return null;
        return printerSend('collector/revoke/', { fingerprint: key.fingerprint }, 'Collector key revoked');
      }, { variant: 'fd-btn-sm fd-btn-danger-subtle' }));
      body.appendChild(actions);
    } else if (!collector.pending) {
      body.appendChild(fdEl('div', 'fd-dim', 'No collector has enrolled yet.'));
    }

    if (!collector.approved || !collector.online) {
      const cli = fdEl('div', 'fd-settings-cli');
      cli.appendChild(fdEl('div', 'fd-dim', 'Host container command (run on the Docker host):'));
      const codeRow = fdEl('div', 'fd-token-row');
      const cmdText = 'docker compose --profile bambu up -d --build bambu-collector';
      const code = fdEl('code', 'fd-mono fd-code-block', cmdText);
      const copy = fdButton('Copy', () => fdCopy(cmdText, copy), { icon: 'copy', variant: 'fd-btn-sm fd-btn-subtle' });
      codeRow.append(code, copy);
      cli.appendChild(codeRow);
      body.appendChild(cli);
    }

    const commandStrip = this.renderCommandStrip(data.commands || []);
    if (commandStrip) body.appendChild(commandStrip);

    // Editable operational settings
    if (data.collector_settings?.length) {
      const sbox = section('Operational settings', 'Applied immediately in InvenTree and picked up by the collector on its next poll');
      const form = fdEl('form', 'fd-settings-form');
      const controls = [];
      for (const item of data.collector_settings) {
        if (item.type === 'bool') {
          const wrapRow = fdEl('label', 'fd-settings-bool');
          const box = document.createElement('input');
          box.type = 'checkbox';
          box.className = 'fd-check';
          box.checked = Boolean(item.value);
          const text = fdEl('span', 'fd-settings-bool-text');
          text.append(fdEl('strong', '', item.label), fdEl('span', 'fd-dim', item.help));
          wrapRow.append(box, text);
          form.appendChild(wrapRow);
          controls.push({ item, read: () => box.checked });
        } else {
          const input = fdInput('number', { value: item.value, step: 1, required: true });
          input.classList.add('fd-settings-num');
          form.appendChild(fdField(item.label, input, item.help));
          controls.push({ item, read: () => Number(input.value) });
        }
      }
      const err = fdErrorBox();
      const saveRow = fdEl('div', 'fd-modal-actions');
      const saveBtn = fdButton('Save settings', async () => {
        err.hidden = true;
        if (!form.reportValidity()) return;
        const payload = {};
        for (const c of controls) payload[c.item.key] = c.read();
        saveBtn.disabled = true;
        try {
          await send('collector/', payload, 'Collector settings saved');
        } catch (error) {
          err.textContent = error.message;
          err.hidden = false;
        } finally {
          saveBtn.disabled = false;
        }
      }, { variant: 'fd-btn-primary fd-btn-sm' });
      saveRow.appendChild(saveBtn);
      form.append(err, saveRow);
      form.addEventListener('submit', event => { event.preventDefault(); saveBtn.click(); });
      padded(sbox, form);
    }

    if (data.events?.length) {
      const ebox = section('Recent activity', 'Collector, Pi scanner and printer audit log');
      const list = fdEl('ol', 'fd-timeline');
      for (const item of data.events) {
        const entry = fdEl('li');
        entry.appendChild(fdEl('div', 'fd-timeline-title', item.message || item.kind));
        entry.appendChild(fdEl('div', 'fd-dim', `${fdDate(item.at, true)}${item.by ? ` \u00b7 ${item.by}` : ''}${item.audit ? ' \u00b7 audit' : ''}`));
        list.appendChild(entry);
      }
      padded(ebox, list);
    }
    return wrap;
  }

  renderCommandStrip(commands) {
    const active = commands.filter(c => c.status === 'pending' || c.status === 'dispatched');
    const recentFailed = commands.filter(c => c.status === 'failed').slice(0, 2);
    if (!active.length && !recentFailed.length) return null;
    const box = fdEl('div', 'fd-settings-cmds');
    for (const cmd of active) {
      const row = fdEl('div', 'fd-alert fd-alert-blue fd-cmd-row');
      const label = cmd.kind.replace(/_/g, ' ');
      const target = cmd.payload?.reader_id ? ` (${cmd.payload.reader_id})` : '';
      row.appendChild(fdEl('span', '', `${cmd.status === 'pending' ? 'Queued' : 'Sent to collector'}: ${label}${target}\u2026`));
      box.appendChild(row);
    }
    for (const cmd of recentFailed) {
      const row = fdEl('div', 'fd-alert fd-alert-red fd-cmd-row');
      row.appendChild(fdEl('span', '', `Failed: ${cmd.kind.replace(/_/g, ' ')} \u2014 ${cmd.error || 'Unknown error'}`));
      box.appendChild(row);
    }
    return box;
  }

  renderScannerSettings(data, send) {
    const wrap = fdEl('div', 'fd-settings-pane');
    const collector = data.collector || {};
    const readers = data.readers || [];
    const pending = readers.filter(r => r.status === 'pending');
    const approved = readers.filter(r => r.status === 'approved');
    const revoked = readers.filter(r => r.status === 'revoked');

    const section = (title, help, ...buttons) => {
      const box = fdEl('section', 'fd-section');
      const head = fdEl('div', 'fd-section-head');
      head.appendChild(fdEl('h3', 'fd-section-title', title));
      if (help) head.appendChild(fdEl('span', 'fd-section-help', help));
      for (const b of buttons) head.appendChild(b);
      box.appendChild(head);
      wrap.appendChild(box);
      return box;
    };
    const padded = (box, ...children) => {
      const inner = fdEl('div', 'fd-section-body');
      inner.append(...children);
      box.appendChild(inner);
      return inner;
    };

    const topBox = section(
      'Pi Scanners',
      data.readers_updated_at ? `Synced ${fdAgo(data.readers_updated_at)}` : 'Waiting for first heartbeat from collector',
      fdAction('Sync now', () => send('collector/command/', { kind: 'readers_sync' }, 'Requested scanner sync'), { variant: 'fd-btn-sm fd-btn-subtle', disabled: !collector.approved }),
      fdButton('Add scanner\u2026', () => this.createScannerDialog(send), { variant: 'fd-btn-sm fd-btn-primary', disabled: !collector.approved }),
    );
    const topBody = padded(topBox);

    if (!collector.approved) {
      topBody.appendChild(fdEl('div', 'fd-alert fd-alert-yellow', 'Approve the Bambu collector key first before managing Pi scanners.'));
    } else if (!collector.online) {
      topBody.appendChild(fdEl('div', 'fd-alert fd-alert-orange', 'The Bambu collector is currently offline. Actions will be queued and executed when it reconnects.'));
    }

    const commandStrip = this.renderCommandStrip(data.commands || []);
    if (commandStrip) topBody.appendChild(commandStrip);

    if (pending.length) {
      const pbox = section('Waiting for approval', 'Verify the 6-character pairing code shown on the Pi screen before approving');
      const pbody = padded(pbox);
      for (const reader of pending) {
        const card = fdEl('div', 'fd-alert fd-alert-yellow fd-pairing-card');
        const main = fdEl('div', 'fd-pairing-main');
        const codeCol = fdEl('div', 'fd-pairing-code-wrap');
        codeCol.appendChild(fdEl('div', 'fd-dim fd-pairing-label', 'Pairing code'));
        codeCol.appendChild(fdEl('div', 'fd-mono fd-pairing-code', reader.pairing_code || '\u2014'));
        main.appendChild(codeCol);

        const infoCol = fdEl('div', 'fd-pairing-info');
        const draftKey = reader.reader_id;
        const nameInput = fdInput('text', {
          maxLength: 80,
          value: this.settings.draftNames.has(draftKey) ? this.settings.draftNames.get(draftKey) : reader.name,
          placeholder: 'Scanner name',
        });
        nameInput.setAttribute('aria-label', `Name for ${reader.reader_id}`);
        nameInput.addEventListener('input', () => this.settings.draftNames.set(draftKey, nameInput.value));
        infoCol.appendChild(fdField('Display name', nameInput));
        infoCol.appendChild(fdEl('div', 'fd-item-meta', [
          reader.reader_id,
          reader.device_id ? `Device ID: ${reader.device_id}` : null,
          reader.last_ip || 'unknown IP',
          reader.app_version ? `v${reader.app_version}` : null,
          reader.last_seen_at ? `seen ${fdAgo(reader.last_seen_at)}` : null,
        ].filter(Boolean).join(' \u00b7 ')));
        main.appendChild(infoCol);

        const actions = fdEl('div', 'fd-pairing-actions');
        const busy = Boolean(reader.pending_command);
        if (busy) {
          actions.appendChild(fdBadge('Working\u2026', 'fd-badge-blue'));
        } else {
          actions.appendChild(fdAction('Approve', async () => {
            const name = nameInput.value.trim();
            await send('readers/approve/', {
              reader_id: reader.reader_id,
              pairing_code: reader.pairing_code,
              name: name || undefined,
            }, `Approval queued for ${name || reader.reader_id}`);
            this.settings.draftNames.delete(draftKey);
          }, { variant: 'fd-btn-primary fd-btn-sm' }));
          actions.appendChild(fdAction('Reject', () => {
            if (!window.confirm(`Reject pairing request from ${reader.name} (${reader.pairing_code})?`)) return null;
            this.settings.draftNames.delete(draftKey);
            return send('readers/delete/', { reader_id: reader.reader_id }, `Rejected ${reader.name}`);
          }, { variant: 'fd-btn-subtle fd-btn-sm' }));
        }
        main.appendChild(actions);
        card.appendChild(main);
        pbody.appendChild(card);
      }
    }

    const rbox = section('Registered scanners', approved.length ? `${fdPlural(approved.length, 'approved scanner')}` : 'No approved scanners yet');
    if (!approved.length && !revoked.length) {
      padded(rbox, fdEl('div', 'fd-dim', 'No Pi scanners registered yet. Tap Register on the Pi touchscreen, or click Add scanner\u2026 to create a pre-issued token.'));
    }
    const renderRow = (reader) => {
      const row = fdEl('div', 'fd-item fd-scanner-row');
      const info = fdEl('div', 'fd-item-info');
      const title = fdEl('div', 'fd-item-title');
      if (reader.status === 'approved') {
        const dot = fdEl('span', `fd-status-dot ${reader.online ? 'fd-dot-on' : 'fd-dot-off'}`);
        dot.title = reader.online ? 'Online (seen recently)' : 'Offline';
        title.appendChild(dot);
      }
      title.appendChild(document.createTextNode(reader.name));
      title.appendChild(fdBadge(
        reader.status === 'approved' ? (reader.online ? 'online' : 'approved') : 'revoked',
        reader.status === 'approved' ? (reader.online ? 'fd-badge-green' : 'fd-badge-blue') : 'fd-badge-orange',
      ));
      if (reader.pending_command) title.appendChild(fdBadge(`${reader.pending_command.kind.replace('reader_', '')}\u2026`, 'fd-badge-blue'));
      if (reader.status === 'approved' && !reader.token_claimed) {
        title.appendChild(fdBadge('Waiting to claim token', 'fd-badge-yellow'));
      }
      info.appendChild(title);
      info.appendChild(fdEl('div', 'fd-item-meta', [
        reader.reader_id,
        reader.last_ip || 'no IP',
        reader.app_version ? `v${reader.app_version}` : null,
        reader.last_seen_at ? `last seen ${fdDate(reader.last_seen_at, true)}` : 'never seen',
      ].filter(Boolean).join(' \u00b7 ')));
      if (reader.device_id) {
        const devLine = fdEl('div', 'fd-item-meta');
        devLine.append(
          document.createTextNode('Device ID: '),
          fdEl('span', 'fd-mono', reader.device_id),
        );
        info.appendChild(devLine);
      }
      row.appendChild(info);
      const actions = fdEl('div', 'fd-item-actions');
      const disabled = Boolean(reader.pending_command);
      actions.appendChild(fdButton('Rename\u2026', () => this.renameScannerDialog(reader, send), { variant: 'fd-btn-sm', disabled }));
      if (reader.status === 'approved') {
        actions.appendChild(fdAction('Revoke', () => {
          if (!window.confirm(`Revoke ${reader.name}? Its Bearer token stops working immediately.`)) return null;
          return send('readers/revoke/', { reader_id: reader.reader_id }, `Revoke queued for ${reader.name}`);
        }, { variant: 'fd-btn-sm fd-btn-danger-subtle', disabled }));
      } else {
        actions.appendChild(fdAction('Delete', () => {
          if (!window.confirm(`Delete revoked scanner ${reader.name}?`)) return null;
          return send('readers/delete/', { reader_id: reader.reader_id }, `Delete queued for ${reader.name}`);
        }, { variant: 'fd-btn-sm fd-btn-danger-subtle', disabled }));
      }
      row.appendChild(actions);
      return row;
    };
    for (const reader of approved) rbox.appendChild(renderRow(reader));
    if (revoked.length) {
      const revBox = section('Revoked scanners', 'Blocked from authenticating until deleted');
      for (const reader of revoked) revBox.appendChild(renderRow(reader));
    }
    return wrap;
  }

  renameScannerDialog(reader, send) {
    const modal = fdModal({ title: 'Rename scanner', subtitle: reader.reader_id });
    const form = fdEl('form', 'fd-form');
    const name = fdInput('text', { required: true, maxLength: 80, value: reader.name });
    form.appendChild(fdField('Display name', name));
    const error = fdErrorBox();
    form.appendChild(error);
    modal.body.appendChild(form);
    const submit = fdSubmit('Save', modal, error, async () => {
      if (!form.reportValidity()) return;
      await send('readers/rename/', { reader_id: reader.reader_id, name: name.value.trim() }, 'Rename queued');
      modal.close();
    });
    form.addEventListener('submit', event => { event.preventDefault(); submit.click(); });
    modal.setFooter(fdButton('Cancel', () => modal.close(), { variant: 'fd-btn-subtle' }), submit);
    name.focus();
  }

  createScannerDialog(send) {
    const modal = fdModal({ title: 'Add scanner (pre-issued token)', subtitle: 'Generate a token once without pairing codes' });
    const form = fdEl('form', 'fd-form');
    form.appendChild(fdEl('p', 'fd-intro', 'The token is generated securely and returned once. Only its SHA-256 hash is sent to the collector — it is never stored in plaintext.'));
    const name = fdInput('text', { required: true, maxLength: 80, placeholder: 'e.g. Bench Pi Scanner' });
    const readerId = fdInput('text', { maxLength: 64, placeholder: 'Optional (auto-generated if blank)' });
    form.appendChild(fdField('Scanner name', name));
    form.appendChild(fdField('Reader ID', readerId, '3\u201364 letters, digits, dots, underscores or hyphens.'));
    const error = fdErrorBox();
    form.appendChild(error);
    modal.body.appendChild(form);
    const submit = fdSubmit('Create token', modal, error, async () => {
      if (!form.reportValidity()) return;
      const body = { name: name.value.trim() };
      if (readerId.value.trim()) body.reader_id = readerId.value.trim();
      const result = await send('readers/create/', body, 'Scanner created');
      const token = result?.issued_token;
      const issued = result?.issued_reader || {};
      const wrap = fdEl('div', 'fd-form');
      wrap.appendChild(fdEl('div', 'fd-alert fd-alert-yellow', 'Copy this token now. It cannot be shown again once you close this dialog.'));
      const facts = fdEl('dl', 'fd-facts');
      facts.append(fdEl('dt', '', 'Scanner'), fdEl('dd', '', issued.name || body.name));
      facts.append(fdEl('dt', '', 'Reader ID'), fdEl('dd', 'fd-mono', issued.reader_id || '\u2014'));
      wrap.appendChild(facts);
      const tokenRow = fdEl('div', 'fd-token-row');
      const code = fdEl('code', 'fd-mono fd-code-block', token || '');
      const copy = fdButton('Copy', () => fdCopy(token || '', copy), { icon: 'copy', variant: 'fd-btn-primary fd-btn-sm' });
      tokenRow.append(code, copy);
      wrap.appendChild(tokenRow);
      wrap.appendChild(fdEl('div', 'fd-dim', 'It will become active on the collector on its next heartbeat (usually within a few seconds).'));
      modal.body.replaceChildren(wrap);
      modal.setFooter(fdButton('Done', () => modal.close(), { variant: 'fd-btn-primary' }));
    });
    form.addEventListener('submit', event => { event.preventDefault(); submit.click(); });
    modal.setFooter(fdButton('Cancel', () => modal.close(), { variant: 'fd-btn-subtle' }), submit);
    name.focus();
  }

  renderPrintersSettings(data, printerSend) {
    return this.printerSettings(data, printerSend, { includeCollector: false, includeEvents: false });
  }

  // ── Attention & help ───────────────────────────────────────────────────────

  async showAttention() {
    await this.loadAttention();
    const data = this.attention;
    const modal = fdModal({ title: 'Reels needing attention', width: 620 });
    modal.setFooter(fdButton('Close', () => modal.close(), { variant: 'fd-btn-primary' }));
    if (!data) {
      modal.body.appendChild(fdInlineError('Could not load reel alerts.'));
      return;
    }
    const list = (title, help, reels, describe, actionLabel, action) => {
      if (!reels.length) return;
      modal.body.appendChild(fdEl('div', 'fd-step', `${title} (${reels.length})`));
      modal.body.appendChild(fdEl('p', 'fd-intro', help));
      const box = fdEl('div', 'fd-section');
      for (const reel of reels) {
        const row = fdEl('div', 'fd-item');
        row.appendChild(fdReelPill(reel, { onClick: () => { modal.close(); this.showReel(reel.code); } }));
        const info = fdEl('div', 'fd-item-info');
        info.appendChild(fdEl('div', 'fd-item-title', reel.part.name));
        const described = describe(reel);
        info.appendChild(described instanceof Node ? described : fdEl('div', 'fd-item-meta', described));
        row.appendChild(info);
        const actions = fdEl('div', 'fd-item-actions');
        actions.appendChild(fdButton(actionLabel, () => { modal.close(); action(reel); }, { variant: 'fd-btn-sm' }));
        row.appendChild(actions);
        box.appendChild(row);
      }
      modal.body.appendChild(box);
    };
    list('Needs review', 'Their stock was changed, moved or removed outside the dashboard, or one reel ID covers several packages.', data.exceptions,
      reel => reel.exceptions.map(problem => problem.label).join(' \u00b7 '), 'Review', reel => this.showReel(reel.code));
    const unsplit = data.unsplit || [];
    if (unsplit.length) {
      modal.body.appendChild(fdEl('div', 'fd-step', `Opened stock to split (${unsplit.length})`));
      modal.body.appendChild(fdEl('p', 'fd-intro', 'Each holds several packages in one stock entry without reel IDs. Select the variant and press Assign ID to split it.'));
      const box = fdEl('div', 'fd-section');
      for (const stock of unsplit) {
        const row = fdEl('div', 'fd-item');
        const info = fdEl('div', 'fd-item-info');
        info.appendChild(fdEl('div', 'fd-item-title', stock.part.name));
        const meta = fdEl('div', 'fd-item-meta');
        meta.appendChild(fdEl('span', '', fdCounted(stock.unit_bucket) ? fdPlural(Number(stock.quantity), 'package') : fdQty(stock.quantity, stock.unit_bucket)));
        meta.appendChild(fdEl('span', '', stock.location));
        meta.appendChild(fdLink(`Stock #${stock.pk}`, fdStockUrl(stock.pk), 'fd-link fd-dim'));
        info.appendChild(meta);
        row.appendChild(info);
        box.appendChild(row);
      }
      modal.body.appendChild(box);
    }
    if (data.exceptions.length || unsplit.length) {
      modal.body.appendChild(fdButton('Show only filaments that need review', () => { modal.close(); this.showNeedsReview(); }, { variant: 'fd-btn-sm' }));
    }
    list('Almost empty', `Remaining estimate at or below ${data.low_percent}%. Retire them when finished.`, data.low_alerts,
      reel => `${fdNumber(reel.latest_reading?.percent, 0)}% left${reel.stock?.location ? ` \u00b7 ${reel.stock.location}` : ''}`,
      'Retire', reel => this.retireReel(reel));
    const unknown = data.unknown_remaining || [];
    list('Unknown remaining', 'Opened reels with no remaining estimate yet. Set the amount left or clear the alert.', unknown,
      reel => `${reel.has_telemetry ? 'Waiting for printer telemetry' : 'No printer telemetry'}${reel.stock?.location ? ` \u00b7 ${reel.stock.location}` : ''}`,
      'Clear', reel => this.dismissUnknownAlert(reel));
    const suggestions = data.retire_suggestions || [];
    list('Printer reports empty', 'The latest printer estimate is at or below the retire threshold. Retire them once the spool is really finished.', suggestions,
      reel => {
        const meta = fdEl('div', 'fd-item-meta', `${fdNumber(reel.latest_reading?.percent, 0)}% left`);
        if (reel.printer?.placement) {
          meta.appendChild(document.createTextNode(' \u00b7 '));
          meta.appendChild(this.slotLink(reel.printer.placement, { prefix: '' }));
        }
        return meta;
      },
      'Retire', reel => this.retireReel(reel));
    if (!data.exceptions.length && !unsplit.length && !data.low_alerts.length && !unknown.length && !suggestions.length) modal.body.appendChild(fdEl('div', 'fd-alert', 'Nothing needs attention.'));
  }

  showHelp() {
    const modal = fdModal({ title: 'How the filament dashboard works', width: 620 });
    modal.setFooter(fdButton('Got it', () => modal.close(), { variant: 'fd-btn-primary' }));
    const steps = fdEl('ol', 'fd-steps');
    const step = (title, text) => {
      const item = fdEl('li');
      item.appendChild(fdEl('strong', '', title));
      item.appendChild(fdEl('div', 'fd-dim', text));
      steps.appendChild(item);
    };
    step('Sealed stock', 'Spools and refills in any location other than your opened location count as sealed.');
    step('Label sealed packages (optional)', 'Choose Assign ID on sealed stock to give unopened packages a reel ID without opening them. Sealed reels can stay in any location; their ID shows a lock and a dashed green outline. Opening one (or loading it in a printer) moves it to the opened location. If an opened reel is really still sealed, use Mark as still sealed.');
    step('Open a spool or refill', 'Select its variant, then choose Open spool or Open refill. One package moves to the opened location and gets a new 4-character reel ID such as M2SX. Write it on the spool.');
    step('Update remaining (optional)', 'Record roughly how much is left. Reels at or below the low threshold are flagged as almost empty.');
    step('Retire', 'When a reel is empty, retire it. Its stock is removed and it counts as used, which drives the burn rate.');
    step('Printers (optional)', 'With the Bambu collector running, AMS RFID tags are linked to reel IDs once (Printers \u203a Unlinked tags). After that the dashboard shows which slot each reel is in and saves the printer\u2019s remaining estimate. Untagged spools can be assigned to a slot by hand.');
    step('Stock follows the reel', 'Each printer, AMS and slot gets a stock location under the opened filament location. Loading a reel moves its stock into the slot; unloading moves it to \u201cUnloaded \u2013 needs shelving\u201d and its ID glows red. Use Needs shelving on the Reels tab to record where you put the spool. Each reel remembers its home shelf.');
    modal.body.appendChild(steps);
    modal.body.appendChild(fdEl('div', 'fd-step', 'Reading a row'));
    const legend = fdEl('div', 'fd-help-legend');
    for (const segment of FD_SEGMENTS) {
      const item = fdEl('div', 'fd-legend-item');
      const swatch = fdEl('span', 'fd-swatch');
      swatch.style.background = segment.striped ? `repeating-linear-gradient(135deg, ${segment.color} 0 3px, transparent 3px 5px)` : segment.color;
      if (segment.striped) swatch.style.boxShadow = `inset 0 0 0 1px ${segment.color}`;
      item.appendChild(swatch);
      item.appendChild(fdEl('strong', '', segment.label));
      item.appendChild(fdEl('span', 'fd-dim', segment.help));
      legend.appendChild(item);
    }
    modal.body.appendChild(legend);
    const notes = fdEl('ul', 'fd-plain-list');
    notes.appendChild(fdEl('li', '', 'Burn rate = filament used up in the selected period \u00f7 tracked days. It is marked Preliminary until 30 days are tracked.'));
    notes.appendChild(fdEl('li', '', 'Cover = stock on hand (plus on-order when Count on-order is on) \u00f7 burn rate. Rows below the reorder threshold, or below the part minimum stock, are flagged Reorder.'));
    notes.appendChild(fdEl('li', '', 'Use the Reel ID box in the toolbar to look up any reel, including retired ones.'));
    modal.body.appendChild(notes);
  }
}

function fdToast(message, error = false) {
  let host = document.getElementById('fd-toasts');
  if (!host) {
    host = fdEl('div', 'fd-toasts');
    host.id = 'fd-toasts';
    host.setAttribute('role', 'status');
    host.setAttribute('aria-live', 'polite');
    document.body.appendChild(host);
  }
  const toast = fdEl('div', `fd-toast${error ? ' fd-toast-error' : ''}`, message);
  host.appendChild(toast);
  setTimeout(() => toast.classList.add('fd-toast-out'), 3200);
  setTimeout(() => toast.remove(), 3600);
}

function fdRenderUnavailable(target) {
  target.innerHTML = '';
  fdInjectStyles();
  const box = fdEl('div', 'fd-alert fd-unavailable');
  box.setAttribute('role', 'status');
  box.appendChild(fdEl('strong', '', 'Filament Dashboard is not available yet'));
  box.appendChild(fdEl('div', '', 'An administrator must enable "App integration" in InvenTree plugin settings, restart InvenTree and run database migrations (invoke migrate). The Tile View panel keeps working meanwhile.'));
  target.appendChild(box);
}

// ── Styles ───────────────────────────────────────────────────────────────────

function fdInjectStyles() {
  const id = 'fd-styles-v10';
  if (document.getElementById(id)) return;
  document.getElementById('fd-styles')?.remove();
  document.getElementById('fd-styles-v2')?.remove();
  document.getElementById('fd-styles-v3')?.remove();
  document.getElementById('fd-styles-v4')?.remove();
  document.getElementById('fd-styles-v5')?.remove();
  document.getElementById('fd-styles-v6')?.remove();
  document.getElementById('fd-styles-v7')?.remove();
  document.getElementById('fd-styles-v8')?.remove();
  document.getElementById('fd-styles-v9')?.remove();
  const style = document.createElement('style');
  style.id = id;
  style.textContent = `
    .fd-root { display: flex; flex-direction: column; font-family: inherit; color: var(--mantine-color-text); }
    .fd-icon { display: inline-flex; align-items: center; justify-content: center; flex-shrink: 0; }
    .fd-dim { color: var(--mantine-color-dimmed); }
    .fd-spacer { flex: 1; }
    .fd-sr { position: absolute; width: 1px; height: 1px; overflow: hidden; clip: rect(0 0 0 0); white-space: nowrap; }
    .fd-text-red { color: var(--mantine-color-red-text, #c92a2a) !important; }
    .fd-text-yellow { color: var(--mantine-color-yellow-text, #e67700) !important; }

    /* Toolbar (mirrors Tile View) */
    .fd-toolbar {
      display: flex; flex-wrap: wrap; gap: 8px; padding: 10px 12px; align-items: center;
      border-bottom: 1px solid var(--mantine-color-default-border);
      background: var(--mantine-color-body); box-shadow: 0 2px 8px rgba(0,0,0,.08);
      position: relative; z-index: 10;
    }
    .fd-search { flex: 1; min-width: 180px; max-width: 360px; }
    .fd-input {
      padding: 6px 10px; border: 1px solid var(--mantine-color-default-border); border-radius: 6px;
      background: var(--mantine-color-default); color: var(--mantine-color-text);
      font-size: 0.84rem; font-family: inherit; outline: none; box-sizing: border-box;
    }
    .fd-input:focus { border-color: var(--mantine-color-blue-filled); }
    select.fd-input { cursor: pointer; }
    textarea.fd-input { resize: vertical; width: 100%; }
    .fd-dates { display: flex; align-items: center; gap: 6px; font-size: 0.8rem; }
    .fd-dates[hidden] { display: none; }
    .fd-toggle { display: inline-flex; align-items: center; gap: 6px; font-size: 0.84rem; cursor: pointer;
      padding: 5px 10px; border: 1px solid var(--mantine-color-default-border); border-radius: 6px; background: var(--mantine-color-default); }
    .fd-toggle input { accent-color: var(--mantine-color-blue-filled); margin: 0; }
    .fd-lookup { display: flex; }
    .fd-lookup .fd-input { width: 92px; border-radius: 6px 0 0 6px; }
    .fd-lookup .fd-btn { border-radius: 0 6px 6px 0; border-left: none; }
    .fd-code-input { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; text-transform: uppercase; letter-spacing: 0.12em; font-weight: 700; }
    .fd-code-input::placeholder { font-family: inherit; letter-spacing: normal; font-weight: 400; text-transform: none; }

    .fd-btn {
      display: inline-flex; align-items: center; justify-content: center; gap: 6px;
      padding: 6px 14px; border: 1px solid var(--mantine-color-default-border); border-radius: 6px;
      background: var(--mantine-color-default); color: var(--mantine-color-text);
      font-size: 0.84rem; font-family: inherit; cursor: pointer; white-space: nowrap; line-height: 1.25;
      transition: background .15s, border-color .15s, box-shadow .15s;
    }
    .fd-btn:hover:not(:disabled) { background: var(--mantine-color-default-hover); }
    .fd-btn:focus-visible { outline: 2px solid var(--mantine-color-blue-filled); outline-offset: 2px; }
    .fd-btn:disabled { opacity: 0.45; cursor: not-allowed; }
    .fd-btn-primary:not(:disabled) { background: var(--mantine-color-blue-filled); border-color: var(--mantine-color-blue-filled); color: #fff; }
    .fd-btn-primary:hover:not(:disabled) { background: var(--mantine-color-blue-filled-hover, #1c7ed6); }
    .fd-btn-danger:not(:disabled) { background: var(--mantine-color-red-filled, #fa5252); border-color: var(--mantine-color-red-filled, #fa5252); color: #fff; }
    .fd-btn-danger:hover:not(:disabled) { background: var(--mantine-color-red-filled-hover, #e03131); }
    .fd-btn-danger-subtle { color: var(--mantine-color-red-text, #c92a2a); }
    .fd-btn-danger-subtle:hover:not(:disabled) { background: var(--mantine-color-red-light, #fff5f5) !important; }
    .fd-btn-warn { color: var(--mantine-color-orange-text, #d9480f); border-color: var(--mantine-color-orange-light-color, #fd7e14); }
    .fd-btn-subtle { background: transparent; }
    .fd-btn-link { border: none; background: none; padding: 0; color: var(--mantine-color-anchor); font-size: 0.72rem; text-transform: none; letter-spacing: 0; cursor: pointer; }
    .fd-btn-icon { padding: 6px 8px; }
    .fd-btn-sm { padding: 4px 10px; font-size: 0.78rem; }
    .fd-btn-icon.fd-btn-sm { padding: 4px 6px; }
    .fd-count { background: #c92a2a; color: #fff; border-radius: 999px; min-width: 1.35em; padding: 1px 4px; text-align: center; font-size: 0.8em; font-weight: 700; }

    /* Dropdown sub-panels (mirrors Tile View) */
    .fd-menu-wrap { position: relative; }
    .fd-menu {
      position: absolute; top: calc(100% + 6px); left: 0; z-index: 30;
      display: flex; flex-direction: column; min-width: 240px; max-width: 320px; max-height: 420px; overflow-y: auto;
      border: 1px solid var(--mantine-color-default-border); border-radius: 8px;
      background: var(--mantine-color-body); box-shadow: 0 6px 20px rgba(0,0,0,.18);
    }
    .fd-menu[hidden] { display: none; }
    .fd-menu-right { left: auto; right: 0; min-width: 210px; }
    .fd-menu-fixed { position: fixed; top: 0; left: auto; z-index: 1000; max-height: min(420px, calc(100vh - 16px)); }
    .fd-menu-section {
      padding: 7px 14px 5px; font-size: 0.70rem; font-weight: 700; letter-spacing: 0.06em; text-transform: uppercase;
      color: var(--mantine-color-dimmed); background: var(--mantine-color-default-hover);
      border-bottom: 1px solid var(--mantine-color-default-border); position: sticky; top: 0;
    }
    .fd-menu-section-row { display: flex; justify-content: space-between; align-items: center; gap: 8px; }
    .fd-menu-row { display: flex; align-items: center; gap: 8px; padding: 6px 14px; border-bottom: 1px solid var(--mantine-color-default-border); cursor: pointer; }
    .fd-menu-row:last-child { border-bottom: none; }
    .fd-menu-row:hover { background: var(--mantine-color-default-hover); }
    .fd-menu-label { flex: 1; font-size: 0.83rem; }
    .fd-menu-select { padding: 3px 6px; border: 1px solid var(--mantine-color-default-border); border-radius: 5px;
      background: var(--mantine-color-default); color: var(--mantine-color-text); font-size: 0.78rem; font-family: inherit; cursor: pointer; }
    .fd-menu-empty { padding: 10px 14px; font-size: 0.82rem; color: var(--mantine-color-dimmed); }
    .fd-check { width: 15px; height: 15px; accent-color: var(--mantine-color-blue-filled); margin: 0; flex-shrink: 0; }
    .fd-check-row { display: flex; align-items: flex-start; gap: 8px; font-size: 0.86rem; line-height: 1.35; cursor: pointer; }
    .fd-check-row .fd-check { margin-top: 2px; }
    .fd-loc-picker { display: flex; flex-direction: column; gap: 6px; width: 100%; }
    .fd-loc-filter { font-size: 0.82rem; padding: 5px 9px; }
    .fd-tabs-spacer { flex: 1; }
    .fd-tab-attention { align-self: center; margin-bottom: 4px; }
    .fd-reel-row-title { padding: 0; text-align: left; font-weight: 600; }
    .fd-menu-item { justify-content: flex-start; border: none; border-radius: 0; border-bottom: 1px solid var(--mantine-color-default-border); background: none; padding: 8px 14px; width: 100%; }
    .fd-menu-item:last-child { border-bottom: none; }

    /* Overview */
    .fd-overview { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 8px 16px; padding: 12px 12px 4px; }
    .fd-kpis { display: flex; flex-wrap: wrap; gap: 8px; }
    .fd-kpi { display: inline-flex; align-items: center; gap: 6px; padding: 6px 12px; border-radius: 8px; line-height: 1.3; font-family: inherit;
      border: 1px solid var(--mantine-color-default-border); background: var(--mantine-color-body); font-size: 0.8rem; color: var(--mantine-color-dimmed); }
    .fd-kpi-value { font-size: 1.05rem; font-weight: 700; color: var(--mantine-color-text); }
    .fd-kpi-btn { cursor: pointer; }
    .fd-kpi-btn:hover { box-shadow: 0 2px 8px rgba(0,0,0,.12); }
    .fd-kpi.fd-tone-red { background: var(--mantine-color-red-light); border-color: transparent; }
    .fd-kpi.fd-tone-red .fd-kpi-value, .fd-kpi.fd-tone-red .fd-kpi-label { color: var(--mantine-color-red-text); }
    .fd-kpi.fd-tone-yellow { background: var(--mantine-color-yellow-light); border-color: transparent; }
    .fd-kpi.fd-tone-yellow .fd-kpi-value, .fd-kpi.fd-tone-yellow .fd-kpi-label { color: var(--mantine-color-yellow-text); }
    .fd-kpi.fd-tone-orange { background: var(--mantine-color-orange-light); border-color: transparent; }
    .fd-kpi.fd-tone-orange .fd-kpi-value, .fd-kpi.fd-tone-orange .fd-kpi-label { color: var(--mantine-color-orange-text); }
    .fd-kpi.fd-tone-ok .fd-kpi-value { color: var(--mantine-color-green-text); }
    .fd-meta { display: flex; flex-wrap: wrap; align-items: center; gap: 4px 12px; font-size: 0.76rem; color: var(--mantine-color-dimmed); }
    .fd-meta > span:not(.fd-badge) + span:not(.fd-badge)::before { content: '\u00b7'; margin-right: 12px; }
    .fd-banner { display: flex; align-items: center; gap: 14px; margin: 8px 12px 0; padding: 12px 16px; border-radius: 8px;
      background: var(--mantine-color-blue-light); color: var(--mantine-color-blue-text, inherit); font-size: 0.84rem; }
    .fd-banner-text { flex: 1; display: flex; flex-direction: column; gap: 2px; color: var(--mantine-color-text); }
    .fd-page-error { margin: 8px 12px 0; }

    /* List & cards */
    .fd-list { display: flex; flex-direction: column; gap: 12px; padding: 12px; transition: opacity .2s; }
    .fd-loading { opacity: 0.55; pointer-events: none; }
    .fd-empty { padding: 40px 12px; text-align: center; color: var(--mantine-color-dimmed); font-size: 0.9rem; }
    .fd-card {
      display: flex; gap: 0; border: 1px solid var(--mantine-color-default-border); border-radius: 8px;
      background: var(--mantine-color-body); overflow: hidden; position: relative;
      transition: box-shadow 0.2s, transform 0.15s;
    }
    .fd-card:hover { box-shadow: 0 4px 16px rgba(0,0,0,.15); }
    .fd-card::before { content: ''; position: absolute; left: 0; top: 0; bottom: 0; width: 4px; background: transparent; z-index: 1; }
    .fd-card-red::before { background: var(--mantine-color-red-filled, #fa5252); }
    .fd-card-orange::before { background: var(--mantine-color-orange-filled, #fd7e14); }
    .fd-media { flex: 0 0 176px; border-right: 1px solid var(--mantine-color-default-border); background: var(--mantine-color-default-hover);
      display: flex; flex-direction: column; }
    .fd-media-link { display: block; position: relative; padding: 12px 12px 6px; }
    .fd-media .fd-thumb { width: 152px; height: 120px; border: none; background: transparent; }
    .fd-specs { margin: 0; padding: 4px 12px 12px; display: flex; flex-direction: column; gap: 5px; font-size: 0.74rem; }
    .fd-spec { display: flex; flex-direction: column; min-width: 0; }
    .fd-spec dt { font-size: 0.62rem; font-weight: 700; letter-spacing: 0.06em; text-transform: uppercase; color: var(--mantine-color-dimmed); }
    .fd-spec dd { margin: 0; line-height: 1.35; word-break: break-word; }
    .fd-mono { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; }
    .fd-hex { display: inline-flex; align-items: center; gap: 6px; }
    .fd-colour { width: 14px; height: 14px; border-radius: 4px; border: 1px solid rgba(0,0,0,.25); flex-shrink: 0; display: inline-block; }
    .fd-spec-order { display: inline-flex; flex-wrap: wrap; gap: 0 6px; }
    .fd-spec-ref { font-size: 0.7rem; }
    .fd-spec-prices { display: flex; flex-direction: column; }
    .fd-group-overlay { position: absolute; top: 8px; right: 8px; background: var(--mantine-color-blue-filled); color: #fff;
      border-radius: 4px; padding: 3px 4px; display: flex; pointer-events: none; }
    .fd-thumb { display: flex; align-items: center; justify-content: center; border-radius: 6px; overflow: hidden; flex-shrink: 0;
      background: var(--mantine-color-default-hover); border: 1px solid var(--mantine-color-default-border); color: var(--mantine-color-dimmed); box-sizing: border-box; }
    .fd-thumb img { width: 100%; height: 100%; object-fit: contain; display: block; }
    .fd-thumb-md { width: 48px; height: 48px; }
    .fd-thumb-sm { width: 44px; height: 44px; }
    .fd-thumb-xs { width: 36px; height: 36px; }
    .fd-thumb-xs .fd-icon svg { width: 20px; height: 20px; }
    .fd-filament-thumb { position: relative; overflow: visible; }
    .fd-thumb-media { width: 100%; height: 100%; border-radius: inherit; overflow: hidden; display: flex; align-items: center; justify-content: center; }
    .fd-filament-thumb .fd-colour { position: absolute; right: 2px; bottom: 2px; width: 13px; height: 13px;
      box-shadow: 0 0 0 1.5px var(--mantine-color-body); z-index: 2; }
    .fd-filament-thumb-reel .fd-colour { bottom: auto; right: auto; top: 2px; left: 2px; }
    .fd-media .fd-filament-thumb .fd-colour { width: 18px; height: 18px; right: 6px; bottom: 6px; border-radius: 5px; }
    .fd-thumb-sealed { position: absolute; top: 2px; right: 2px; width: 17px; height: 17px; border-radius: 4px;
      display: flex; align-items: center; justify-content: center;
      background: var(--mantine-color-green-light); color: var(--mantine-color-green-text);
      border: 1px solid var(--mantine-color-green-outline); box-shadow: 0 0 0 1px var(--mantine-color-body);
      z-index: 2; pointer-events: none; }
    .fd-filament-thumb .fd-group-overlay { top: 4px; right: 4px; z-index: 2; }
    .fd-btn.fd-code.fd-code-thumb {
      position: absolute; left: 50%; bottom: -5px; transform: translateX(-50%); z-index: 3;
      min-width: 0; padding: 1px 5px; font-size: 0.62rem; letter-spacing: 0.08em; line-height: 1.25;
      box-shadow: 0 1px 3px rgba(0, 0, 0, .28);
    }
    .fd-btn.fd-code.fd-code-thumb .fd-icon { display: none; }
    .fd-main { flex: 1; min-width: 0; padding: 12px 14px 10px; display: flex; flex-direction: column; gap: 10px; }
    .fd-card-header { display: flex; justify-content: space-between; align-items: flex-start; gap: 12px; flex-wrap: wrap; }
    .fd-title { display: flex; flex-direction: column; gap: 2px; min-width: 0; }
    .fd-name { font-weight: 600; font-size: 0.98rem; color: var(--mantine-color-text); text-decoration: none; line-height: 1.3; word-break: break-word; }
    .fd-name:hover { color: var(--mantine-color-anchor); text-decoration: underline; }
    .fd-subtitle { display: flex; align-items: center; flex-wrap: wrap; gap: 6px; font-size: 0.76rem; color: var(--mantine-color-dimmed); }
    .fd-partname { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 0.72rem; }
    .fd-pills { display: flex; flex-wrap: wrap; gap: 4px; justify-content: flex-end; }
    .fd-pills-left { justify-content: flex-start; }
    .fd-none { font-size: 0.82rem; }

    .fd-badge { display: inline-flex; align-items: center; font-size: 0.68rem; font-weight: 600; padding: 2px 9px; border-radius: 100px; white-space: nowrap; line-height: 1.4; }
    .fd-badge-red { background: var(--mantine-color-red-light); color: var(--mantine-color-red-text); }
    .fd-badge-green { background: var(--mantine-color-green-light); color: var(--mantine-color-green-text); }
    .fd-badge-yellow { background: var(--mantine-color-yellow-light); color: var(--mantine-color-yellow-text); }
    .fd-badge-orange { background: var(--mantine-color-orange-light); color: var(--mantine-color-orange-text); }
    .fd-badge-violet { background: var(--mantine-color-violet-light); color: var(--mantine-color-violet-text); }
    .fd-badge-blue { background: var(--mantine-color-blue-light); color: var(--mantine-color-blue-text); }
    .fd-badge-variant { background: var(--mantine-color-default-hover); color: var(--mantine-color-dimmed); border: 1px solid var(--mantine-color-default-border); font-weight: 500; }
    .fd-btn.fd-badge-btn { padding: 2px 9px; border-radius: 100px; font-size: 0.68rem; font-weight: 600; line-height: 1.4;
      border: 1px solid transparent; cursor: pointer; }
    .fd-btn.fd-badge-btn.fd-badge-yellow { background: var(--mantine-color-yellow-light); color: var(--mantine-color-yellow-text); border-color: var(--mantine-color-yellow-outline, transparent); }
    .fd-btn.fd-badge-btn:hover:not(:disabled) { filter: brightness(0.95); }
    .fd-param-preview { display: flex; align-items: center; gap: 12px; padding: 10px 12px; border-radius: 8px; background: var(--mantine-color-default-hover); }
    .fd-param-preview-text { display: flex; flex-direction: column; gap: 2px; min-width: 0; }
    .fd-param-preview-desc { font-size: 0.78rem; overflow-wrap: anywhere; }
    .fd-hex-wrap { display: flex; flex-direction: column; gap: 6px; }
    .fd-hex-row { display: flex; align-items: center; gap: 8px; }
    .fd-hex-row .fd-input { flex: 1; }
    .fd-hex-stops { display: flex; flex-wrap: wrap; gap: 6px; }
    .fd-hex-stops[hidden] { display: none; }
    .fd-hex-stop { display: inline-flex; align-items: center; gap: 5px; padding: 2px 4px 2px 3px; border-radius: 6px;
      border: 1px solid var(--mantine-color-default-border); background: var(--mantine-color-default); font-size: 0.72rem; }
    .fd-hex-stop-picker { width: 18px; height: 18px; padding: 0; border: none; border-radius: 4px; background: none; cursor: pointer; }
    .fd-hex-stop-del { padding: 1px 2px; border: none; background: transparent; color: var(--mantine-color-dimmed); }
    .fd-hex-stop-del:hover:not(:disabled) { color: var(--mantine-color-text); background: var(--mantine-color-default-hover); }
    .fd-color-picker { width: 38px; height: 34px; padding: 2px; border-radius: 6px; border: 1px solid var(--mantine-color-default-border);
      background: var(--mantine-color-default); cursor: pointer; flex-shrink: 0; }

    /* Metrics + lifecycle bar */
    .fd-bucket { display: flex; flex-direction: column; gap: 8px; }
    .fd-bucket + .fd-bucket { padding-top: 10px; border-top: 1px dashed var(--mantine-color-default-border); }
    .fd-bucket-label { font-size: 0.70rem; font-weight: 700; letter-spacing: 0.06em; text-transform: uppercase; color: var(--mantine-color-dimmed); }
    .fd-metrics { display: grid; grid-template-columns: repeat(5, minmax(0, 1fr)); gap: 8px; }
    .fd-metric { padding: 7px 10px; border-radius: 6px; background: var(--mantine-color-default-hover); border: 1px solid transparent; min-width: 0; }
    .fd-metric-label { font-size: 0.66rem; font-weight: 700; letter-spacing: 0.06em; text-transform: uppercase; color: var(--mantine-color-dimmed); }
    .fd-metric-value { font-size: 1rem; font-weight: 700; line-height: 1.35; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
    .fd-metric-note { font-size: 0.72rem; color: var(--mantine-color-dimmed); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
    .fd-metric-muted .fd-metric-value { color: var(--mantine-color-dimmed); }
    .fd-metric-red { background: var(--mantine-color-red-light); }
    .fd-metric-red .fd-metric-value { color: var(--mantine-color-red-text); }
    .fd-metric-yellow { background: var(--mantine-color-yellow-light); }
    .fd-metric-yellow .fd-metric-value { color: var(--mantine-color-yellow-text); }
    .fd-metric-green .fd-metric-value { color: var(--mantine-color-green-text); }
    .fd-metric-violet .fd-metric-value { color: var(--mantine-color-violet-text); }
    .fd-metric-prelim { border-color: var(--mantine-color-yellow-light-color, #fab005); border-style: dashed; }
    .fd-bar { display: flex; gap: 2px; height: 12px; border-radius: 100px; overflow: hidden; background: var(--mantine-color-default-hover); }
    .fd-seg { flex-basis: 0; min-width: 6px; }
    .fd-seg-empty { flex: 1; }
    .fd-legend { display: flex; flex-wrap: wrap; gap: 4px 16px; font-size: 0.76rem; }
    .fd-legend-item { display: inline-flex; align-items: center; gap: 5px; }
    .fd-legend-name { color: var(--mantine-color-dimmed); }
    .fd-swatch { width: 10px; height: 10px; border-radius: 3px; flex-shrink: 0; }

    .fd-hints { list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; gap: 3px; }
    .fd-hint { display: flex; align-items: center; gap: 8px; font-size: 0.8rem; }
    .fd-hint-dot { width: 7px; height: 7px; border-radius: 50%; flex-shrink: 0; background: var(--mantine-color-blue-filled); }
    .fd-hint-red .fd-hint-dot { background: var(--mantine-color-red-filled, #fa5252); }
    .fd-hint-orange .fd-hint-dot { background: var(--mantine-color-orange-filled, #fd7e14); }
    .fd-hint-yellow .fd-hint-dot { background: var(--mantine-color-yellow-filled, #fab005); }

    .fd-variants { border: 1px solid var(--mantine-color-default-border); border-radius: 8px; overflow-x: auto; }
    .fd-vtable { width: 100%; border-collapse: collapse; font-size: 0.8rem; }
    .fd-vtable th { text-align: right; padding: 6px 10px; font-size: 0.64rem; font-weight: 700; letter-spacing: 0.06em; text-transform: uppercase;
      color: var(--mantine-color-dimmed); background: var(--mantine-color-default-hover); border-bottom: 1px solid var(--mantine-color-default-border); white-space: nowrap; }
    .fd-vtable th:first-child { text-align: left; }
    .fd-vtable td { padding: 6px 10px; border-bottom: 1px solid var(--mantine-color-default-border); vertical-align: middle; }
    .fd-vtable tr:last-child td { border-bottom: none; }
    .fd-vtable tbody tr:hover { background: var(--mantine-color-default-hover); }
    .fd-vname { width: 100%; min-width: 220px; }
    .fd-vlabel { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
    .fd-vlabel .fd-badge { min-width: 44px; justify-content: center; }
    .fd-btn.fd-vlink { height: auto; min-height: 28px; padding: 2px 4px; border-color: transparent;
      background: transparent; color: var(--mantine-color-anchor); text-align: left; white-space: normal; font-size: 0.78rem; }
    .fd-btn.fd-vlink:hover { text-decoration: underline; }
    .fd-vnum { text-align: right; white-space: nowrap; font-variant-numeric: tabular-nums; }
    .fd-vsealed { color: var(--mantine-color-green-text); font-weight: 600; }
    .fd-vorder { color: var(--mantine-color-violet-text); }
    .fd-vnote { font-size: 0.72rem; font-weight: normal; white-space: normal; }
    .fd-variants { container: fd-variants / inline-size; }

    .fd-open-reels-section { border: 1px solid var(--mantine-color-default-border); border-radius: 8px; overflow: hidden; }
    .fd-open-reels-section .fd-section-title { padding: 7px 12px 5px; background: var(--mantine-color-default-hover); border-bottom: 1px solid var(--mantine-color-default-border); margin: 0; }
    .fd-open-reels-list { display: flex; flex-direction: column; }
    .fd-open-reels-empty { padding: 8px 12px; }
    .fd-reel-warning { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; padding: 8px 12px; font-size: 0.82rem;
      background: var(--mantine-color-orange-light); color: var(--mantine-color-orange-text, #d9480f);
      border-bottom: 1px solid var(--mantine-color-default-border); }

    @container fd-variants (max-width: 620px) {
      .fd-vtable thead { display: none; }
      .fd-vtable, .fd-vtable tbody { display: block; }
      .fd-vtable tr { display: flex; flex-wrap: wrap; align-items: center; gap: 4px 14px; padding: 8px 10px;
        border-bottom: 1px solid var(--mantine-color-default-border); }
      .fd-vtable tr:last-child { border-bottom: none; }
      .fd-vtable td { padding: 0; border: none; }
      .fd-vname { flex: 1 1 100%; min-width: 0; }
      .fd-vnum.fd-dim { display: none; }
      .fd-vnum[data-label]::before { content: attr(data-label); margin-right: 5px; font-size: 0.62rem; font-weight: 700;
        letter-spacing: 0.05em; text-transform: uppercase; color: var(--mantine-color-dimmed); }
    }

    /* Variant management */
    .fd-variant-tools { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 16px; font-size: 0.82rem; }
    .fd-variant-tools .fd-lookup { margin-left: auto; }
    .fd-variant-retired-toggle { display: inline-flex; align-items: center; gap: 6px; }
    .fd-detail { display: flex; flex-direction: column; gap: 10px; }
    .fd-detail-loading { font-size: 0.82rem; padding: 4px 0; }
    .fd-section { border: 1px solid var(--mantine-color-default-border); border-radius: 8px; overflow: hidden; }
    .fd-section-head { display: flex; align-items: center; gap: 8px; padding: 7px 12px 5px; background: var(--mantine-color-default-hover);
      border-bottom: 1px solid var(--mantine-color-default-border); }
    .fd-section-title { margin: 0; font-size: 0.70rem; font-weight: 700; letter-spacing: 0.06em;
      text-transform: uppercase; color: var(--mantine-color-dimmed); }
    .fd-section-count { font-size: 0.68rem; font-weight: 700; padding: 0 7px; border-radius: 100px; background: var(--mantine-color-default-border); }
    .fd-section-help { font-size: 0.74rem; color: var(--mantine-color-dimmed); margin-left: auto; }
    .fd-section-empty { padding: 8px 12px; font-size: 0.82rem; }
    .fd-item { display: flex; align-items: center; gap: 12px; padding: 8px 12px; border-bottom: 1px solid var(--mantine-color-default-border); }
    .fd-item:last-child { border-bottom: none; }
    .fd-item:hover { background: var(--mantine-color-default-hover); }
    .fd-item-warn { background: var(--mantine-color-orange-light); }
    .fd-item-info { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 3px; }
    .fd-item-title { align-self: flex-start; font-size: 0.85rem; font-weight: 600; color: var(--mantine-color-text); text-decoration: none; }
    a.fd-item-title:hover { color: var(--mantine-color-anchor); text-decoration: underline; }
    .fd-item-meta { display: flex; flex-wrap: wrap; align-items: center; gap: 4px 10px; font-size: 0.75rem; color: var(--mantine-color-dimmed); }
    .fd-item-warning { font-size: 0.75rem; color: var(--mantine-color-orange-text); font-weight: 600; }
    .fd-item-qty { font-weight: 700; font-size: 0.88rem; white-space: nowrap; }
    .fd-item-remaining { width: 150px; display: flex; flex-direction: column; gap: 4px; }
    .fd-item-actions { display: flex; align-items: center; gap: 6px; flex-shrink: 0; }
    .fd-rfid { font-size: 0.7rem; color: var(--mantine-color-dimmed); font-family: ui-monospace, SFMono-Regular, Menlo, monospace; }
    .fd-link { color: var(--mantine-color-anchor); text-decoration: none; }
    .fd-link:hover { text-decoration: underline; }
    .fd-link.fd-dim { color: var(--mantine-color-dimmed); }

    .fd-code, .fd-btn.fd-code { display: inline-flex; align-items: center; justify-content: center; flex: none; white-space: nowrap;
      font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-weight: 800; letter-spacing: 0.14em;
      padding: 3px 9px 3px 11px; border-radius: 100px; font-size: 0.86rem; line-height: 1.4;
      background: var(--mantine-color-blue-light); color: var(--mantine-color-blue-light-color);
      border: 1px solid var(--mantine-color-blue-outline); min-width: 64px; box-sizing: border-box; }
    .fd-btn.fd-code:hover, .fd-btn.fd-code:focus-visible, .fd-code[aria-describedby] {
      box-shadow: 0 0 0 2px var(--mantine-color-blue-light); }
    .fd-left-list { display: flex; flex-direction: column; gap: 8px; }
    .fd-code-list { display: flex; flex-direction: column; gap: 8px; align-self: stretch; }
    .fd-code-line { display: flex; align-items: center; gap: 12px; }
    .fd-code-line .fd-dim { flex: 1; text-align: left; }
    .fd-btn.fd-code-lg { font-size: 1.5rem; padding: 8px 14px 8px 18px; }
    .fd-btn.fd-code-xl { font-size: 2.6rem; padding: 12px 22px 12px 30px; letter-spacing: 0.22em; }
    .fd-code.fd-code-sealed, .fd-btn.fd-code.fd-code-sealed { background: var(--mantine-color-green-light); color: var(--mantine-color-green-light-color);
      border: 1px dashed var(--mantine-color-green-outline); gap: 4px; padding-left: 8px; }
    .fd-code.fd-code-retired, .fd-btn.fd-code.fd-code-retired { background: var(--mantine-color-red-light); color: var(--mantine-color-red-text);
      border: 1.5px solid var(--mantine-color-red-filled); text-decoration: line-through; text-decoration-thickness: 2px; }
    .fd-hero-retired { border: 1.5px solid var(--mantine-color-red-filled); border-radius: 10px; padding: 10px 12px;
      background: color-mix(in srgb, var(--mantine-color-red-light) 45%, transparent); }
    .fd-retired-banner { border: 1.5px solid var(--mantine-color-red-filled); font-weight: 500; }
    .fd-retired-banner strong { font-size: 0.92rem; letter-spacing: 0.03em; }
    .fd-btn.fd-code.fd-code-sealed:hover, .fd-btn.fd-code.fd-code-sealed:focus-visible, .fd-code.fd-code-sealed[aria-describedby] {
      box-shadow: 0 0 0 2px var(--mantine-color-green-light); }
    .fd-code-sealed .fd-icon { display: inline-flex; }
    .fd-code-sealed .fd-icon svg { width: 0.85em; height: 0.85em; }
    .fd-reels-attention { margin-left: 8px; padding: 1px 6px; border-radius: 10px; font-size: 0.75rem; font-weight: 700;
      color: var(--mantine-color-red-text); background: var(--mantine-color-red-light); }
    .fd-code.fd-code-shelve, .fd-btn.fd-code.fd-code-shelve, .fd-reels-attention { border-color: var(--mantine-color-red-filled);
      animation: fd-shelve-glow 1.6s ease-in-out infinite; }
    @keyframes fd-shelve-glow {
      0%, 100% { box-shadow: 0 0 0 1px var(--mantine-color-red-filled), 0 0 2px 0 var(--mantine-color-red-filled); }
      50% { box-shadow: 0 0 0 1px var(--mantine-color-red-filled), 0 0 10px 3px var(--mantine-color-red-filled); } }
    @media (prefers-reduced-motion: reduce) {
      .fd-code.fd-code-shelve, .fd-btn.fd-code.fd-code-shelve, .fd-reels-attention { animation: none; box-shadow: 0 0 0 2px var(--mantine-color-red-filled); }
      .fd-shelving-dock { animation: none; }
    }
    .fd-shelving-bar { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 12px; padding: 8px 12px;
      border: 1px solid var(--mantine-color-default-border); border-radius: 8px; background: var(--mantine-color-default-hover); }
    .fd-shelving-select-all { display: inline-flex; align-items: center; gap: 8px; font-size: 0.82rem; font-weight: 600;
      cursor: pointer; user-select: none; }
    .fd-shelving-hint { font-size: 0.78rem; flex: 1; min-width: 180px; }
    .fd-group-check { flex-shrink: 0; cursor: pointer; }
    .fd-item-selected { background: var(--mantine-color-blue-light); box-shadow: inset 3px 0 0 var(--mantine-color-blue-filled); }
    .fd-item-selected:hover { background: var(--mantine-color-blue-light-hover, var(--mantine-color-blue-light)); }
    .fd-item-selectable { cursor: pointer; }
    .fd-reels-body.fd-has-dock { padding-bottom: 96px; }
    .fd-shelving-dock {
      position: fixed; bottom: 16px; left: 50%; transform: translateX(-50%); z-index: 950;
      max-width: calc(100vw - 24px); padding: 10px 14px; border-radius: 12px;
      background: var(--mantine-color-body); color: var(--mantine-color-text);
      border: 1px solid var(--mantine-color-blue-outline, var(--mantine-color-default-border));
      box-shadow: 0 10px 30px rgba(0, 0, 0, .24);
      animation: fd-dock-in .16s ease-out;
    }
    .fd-shelving-dock[hidden] { display: none; }
    @keyframes fd-dock-in { from { opacity: 0; transform: translate(-50%, 10px); } to { opacity: 1; transform: translate(-50%, 0); } }
    .fd-shelving-dock-inner { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 10px; }
    .fd-dock-selection { display: inline-flex; align-items: center; gap: 6px; }
    .fd-dock-count { font-size: 0.82rem; font-weight: 700; padding: 3px 10px; border-radius: 100px;
      background: var(--mantine-color-blue-light); color: var(--mantine-color-blue-light-color, var(--mantine-color-blue-text)); white-space: nowrap; }
    .fd-dock-select { min-width: 190px; max-width: 300px; }
    .fd-dock-error { margin-top: 8px; padding: 6px 10px; font-size: 0.8rem; }
    .fd-shelf-modal-row { display: flex; gap: 8px; align-items: center; }
    .fd-shelf-modal-row .fd-input { flex: 1; min-width: 0; }
    @media (max-width: 760px) {
      .fd-shelving-hint { display: none; }
    }
    .fd-shelve-note { color: var(--mantine-color-red-text); font-weight: 600; }

    .fd-remaining-filament { display: grid; gap: 4px; min-width: 0; font-size: 0.74rem; }
    .fd-remaining-slot { overflow-wrap: anywhere; }
    .fd-meter-face { display: grid; gap: 4px; position: relative; }
    .fd-meter-trigger { position: absolute; inset: 0; padding: 0; border: 0; border-radius: 4px; background: transparent; cursor: help; }
    .fd-meter-trigger:focus-visible { outline: 2px solid var(--mantine-primary-color-filled, #228be6); outline-offset: 2px; }
    .fd-meter { position: relative; display: block; height: 8px; border-radius: 100px; background: var(--mantine-color-default-border); }
    .fd-meter[hidden], .fd-meter-pop[hidden] { display: none; }
    .fd-meter-fill { display: block; height: 100%; border-radius: inherit; background-color: var(--mantine-color-gray-filled, #868e96);
      box-shadow: inset 0 0 0 1px rgba(128,128,128,.65); transition: width .25s ease; }
    .fd-meter[data-warning] { --fd-glow-color: var(--mantine-color-yellow-filled, #fab005);
      animation: fd-meter-warning var(--fd-glow-period) ease-in-out infinite; }
    .fd-meter[data-warning="critical"] { --fd-glow-color: var(--mantine-color-red-filled, #fa5252); }
    .fd-meter-loaded::after { content: ''; position: absolute; inset: 0 auto 0 0; border-radius: inherit;
      width: var(--fd-meter-width); transition: width .25s ease;
      background-image: repeating-linear-gradient(120deg, transparent 0 8px, rgba(255,255,255,.35) 8px 16px);
      background-size: 18.5px 100%; animation: fd-meter-flow .8s linear infinite; }
    .fd-meter-loaded.fd-meter-no-fill::after { width: 100%; }
    @keyframes fd-meter-flow { to { background-position: 18.5px 0; } }
    @keyframes fd-meter-warning {
      0%, 100% { box-shadow: 0 0 0 1px var(--fd-glow-color), 0 0 2px var(--fd-glow-color); }
      50% { box-shadow: 0 0 0 1px var(--fd-glow-color), 0 0 var(--fd-glow-radius) var(--fd-glow-color); } }
    .fd-meter-pop { display: grid; gap: 4px; }
    .fd-meter-warnings { margin: 2px 0 0; padding-inline-start: 1.2em; }
    @media (prefers-reduced-motion: reduce) {
      .fd-meter-fill, .fd-meter-loaded::after, .fd-meter[data-warning] { animation: none; transition: none; }
      .fd-meter[data-warning] { box-shadow: 0 0 0 2px var(--fd-glow-color); }
    }

    .fd-table-wrap { overflow-x: auto; border: 1px solid var(--mantine-color-default-border); border-radius: 8px; margin-top: 6px; }
    .fd-table { width: 100%; border-collapse: collapse; font-size: 0.8rem; }
    .fd-table th { text-align: left; padding: 6px 10px; font-size: 0.68rem; font-weight: 700; letter-spacing: 0.06em; text-transform: uppercase;
      color: var(--mantine-color-dimmed); background: var(--mantine-color-default-hover); border-bottom: 1px solid var(--mantine-color-default-border); }
    .fd-table td { padding: 7px 10px; border-bottom: 1px solid var(--mantine-color-default-border); vertical-align: middle; }
    .fd-table tr:last-child td { border-bottom: none; }
    .fd-td-actions { text-align: right; }

    .fd-pager { display: flex; gap: 8px; align-items: center; justify-content: flex-end; padding: 0 12px 12px; font-size: 0.8rem; }
    .fd-alert { padding: 10px 14px; border-radius: 8px; font-size: 0.84rem; background: var(--mantine-color-default-hover); display: flex; flex-direction: column; gap: 4px; }
    .fd-alert[hidden] { display: none; }
    .fd-alert-red { background: var(--mantine-color-red-light); color: var(--mantine-color-red-text); }
    .fd-alert-yellow { background: var(--mantine-color-yellow-light); color: var(--mantine-color-text); }
    .fd-alert-orange { background: var(--mantine-color-orange-light); color: var(--mantine-color-text); }
    .fd-unavailable { margin: 12px; }
    .fd-plain-list { margin: 0; padding-left: 18px; font-size: 0.82rem; display: flex; flex-direction: column; gap: 4px; }

    /* Modal (mirrors Tile View settings dialog) */
    .fd-modal { background: var(--mantine-color-body); color: var(--mantine-color-text); border: 1px solid var(--mantine-color-default-border);
      border-radius: 12px; padding: 0; box-shadow: 0 16px 48px rgba(0,0,0,.28); max-height: calc(100vh - 48px); font-family: inherit; }
    .fd-modal[open] { display: flex; flex-direction: column; }
    .fd-modal::backdrop { background: #0008; }
    .fd-modal-header { display: flex; align-items: center; gap: 12px; padding: 16px 16px 14px 20px; border-bottom: 1px solid var(--mantine-color-default-border); }
    .fd-modal-heading { flex: 1; min-width: 0; }
    .fd-modal-title { margin: 0; font-size: 1.05rem; font-weight: 700; }
    .fd-modal-subtitle { font-size: 0.8rem; color: var(--mantine-color-dimmed); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
    .fd-modal-header .fd-btn-icon { border-color: transparent; background: transparent; }
    .fd-modal-body { padding: 16px 20px; overflow-y: auto; display: flex; flex-direction: column; gap: 12px; }
    .fd-modal-footer { display: flex; justify-content: flex-end; gap: 8px; padding: 12px 20px; border-top: 1px solid var(--mantine-color-default-border);
      background: var(--mantine-color-default-hover); border-radius: 0 0 12px 12px; }
    .fd-modal-footer[hidden] { display: none; }
    .fd-modal-actions { display: flex; flex-wrap: wrap; gap: 8px; }
    .fd-form { display: flex; flex-direction: column; gap: 12px; }
    .fd-intro { margin: 0; font-size: 0.84rem; color: var(--mantine-color-dimmed); line-height: 1.45; }
    .fd-step { font-size: 0.70rem; font-weight: 700; letter-spacing: 0.06em; text-transform: uppercase; color: var(--mantine-color-dimmed); margin-top: 4px; }
    .fd-field { display: flex; flex-direction: column; gap: 4px; }
    .fd-field[hidden] { display: none; }
    .fd-field-label { font-size: 0.8rem; font-weight: 600; }
    .fd-field-help { font-size: 0.74rem; color: var(--mantine-color-dimmed); }
    .fd-field .fd-input { width: 100%; }
    .fd-field-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr)); gap: 12px; }
    .fd-choices { display: flex; flex-direction: column; gap: 6px; }
    .fd-choice { display: flex; align-items: center; gap: 12px; padding: 10px 12px; border: 1px solid var(--mantine-color-default-border);
      border-radius: 8px; cursor: pointer; transition: border-color .15s, background .15s, box-shadow .15s; }
    .fd-choice:hover { background: var(--mantine-color-default-hover); }
    .fd-choice input { accent-color: var(--mantine-color-blue-filled); margin: 0; flex-shrink: 0; }
    .fd-choice-on { border-color: var(--mantine-color-blue-filled); background: var(--mantine-color-blue-light) !important;
      box-shadow: 0 0 0 1px var(--mantine-color-blue-filled); }
    .fd-choice-text { flex: 1; min-width: 0; }
    .fd-choice-label { display: flex; align-items: center; flex-wrap: wrap; gap: 6px; font-size: 0.86rem; font-weight: 600; }
    .fd-choice-help { font-size: 0.75rem; color: var(--mantine-color-dimmed); }
    .fd-choice-aside { font-weight: 700; font-size: 0.86rem; white-space: nowrap; }
    .fd-code-picker .fd-choices { flex-direction: row; }
    .fd-code-picker .fd-choice { flex: 1; }
    .fd-code-custom { display: flex; flex-direction: column; gap: 4px; margin-top: 8px; }
    .fd-code-custom[hidden] { display: none; }
    .fd-code-custom .fd-input { width: 120px; font-size: 1.1rem; }
    .fd-summary { padding: 10px 14px; border-radius: 8px; font-size: 0.84rem; background: var(--mantine-color-blue-light); border-left: 3px solid var(--mantine-color-blue-filled); }
    .fd-summary-red { background: var(--mantine-color-red-light); border-left-color: var(--mantine-color-red-filled, #fa5252); }
    .fd-recap { display: flex; align-items: center; flex-wrap: wrap; gap: 10px; padding: 10px 12px; border-radius: 8px; background: var(--mantine-color-default-hover); font-size: 0.84rem; }
    .fd-success { display: flex; flex-direction: column; align-items: center; gap: 10px; padding: 12px 0 4px; text-align: center; }
    .fd-success-icon { width: 48px; height: 48px; border-radius: 50%; display: flex; align-items: center; justify-content: center;
      background: var(--mantine-color-green-light); color: var(--mantine-color-green-text); }
    .fd-success-label { font-size: 0.70rem; font-weight: 700; letter-spacing: 0.08em; text-transform: uppercase; color: var(--mantine-color-dimmed); }
    .fd-success-text { margin: 0; max-width: 380px; font-size: 0.86rem; color: var(--mantine-color-dimmed); }
    .fd-slider-row { display: flex; align-items: center; gap: 12px; }
    .fd-slider { flex: 1; accent-color: var(--mantine-color-blue-filled); }
    .fd-number-wrap { display: flex; align-items: center; gap: 6px; }
    .fd-number-wrap .fd-input { width: 90px; }
    .fd-chips { display: flex; gap: 6px; }
    .fd-chip { padding: 3px 12px; border-radius: 100px; font-size: 0.78rem; }
    .fd-hero { display: flex; align-items: center; gap: 16px; }
    .fd-hero-info { flex: 1; display: flex; flex-direction: column; gap: 6px; min-width: 0; font-size: 0.8rem; }
    .fd-facts { display: grid; grid-template-columns: max-content 1fr; gap: 6px 16px; margin: 0; font-size: 0.84rem;
      padding: 12px 14px; border: 1px solid var(--mantine-color-default-border); border-radius: 8px; }
    .fd-facts dt { color: var(--mantine-color-dimmed); }
    .fd-facts dd { margin: 0; min-width: 0; overflow-wrap: anywhere; }
    .fd-timeline { list-style: none; margin: 0; padding: 0 0 0 14px; border-left: 2px solid var(--mantine-color-default-border); display: flex; flex-direction: column; gap: 10px; font-size: 0.8rem; }
    .fd-timeline li { position: relative; }
    .fd-timeline li::before { content: ''; position: absolute; left: -20px; top: 4px; width: 10px; height: 10px; border-radius: 50%;
      background: var(--mantine-color-body); border: 2px solid var(--mantine-color-blue-filled); }
    .fd-timeline-title { font-weight: 600; }
    .fd-steps { margin: 0; padding-left: 20px; display: flex; flex-direction: column; gap: 10px; font-size: 0.86rem; }
    .fd-help-legend { display: grid; grid-template-columns: 1fr; gap: 4px; font-size: 0.82rem; }
    .fd-help-legend .fd-legend-item { gap: 8px; }

    .fd-toasts { position: fixed; bottom: 20px; right: 20px; z-index: 10000; display: flex; flex-direction: column; gap: 8px; }
    .fd-toast { padding: 10px 16px; border-radius: 8px; background: var(--mantine-color-dark-6, #25262b); color: #fff; font-size: 0.85rem;
      box-shadow: 0 6px 20px rgba(0,0,0,.25); transition: opacity .3s, transform .3s; }
    .fd-toast-error { background: var(--mantine-color-red-filled, #fa5252); }
    .fd-toast-out { opacity: 0; transform: translateY(8px); }

    @media (max-width: 900px) {
      .fd-metrics { grid-template-columns: repeat(3, minmax(0, 1fr)); }
      .fd-item-remaining { width: 110px; }
    }
    @media (max-width: 640px) {
      .fd-card { flex-direction: column; }
      .fd-media { flex: none; border-right: none; border-bottom: 1px solid var(--mantine-color-default-border); }
      .fd-media { flex-direction: row; align-items: flex-start; }
      .fd-media .fd-thumb { width: 72px; height: 72px; }
      .fd-specs { flex-direction: row; flex-wrap: wrap; gap: 6px 16px; padding-top: 12px; }
      .fd-metrics { grid-template-columns: repeat(2, minmax(0, 1fr)); }
      .fd-item { flex-wrap: wrap; }
      .fd-code-picker .fd-choices { flex-direction: column; }
      .fd-reels-body.fd-has-dock { padding-bottom: 140px; }
      .fd-shelving-dock { left: 12px; right: 12px; bottom: 12px; transform: none; max-width: none; }
      @keyframes fd-dock-in { from { opacity: 0; transform: translateY(10px); } to { opacity: 1; transform: translateY(0); } }
      .fd-dock-select { flex: 1 1 180px; max-width: none; }
    }
    .fd-text-green { color: var(--mantine-color-green-text, #2b8a3e); }
    .fd-tabs {
      display: flex; align-items: center; gap: 6px;
      border-bottom: 1px solid var(--mantine-color-default-border);
      margin-top: 4px; margin-bottom: 16px;
    }
    .fd-tab {
      position: relative; padding: 9px 18px; font-weight: 500; font-size: 0.9rem;
      color: var(--mantine-color-dimmed);
      background: transparent;
      border: 1px solid transparent;
      border-radius: 8px;
      transition: background 140ms ease, color 140ms ease, border-color 140ms ease, box-shadow 140ms ease;
    }
    .fd-tab:hover {
      color: var(--mantine-color-text);
      background: var(--mantine-color-default-hover);
      border-color: var(--mantine-color-default-border);
    }
    .fd-tab-on {
      color: var(--mantine-color-blue-light-color, var(--mantine-color-blue-text, #4dabf7));
      font-weight: 600;
      background: color-mix(in srgb, var(--mantine-color-blue-6, #228be6) 14%, transparent);
      border-color: color-mix(in srgb, var(--mantine-color-blue-6, #228be6) 40%, transparent);
      box-shadow: inset 0 -2px 0 var(--mantine-color-blue-filled, #228be6);
    }
    .fd-page-tabs {
      display: inline-flex; width: fit-content; max-width: 100%; flex-wrap: wrap;
      gap: 6px; padding: 6px; margin: 10px 12px 22px;
      border: 1px solid var(--mantine-color-default-border);
      border-radius: 12px;
      background: color-mix(in srgb, var(--mantine-color-default-hover) 55%, var(--mantine-color-body));
    }
    .fd-page[hidden] { display: none; }
    .fd-reels-body { display: flex; flex-direction: column; gap: 12px; padding: 12px; }
    .fd-reel-filters { flex-wrap: wrap; }
    .fd-chip-count { margin-left: 6px; font-weight: 700; opacity: 0.75; }
    .fd-reels { display: flex; flex-direction: column; gap: 10px; }
    .fd-reels.fd-loading { opacity: 0.6; }
    .fd-reel-type { border: 1px solid var(--mantine-color-default-border); border-radius: 8px; }
    .fd-reel-type-head { display: flex; flex-wrap: wrap; align-items: center; gap: 6px 10px; padding: 10px 12px; cursor: pointer;
      background: var(--mantine-color-default-hover); border-radius: 8px; }
    .fd-reel-type[open] > .fd-reel-type-head { border-bottom: 1px solid var(--mantine-color-default-border); border-radius: 8px 8px 0 0; }
    .fd-reel-type-name { font-weight: 700; font-size: 0.95rem; }
    .fd-reel-type-badges { display: flex; flex-wrap: wrap; gap: 4px; margin-left: auto; }
    .fd-reel-type-body { display: flex; flex-direction: column; gap: 10px; padding: 10px 12px 12px; }
    .fd-reel-total { font-size: 0.74rem; }
    .fd-printers > div { display: flex; flex-direction: column; gap: 12px; }
    .fd-section-body { padding: 10px 12px; display: flex; flex-direction: column; gap: 8px; align-items: flex-start; }
    .fd-ams-list { display: flex; flex-direction: column; gap: 10px; padding: 10px 12px; }
    .fd-ams-title { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; font-size: 0.84rem; margin-bottom: 6px; }
    .fd-slots { display: grid; grid-template-columns: repeat(auto-fill, minmax(170px, 1fr)); gap: 8px; }
    .fd-slot { border: 1px solid var(--mantine-color-default-border); border-radius: 8px; padding: 8px 10px; display: flex; flex-direction: column;
      gap: 5px; align-items: flex-start; font-size: 0.8rem; min-height: 92px; }
    .fd-slot .fd-meter { width: 100%; }
    .fd-slot-top { display: flex; align-items: center; gap: 6px; align-self: stretch; margin: -8px -10px 2px;
      padding: 8px 10px; border-radius: 7px 7px 0 0; background: var(--mantine-color-default-hover); }
    .fd-slot-name { font-weight: 600; flex: 1; }
    .fd-slot-material { font-weight: 500; }
    .fd-filament-item { display: flex; align-items: center; gap: 8px; }
    .fd-filament-item-label { display: flex; flex-wrap: wrap; gap: 4px 8px; align-items: center; min-width: 0; overflow-wrap: anywhere; }
    .fd-filament-item-name { font-weight: 600; color: inherit; }
    .fd-slot-likely { font-size: 0.74rem; color: var(--mantine-color-dimmed); }
    .fd-slot-likely .fd-thumb { width: 32px; height: 32px; }
    .fd-suggest { display: flex; flex-direction: column; gap: 8px; padding: 10px 12px; border: 1px solid var(--mantine-color-default-border);
      border-radius: 8px; font-size: 0.82rem; }
    .fd-suggest-title { font-weight: 600; }
    .fd-suggest-row { display: flex; flex-direction: column; gap: 6px; }
    .fd-suggest-reels { display: flex; gap: 6px; flex-wrap: wrap; padding-left: 20px; }
    .fd-pick-list { display: flex; flex-direction: column; gap: 10px; max-height: 340px; overflow-y: auto; padding: 8px 10px;
      border: 1px solid var(--mantine-color-default-border); border-radius: 8px; font-size: 0.82rem; }
    .fd-pick-empty { padding: 6px 2px; }
    .fd-pick-group { display: flex; flex-direction: column; gap: 6px; }
    .fd-pick-group + .fd-pick-group { border-top: 1px solid var(--mantine-color-default-border); padding-top: 10px; }
    .fd-pick-variant { display: flex; flex-direction: column; gap: 4px; padding-left: 20px; }
    .fd-pick-vname { display: flex; align-items: center; gap: 6px; font-size: 0.78rem; color: var(--mantine-color-dimmed); }
    .fd-pick-items { display: flex; flex-direction: column; gap: 4px; }
    .fd-btn.fd-pick-item { display: flex; align-items: center; gap: 10px; width: 100%; justify-content: flex-start; text-align: left;
      padding: 5px 10px; font-weight: 400; white-space: normal; }
    .fd-btn.fd-suggest-stock { display: grid; grid-template-columns: minmax(0, 1fr) auto; }
    .fd-suggest-stock-text { display: grid; gap: 2px; overflow-wrap: anywhere; }
    .fd-pick-item[aria-disabled="true"] { opacity: 0.45; cursor: not-allowed; }
    .fd-btn.fd-pick-on, .fd-btn.fd-pick-on:hover { border-color: var(--mantine-color-blue-filled); background: var(--mantine-color-blue-light); }
    .fd-pick-meta { flex: 1; min-width: 0; color: var(--mantine-color-dimmed); font-size: 0.78rem; }
    .fd-pick-qty { font-weight: 600; white-space: nowrap; }
    .fd-btn.fd-chip-selected, .fd-btn.fd-chip-selected:hover { background: var(--mantine-color-blue-filled, #228be6); color: #fff; border-color: transparent; }
    .fd-slot-focus { outline: 2px solid var(--mantine-color-blue-filled, #228be6); outline-offset: 2px; animation: fd-slot-flash 1.2s ease-out 2; }
    @keyframes fd-slot-flash { 0%, 100% { box-shadow: 0 0 0 0 transparent; } 40% { box-shadow: 0 0 0 6px var(--mantine-color-blue-light, #228be633); } }
    .fd-slot-link { border: none; background: none; padding: 0; margin: 0; font: inherit; color: var(--mantine-color-anchor); cursor: pointer;
      text-decoration: underline dotted; text-underline-offset: 2px; text-align: left; }
    .fd-slot-link:hover, .fd-slot-link:focus-visible { text-decoration-style: solid; }
    .fd-slot-link.fd-rfid { color: var(--mantine-color-anchor); }
    .fd-slot-pop, .fd-reel-pop { position: fixed; inset: auto; margin: 0; z-index: 10001; width: max-content; max-width: min(380px, calc(100vw - 16px));
      max-height: min(560px, calc(100vh - 16px)); overflow-y: auto; padding: 10px 12px; border-radius: 8px; font-size: 0.78rem;
      background: var(--mantine-color-body); color: var(--mantine-color-text); border: 1px solid var(--mantine-color-default-border);
      box-shadow: 0 8px 24px rgba(0,0,0,.35); }
    .fd-reel-pop { z-index: 10002; box-sizing: border-box; max-width: min(300px, calc(100vw - 16px)); }
    .fd-reel-pop-body { display: grid; gap: 6px; min-width: min(205px, calc(100vw - 44px)); overflow-wrap: anywhere; }
    .fd-reel-pop-details { display: grid; grid-template-columns: auto 1fr; gap: 2px 10px; margin: 0; }
    .fd-reel-pop-details dd { display: flex; align-items: center; gap: 6px; min-width: 0; margin: 0; }
    .fd-reel-pop-details .fd-colour { width: 12px; height: 12px; flex: none; }
    .fd-slot-pop-body { display: flex; flex-direction: column; gap: 8px; }
    .fd-slot-pop-head { display: flex; align-items: center; gap: 8px; }
    .fd-slot-pop-head strong { flex: 1; }
    .fd-slot-pop-unit { display: flex; flex-direction: column; gap: 2px; }
    .fd-slot-pop-unit-title { font-size: 0.68rem; font-weight: 700; text-transform: uppercase; letter-spacing: .04em; color: var(--mantine-color-dimmed); }
    .fd-slot-pop-row { display: grid; grid-template-columns: 12px minmax(0, 1fr) minmax(54px, 1.2fr) 4ch 6.5rem;
      align-items: center; gap: 6px; padding: 3px 6px; border-radius: 6px; border: 1px solid transparent; }
    .fd-slot-pop-row .fd-colour { width: 12px; height: 12px; }
    .fd-slot-pop-current { border-color: var(--mantine-color-blue-filled, #228be6); background: var(--mantine-color-blue-light, #228be61a); }
    .fd-slot-pop-name { font-weight: 600; }
    .fd-slot-pop-name, .fd-slot-pop-material { display: block; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    .fd-slot-pop-what .fd-btn.fd-code { min-width: 54px; padding: 2px 6px; font-size: 0.75rem; }
    .fd-slot-pop-remain { grid-column: 4; text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap; }
    .fd-slot-pop-row > .fd-badge { grid-column: 5; grid-row: 1; justify-self: end; }
    .fd-slot-pop-hint { font-size: 0.7rem; }
    .fd-slot-actions { display: flex; gap: 4px; flex-wrap: wrap; margin-top: auto; }
    .fd-slot-unlinked, .fd-slot-retired_conflict { border-color: var(--mantine-color-yellow-filled, #fab005); }
    .fd-slot-conflict { border-color: var(--mantine-color-red-filled, #fa5252); }
    .fd-slot-empty, .fd-slot-stale, .fd-slot-unknown, .fd-slot-excluded { opacity: .7; }
    .fd-colour-empty { background: repeating-linear-gradient(135deg, transparent 0 3px, var(--mantine-color-default-border) 3px 4px); }
    .fd-printer-row { border-top: 1px solid var(--mantine-color-default-border); padding-bottom: 6px; }
    .fd-printer-row:first-of-type { border-top: none; }
    .fd-printer-row .fd-item-title { display: flex; align-items: center; gap: 8px; }
    .fd-ams-settings { padding: 4px 12px 6px 24px; }
    .fd-cert { margin: 4px 12px 8px; }
    .fd-fingerprint { word-break: break-all; font-size: 0.78rem; }
    .fd-tag-list { display: flex; flex-direction: column; gap: 2px; }
    .fd-tag-line { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
    .fd-printer-banner { flex-direction: row; align-items: center; gap: 12px; margin-bottom: 8px; }
    .fd-printer-banner .fd-banner-text { flex: 1; }

    /* Color spectrum */
    .fd-spectrum-wrap { margin: 8px 12px 2px; }
    .fd-spectrum-wrap:empty { display: none; }
    .fd-spectrum {
      border: 1px solid var(--mantine-color-default-border); border-radius: 10px;
      background: var(--mantine-color-body); padding: 10px 14px 12px;
    }
    .fd-sp-head { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 8px 14px; }
    .fd-sp-head-left, .fd-sp-head-right { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 10px; }
    .fd-sp-title-btn {
      border: none; background: transparent; padding: 2px 4px 2px 0; font-weight: 600; font-size: 0.88rem;
      color: var(--mantine-color-text); gap: 5px;
    }
    .fd-sp-title-btn:hover:not(:disabled) { background: transparent; color: var(--mantine-color-blue-text, var(--mantine-color-text)); }
    .fd-sp-title-btn .fd-icon { color: var(--mantine-color-dimmed); transition: transform 180ms cubic-bezier(0.22, 1, 0.36, 1); }
    .fd-sp-chev-shut { transform: rotate(-90deg); }
    .fd-sp-totals { font-size: 0.78rem; }
    .fd-sp-filter-chip {
      padding: 2px 8px; border-radius: 999px; font-size: 0.74rem; gap: 5px;
      background: var(--mantine-color-blue-light); color: var(--mantine-color-blue-text, var(--mantine-color-blue-filled));
      border-color: transparent;
    }
    .fd-sp-legend { display: inline-flex; align-items: center; gap: 10px; font-size: 0.73rem; margin-right: 4px; }
    .fd-sp-legend-item { display: inline-flex; align-items: center; gap: 5px; }
    .fd-sp-key { display: inline-block; width: 9px; height: 9px; border-radius: 2.5px; }
    .fd-sp-key-sealed { background: var(--mantine-color-dimmed); }
    .fd-sp-key-open {
      background: repeating-linear-gradient(-45deg, var(--mantine-color-dimmed) 0 1.5px, transparent 1.5px 3.5px);
      box-shadow: inset 0 0 0 1px var(--mantine-color-dimmed);
    }
    .fd-sp-key-empty { height: 3.5px; border-radius: 999px; background: var(--mantine-color-dimmed); opacity: 0.45; }
    .fd-sp-seg {
      display: inline-flex; padding: 2px; border-radius: 7px;
      background: var(--mantine-color-default-hover); border: 1px solid var(--mantine-color-default-border);
    }
    .fd-sp-seg-btn {
      border: none; background: transparent; padding: 3px 9px; border-radius: 5px; font-size: 0.74rem;
      color: var(--mantine-color-dimmed); font-weight: 500;
    }
    .fd-sp-seg-btn:hover:not(:disabled) { background: transparent; color: var(--mantine-color-text); }
    .fd-sp-seg-on {
      background: var(--mantine-color-body) !important; color: var(--mantine-color-text) !important;
      box-shadow: 0 1px 2px rgba(0, 0, 0, 0.12);
    }
    .fd-sp-pill {
      padding: 4px 10px; border-radius: 999px; font-size: 0.74rem; background: transparent;
      color: var(--mantine-color-dimmed); border-color: var(--mantine-color-default-border);
    }
    .fd-sp-pill-on {
      background: var(--mantine-color-default-hover); color: var(--mantine-color-text);
      border-color: color-mix(in srgb, var(--mantine-color-text) 24%, var(--mantine-color-default-border));
    }
    .fd-sp-body { margin-top: 10px; }
    .fd-sp-empty-msg { padding: 18px 0; text-align: center; font-size: 0.82rem; }
    .fd-sp-row { display: flex; align-items: flex-end; gap: 20px; overflow-x: auto; padding: 2px 2px 2px; }
    .fd-sp-section { display: flex; flex-direction: column; min-width: 0; }
    .fd-sp-top {
      display: flex; justify-content: flex-end; min-height: 15px; padding-bottom: 2px;
      border-top: 1px solid color-mix(in srgb, var(--mantine-color-default-border) 55%, transparent);
    }
    .fd-sp-max { font-size: 0.67rem; letter-spacing: 0.01em; line-height: 1.2; padding-top: 2px; white-space: nowrap; }
    .fd-sp-track { height: 112px; display: flex; align-items: flex-end; gap: 2px; padding: 4px 0 2px; }
    .fd-sp-bar {
      position: relative; flex: 1 1 0; min-width: 5px; max-width: 32px; height: 100%;
      padding: 0; margin: 0; border: none; background: transparent; cursor: pointer;
      display: flex; align-items: flex-end; border-radius: 5px;
      transition: opacity 150ms ease, transform 150ms ease;
    }
    .fd-sp-bar:focus-visible { outline: 2px solid var(--mantine-color-blue-filled); outline-offset: 2px; }
    .fd-sp-bar-dim { opacity: 0.28; }
    .fd-sp-bar-dim:hover, .fd-sp-bar-dim:focus-visible { opacity: 0.78; }
    .fd-sp-bar-selected .fd-sp-stack, .fd-sp-bar-selected .fd-sp-empty {
      box-shadow: 0 0 0 2px var(--mantine-color-body), 0 0 0 3.5px var(--mantine-color-blue-filled);
    }
    .fd-sp-stack {
      width: 100%; display: flex; flex-direction: column; border-radius: 5px 5px 3px 3px; overflow: hidden;
      transition: height 260ms cubic-bezier(0.22, 1, 0.36, 1), transform 150ms ease, filter 150ms ease;
    }
    .fd-sp-bar:hover .fd-sp-stack { filter: brightness(1.04); transform: translateY(-1px); }
    .fd-sp-seg-sealed {
      width: 100%; min-height: 2px; border-radius: 3px 3px 2px 2px;
      box-shadow: inset 0 0 0 1px var(--fd-bar-edge, rgba(0, 0, 0, 0.14));
    }
    .fd-sp-seg-open {
      position: relative; width: 100%; min-height: 3px; border-radius: 5px 5px 2px 2px; overflow: hidden;
      box-shadow: inset 0 0 0 1px var(--fd-bar-edge, rgba(0, 0, 0, 0.14));
    }
    .fd-sp-seg-open::after {
      content: ''; position: absolute; inset: 0; pointer-events: none;
      background: repeating-linear-gradient(
        -45deg,
        var(--fd-hatch-a, rgba(255, 255, 255, 0.28)) 0 2.5px,
        var(--fd-hatch-b, rgba(0, 0, 0, 0.05)) 2.5px 5px
      );
    }
    .fd-sp-seg-gap { margin-bottom: 1.5px; }
    .fd-sp-empty {
      width: 100%; height: 4px; border-radius: 999px; opacity: 0.42;
      box-shadow: inset 0 0 0 0.5px var(--fd-bar-edge, rgba(0, 0, 0, 0.18));
      transition: opacity 150ms ease, transform 150ms ease;
    }
    .fd-sp-bar:hover .fd-sp-empty, .fd-sp-bar:focus-visible .fd-sp-empty { opacity: 0.95; transform: scaleY(1.4); }
    .fd-sp-line { height: 2px; border-radius: 999px; margin-top: 2px; opacity: 0.85; }
    .fd-sp-line-rainbow { background: linear-gradient(90deg, #b8292f, #e8590c, #f0b400, #2f9e44, #0ca678, #1971c2, #6741d9, #d6336c); }
    .fd-sp-line-shades { background: linear-gradient(90deg, #f1f3f5, #adb5bd, #495057, #111315); }
    .fd-sp-line-multi { background: linear-gradient(90deg, #7f3696, #006ec9, #20c997, #ffd43b, #ff6b6b); }
    .fd-sp-line-missing { background: repeating-linear-gradient(90deg, var(--mantine-color-dimmed) 0 4px, transparent 4px 7px); opacity: 0.5; }
    .fd-sp-caption { display: flex; align-items: center; justify-content: space-between; margin-top: 4px; font-size: 0.7rem; color: var(--mantine-color-text); }

    /* By-type matrix */
    .fd-sp-matrix { display: flex; flex-direction: column; overflow-x: auto; padding-bottom: 2px; }
    .fd-sp-type-row {
      display: flex; align-items: flex-end; gap: 14px; padding: 6px 2px;
      width: max-content; min-width: 100%; box-sizing: border-box;
      border-top: 1px solid color-mix(in srgb, var(--mantine-color-default-border) 50%, transparent);
    }
    .fd-sp-type-head { border-top: none; padding-top: 0; padding-bottom: 4px; }
    .fd-sp-type-label { flex: 0 0 132px; display: flex; flex-direction: column; justify-content: flex-end; min-width: 0; padding-bottom: 2px; }
    .fd-sp-type-name { font-size: 0.78rem; font-weight: 600; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
    .fd-sp-type-qty { font-size: 0.69rem; }
    .fd-sp-type-cols { flex: 1; display: flex; align-items: flex-end; gap: 20px; min-width: 0; }
    .fd-sp-col-head { display: flex; flex-direction: column; min-width: 0; }
    .fd-sp-col-meta { display: flex; justify-content: space-between; gap: 8px; font-size: 0.7rem; }
    .fd-sp-type-track { height: 54px; display: flex; align-items: flex-end; gap: 2px; }

    /* Gliding spectrum popover */
    .fd-sp-pop {
      min-width: 210px; max-width: 290px; pointer-events: none; z-index: 1100;
      padding: 10px 12px; display: flex; flex-direction: column; gap: 5px;
    }
    .fd-sp-pop[hidden] { display: none; }
    .fd-sp-pop-glide { transition: left 90ms cubic-bezier(0.22, 1, 0.36, 1), top 90ms cubic-bezier(0.22, 1, 0.36, 1); }
    .fd-sp-pop-head { display: flex; align-items: center; gap: 7px; font-size: 0.84rem; line-height: 1.25; }
    .fd-sp-pop-meta { font-size: 0.72rem; }
    .fd-sp-pop-rows { display: flex; flex-direction: column; gap: 2px; font-size: 0.78rem; }
    .fd-sp-pop-row { display: flex; flex-wrap: wrap; align-items: baseline; gap: 4px 7px; }
    .fd-sp-pop-val { font-weight: 600; }
    .fd-sp-pop-note { font-size: 0.71rem; }
    .fd-sp-pop-hint { font-size: 0.7rem; margin-top: 2px; border-top: 1px solid color-mix(in srgb, var(--mantine-color-default-border) 50%, transparent); padding-top: 4px; }

    @media (prefers-reduced-motion: reduce) {
      .fd-sp-stack, .fd-sp-bar, .fd-sp-empty, .fd-sp-pop-glide, .fd-sp-title-btn .fd-icon { transition: none !important; }
    }

    /* Settings view (staff) */
    .fd-settings-layout { display: grid; grid-template-columns: 250px minmax(0, 1fr); gap: 18px; align-items: start; margin-top: 4px; }
    .fd-settings-nav { display: flex; flex-direction: column; gap: 4px; position: sticky; top: 12px; min-width: 0; overflow: hidden; }
    .fd-settings-nav-btn {
      display: flex; align-items: flex-start; gap: 10px; width: 100%; max-width: 100%; min-width: 0; text-align: left;
      padding: 10px 12px; border-radius: 6px; border: 1px solid transparent; background: transparent;
      color: var(--mantine-color-text); cursor: pointer; white-space: normal; box-sizing: border-box;
    }
    .fd-settings-nav-btn:hover { background: var(--mantine-color-default-hover); }
    .fd-settings-nav-on {
      background: color-mix(in srgb, var(--mantine-color-blue-6, #228be6) 12%, transparent);
      border-color: color-mix(in srgb, var(--mantine-color-blue-6, #228be6) 35%, transparent);
    }
    .fd-settings-nav-text { display: flex; flex-direction: column; gap: 2px; min-width: 0; flex: 1; white-space: normal; }
    .fd-settings-nav-title { display: flex; align-items: center; gap: 6px; font-weight: 600; font-size: 0.88rem; white-space: normal; }
    .fd-settings-nav-help { font-size: 0.72rem; color: var(--mantine-color-dimmed); line-height: 1.3; white-space: normal; overflow-wrap: break-word; }
    .fd-settings-nav-badge { margin-left: auto; }
    .fd-settings-pane { display: flex; flex-direction: column; gap: 14px; min-width: 0; }
    .fd-settings-actions { margin-top: 10px; justify-content: flex-start; }
    .fd-settings-cli { margin-top: 12px; display: flex; flex-direction: column; gap: 6px; }
    .fd-settings-cmds { margin-top: 10px; display: flex; flex-direction: column; gap: 6px; }
    .fd-cmd-row { padding: 8px 12px; font-size: 0.82rem; }
    .fd-alert-blue {
      background: color-mix(in srgb, var(--mantine-color-blue-6, #228be6) 12%, transparent);
      border-color: color-mix(in srgb, var(--mantine-color-blue-6, #228be6) 35%, transparent);
    }
    .fd-settings-form { display: flex; flex-direction: column; gap: 10px; max-width: 620px; }
    .fd-settings-bool { display: flex; align-items: flex-start; gap: 10px; cursor: pointer; }
    .fd-settings-bool-text { display: flex; flex-direction: column; gap: 2px; font-size: 0.84rem; }
    .fd-settings-num { max-width: 140px; }
    .fd-token-row { display: flex; gap: 8px; align-items: center; }
    .fd-code-block {
      flex: 1; min-width: 0; overflow-x: auto; padding: 8px 10px; border-radius: 4px;
      border: 1px solid var(--mantine-color-default-border); background: var(--mantine-color-body);
      font-size: 0.8rem; user-select: all;
    }
    .fd-pairing-card { padding: 12px 14px; }
    .fd-pairing-card + .fd-pairing-card { margin-top: 10px; }
    .fd-pairing-main { display: flex; flex-wrap: wrap; gap: 16px; align-items: center; }
    .fd-pairing-code-wrap { flex: 0 0 auto; min-width: 132px; text-align: center; padding: 8px 12px; border-radius: 6px; border: 1px solid var(--mantine-color-default-border); background: var(--mantine-color-body); }
    .fd-pairing-label { font-size: 0.68rem; text-transform: uppercase; letter-spacing: 0.06em; }
    .fd-pairing-code { font-size: 1.35rem; font-weight: 700; letter-spacing: 0.1em; }
    .fd-pairing-info { flex: 1 1 220px; display: flex; flex-direction: column; gap: 6px; min-width: 0; }
    .fd-pairing-actions { display: flex; gap: 8px; align-items: center; }
    .fd-scanner-row .fd-item-title { display: flex; align-items: center; gap: 7px; flex-wrap: wrap; }
    .fd-status-dot { width: 8px; height: 8px; border-radius: 50%; flex: 0 0 8px; }
    .fd-dot-on { background: var(--mantine-color-green-6, #40c057); box-shadow: 0 0 0 2px color-mix(in srgb, var(--mantine-color-green-6, #40c057) 25%, transparent); }
    .fd-dot-off { background: var(--mantine-color-gray-5, #868e96); }
    @media (max-width: 760px) {
      .fd-settings-layout { grid-template-columns: minmax(0, 1fr); }
      .fd-settings-nav { flex-direction: row; overflow-x: auto; position: static; }
      .fd-settings-nav-btn { width: auto; flex: 0 0 auto; }
      .fd-settings-nav-help { display: none; }
    }
    /* Inventory Walk-Through, Print Dialog, Batch Sealed & Label Printers */
    .fd-card-head-right { display: flex; flex-direction: column; align-items: flex-end; gap: 6px; flex-shrink: 0; }
    .fd-inv-toolbar { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; margin-bottom: 10px; }
    .fd-inv-loc-wrap { min-width: 220px; max-width: 320px; flex: 1 1 220px; }
    .fd-inv-barcode-wrap { display: flex; gap: 6px; align-items: center; flex: 1 1 220px; max-width: 320px; }
    .fd-inv-progress { display: flex; flex-wrap: wrap; gap: 14px; align-items: center; padding: 10px 14px; border: 1px solid var(--mantine-color-default-border); border-radius: 8px; background: var(--mantine-color-default-hover); margin-bottom: 10px; font-size: 0.85rem; }
    .fd-inv-stat { display: inline-flex; gap: 6px; align-items: center; }
    .fd-inv-stat strong { font-variant-numeric: tabular-nums; }
    .fd-inv-bulk { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; padding: 8px 12px; border: 1px solid var(--mantine-color-blue-6, #228be6); border-radius: 8px; background: color-mix(in srgb, var(--mantine-color-blue-6, #228be6) 8%, transparent); margin-bottom: 10px; }
    .fd-inv-row-highlight { outline: 2px solid var(--mantine-color-blue-6, #228be6); outline-offset: 2px; border-radius: 8px; }
    .fd-print-preview { display: flex; align-items: center; justify-content: center; min-height: 180px; padding: 14px; border: 1px solid var(--mantine-color-default-border); border-radius: 8px; background: #f8f9fa; overflow: hidden; }
    .fd-print-preview img { max-width: 100%; max-height: 260px; image-rendering: pixelated; image-rendering: crisp-edges; border: 1px solid #ced4da; background: #fff; }
    .fd-print-pager { display: flex; align-items: center; justify-content: space-between; gap: 8px; margin-top: 6px; font-size: 0.84rem; }
    .fd-print-qty-row { display: flex; flex-wrap: wrap; gap: 12px; align-items: center; padding: 10px 12px; border: 1px solid var(--mantine-color-default-border); border-radius: 8px; background: var(--mantine-color-default-hover); }
    .fd-print-qty-row input[type=number] { width: 80px; }
    .fd-batch-row { display: grid; grid-template-columns: minmax(0, 1fr) 120px 120px; gap: 10px; align-items: center; padding: 10px; border: 1px solid var(--mantine-color-default-border); border-radius: 8px; }
    .fd-rfid-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; }
    @media (max-width: 680px) { .fd-rfid-grid { grid-template-columns: minmax(0, 1fr); } .fd-batch-row { grid-template-columns: minmax(0, 1fr); } }
    .fd-rfid-pick { display: flex; flex-direction: column; gap: 6px; max-height: 280px; overflow-y: auto; }
    .fd-rfid-opt { text-align: left; padding: 8px 10px; border-radius: 6px; border: 1px solid var(--mantine-color-default-border); background: var(--mantine-color-body); cursor: pointer; display: flex; flex-direction: column; gap: 2px; color: inherit; }
    .fd-rfid-opt.is-selected { border-color: var(--mantine-color-blue-6, #228be6); background: color-mix(in srgb, var(--mantine-color-blue-6, #228be6) 10%, transparent); }
    .fd-layout-editor { width: 100%; min-height: 220px; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 0.78rem; padding: 8px; border-radius: 6px; border: 1px solid var(--mantine-color-default-border); background: var(--mantine-color-body); color: inherit; }
    .fd-lp-card { padding: 12px; border: 1px solid var(--mantine-color-default-border); border-radius: 8px; display: flex; flex-direction: column; gap: 6px; }
    /* Shelf & Geometry Manager */
    .fd-shelf-box-grid { display: flex; flex-direction: column; gap: 8px; margin-bottom: 10px; }
    .fd-shelf-box-row { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; }
    .fd-shelf-num { width: 82px; }
    .fd-shelf-vol-inline { margin-left: 6px; font-size: 0.82rem; font-variant-numeric: tabular-nums; }
    .fd-shelf-toolbar { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 10px; margin-bottom: 12px; }
    .fd-shelf-filter-pills { display: flex; flex-wrap: wrap; gap: 6px; }
    .fd-shelf-add-wrap { display: flex; flex-wrap: wrap; gap: 6px; align-items: center; }
    .fd-shelf-list { display: flex; flex-direction: column; gap: 12px; }
    .fd-shelf-card { padding: 14px; border: 1px solid var(--mantine-color-default-border); border-radius: 10px; background: var(--mantine-color-body); display: flex; flex-direction: column; gap: 10px; }
    .fd-shelf-card-head { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 8px; }
    .fd-shelf-card-title { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
    .fd-shelf-class-wrap { display: flex; align-items: center; gap: 6px; }
    .fd-shelf-seg { display: inline-flex; gap: 4px; }
    .fd-shelf-parent-row { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; padding: 6px 10px; border-radius: 6px; background: var(--mantine-color-default-hover); font-size: 0.85rem; }
    .fd-shelf-card-body { display: grid; grid-template-columns: minmax(0, 1fr) 280px; gap: 14px; align-items: start; }
    .fd-shelf-form { display: flex; flex-direction: column; gap: 8px; }
    .fd-shelf-row-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; }
    .fd-shelf-dims-grid { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 10px; }
    .fd-shelf-vol-readout { font-size: 0.82rem; font-variant-numeric: tabular-nums; }
    .fd-shelf-preview-box { display: flex; flex-direction: column; gap: 4px; align-items: center; }
    .fd-shelf-preview-img { width: 100%; border-radius: 8px; border: 1px solid var(--mantine-color-default-border); background: #0f172a; cursor: zoom-in; display: block; }
    .fd-shelf-preview-cap { font-size: 0.76rem; }
    .fd-shelf-modal-wrap { display: flex; flex-direction: column; gap: 10px; align-items: stretch; }
    .fd-shelf-modal-bar { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 8px; }
    .fd-shelf-modal-badges { display: flex; flex-wrap: wrap; gap: 6px; align-items: center; }
    .fd-shelf-modal-img { width: 100%; max-height: 70vh; object-fit: contain; border-radius: 8px; border: 1px solid var(--mantine-color-default-border); background: #0f172a; }
    .fd-shelf-svg { width: 100%; height: auto; max-height: 58vh; display: block; border-radius: 10px; border: 1px solid var(--mantine-color-default-border); background: #0f172a; user-select: none; }
    .fd-shelf-box { cursor: pointer; transition: filter 120ms ease; }
    .fd-shelf-box:hover { filter: brightness(1.18); }
    .fd-shelf-box.is-selected { filter: brightness(1.14) drop-shadow(0 0 6px rgba(34, 197, 94, 0.7)); }
    .fd-shelf-hover-bar { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; padding: 7px 10px; border-radius: 8px; border: 1px solid var(--mantine-color-default-border); background: var(--mantine-color-default-hover); font-size: 0.84rem; min-height: 34px; }
    .fd-shelf-mini-swatch { display: inline-block; width: 14px; height: 14px; border-radius: 4px; border: 1px solid rgba(255,255,255,0.28); flex: 0 0 auto; }
    .fd-shelf-legend { display: flex; flex-wrap: wrap; gap: 6px; align-items: center; font-size: 0.78rem; }
    .fd-shelf-inspector { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 10px; padding: 10px 12px; border-radius: 8px; border: 1px solid var(--mantine-color-green-6, #40c057); background: color-mix(in srgb, var(--mantine-color-green-6, #40c057) 10%, transparent); }
    .fd-shelf-insp-info { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; font-size: 0.85rem; }
    .fd-shelf-insp-actions { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; }
    .fd-shelf-2d-wrap { display: flex; flex-direction: column; gap: 10px; max-height: 55vh; overflow-y: auto; }
    .fd-shelf-2d-sec { display: flex; flex-direction: column; gap: 6px; }
    .fd-shelf-2d-sec-title { font-weight: 700; font-size: 0.82rem; text-transform: uppercase; letter-spacing: 0.04em; opacity: 0.8; }
    .fd-shelf-2d-strip { display: flex; flex-wrap: wrap; gap: 8px; }
    .fd-shelf-2d-col { width: 108px; padding: 7px; border-radius: 8px; border: 1px solid var(--mantine-color-default-border); background: var(--mantine-color-default-hover); display: flex; flex-direction: column; gap: 4px; }
    .fd-shelf-2d-col.is-ovf-col { border-color: #38bdf8; }
    .fd-shelf-2d-swatch { height: 26px; border-radius: 5px; display: flex; align-items: center; justify-content: center; font-weight: 700; font-size: 0.78rem; color: #fff; text-shadow: 0 1px 2px rgba(0,0,0,0.75); }
    .fd-shelf-2d-colour { font-size: 0.76rem; font-weight: 600; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; text-align: center; }
    .fd-shelf-2d-codes { display: flex; flex-direction: column; gap: 3px; }
    .fd-shelf-ovf-panel { display: flex; flex-direction: column; gap: 8px; padding: 10px 12px; border-radius: 8px; border: 1px solid var(--mantine-color-red-6, #fa5252); background: color-mix(in srgb, var(--mantine-color-red-6, #fa5252) 10%, transparent); }
    .fd-shelf-ovf-head { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; font-size: 0.86rem; }
    .fd-shelf-ovf-list { display: flex; flex-direction: column; gap: 6px; }
    .fd-shelf-ovf-row { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 8px; padding: 8px 10px; border-radius: 6px; border: 1px solid var(--mantine-color-default-border); background: var(--mantine-color-body); }
    .fd-shelf-ovf-info { display: flex; flex-direction: column; gap: 2px; font-size: 0.84rem; }
    .fd-shelf-ovf-custom { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; }
    @media (max-width: 820px) {
      .fd-shelf-card-body { grid-template-columns: minmax(0, 1fr); }
      .fd-shelf-dims-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
    }
  `;
  document.head.appendChild(style);
}

// ── Panel entry point ────────────────────────────────────────────────────────

export async function renderPanel(target, data) {
  if (!target) return;
  fdPanels.get(target)?.dispose();
  fdInjectStyles();
  if (data?.context?.app_ready === false) {
    fdRenderUnavailable(target);
    return;
  }
  const view = new FilamentDashboard(target, data?.id, data?.context);
  fdPanels.set(target, view);
  try {
    target.textContent = 'Loading Filament Dashboard\u2026';
    await view.loadPreferences();
    if (fdPanels.get(target) === view) view.init();
  } catch (error) {
    if (error.status === 503) {
      fdRenderUnavailable(target);
      return;
    }
    target.innerHTML = '';
    const box = fdEl('div', 'fd-alert fd-alert-red fd-unavailable');
    box.setAttribute('role', 'alert');
    box.appendChild(fdEl('strong', '', 'Filament Dashboard failed to load'));
    box.appendChild(fdEl('div', '', error?.message || 'An unexpected error occurred.'));
    target.appendChild(box);
    console.error('[FilamentDashboard] renderPanel error:', error);
  }
}
