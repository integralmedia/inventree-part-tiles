/**
 * InvenTree Filament Dashboard Panel
 * One card per filament group: part image, stock lifecycle (used → opened → sealed → on order),
 * burn rate, days of cover, reorder status and the next step to take.
 * Reel IDs (4 characters) identify every opened spool or refill; all reel actions run in modals.
 */

const FD_API = '/plugin/tileview/filament/';
const FD_PAGE_SIZE = 25;
const FD_DEBOUNCE_MS = 350;
const FD_OPENED_FILTER = 'opened_filament';
const FD_LAST_LOCATION_KEY = 'inventree_filament_open_location';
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
];
// Left to right: the reel lifecycle from past usage to future deliveries.
const FD_SEGMENTS = [
  { key: 'consumed', label: 'Used', color: 'var(--mantine-color-gray-5, #adb5bd)', help: 'Fully consumed in the selected period' },
  { key: 'opened', label: 'Opened', color: 'var(--mantine-color-blue-6, #228be6)', help: 'In the opened filament location' },
  { key: 'sealed', label: 'Sealed', color: 'var(--mantine-color-green-6, #40c057)', help: 'In any other location' },
  { key: 'unlocated', label: 'No location', color: 'var(--mantine-color-yellow-6, #fab005)', help: 'Stock without a location' },
  { key: 'exceptions', label: 'Needs review', color: 'var(--mantine-color-orange-6, #fd7e14)', help: 'Reels whose stock changed outside the dashboard' },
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
  spool: '<path d="M12 2C6.48 2 2 6.48 2 12s4.48 10 10 10 10-4.48 10-10S17.52 2 12 2zm0 18a8 8 0 1 1 0-16 8 8 0 0 1 0 16zm0-11a3 3 0 1 0 0 6 3 3 0 0 0 0-6zm0 4.5a1.5 1.5 0 1 1 0-3 1.5 1.5 0 0 1 0 3z"/>',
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
  constructor(message, status) {
    super(message);
    this.status = status;
  }
}

