const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];
const WEEKDAYS = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday'];
const EXAMPLES = {
  'Days with the highest consumption': `SELECT name, date(time) AS day, round(sum(consumed_kwh), 2) AS kwh, round(sum(cost_eur), 2) AS eur
FROM data
GROUP BY name, day
ORDER BY kwh DESC
LIMIT 10`,
  'Consumption when the price was above 200 EUR/MWh': `SELECT name, date(time) AS day, round(sum(consumed_kwh), 2) AS kwh, round(sum(cost_eur), 2) AS eur
FROM data
WHERE price_eur_mwh > 200
GROUP BY name, day
ORDER BY eur DESC`,
  'Electricity sent to the grid at a negative price': `SELECT name, time, sent_kwh, price_eur_mwh, round(sent_value_eur, 4) AS eur
FROM data
WHERE sent_kwh > 0 AND price_eur_mwh < 0
ORDER BY time`,
  'Months of all meters': `SELECT name, strftime('%Y-%m', time) AS month,
       round(sum(consumed_kwh), 1) AS consumed, round(sum(sent_kwh), 1) AS sent,
       round(sum(cost_eur), 2) AS cost_eur,
       round(1000 * sum(cost_eur) / sum(CASE WHEN price_eur_mwh IS NOT NULL THEN consumed_kwh END), 2) AS paid_eur_mwh
FROM data
GROUP BY name, month
ORDER BY name, month`,
};

const saved = JSON.parse(localStorage.getItem('edisplay') || '{}');
const state = { meter: saved.meter, type: saved.type || 'bar', price: saved.price ?? true, period: 'day', date: null };
let meters = [];
let sqlResult = null;

// Helpers

function element(tag, properties = {}, ...children) {
  const node = Object.assign(document.createElement(tag), properties);
  node.append(...children);
  return node;
}

function number(value, digits = 2) {
  if (value === null || value === undefined) return '–';
  const text = value.toLocaleString('en-GB', { minimumFractionDigits: digits, maximumFractionDigits: digits });
  return /^-[0.,]+$/.test(text) ? text.slice(1) : text;
}

// EUR/MWh to ct/kWh
const cents = (price) => (price === null ? null : price / 10);

// Dates are handled as UTC, so the time zone of the browser does not matter
const toDate = (text) => new Date(`${text.slice(0, 10)}T00:00Z`);
const toText = (value) => value.toISOString().slice(0, 10);
const formatDate = (text, options) => toDate(text).toLocaleDateString('en-GB', { timeZone: 'UTC', ...options });
const longDate = (text) => formatDate(text, { day: 'numeric', month: 'short', year: 'numeric' });

async function api(path, options = {}) {
  if (options.json) {
    options = { ...options, body: JSON.stringify(options.json), headers: { 'Content-Type': 'application/json' } };
  }
  const response = await fetch(`/api/${path}`, options);
  const body = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new Error(typeof body.detail === 'string' ? body.detail : `The request failed (${response.status})`);
  }
  return body;
}

function showError(error) {
  $('#error').textContent = error ? error.message : '';
  $('#error').hidden = !error;
}

async function attempt(action) {
  showError();
  try {
    await action();
  } catch (error) {
    showError(error);
  }
}

function download(name, columns, rows) {
  const quote = (value) => (/[",\n\r]/.test(value ?? '') ? `"${String(value).replaceAll('"', '""')}"` : value ?? '');
  const text = [columns, ...rows].map((row) => row.map(quote).join(',')).join('\r\n');
  const link = element('a', { href: URL.createObjectURL(new Blob([text], { type: 'text/csv' })), download: name });
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 1000);
}

function table(columns, rows) {
  const isNumber = columns.map((_, i) => rows.some((row) => typeof row[i] === 'number' || row[i]?.number));
  const cell = (tag, value, i) => element(tag, { className: isNumber[i] ? 'number' : '' }, value?.number ?? String(value ?? '–'));
  return element('table', {},
    element('thead', {}, element('tr', {}, ...columns.map((value, i) => cell('th', value, i)))),
    element('tbody', {}, ...rows.map((row) => element('tr', {}, ...row.map((value, i) => cell('td', value, i))))));
}

// Charts

function bucketLabel(data, bucket, severalDays) {
  if (data.by === 'hour') return `${String(bucket.key).padStart(2, '0')}:00`;
  if (data.by === 'weekday') return WEEKDAYS[bucket.key];
  if (data.group === 'year') return bucket.time.slice(0, 4);
  if (data.group === 'month') return formatDate(bucket.time, { month: 'short', year: 'numeric' });
  const day = formatDate(bucket.time, { day: 'numeric', month: 'short' });
  if (data.group === 'day') return day;
  return severalDays ? `${day} ${bucket.time.slice(11)}` : bucket.time.slice(11);
}

function drawChart(node, data, labels) {
  const css = getComputedStyle(document.documentElement);
  const color = (name) => css.getPropertyValue(`--${name}`).trim();
  const { buckets } = data;
  const hasSent = buckets.some((bucket) => bucket.sent !== null);
  const bar = state.type === 'bar';
  const withPrice = state.price && buckets.some((bucket) => bucket.price !== null);
  const steps = ['15min', 'hour'].includes(data.group ?? data.by);
  node.classList.toggle('with-price', withPrice);

  const energy = (name, variable, values, radius) => ({
    name, type: state.type, data: values, stack: bar ? 'energy' : undefined, color: color(variable),
    barMaxWidth: 24, barCategoryGap: buckets.length > 60 ? '15%' : '25%', itemStyle: { borderRadius: bar ? radius : 0 },
    lineStyle: { width: 2, cap: 'round', join: 'round' }, showSymbol: buckets.length === 1, symbol: 'circle', symbolSize: 8,
  });
  const series = [energy('Consumed', 'consumed', buckets.map((b) => b.consumed), [4, 4, 0, 0])];
  if (hasSent) series.push(energy('Sent to grid', 'sent', buckets.map((b) => (b.sent === null ? null : -b.sent)), [0, 0, 4, 4]));

  const missing = buckets.flatMap((bucket, i) => (bucket.complete === false ? [[i]] : []));
  if (missing.length) {
    series.push({
      name: 'Missing data', type: 'custom', data: missing, encode: { x: 0 }, silent: true, z: 0, color: color('missing'),
      renderItem: ({ coordSys }, chart) => {
        const width = chart.size([1, 0])[0];
        return {
          type: 'rect', style: { fill: color('missing') },
          shape: { x: chart.coord([chart.value(0), 0])[0] - width / 2, y: coordSys.y, width, height: coordSys.height },
        };
      },
    });
  }
  if (withPrice) {
    series.push({
      name: 'Nord Pool price', type: 'line', step: steps ? 'middle' : false, xAxisIndex: 1, yAxisIndex: 1, color: color('price'),
      data: buckets.map((b) => cents(b.price)), lineStyle: { width: 2 }, showSymbol: !steps && buckets.length <= 31, symbol: 'circle', symbolSize: 8,
    });
  }

  const xAxis = (gridIndex, visible) => ({
    type: 'category', gridIndex, data: labels, axisTick: { show: false }, axisLine: { onZero: visible === 'line', lineStyle: { color: color('grid') } },
    axisLabel: { show: visible !== 'line', color: color('muted'), hideOverlap: true },
  });
  const yAxis = (gridIndex, name) => ({
    type: 'value', gridIndex, name, nameTextStyle: { color: color('muted'), align: 'left' }, nameGap: 12,
    axisLabel: { color: color('muted'), formatter: (value) => (gridIndex ? value : Math.abs(value)).toLocaleString('en-GB') },
    splitLine: { lineStyle: { color: color('grid') } },
  });

  const tooltip = (items) => {
    const i = items[0].dataIndex;
    const bucket = buckets[i];
    const row = (name, value, variable) => element('div', { className: 'tip-row' },
      element('span', { className: 'tip-key', style: variable ? `background: var(--${variable})` : '' }),
      element('span', { className: 'tip-value' }, value), element('span', { className: 'tip-label' }, name));
    const rows = [row('consumed', `${number(bucket.consumed, 3)} kWh`, 'consumed')];
    if (hasSent) rows.push(row('sent to grid', `${number(bucket.sent, 3)} kWh`, 'sent'));
    if (bucket.price !== null) {
      rows.push(row('Nord Pool price', `${number(cents(bucket.price))} ct/kWh`, 'price'), row('cost', `${number(bucket.cost, 3)} €`));
      if (hasSent) rows.push(row('value of sent', `${number(bucket.sent_value, 3)} €`));
    }
    if (bucket.complete === false) rows.push(element('div', { className: 'tip-label' }, '⚠ Readings are missing'));
    return element('div', { className: 'tip' }, element('div', { className: 'tip-title' }, labels[i]), ...rows);
  };

  const chart = echarts.getInstanceByDom(node) || echarts.init(node, null, { renderer: 'canvas' });
  chart.resize();
  chart.setOption({
    animation: false, aria: { enabled: true }, textStyle: { fontFamily: 'system-ui, sans-serif' },
    legend: { top: 0, left: 0, textStyle: { color: color('muted') }, itemHeight: 10, selectedMode: false },
    grid: withPrice
      ? [{ left: 56, right: 16, top: 64, height: 270 }, { left: 56, right: 16, top: 400, height: 140 }]
      : [{ left: 56, right: 16, top: 64, bottom: 32 }],
    xAxis: withPrice ? [{ ...xAxis(0, 'line') }, xAxis(1)] : [{ ...xAxis(0), axisLine: { onZero: true, lineStyle: { color: color('grid') } }, offset: 0, axisLabel: { ...xAxis(0).axisLabel }, position: 'bottom' }],
    yAxis: withPrice ? [yAxis(0, 'kWh'), yAxis(1, 'ct/kWh')] : [yAxis(0, 'kWh')],
    axisPointer: { link: [{ xAxisIndex: 'all' }], label: { show: false } },
    tooltip: {
      trigger: 'axis', formatter: tooltip, confine: true, backgroundColor: color('surface'), borderColor: color('grid'), textStyle: { color: color('text') },
      axisPointer: { type: bar ? 'shadow' : 'line', shadowStyle: { color: color('missing') }, lineStyle: { color: color('muted'), type: 'solid', width: 1 } },
    },
    series,
  }, true);
}

function describeMissing(missing) {
  const texts = missing.map(({ from, to, hours, expected }) => {
    if (hours) return `${longDate(from)} has ${number(hours, hours % 1 ? 2 : 0)} of ${expected} hours`;
    return from === to ? longDate(from) : `${longDate(from)} – ${longDate(to)}`;
  });
  const rest = texts.length - 6;
  return `Readings are missing, so the totals are too low: ${texts.slice(0, 6).join(', ')}${rest > 0 ? ` and ${rest} more` : ''}.`;
}

function tiles(totals) {
  const tile = (label, value, unit, digits = 2) => element('div', { className: 'tile' },
    element('div', { className: 'label' }, label),
    element('div', { className: 'value' }, `${number(value, digits)} `, element('span', { className: 'unit' }, unit)));
  const net = totals.consumed === null ? null : totals.consumed - (totals.sent ?? 0);
  return element('div', { className: 'tiles' },
    tile('Consumed', totals.consumed, 'kWh'), tile('Sent to grid', totals.sent, 'kWh'), tile('Net from grid', net, 'kWh'),
    tile('Cost at market price', totals.cost, '€'), tile('Value of sent', totals.sent_value, '€'),
    tile('Weighted average price', cents(totals.paid_price), 'ct/kWh'));
}

function render(result, data, name) {
  const { buckets } = data;
  const severalDays = data.group && buckets[0]?.time.slice(0, 10) !== buckets.at(-1)?.time.slice(0, 10);
  const labels = buckets.map((bucket) => bucketLabel(data, bucket, severalDays));
  result.replaceChildren();

  if (buckets.every((bucket) => bucket.consumed === null && bucket.sent === null)) {
    result.append(element('p', { className: 'card' }, 'There are no readings for this period.'));
    return;
  }
  if (data.totals) result.append(tiles(data.totals));
  if (data.missing?.length) result.append(element('p', { className: 'note' }, describeMissing(data.missing)));
  if (data.hourly_only) result.append(element('p', { className: 'note' }, 'Some of the readings are hourly, so the data is shown by hour.'));
  if (data.totals?.unpriced_hours) {
    result.append(element('p', { className: 'note' }, `Prices are missing for ${number(data.totals.unpriced_hours, 0)} hours, which are not included in the costs. Run the import again to retrieve them.`));
  }
  if (data.by) result.append(element('p', { className: 'muted' }, 'Average values. Periods with missing readings are not included.'));

  const chart = element('div', { className: 'chart' });
  const columns = ['Time', 'Consumed, kWh', 'Sent to grid, kWh', 'Price, ct/kWh', 'Cost, €', 'Value of sent, €'];
  const values = (bucket) => [bucket.consumed, bucket.sent, cents(bucket.price), bucket.cost, bucket.sent_value];
  const details = element('details', {}, element('summary', {}, 'Table'));
  details.addEventListener('toggle', () => {
    if (!details.open || $('table', details)) return;
    details.append(element('div', { className: 'table-wrap' }, table(columns, buckets.map((bucket, i) => [
      labels[i], ...values(bucket).map((value, column) => ({ number: number(value, column === 2 ? 2 : 3) })),
    ]))));
  });
  const csv = element('button', { type: 'button' }, 'Download CSV');
  csv.addEventListener('click', () => download(`${name}.csv`, columns,
    buckets.map((bucket, i) => [bucket.time?.replace('T', ' ') ?? labels[i], ...values(bucket)])));

  result.append(element('div', { className: 'chart-card' }, chart), element('div', { className: 'card' }, element('div', { className: 'filters' }, csv), details));
  result.redraw = () => drawChart(chart, data, labels);
  result.redraw();
}

async function load(result, path, parameters, name) {
  const request = Symbol('request');
  result.request = request;
  result.classList.add('loading');
  try {
    const data = await api(`${path}?${new URLSearchParams(parameters)}`);
    if (result.request === request) render(result, data, name);
  } finally {
    if (result.request === request) result.classList.remove('loading');
  }
}

function redraw() {
  $$('section:not([hidden]) .result').forEach((result) => result.firstChild && result.redraw?.());
}

// Dashboard

function getRange() {
  const day = toDate(state.date);
  const year = day.getUTCFullYear();
  const month = day.getUTCMonth();
  if (state.period === 'day') return [state.date, state.date];
  if (state.period === 'month') return [toText(new Date(Date.UTC(year, month, 1))), toText(new Date(Date.UTC(year, month + 1, 0)))];
  return [`${year}-01-01`, `${year}-12-31`];
}

function step(direction) {
  const day = toDate(state.date);
  if (state.period === 'day') day.setUTCDate(day.getUTCDate() + direction);
  if (state.period === 'month') day.setUTCMonth(day.getUTCMonth() + direction, 1);
  if (state.period === 'year') day.setUTCFullYear(day.getUTCFullYear() + direction, 0, 1);
  state.date = toText(day);
  showDashboard();
}

function showDashboard() {
  const result = $('#dashboard-result');
  $('#dashboard-title').hidden = !state.meter;
  if (!state.meter || !state.date) {
    result.replaceChildren(element('p', { className: 'card' }, 'There are no readings yet. ', element('a', { href: '#settings' }, 'Import them in Settings.')));
    return;
  }
  $('#date').value = state.date;
  $$('#period button').forEach((button) => button.setAttribute('aria-pressed', button.value === state.period));
  $('#resolution-label').hidden = state.period !== 'day';

  const [first, last] = getRange();
  const title = { day: { weekday: 'long', day: 'numeric', month: 'long', year: 'numeric' }, month: { month: 'long', year: 'numeric' }, year: { year: 'numeric' } };
  $('#dashboard-title').textContent = formatDate(first, title[state.period]);
  const group = { day: $('#resolution').value, month: 'day', year: 'month' }[state.period];
  attempt(() => load(result, 'series', { meter: state.meter, first, last, group }, `electricity-${first}-${last}`));
}

// Custom view

function showCustom() {
  const form = $('#custom-form');
  if (!state.meter || !form.reportValidity()) return;
  const [first, last, group] = [$('#from').value, $('#to').value, $('#group').value];
  const name = `electricity-${first}-${last}`;
  attempt(() => {
    if (!group.startsWith('profile-')) return load($('#custom-result'), 'series', { meter: state.meter, first, last, group }, name);
    const by = group.replace('profile-', '');
    const weekdays = by === 'hour' && $('#weekdays').value ? $('#weekdays').value.split(',') : [];
    return load($('#custom-result'), 'profile', [['meter', state.meter], ['first', first], ['last', last], ['by', by], ...weekdays.map((day) => ['weekday', day])], `${name}-average`);
  });
}

// SQL

async function runSql() {
  const button = $('#sql-form .primary');
  button.disabled = true;
  $('#sql-status').textContent = 'Running…';
  try {
    sqlResult = await api('sql', { method: 'POST', json: { query: $('#sql-query').value } });
    const { columns, rows, truncated } = sqlResult;
    const shown = rows.slice(0, 1000);
    $('#sql-result').replaceChildren(table(columns, shown));
    $('#sql-status').textContent = `${number(rows.length, 0)} rows${truncated ? ', the rest were left out' : ''}${shown.length < rows.length ? `, the first ${number(shown.length, 0)} are shown` : ''}`;
  } catch (error) {
    sqlResult = null;
    $('#sql-result').replaceChildren();
    $('#sql-status').textContent = '';
    throw error;
  } finally {
    button.disabled = false;
    $('#sql-csv').disabled = !sqlResult;
  }
}

// Settings

function showImportResult(result) {
  const card = $('#import-result');
  card.replaceChildren(element('p', {}, `Imported ${number(result.files, 0)} files with ${number(result.readings, 0)} readings and ${number(result.prices, 0)} new prices.`),
    ...result.errors.slice(0, 20).map((text) => element('p', { className: 'note' }, text)));
  if (result.errors.length > 20) card.append(element('p', {}, `And ${result.errors.length - 20} more problems.`));
  card.hidden = false;
}

async function runImport(button, path, options) {
  const text = button.textContent;
  button.disabled = true;
  button.textContent = 'Importing…';
  try {
    showImportResult(await api(path, { method: 'POST', ...options }));
    await loadMeters();
  } finally {
    button.disabled = false;
    button.textContent = text;
  }
}

function showMeters() {
  const rows = meters.map((meter) => {
    const input = element('input', { value: meter.name ?? '', placeholder: meter.id, maxLength: 100, ariaLabel: `Name of ${meter.id}` });
    const button = element('button', {}, 'Save');
    const form = element('form', { className: 'filters' }, element('label', {}, meter.id, input), button,
      element('span', { className: 'muted' }, meter.first ? `${longDate(meter.first)} – ${longDate(meter.last)}` : 'No readings'));
    form.addEventListener('submit', (event) => {
      event.preventDefault();
      attempt(async () => {
        await api(`meters/${encodeURIComponent(meter.id)}`, { method: 'PUT', json: { name: input.value } });
        await loadMeters();
      });
    });
    return form;
  });
  $('#meters').replaceChildren(...(rows.length ? rows : [element('p', { className: 'muted' }, 'Meters are added when their readings are imported.')]));
}

async function loadMeters() {
  meters = await api('meters');
  if (!meters.some((meter) => meter.id === state.meter)) state.meter = meters[0]?.id;
  $$('select.meter').forEach((select) => {
    select.replaceChildren(...meters.map((meter) => element('option', { value: meter.id }, meter.name ?? meter.id)));
    select.value = state.meter ?? '';
  });
  $('#meter-ids').replaceChildren(...meters.map((meter) => element('option', { value: meter.id }, meter.name ?? '')));
  const current = meters.find((meter) => meter.id === state.meter);
  state.date ??= current?.last ?? null;
  if (current?.last && !$('#to').value) {
    $('#to').value = current.last;
    $('#from').value = [current.first, `${current.last.slice(0, 7)}-01`].sort().at(-1);
  }
  showMeters();
}

// Navigation and events

function showPage() {
  const page = ['dashboard', 'custom', 'sql', 'settings'].find((name) => location.hash === `#${name}`) ?? 'dashboard';
  $$('main > section').forEach((section) => { section.hidden = section.id !== page; });
  $$('nav a').forEach((link) => (link.hash === `#${page}` ? link.setAttribute('aria-current', 'page') : link.removeAttribute('aria-current')));
  showError();
  if (page === 'dashboard') showDashboard();
  if (page === 'custom') showCustom();
}

function showOptions() {
  localStorage.setItem('edisplay', JSON.stringify({ meter: state.meter, type: state.type, price: state.price }));
  $$('.chart-type button').forEach((button) => button.setAttribute('aria-pressed', button.value === state.type));
  $$('.show-price').forEach((input) => { input.checked = state.price; });
}

$$('select.meter').forEach((select) => select.addEventListener('change', () => {
  state.meter = select.value;
  $$('select.meter').forEach((other) => { other.value = state.meter; });
  showOptions();
  showPage();
}));
$$('.chart-type button').forEach((button) => button.addEventListener('click', () => { state.type = button.value; showOptions(); redraw(); }));
$$('.show-price').forEach((input) => input.addEventListener('change', () => { state.price = input.checked; showOptions(); redraw(); }));
$$('#period button').forEach((button) => button.addEventListener('click', () => { state.period = button.value; showDashboard(); }));
$('#previous').addEventListener('click', () => state.date && step(-1));
$('#next').addEventListener('click', () => state.date && step(1));
$('#date').addEventListener('change', (event) => { if (event.target.value) { state.date = event.target.value; showDashboard(); } });
$('#resolution').addEventListener('change', showDashboard);

$('#custom-form').addEventListener('submit', (event) => { event.preventDefault(); showCustom(); });
$('#group').addEventListener('change', (event) => { $('#weekday-label').hidden = event.target.value !== 'profile-hour'; });

$('#sql-examples').append(...Object.keys(EXAMPLES).map((name) => element('option', {}, name)));
$('#sql-examples').addEventListener('change', (event) => { if (EXAMPLES[event.target.value]) $('#sql-query').value = EXAMPLES[event.target.value]; });
$('#sql-query').value = Object.values(EXAMPLES)[0];
$('#sql-query').addEventListener('keydown', (event) => { if (event.key === 'Enter' && (event.metaKey || event.ctrlKey)) $('#sql-form').requestSubmit(); });
$('#sql-form').addEventListener('submit', (event) => { event.preventDefault(); attempt(runSql); });
$('#sql-csv').addEventListener('click', () => download('query.csv', sqlResult.columns, sqlResult.rows));

$('#import').addEventListener('click', (event) => attempt(() => runImport(event.target, 'import')));
$('#upload-form').addEventListener('submit', (event) => {
  event.preventDefault();
  attempt(() => runImport($('button', event.target), 'upload', { body: new FormData(event.target) }));
});

window.addEventListener('hashchange', showPage);
window.addEventListener('resize', () => $$('.chart').forEach((node) => echarts.getInstanceByDom(node)?.resize()));
matchMedia('(prefers-color-scheme: dark)').addEventListener('change', redraw);

attempt(async () => {
  await loadMeters();
  showOptions();
  showPage();
});