async function fdFetch(url, options = {}) {
  const response = await fetch(url, { credentials: 'same-origin', ...options });
  const json = response.headers.get('content-type')?.includes('application/json');
  const body = json ? await response.json().catch(() => null) : null;
  if (!response.ok) throw new FdError(fdErrorText(body, response.status), response.status);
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

function fdColourSwatch(hex) {
  const colours = String(hex || '').split(/[\s,;/]+/).map(value => value.replace(/^#?/, '#'))
    .filter(value => /^#([0-9a-f]{3}|[0-9a-f]{6}|[0-9a-f]{8})$/i.test(value));
  if (!colours.length) return null;
  const swatch = fdEl('span', 'fd-colour');
  swatch.style.background = colours.length > 1 ? `linear-gradient(135deg, ${colours.join(', ')})` : colours[0];
  return swatch;
}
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

function fdCode(code, { size = '' } = {}) {
  const chip = fdEl('span', `fd-code ${size}`.trim(), code);
  chip.setAttribute('aria-label', `Reel ID ${code.split('').join(' ')}`);
  return chip;
}

function fdKindLabel(kind) {
  return kind === 'spool' ? 'Spool' : 'Refill';
}

function fdInlineError(message) {
  const el = fdEl('div', 'fd-alert fd-alert-red', message);
  el.setAttribute('role', 'alert');
  return el;
}

function fdRemainingPercent(reel) {
  return reel.latest_reading ? Number(reel.latest_reading.percent) : 100;
}

function fdMeter(percent, tone = '') {
  const meter = fdEl('div', `fd-meter ${tone}`.trim());
  meter.setAttribute('role', 'meter');
  meter.setAttribute('aria-valuemin', '0');
  meter.setAttribute('aria-valuemax', '100');
  meter.setAttribute('aria-valuenow', String(Math.round(percent)));
  const fill = fdEl('div', 'fd-meter-fill');
  fill.style.width = `${Math.max(0, Math.min(100, percent))}%`;
  meter.appendChild(fill);
  return meter;
}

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
function fdShowCode(modal, code, message, extraButtons = []) {
  const success = fdEl('div', 'fd-success');
  success.appendChild(fdEl('div', 'fd-success-icon')).appendChild(fdIcon('check', 28));
  success.appendChild(fdEl('div', 'fd-success-label', 'Reel ID'));
  success.appendChild(fdCode(code, { size: 'fd-code-xl' }));
  success.appendChild(fdEl('p', 'fd-success-text', message));
  const copy = fdButton('Copy ID', event => fdCopy(code, event.currentTarget), { variant: 'fd-btn-subtle' });
  success.appendChild(copy);
  modal.body.replaceChildren(success);
  const done = fdButton('Done', () => modal.close(), { variant: 'fd-btn-primary' });
  modal.setFooter(...extraButtons, done);
  done.focus();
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
    };
    this.variantModal = null;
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
    this.variantModal?.close();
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

    this.buildToolbar();
    this.overviewEl = fdEl('div', 'fd-overview');
    this.overviewEl.setAttribute('role', 'status');
    this.overviewEl.setAttribute('aria-live', 'polite');
    this.root.appendChild(this.overviewEl);
    this.bannerEl = fdEl('div', 'fd-banner-slot');
    this.root.appendChild(this.bannerEl);

    this.errorEl = fdEl('div', 'fd-alert fd-alert-red fd-page-error');
    this.errorEl.setAttribute('role', 'alert');
    this.errorEl.hidden = true;
    this.root.appendChild(this.errorEl);

    this.listEl = fdEl('div', 'fd-list');
    this.listEl.setAttribute('aria-busy', 'false');
    this.listEl.appendChild(fdEl('div', 'fd-empty', 'Loading filament\u2026'));
    this.root.appendChild(this.listEl);
    this.pagerEl = fdEl('div', 'fd-pager');
    this.root.appendChild(this.pagerEl);

    document.addEventListener('click', this.closeMenus);
    this.load();
    this.loadAttention();
  }

  closeMenus(event) {
    for (const menu of this.root?.querySelectorAll('.fd-menu:not([hidden])') || []) {
      if (!menu.parentElement.contains(event.target)) menu.hidden = true;
    }
  }

  buildToolbar() {
    const bar = fdEl('div', 'fd-toolbar');
    this.root.appendChild(bar);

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
      if (def.key !== FD_OPENED_FILTER) options.push(['false', 'No']);
      const current = this.state.filters[def.key];
      const select = fdSelect(options, current === undefined ? '' : String(current));
      select.className = 'fd-menu-select';
      select.setAttribute('aria-label', def.label);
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
    return params;
  }

  reset() {
    this.state.offset = 0;
    this.load();
  }

  refresh() {
    this.details.clear();
    this.locations = null;
    return Promise.all([this.load(), this.loadAttention(), this.variantModal?.refresh()]);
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
      this.renderOverview();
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
    try {
      const data = await fdFetch(`${FD_API}attention/`);
      if (this.disposed) return;
      this.attention = data;
    } catch (error) {
      if (this.disposed) return;
      this.attention = null;
      if (error.status !== 503) console.warn('[FilamentDashboard] Could not load reel alerts:', error);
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
    await this.refresh();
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
    kpi(data.count, data.count === 1 ? 'filament' : 'filaments', '');
    kpi(data.reorder_count, 'to reorder', data.reorder_count ? 'fd-tone-red' : 'fd-tone-ok', null,
      `Days of cover below ${data.cover_threshold}, or stock below the part minimum`);
    const attention = this.attention;
    if (attention) {
      const low = attention.low_alerts.length;
      const review = attention.exceptions.length;
      kpi(low, low === 1 ? 'reel almost empty' : 'reels almost empty', low ? 'fd-tone-yellow' : 'fd-tone-ok',
        low ? () => this.showAttention() : null, `Remaining estimate at or below ${attention.low_percent}%`);
      kpi(review, review === 1 ? 'reel to review' : 'reels to review', review ? 'fd-tone-orange' : 'fd-tone-ok',
        review ? () => this.showAttention() : null, 'Reels whose InvenTree stock changed outside the dashboard');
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
    imageLink.appendChild(fdThumb(group.head.thumbnail, group.head.name));
    if (group.full_group) {
      const overlay = fdEl('span', 'fd-group-overlay');
      overlay.title = `Template with ${fdPlural(group.variants, 'variant')}; totals include all of them`;
      overlay.appendChild(fdIcon('layers', 14));
      imageLink.appendChild(overlay);
    }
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
    header.appendChild(this.statusPills(group));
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
    const swatch = fdColourSwatch(info.hex);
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
    const wrap = fdEl('div', 'fd-variants');
    const table = fdEl('table', 'fd-vtable');
    const head = fdEl('tr');
    for (const label of ['Variant', 'Sealed', 'In use', 'On order', 'Used', 'Last price']) head.appendChild(fdEl('th', '', label));
    table.appendChild(fdEl('thead')).appendChild(head);
    const body = fdEl('tbody');
    const cell = (value, unit, tone = '', label = '') => {
      const td = fdEl('td', 'fd-vnum');
      td.dataset.label = label;
      const zero = !Number(value);
      td.textContent = zero ? '\u2013' : fdQty(value, unit);
      if (zero) td.classList.add('fd-dim');
      else if (tone) td.classList.add(tone);
      return td;
    };
    for (const part of group.parts) {
      const row = fdEl('tr');
      const name = fdEl('td', 'fd-vname');
      const label = fdEl('div', 'fd-vlabel');
      label.appendChild(fdBadge(fdKindLabel(part.kind), part.kind === 'spool' ? 'fd-badge-blue' : 'fd-badge-variant'));
      const manage = fdButton(part.name, () => this.showVariant(group, part), {
        variant: 'fd-vlink', title: `Manage ${part.name}`,
      });
      manage.setAttribute('aria-haspopup', 'dialog');
      manage.dataset.variant = part.pk;
      label.appendChild(manage);
      if (Number(part.minimum_stock) > 0 && Number(part.in_stock) < Number(part.minimum_stock)) {
        label.appendChild(fdBadge('Below min', 'fd-badge-red', `Minimum stock ${fdNumber(part.minimum_stock)}, in stock ${fdNumber(part.in_stock)}`));
      }
      if (!part.active) label.appendChild(fdBadge('Inactive', 'fd-badge-red'));
      name.appendChild(label);
      row.appendChild(name);
      const sealed = cell(part.sealed, part.unit_bucket, 'fd-vsealed', 'Sealed');
      if (part.sealed_stock_entries) {
        const noun = fdKindLabel(part.kind).toLowerCase();
        if (part.unit_bucket === 'count') {
          sealed.textContent = `${fdNumber(part.sealed)} ${Number(part.sealed) === 1 ? noun : `${noun}s`}`;
        } else {
          sealed.appendChild(fdEl('div', 'fd-dim fd-vnote', fdPlural(part.sealed_stock_entries, 'stock entry', 'stock entries')));
        }
      }
      row.appendChild(sealed);
      const inUse = fdEl('td', 'fd-vnum');
      inUse.dataset.label = 'In use';
      if (part.in_use_loads) {
        inUse.textContent = `${fdPlural(part.in_use_loads, 'load')} \u00b7 ${fdQty(part.in_use_remaining, part.unit_bucket)} left`;
        if (part.in_use_nominal) {
          inUse.appendChild(fdEl('div', 'fd-dim fd-vnote',
            part.in_use_nominal === part.in_use_loads ? 'Not estimated' : `${part.in_use_nominal} not estimated`));
        }
      } else {
        inUse.appendChild(fdEl('span', 'fd-dim', '0 loads'));
      }
      const notes = [
        part.unidentified_entries && `${part.unidentified_entries} without ID`,
        part.review_loads && `${part.review_loads} to review`,
        Number(part.unlocated) && `${fdQty(part.unlocated, part.unit_bucket)} unlocated`,
      ].filter(Boolean);
      if (notes.length) inUse.appendChild(fdEl('div', 'fd-dim fd-vnote', notes.join(' \u00b7 ')));
      row.appendChild(inUse);
      row.appendChild(cell(part.on_order, part.unit_bucket, 'fd-vorder', 'On order'));
      const used = cell(part.used, part.unit_bucket, '', 'Used');
      if (part.used_reels) used.title = `${fdPlural(part.used_reels, 'reel')} used up in the selected period`;
      row.appendChild(used);
      const price = fdEl('td', 'fd-vnum');
      price.dataset.label = 'Last price';
      if (part.last_order?.price != null) {
        price.textContent = fdMoney(part.last_order.price, part.last_order.currency);
        price.title = `${part.last_order.reference} \u00b7 ${fdDate(part.last_order.date)}`;
      } else {
        price.textContent = '\u2013';
        price.classList.add('fd-dim');
      }
      row.appendChild(price);
      body.appendChild(row);
    }
    table.appendChild(body);
    wrap.appendChild(table);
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
    if (group.exception_reels) pills.appendChild(fdBadge(`${group.exception_reels} to review`, 'fd-badge-orange'));
    if (group.low_alerts) pills.appendChild(fdBadge(`${group.low_alerts} almost empty`, 'fd-badge-yellow'));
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
      hints.push({ tone: 'fd-hint-orange', text: `${fdPlural(group.exception_reels, 'reel')} changed outside the dashboard. Select its variant to review.` });
    }
    if (group.low_alerts) {
      hints.push({ tone: 'fd-hint-yellow', text: `${fdPlural(group.low_alerts, 'reel is', 'reels are')} almost empty. Retire when finished.` });
    }
    const unidentified = group.buckets.reduce((sum, bucket) => sum + bucket.opened.unidentified, 0);
    if (unidentified) {
      hints.push({ tone: 'fd-hint-blue', text: `${fdPlural(unidentified, 'opened package has', 'opened packages have')} no reel ID. Select its variant to assign one.` });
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
      opened: bucket.opened.unidentified ? `${bucket.opened.identified} with ID \u00b7 ${bucket.opened.unidentified} without` : kinds(bucket.opened),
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
      item.appendChild(fdEl('strong', '', fdQty(value, unit)));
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
    for (const stock of sealed) sealedBox.appendChild(this.stockRow(stock, detail));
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

  stockRow(stock, detail) {
    const row = fdEl('div', 'fd-item');
    const part = detail.parts.find(p => p.pk === stock.part);
    row.appendChild(fdThumb(part?.thumbnail ?? detail.thumbnail, stock.part_name, 'fd-thumb-xs'));
    const info = fdEl('div', 'fd-item-info');
    info.appendChild(fdLink(stock.part_name, fdPartUrl(stock.part), 'fd-item-title'));
    const meta = fdEl('div', 'fd-item-meta');
    meta.appendChild(fdBadge(fdKindLabel(stock.kind), stock.kind === 'spool' ? 'fd-badge-blue' : 'fd-badge-variant'));
    meta.appendChild(fdEl('span', '', stock.location || 'No location'));
    meta.appendChild(fdLink(`Stock #${stock.pk}`, fdStockUrl(stock.pk), 'fd-link fd-dim'));
    info.appendChild(meta);
    row.appendChild(info);
    row.appendChild(fdEl('div', 'fd-item-qty', fdQty(stock.quantity, stock.unit_bucket)));
    const actions = fdEl('div', 'fd-item-actions');
    if (stock.state === 'sealed') {
      const noun = fdKindLabel(stock.kind).toLowerCase();
      actions.appendChild(fdButton(`Open ${noun}`, () => this.openReel(detail.head, stock.pk, stock.part), {
        variant: 'fd-btn-primary fd-btn-sm', disabled: stock.serialized,
        title: stock.serialized ? 'Serialized stock cannot be opened here' : 'Open one package from this stock',
      }));
    } else if (stock.state === 'opened') {
      actions.appendChild(fdButton('Assign ID', () => this.registerReel(stock, detail), {
        variant: 'fd-btn-primary fd-btn-sm', disabled: stock.serialized,
        title: stock.serialized ? 'Serialized stock cannot get a reel ID here' : 'Give this opened package a reel ID',
      }));
    }
    row.appendChild(actions);
    return row;
  }

  reelRow(reel) {
    const row = fdEl('div', `fd-item fd-item-reel${reel.exceptions.length ? ' fd-item-warn' : ''}`);
    const code = fdButton(reel.code, () => this.showReel(reel.code), { variant: 'fd-code fd-code-btn', aria: `Show reel ${reel.code}`, title: 'Reel details and history' });
    row.appendChild(code);
    const info = fdEl('div', 'fd-item-info');
    const partPk = reel.part.pk;
    info.appendChild(reel.part.exists ? fdLink(reel.part.name, fdPartUrl(partPk), 'fd-item-title') : fdEl('span', 'fd-item-title', `${reel.part.name} (deleted)`));
    const meta = fdEl('div', 'fd-item-meta');
    meta.appendChild(fdBadge(fdKindLabel(reel.kind), reel.kind === 'spool' ? 'fd-badge-blue' : 'fd-badge-variant'));
    meta.appendChild(fdEl('span', '', reel.stock?.location || reel.location || 'No location'));
    meta.appendChild(fdEl('span', 'fd-dim', `opened ${fdDate(reel.registered_at)}`));
    meta.appendChild(fdEl('span', 'fd-rfid', reel.rfid_uuid ? `RFID ${reel.rfid_uuid}` : 'RFID not linked'));
    info.appendChild(meta);
    if (reel.exceptions.length) {
      info.appendChild(fdEl('div', 'fd-item-warning', reel.exceptions.map(problem => problem.label).join(' \u00b7 ')));
    }
    row.appendChild(info);

    const remaining = fdEl('div', 'fd-item-remaining');
    const percent = fdRemainingPercent(reel);
    const low = reel.alert === 'open';
    remaining.appendChild(fdMeter(percent, low ? 'fd-meter-low' : ''));
    const label = reel.latest_reading
      ? (reel.latest_reading.mode === 'kg' ? `${fdQty(reel.latest_reading.value, 'kg')} left` : `${fdNumber(percent, 0)}% left`)
      : `${fdQty(reel.stock?.quantity ?? reel.registered_quantity, reel.unit_bucket)} \u00b7 not estimated`;
    remaining.appendChild(fdEl('div', `fd-item-meta${low ? ' fd-text-yellow' : ''}`, label));
    row.appendChild(remaining);

    const actions = fdEl('div', 'fd-item-actions');
    if (reel.status === 'active' && !reel.exceptions.length) {
      actions.appendChild(fdButton('Remaining', () => this.updateRemaining(reel), { variant: 'fd-btn-sm', title: 'Record how much is left' }));
      actions.appendChild(fdButton('Retire', () => this.retireReel(reel), { variant: 'fd-btn-sm fd-btn-danger-subtle', disabled: !reel.stock, title: 'The reel is finished or no longer usable' }));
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
      const button = fdButton(label, () => { menu.hidden = true; action(); }, { variant: `fd-menu-item${danger ? ' fd-text-red' : ''}` });
      menu.appendChild(button);
    };
    item('Details & history', () => this.showReel(reel.code));
    item('Copy reel ID', () => fdCopy(reel.code));
    if (reel.alert === 'open') item('Dismiss almost-empty alert', () => this.dismissAlert(reel));
    if (this.isStaff && reel.status === 'active') {
      item('Relink to other stock\u2026', () => this.relinkReel(reel));
      item('Void reel ID\u2026', () => this.voidReel(reel), true);
    }
    const wrap = fdEl('div', 'fd-menu-wrap');
    const button = fdButton('', () => {
      const open = menu.hidden;
      document.querySelectorAll('.fd-menu').forEach(other => { other.hidden = true; });
      menu.hidden = !open;
      button.setAttribute('aria-expanded', String(open));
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
      codeCell.appendChild(fdButton(record.code, () => this.showReel(record.code), { variant: 'fd-code fd-code-btn', aria: `Show reel ${record.code}` }));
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

  async openReel(head, stockPk, partPk) {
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
    modal.dialog.querySelector('.fd-modal-header .fd-thumb')?.replaceWith(fdThumb(detail.thumbnail, detail.name, 'fd-thumb-sm'));
    const variant = partPk ? detail.parts.find(part => part.pk === partPk) : null;
    const sealed = detail.stock.filter(stock => stock.state === 'sealed' && !stock.serialized && (!variant || stock.part === variant.pk));
    const noun = variant ? fdKindLabel(variant.kind).toLowerCase() : 'reel';
    modal.setTitle(`Open a ${noun}`, variant ? variant.name : detail.name);
    if (variant) modal.dialog.querySelector('.fd-modal-header .fd-thumb')?.replaceWith(fdThumb(variant.thumbnail, variant.name, 'fd-thumb-sm'));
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

    form.appendChild(fdEl('div', 'fd-step', sealed.length > 1 ? '1 \u00b7 Which package are you opening?' : '1 \u00b7 Package'));
    form.appendChild(fdChoices('fd-open-stock', sealed.map(stock => ({
      value: stock.pk,
      label: stock.part_name,
      badges: [fdBadge(fdKindLabel(stock.kind), stock.kind === 'spool' ? 'fd-badge-blue' : 'fd-badge-variant')],
      help: `${stock.location || 'No location'} \u00b7 Stock #${stock.pk}`,
      aside: fdQty(stock.quantity, stock.unit_bucket),
      visual: fdThumb(thumbFor(stock), stock.part_name, 'fd-thumb-xs'),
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
      const count = selected.unit_bucket === 'count';
      amountField.hidden = count;
      amount.required = !count;
      amount.max = selected.unallocated;
      amount.value = Math.min(Number(selected.unallocated), 1) || '';
      amountField.querySelector('label').textContent = `Amount in this package (${fdUnitLabel(selected.unit_bucket) || 'qty'})`;
    };
    grid.appendChild(amountField);
    const remembered = localStorage.getItem(FD_LAST_LOCATION_KEY);
    const location = fdSelect(locations.map(loc => [String(loc.pk), loc.name]),
      locations.some(loc => String(loc.pk) === remembered) ? remembered : String(locations[0].pk));
    grid.appendChild(fdField('Move to', location, 'Where you keep opened filament.'));
    form.appendChild(grid);

    form.appendChild(fdEl('div', 'fd-step', '3 \u00b7 Reel ID'));
    const picker = fdCodePicker();
    form.appendChild(picker.element);

    const summary = fdEl('div', 'fd-summary');
    form.appendChild(summary);
    const updateSummary = () => {
      const qty = selected.unit_bucket === 'count' ? `1 ${fdKindLabel(selected.kind).toLowerCase()}` : fdQty(amount.value || 0, selected.unit_bucket);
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
      if (selected.unit_bucket !== 'count') payload.quantity = amount.value;
      const reel = await fdSend(`${FD_API}reels/open/`, 'POST', payload);
      localStorage.setItem(FD_LAST_LOCATION_KEY, location.value);
      modal.setTitle('Reel opened', `${reel.part.name} \u00b7 ${fdKindLabel(reel.kind)} \u00b7 ${reel.stock?.location || ''}`);
      const more = sealed.length > 1 || Number(selected.quantity) - Number(payload.quantity || 1) > 0;
      fdShowCode(modal, reel.code, `Write ${reel.code} on the spool or its label. Use it later to record what\u2019s left and to retire the reel.`,
        more ? [fdButton('Open another', () => { modal.close(); this.openReel(head, null, partPk); }, { variant: 'fd-btn-subtle' })] : []);
      this.afterChange();
    });
    form.addEventListener('submit', event => { event.preventDefault(); submit.click(); });
    modal.setFooter(fdButton('Cancel', () => modal.close(), { variant: 'fd-btn-subtle' }), submit);
  }

  registerReel(stock, detail) {
    const part = detail.parts.find(p => p.pk === stock.part);
    const modal = fdModal({ title: 'Assign a reel ID', subtitle: stock.part_name, thumbnail: part?.thumbnail ?? detail.thumbnail });
    const form = fdEl('form', 'fd-form');
    form.appendChild(fdEl('p', 'fd-intro', 'For a package that was opened before reel tracking. Stock is not moved or changed.'));
    const card = fdEl('div', 'fd-recap');
    card.appendChild(fdBadge(fdKindLabel(stock.kind), stock.kind === 'spool' ? 'fd-badge-blue' : 'fd-badge-variant'));
    card.appendChild(fdEl('strong', '', fdQty(stock.quantity, stock.unit_bucket)));
    card.appendChild(fdEl('span', 'fd-dim', `${stock.location || 'No location'} \u00b7 Stock #${stock.pk}`));
    form.appendChild(card);
    if (stock.unit_bucket === 'kg' && Number(stock.quantity) > 1) {
      form.appendChild(fdEl('div', 'fd-alert fd-alert-yellow',
        `This stock entry holds ${fdQty(stock.quantity, 'kg')}. A reel ID stands for one physical spool or refill. If it holds several, split the stock in InvenTree first so each package gets its own ID.`));
    }
    form.appendChild(fdEl('div', 'fd-step', 'Reel ID'));
    const picker = fdCodePicker();
    form.appendChild(picker.element);
    const error = fdErrorBox();
    form.appendChild(error);
    modal.body.appendChild(form);
    const submit = fdSubmit('Assign ID', modal, error, async () => {
      if (!picker.validate()) return;
      const reel = await fdSend(`${FD_API}reels/register/`, 'POST', {
        stock_item: stock.pk,
        expected_quantity: stock.quantity,
        confirm_single: true,
        code: picker.value(),
      });
      modal.setTitle('Reel ID assigned', `${reel.part.name} \u00b7 ${fdKindLabel(reel.kind)}`);
      fdShowCode(modal, reel.code, `Write ${reel.code} on the spool or its label.`);
      this.afterChange();
    });
    form.addEventListener('submit', event => { event.preventDefault(); submit.click(); });
    modal.setFooter(fdButton('Cancel', () => modal.close(), { variant: 'fd-btn-subtle' }), submit);
  }

  // ── Reel actions ───────────────────────────────────────────────────────────

  reelModal(reel, title, width) {
    const modal = fdModal({ title, subtitle: `${reel.part.name} \u00b7 ${fdKindLabel(reel.kind)}`, width });
    const ident = fdEl('div', 'fd-recap');
    ident.appendChild(fdCode(reel.code));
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
    const slider = fdInput('range', { min: 0, max, step: kg ? 0.01 : 1, value: current });
    slider.classList.add('fd-slider');
    slider.setAttribute('aria-label', 'Remaining');
    const number = fdInput('number', { min: 0, max, step: kg ? 'any' : 1, value: current, required: true });
    number.classList.add('fd-number');
    const row = fdEl('div', 'fd-slider-row');
    row.appendChild(slider);
    const numberWrap = fdEl('div', 'fd-number-wrap');
    numberWrap.appendChild(number);
    numberWrap.appendChild(fdEl('span', 'fd-dim', kg ? 'kg' : '%'));
    row.appendChild(numberWrap);
    const field = fdField(kg ? `Remaining (of ${fdQty(max, 'kg')})` : 'Remaining', row);
    number.id = `${row.id}-value`;
    field.querySelector('label').htmlFor = number.id;
    form.appendChild(field);
    const chips = fdEl('div', 'fd-chips');
    for (const pct of [75, 50, 25, 10]) {
      chips.appendChild(fdButton(`${pct}%`, () => {
        const value = kg ? Math.round(max * pct) / 100 : pct;
        slider.value = value;
        number.value = value;
      }, { variant: 'fd-chip' }));
    }
    form.appendChild(chips);
    slider.addEventListener('input', () => { number.value = slider.value; });
    number.addEventListener('input', () => { slider.value = number.value; });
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
    if (reel.exceptions.length) {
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
    form.appendChild(fdEl('div', 'fd-summary fd-summary-red',
      `Removes the remaining ${qty} from InvenTree stock #${reel.stock?.pk} and closes reel ID ${reel.code}. IDs are never reused.`));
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

  voidReel(reel, onDone) {
    this.reasonModal(reel, {
      title: 'Void reel ID',
      intro: 'Closes an ID that was assigned by mistake. Stock is not changed and the ID is never reused.',
      submitLabel: 'Void ID',
      danger: true,
      url: `${FD_API}reels/${reel.code}/void/`,
      payload: () => ({}),
      message: `Voided ${reel.code}`,
      onDone,
    });
  }

  async reverseRetirement(record, onDone) {
    const modal = fdModal({ title: 'Reverse retirement', subtitle: `${record.part.name} \u00b7 ${record.code}` });
    const form = fdEl('form', 'fd-form');
    form.appendChild(fdEl('p', 'fd-intro', record.stock_exists
      ? `Adds ${fdQty(record.quantity, record.unit)} back to stock #${record.stock_item} and reactivates reel ${record.code}.`
      : `The original stock entry was deleted, so a new entry with ${fdQty(record.quantity, record.unit)} is created for reel ${record.code}.`));
    let location = null;
    if (!record.stock_exists) {
      try {
        const locations = await this.loadLocations();
        location = fdSelect([['', `Original location${record.location ? ` (${record.location})` : ''}`], ...locations.map(loc => [String(loc.pk), loc.name])], '');
        form.appendChild(fdField('Restore to', location));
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
      reel = await fdFetch(`${FD_API}reels/${encodeURIComponent(code)}/`);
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
    modal.dialog.querySelector('.fd-modal-header .fd-thumb')?.replaceWith(fdThumb(reel.thumbnail, reel.part.name, 'fd-thumb-sm'));
    modal.setTitle(`Reel ${reel.code}`, reel.part.name);
    this.renderReelDetails(reel, modal);
  }

  renderReelDetails(reel, modal) {
    const body = fdEl('div', 'fd-reel-details');
    const hero = fdEl('div', 'fd-hero');
    hero.appendChild(fdCode(reel.code, { size: 'fd-code-lg' }));
    const heroInfo = fdEl('div', 'fd-hero-info');
    const status = fdEl('div', 'fd-pills fd-pills-left');
    const statusTone = { active: 'fd-badge-green', retired: 'fd-badge-variant', voided: 'fd-badge-red' }[reel.status] || 'fd-badge-variant';
    status.appendChild(fdBadge(reel.status_label, statusTone));
    status.appendChild(fdBadge(fdKindLabel(reel.kind), reel.kind === 'spool' ? 'fd-badge-blue' : 'fd-badge-variant'));
    if (reel.alert === 'open') status.appendChild(fdBadge('Almost empty', 'fd-badge-yellow'));
    if (reel.exceptions.length) status.appendChild(fdBadge('Needs review', 'fd-badge-orange'));
    heroInfo.appendChild(status);
    if (reel.status === 'active') {
      const percent = fdRemainingPercent(reel);
      heroInfo.appendChild(fdMeter(percent, reel.alert === 'open' ? 'fd-meter-low' : ''));
      heroInfo.appendChild(fdEl('div', 'fd-dim', reel.latest_reading
        ? `${reel.latest_reading.mode === 'kg' ? fdQty(reel.latest_reading.value, 'kg') : `${fdNumber(percent, 0)}%`} left \u00b7 estimated ${fdDate(reel.latest_reading.recorded_at)}`
        : 'No remaining estimate yet'));
    }
    hero.appendChild(heroInfo);
    hero.appendChild(fdButton('Copy ID', event => fdCopy(reel.code, event.currentTarget), { variant: 'fd-btn-subtle fd-btn-sm' }));
    body.appendChild(hero);

    if (reel.exceptions.length) {
      const alert = fdEl('div', 'fd-alert fd-alert-orange');
      alert.appendChild(fdEl('strong', '', 'Needs review'));
      const list = fdEl('ul', 'fd-plain-list');
      for (const problem of reel.exceptions) {
        const extra = problem.recorded != null || problem.live != null ? ` (recorded ${problem.recorded ?? '\u2014'}, now ${problem.live ?? '\u2014'})` : '';
        list.appendChild(fdEl('li', '', `${problem.label}${extra}`));
      }
      alert.appendChild(list);
      alert.appendChild(fdEl('div', '', this.isStaff
        ? 'Fix the stock in InvenTree, or relink the reel to the correct stock entry.'
        : 'Fix the stock in InvenTree, or ask staff to relink the reel.'));
      body.appendChild(alert);
    }

    const facts = fdEl('dl', 'fd-facts');
    const fact = (label, value) => {
      facts.appendChild(fdEl('dt', '', label));
      const dd = fdEl('dd');
      if (value instanceof Node) dd.appendChild(value); else dd.textContent = value;
      facts.appendChild(dd);
    };
    fact('Filament', reel.part.exists ? fdLink(reel.part.name, fdPartUrl(reel.part.pk)) : `${reel.part.name} (deleted)`);
    fact('Location', reel.stock?.location || reel.location || '\u2014');
    fact('In stock', reel.stock ? (() => {
      const span = fdEl('span');
      span.appendChild(document.createTextNode(`${fdQty(reel.stock.quantity, reel.unit_bucket)} \u00b7 `));
      span.appendChild(fdLink(`Stock #${reel.stock.pk}`, fdStockUrl(reel.stock.pk)));
      return span;
    })() : 'Not linked to stock');
    fact('Opened', `${fdDate(reel.registered_at)}${reel.registered_by ? ` by ${reel.registered_by}` : ''} \u00b7 ${reel.origin}`);
    fact('Started with', fdQty(reel.registered_quantity, reel.unit_bucket));
    fact('Bambu RFID', reel.rfid_uuid || 'Not linked yet (RFID reader coming later)');
    body.appendChild(facts);

    const refresh = async () => { modal.close(); await this.showReel(reel.code); };
    if (reel.status === 'active') {
      const actions = fdEl('div', 'fd-modal-actions');
      if (!reel.exceptions.length) {
        actions.appendChild(fdButton('Update remaining', () => { modal.close(); this.updateRemaining(reel, () => this.showReel(reel.code)); }));
        actions.appendChild(fdButton('Retire', () => { modal.close(); this.retireReel(reel, () => this.showReel(reel.code)); }, { variant: 'fd-btn-danger-subtle', disabled: !reel.stock }));
      }
      if (reel.alert === 'open') actions.appendChild(fdButton('Dismiss alert', () => this.dismissAlert(reel, refresh), { variant: 'fd-btn-subtle' }));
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
        row.appendChild(fdButton(reel.code, () => { modal.close(); this.showReel(reel.code); }, { variant: 'fd-code fd-code-btn', aria: `Show reel ${reel.code}` }));
        const info = fdEl('div', 'fd-item-info');
        info.appendChild(fdEl('div', 'fd-item-title', reel.part.name));
        info.appendChild(fdEl('div', 'fd-item-meta', describe(reel)));
        row.appendChild(info);
        const actions = fdEl('div', 'fd-item-actions');
        actions.appendChild(fdButton(actionLabel, () => { modal.close(); action(reel); }, { variant: 'fd-btn-sm' }));
        row.appendChild(actions);
        box.appendChild(row);
      }
      modal.body.appendChild(box);
    };
    list('Needs review', 'Their stock was changed, moved or removed outside the dashboard.', data.exceptions,
      reel => reel.exceptions.map(problem => problem.label).join(' \u00b7 '), 'Review', reel => this.showReel(reel.code));
    list('Almost empty', `Remaining estimate at or below ${data.low_percent}%. Retire them when finished.`, data.low_alerts,
      reel => `${fdNumber(reel.latest_reading?.percent, 0)}% left${reel.stock?.location ? ` \u00b7 ${reel.stock.location}` : ''}`,
      'Retire', reel => this.retireReel(reel));
    if (!data.exceptions.length && !data.low_alerts.length) modal.body.appendChild(fdEl('div', 'fd-alert', 'Nothing needs attention.'));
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
    step('Open a spool or refill', 'Select its variant, then choose Open spool or Open refill. One package moves to the opened location and gets a new 4-character reel ID such as M2SX. Write it on the spool.');
    step('Update remaining (optional)', 'Record roughly how much is left. Reels at or below the low threshold are flagged as almost empty.');
    step('Retire', 'When a reel is empty, retire it. Its stock is removed and it counts as used, which drives the burn rate.');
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
  const id = 'fd-styles-v2';
  if (document.getElementById(id)) return;
  document.getElementById('fd-styles')?.remove();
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
    .fd-check { width: 15px; height: 15px; accent-color: var(--mantine-color-blue-filled); margin: 0; }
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
    .fd-thumb-sm { width: 44px; height: 44px; }
    .fd-thumb-xs { width: 36px; height: 36px; }
    .fd-thumb-xs .fd-icon svg { width: 20px; height: 20px; }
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
    .fd-item-title { font-size: 0.85rem; font-weight: 600; color: var(--mantine-color-text); text-decoration: none; }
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

    .fd-code { display: inline-flex; align-items: center; justify-content: center; font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
      font-weight: 800; letter-spacing: 0.14em; padding: 4px 8px 4px 10px; border-radius: 6px; font-size: 0.86rem;
      background: var(--mantine-color-dark-7, #1a1b1e); color: #fff; border: none; min-width: 64px; box-sizing: border-box; }
    .fd-code-btn { cursor: pointer; }
    .fd-code-btn:hover { box-shadow: 0 0 0 3px var(--mantine-color-blue-light); }
    .fd-code-lg { font-size: 1.5rem; padding: 8px 14px 8px 18px; border-radius: 8px; }
    .fd-code-xl { font-size: 2.6rem; padding: 12px 22px 12px 30px; border-radius: 10px; letter-spacing: 0.22em; }

    .fd-meter { height: 8px; border-radius: 100px; background: var(--mantine-color-default-border); overflow: hidden; }
    .fd-meter-fill { height: 100%; border-radius: 100px; background: var(--mantine-color-blue-filled); }
    .fd-meter-low .fd-meter-fill { background: var(--mantine-color-yellow-filled, #fab005); }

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
