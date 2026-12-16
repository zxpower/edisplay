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
const state = { meter: saved.meter, type: saved.type || 'bar', price: saved.price ?? true, connections: saved.connections ?? {}, period: 'day', date: null };
let meters = [];
let plans = {};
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
    const detail = Array.isArray(body.detail) ? body.detail.map((item) => item.msg).join(', ') : body.detail;
    throw new Error(detail || `The request failed (${response.status})`);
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

function table(columns, rows, footer) {
  const isNumber = columns.map((_, i) => rows.some((row) => typeof row[i] === 'number' || row[i]?.number));
  const cell = (tag, value, i) => element(tag, { className: isNumber[i] ? 'number' : '' }, value?.number ?? String(value ?? '–'));
  return element('table', {},
    element('thead', {}, element('tr', {}, ...columns.map((value, i) => cell('th', value, i)))),
    element('tbody', {}, ...rows.map((row) => element('tr', {}, ...row.map((value, i) => cell('td', value, i))))),
    ...(footer ? [element('tfoot', {}, element('tr', {}, ...footer.map((value, i) => cell('td', value, i))))] : []));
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

  const hasFixed = withPrice && buckets.some((bucket) => bucket.fixed_price != null);
  if (hasFixed) {
    series.push({
      name: 'Fixed price', type: 'line', step: 'middle', xAxisIndex: 1, yAxisIndex: 1, color: color('fixed'),
      data: buckets.map((b) => b.fixed_price), lineStyle: { width: 2 }, showSymbol: buckets.length === 1, symbol: 'circle', symbolSize: 8,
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
    if (hasFixed && bucket.fixed_price !== null) rows.push(row('fixed price', `${number(bucket.fixed_price)} ct/kWh`, 'fixed'));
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
    tile('Cost at Nord Pool price', totals.cost, '€'), tile('Value of sent', totals.sent_value, '€'),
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

async function load(result, path, parameters, name, show = render) {
  const request = Symbol('request');
  result.request = request;
  result.classList.add('loading');
  try {
    const data = await api(`${path}?${new URLSearchParams(parameters)}`);
    if (result.request === request) show(result, data, name);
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
  $('#dashboard-costs').hidden = !state.meter;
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
  attempt(() => Promise.all([
    load(result, 'series', { meter: state.meter, first, last, group }, `electricity-${first}-${last}`),
    load($('#dashboard-costs'), 'costs', { meter: state.meter, first, last }, '', renderDashboardCosts),
  ]));
}

// Costs

const money = (value) => ({ number: number(value) });
const signed = (value) => ({ number: value === null || value === undefined ? '–' : `${value >= 0.005 ? '+' : ''}${number(value)}` });

function describeDifference({ contract, totals }) {
  if (!totals.fixed) return 'Add a fixed price in Settings to compare it with Nord Pool.';
  const amount = `${number(Math.abs(totals.difference))} €`;
  if (Math.abs(totals.difference) < 0.005) return 'Both prices cost the same.';
  const dynamicCheaper = totals.difference < 0;
  if (contract === 'fixed') return `With Nord Pool you would have paid ${amount} ${dynamicCheaper ? 'less' : 'more'} than with your fixed price.`;
  return `With the fixed price you would have paid ${amount} ${dynamicCheaper ? 'more' : 'less'} than with Nord Pool.`;
}

function costTable({ fixed, dynamic }, support) {
  const row = (name, key) => [name, money(fixed?.[key]), money(dynamic[key]), signed(fixed && dynamic[key] - fixed[key])];
  return element('div', { className: 'table-wrap narrow' }, table(['€', 'Fixed price', 'Nord Pool', 'Difference'], [
    row('Electricity', 'energy'), row('Supplier monthly fee', 'fee'), row('Balancing capacity fee', 'balancing'), row('Grid fees', 'grid'), row('VAT', 'vat'),
    ...(support ? [['State support', money(fixed && -fixed.support), money(-dynamic.support), signed(fixed && fixed.support - dynamic.support)]] : []),
  ], row('Total', 'total')));
}

function costNotes(data) {
  const note = (text) => element('p', { className: 'note' }, text);
  return [
    ...(data.neto && data.totals ? [element('p', {}, `With NETO ${number(data.totals.paid)} of ${number(data.totals.consumed)} kWh are left to pay for. Grid fees are paid for all of them.`)] : []),
    ...(data.support && data.totals ? [element('p', {}, 'The state support for protected users is subtracted from the costs. It does not cover VAT, and the unused part is saved for the next months until the end of the year.')] : []),
    ...(data.unpriced_hours ? [note(`${number(data.unpriced_hours, 0)} hours without a Nord Pool price are not included.`)] : []),
    ...(data.days_without_tariff ? [note(`${data.days_without_tariff} days before the first entry in Prices are not included.`)] : []),
    ...(data.months_without_balancing.length ? [note(`The balancing capacity fee is not entered for ${data.months_without_balancing.join(', ')}, so it is not included. Add it in Settings.`)] : []),
  ];
}

const noTariff = () => element('p', { className: 'card' }, 'To see the total costs and compare a fixed price with Nord Pool, ',
  element('a', { href: '#settings' }, 'enter the prices in Settings.'));

function renderDashboardCosts(node, data) {
  node.replaceChildren();
  if (!data.totals) {
    if (data.days_without_tariff) node.append(noTariff());
    return;
  }
  node.append(element('div', { className: 'card' }, element('h2', {}, 'Total costs'),
    element('p', { className: 'headline' }, describeDifference(data)), ...costNotes(data), costTable(data.totals, data.support)));
}

function drawCosts(node, data) {
  const color = (name) => getComputedStyle(document.documentElement).getPropertyValue(`--${name}`).trim();
  const labels = data.months.map(({ month }) => formatDate(`${month}-01`, { month: 'short', year: 'numeric' }));
  const bars = (name, variable, key) => ({
    name, type: 'bar', color: color(variable), barMaxWidth: 24, barGap: '10%', itemStyle: { borderRadius: [4, 4, 0, 0] },
    data: data.months.map((month) => month[key]?.total ?? null),
  });
  const series = [bars('Nord Pool', 'price', 'dynamic')];
  if (data.months.some((month) => month.fixed)) series.unshift(bars('Fixed price', 'fixed', 'fixed'));
  const tooltip = (items) => {
    const month = data.months[items[0].dataIndex];
    const row = (name, value, variable) => element('div', { className: 'tip-row' },
      element('span', { className: 'tip-key', style: variable ? `background: var(--${variable})` : '' }),
      element('span', { className: 'tip-value' }, value), element('span', { className: 'tip-label' }, name));
    return element('div', { className: 'tip' }, element('div', { className: 'tip-title' }, `${labels[items[0].dataIndex]}${month.complete ? '' : ' (incomplete)'}`),
      ...(month.fixed ? [row('fixed price', `${number(month.fixed.total)} €`, 'fixed')] : []), row('Nord Pool', `${number(month.dynamic.total)} €`, 'price'),
      ...(month.fixed ? [row('difference', `${signed(month.difference).number} €`)] : []));
  };
  const chart = echarts.getInstanceByDom(node) || echarts.init(node);
  chart.resize();
  chart.setOption({
    animation: false, aria: { enabled: true }, textStyle: { fontFamily: 'system-ui, sans-serif' },
    legend: { top: 0, left: 0, textStyle: { color: color('muted') }, itemHeight: 10, selectedMode: false },
    grid: { left: 56, right: 16, top: 64, bottom: 32 },
    xAxis: { type: 'category', data: labels, axisTick: { show: false }, axisLine: { lineStyle: { color: color('grid') } }, axisLabel: { color: color('muted'), hideOverlap: true } },
    yAxis: {
      type: 'value', name: '€ with VAT', nameGap: 12, nameTextStyle: { color: color('muted'), align: 'left' },
      axisLabel: { color: color('muted'), formatter: (value) => value.toLocaleString('en-GB') }, splitLine: { lineStyle: { color: color('grid') } },
    },
    tooltip: {
      trigger: 'axis', formatter: tooltip, confine: true, backgroundColor: color('surface'), borderColor: color('grid'), textStyle: { color: color('text') },
      axisPointer: { type: 'shadow', shadowStyle: { color: color('missing') } },
    },
    series,
  }, true);
}

function renderCosts(result, data, name) {
  result.replaceChildren();
  if (!data.totals) {
    result.append(data.days_without_tariff ? noTariff() : element('p', { className: 'card' }, 'There are no readings with prices for this period.'));
    return;
  }
  const incomplete = data.months.filter((month) => !month.complete);
  const chart = element('div', { className: 'chart' });
  const monthName = ({ month }) => formatDate(`${month}-01`, { month: 'long', year: 'numeric' });
  const columns = ['Month', 'Consumed, kWh', ...(data.neto ? ['To pay, kWh'] : []), 'Fixed price, €', 'Nord Pool, €', 'Difference, €', 'Average fixed, ct/kWh', 'Average Nord Pool, ct/kWh'];
  const values = (item) => [item.consumed, ...(data.neto ? [item.paid] : []), item.fixed?.total ?? null, item.dynamic.total, item.difference, item.fixed?.price ?? null, item.dynamic.price];
  const cells = (item) => values(item).map((value, i) => (i === (data.neto ? 4 : 3) ? signed(value) : money(value)));
  const csv = element('button', { type: 'button' }, 'Download CSV');
  csv.addEventListener('click', () => download(`${name}.csv`, [...columns, 'Complete'],
    data.months.map((month) => [month.month, ...values(month), month.complete ? 'yes' : 'no'])));

  result.append(
    element('p', { className: 'headline' }, describeDifference(data)), ...costNotes(data),
    ...(incomplete.length ? [element('p', { className: 'note' }, `Not all readings are available for ${incomplete.map(monthName).join(', ')}, so their costs are too low.`)] : []),
    element('div', { className: 'chart-card' }, chart),
    element('div', { className: 'card' }, element('h2', {}, 'Months'),
      element('div', { className: 'table-wrap' }, table(columns, data.months.map((month) => [`${monthName(month)}${month.complete ? '' : ' ⚠'}`, ...cells(month)]), ['Total', ...cells(data.totals)])),
      element('p', { className: 'muted' }, 'Costs include the supplier, balancing and grid fees and VAT. Average prices are without VAT and fees, Nord Pool includes the supplier markup and is weighted by your consumption. A positive difference means that Nord Pool is more expensive. Electricity sent to the grid is not included.'),
      csv),
    element('div', { className: 'card' }, element('h2', {}, 'Total costs'), costTable(data.totals, data.support)));
  result.redraw = () => drawCosts(chart, data);
  result.redraw();
}

function fillMonths(page) {
  const meter = meters.find(({ id }) => id === state.meter);
  const months = [];
  if (meter?.first) {
    for (let day = toDate(`${meter.first.slice(0, 7)}-01`); toText(day) <= meter.last; day.setUTCMonth(day.getUTCMonth() + 1)) months.push(toText(day).slice(0, 7));
  }
  const fill = (select, preferred) => {
    const previous = select.value;
    select.replaceChildren(...months.map((month) => element('option', { value: month }, formatDate(`${month}-01`, { month: 'short', year: 'numeric' }))));
    select.value = months.includes(previous) && select.meter === state.meter ? previous : preferred ?? '';
    select.meter = state.meter;
  };
  fill($(`#${page}-from`), months.at(-12) ?? months[0]);
  fill($(`#${page}-to`), months.at(-1));
}

// Get the parameters for the selected months, null if there are no readings
function getMonths(page) {
  fillMonths(page);
  const [from, to] = [$(`#${page}-from`).value, $(`#${page}-to`).value];
  if (!from) return null;
  const end = toDate(`${to}-01`);
  end.setUTCMonth(end.getUTCMonth() + 1, 0);
  return { meter: state.meter, first: `${from}-01`, last: toText(end) };
}

function showCosts() {
  const result = $('#costs-result');
  const parameters = getMonths('costs');
  if (!parameters) {
    result.replaceChildren(element('p', { className: 'card' }, 'There are no readings yet.'));
    $('#grid-result').replaceChildren();
    $('#neto').hidden = true;
    return;
  }
  const name = `costs-${parameters.first.slice(0, 7)}-${parameters.last.slice(0, 7)}`;
  attempt(() => Promise.all([load(result, 'costs', parameters, name, renderCosts), showGridPlans(parameters), showNeto(parameters)]));
}

// NETO accounting

async function showNeto({ meter, first, last }) {
  const data = await api(`neto?${new URLSearchParams({ meter })}`);
  if (meter !== state.meter) return;
  const card = $('#neto');
  card.hidden = !data.neto;
  if (!data.neto) return;
  const note = (text) => element('p', { className: 'note' }, text);
  const expires = longDate(data.expires);
  const months = data.months.filter(({ month }) => month >= first.slice(0, 7) && month <= last.slice(0, 7));
  let advice = '';
  if (data.balance > 0.005 && data.needed !== null) {
    advice = `Until then you used ${number(data.needed, 0)} kWh more than you sent to the grid a year ago, ${data.needed >= data.balance
      ? 'so all of it would be used.' : `so about ${number(data.balance - data.needed, 0)} kWh would be lost.`}`;
  }
  card.replaceChildren(element('h2', {}, 'NETO accounting'),
    element('p', { className: 'headline' }, data.balance > 0.005 ? `${number(data.balance)} kWh are saved. They can be used until ${expires}, when the rest is deleted.` : 'No electricity is saved at the moment.'),
    ...(advice ? [element('p', {}, advice)] : []),
    ...(data.uncertain ? [note('The electricity saved before the first readings is not known. Import the NETO data of the portal.')] : []),
    ...(months.length ? [element('div', { className: 'table-wrap' }, table(['Month', 'Consumed, kWh', 'Sent, kWh', 'Saved at the end, kWh', 'To pay, kWh', 'Data'], [...months].reverse().map((month) => [
      formatDate(`${month.month}-01`, { month: 'long', year: 'numeric' }), ...['consumed', 'sent', 'balance', 'payable'].map((key) => ({ number: number(month[key]) })), month.official ? 'Portal' : 'Calculated'])))] : []),
    element('p', { className: 'muted' }, 'Electricity sent to the grid is subtracted from the consumption of the same month, and the rest is saved for the next months. Grid fees are paid for all the consumption. Costs by day and by price assume that the electricity to pay for is divided in the month in the same way as the consumption.'));
}

// Recommendation of the grid tariff plan

const PLAN_NAMES = { special: 'Speciālais', basic: 'Pamata', basic2027: 'Pamata', powerful: 'Jaudīgais' };

async function showGridPlans(parameters) {
  const { meter } = parameters;
  const tariffs = await api(`meters/${encodeURIComponent(meter)}/tariffs`);
  if (meter !== state.meter) return;
  const today = toText(new Date());
  const tariff = tariffs.filter(({ valid_from: validFrom }) => validFrom <= today).at(-1) ?? tariffs[0];
  const current = tariff ? findPlan(tariff) : null;
  const connection = state.connections[meter] ?? (current && `${current.phases}-${current.amperes}`) ?? '';
  $('#grid-connection').value = connection;
  if (!connection) {
    $('#grid-result').replaceChildren(element('p', {}, 'Choose the connection of this meter to get a recommendation.'));
    return;
  }
  const [phases, amperes] = connection.split('-');
  await load($('#grid-result'), 'plans/compare', { ...parameters, phases, amperes }, '', (node, data) => renderGridPlans(node, data, current && PLAN_NAMES[current.name]));
}

function listMonths(months) {
  return months.map(({ month }) => formatDate(`${month}-01`, { month: 'short', year: 'numeric' })).join(', ');
}

function renderGridPlans(node, data, current) {
  const names = ['special', 'basic2027', 'powerful'];
  const { months, totals, cheapest, switching, limits } = data;
  node.replaceChildren();
  const skipped = data.skipped.length ? [element('p', { className: 'note' }, `Months with less than 7 days of readings are not included: ${listMonths(data.skipped.map((month) => ({ month })))}.`)] : [];
  if (!months.length) {
    node.append(element('p', {}, 'There are not enough readings for a recommendation.'), ...skipped);
    return;
  }

  const currentKey = names.find((name) => PLAN_NAMES[name] === current);
  const period = months.length === 1 ? 'this month' : `these ${months.length} months`;
  let text = `${PLAN_NAMES[cheapest]} is the cheapest plan for ${period}`;
  if (currentKey === cheapest) text += ', so there is no need to change your current plan.';
  else if (currentKey) text += `: ${number(totals[currentKey] - totals[cheapest])} € less than your current plan ${current}.`;
  else text += '.';
  node.append(element('p', { className: 'headline' }, text));

  const extra = totals[cheapest] - switching;
  if (extra >= 0.005) {
    const groups = names.map((name) => [name, months.filter((month) => month.cheapest === name)]).filter(([, list]) => list.length);
    node.append(element('p', {}, `Changing the plan between months would save another ${number(extra)} €: ${groups.map(([name, list]) => `${PLAN_NAMES[name]} in ${listMonths(list)}`).join('; ')}.`));
  }
  node.append(...skipped);
  if (months.some((month) => month.estimated)) node.append(element('p', { className: 'note' }, 'Months marked with ≈ are incomplete, so their consumption is estimated from the average of the available days.'));
  if (months.length < 12) node.append(element('p', { className: 'note' }, 'Consumption changes during the year, so choose at least 12 months for a reliable recommendation.'));
  if (!data.available) node.append(element('p', { className: 'note' }, 'The comparison uses the rates valid from January 2027. The Jaudīgais plan is not available before that.'));

  const cells = (costs, best) => names.map((name) => ({ number: `${name === best ? '✓ ' : ''}${number(costs[name])}` }));
  node.append(
    element('div', { className: 'table-wrap' }, table(['Month', 'Consumed, kWh', ...names.map((name) => `${PLAN_NAMES[name]}, €`)],
      months.map((month) => [`${month.estimated ? '≈ ' : ''}${formatDate(`${month.month}-01`, { month: 'long', year: 'numeric' })}`, { number: number(month.consumed) }, ...cells(month.costs, month.cheapest)]),
      ['Total', { number: number(months.reduce((sum, month) => sum + month.consumed, 0)) }, ...cells(totals, cheapest)])),
    element('p', { className: 'muted' }, `Grid fees with ${number(data.vat, 0)}% VAT, ✓ is the cheapest. For this connection Speciālais is the cheapest below ${number(limits[0], 0)} kWh per month and Jaudīgais above ${number(limits[1], 0)} kWh.`));
}

// Offers of the suppliers

const OFFER_TYPES = { fixed: 'Fixed', dynamic: 'Nord Pool', schedule: 'By time of day' };

function showSuppliers() {
  const result = $('#suppliers-result');
  const parameters = getMonths('suppliers');
  if (!parameters) {
    result.replaceChildren(element('p', { className: 'card' }, 'There are no readings yet.'));
    return;
  }
  attempt(() => load(result, 'offers/compare', parameters, `suppliers-${parameters.first.slice(0, 7)}-${parameters.last.slice(0, 7)}`, renderSuppliers));
}

const offerType = (offer) => (offer.schedule.length ? 'schedule' : offer.type);

function describePrice(offer) {
  const price = (type, value) => (type === 'dynamic' ? `Nord Pool + ${number(value)}` : number(value));
  return [price(offer.type, offer.used_price), ...new Set(offer.schedule.map((period) => price(period.type, period.price)))].join(' / ');
}

// Add a row of inputs with a button that removes it
function addRow(list, className, ...fields) {
  const remove = element('button', { type: 'button' }, 'Remove');
  const row = element('div', { className: `filters ${className}` }, ...fields, remove);
  remove.addEventListener('click', () => row.remove());
  $('div', $(list)).append(row);
}

function rowField(label, name, value, properties = {}) {
  return element('label', {}, label, element('input', { type: 'number', name, step: 'any', required: true, value, ...properties }));
}

function rowSelect(label, name, value, options) {
  const select = element('select', { name }, ...Object.entries(options).map(([key, text]) => element('option', { value: key }, text)));
  select.value = value;
  return element('label', {}, label, select);
}

function addPeriod({ days = 'all', hours = ['', ''], type = 'fixed', price = '' } = {}) {
  addRow('#offer-schedule', 'period',
    rowSelect('Days', 'days', days, { all: 'Every day', work: 'Workdays', free: 'Weekends and holidays' }),
    rowField('From hour', 'start', hours[0], { min: 0, max: 23, step: 1 }), rowField('to', 'end', hours[1], { min: 0, max: 24, step: 1 }),
    rowSelect('Type', 'type', type, { fixed: 'Fixed price', dynamic: 'Nord Pool and markup' }), rowField('ct/kWh', 'price', price));
}

function addTier({ from = '', price = '', fee = '' } = {}) {
  addRow('#offer-tiers', 'tier', rowField('From kWh', 'from', from, { min: 1 }), rowField('Price or markup, ct/kWh', 'price', price), rowField('Fee, €', 'fee', fee, { min: 0 }));
}

function clearOffer() {
  const form = $('#offer-form');
  form.offer = null;
  $$('.rows > div', form).forEach((rows) => rows.replaceChildren());
  $('#offer-title').textContent = 'Add an offer';
}

function fillOffer(offer) {
  const form = $('#offer-form');
  form.reset();
  ['supplier', 'name', 'type', 'price', 'fee', 'balancing', 'exit_fee', 'min_usage', 'max_usage', 'note'].forEach((name) => {
    $(`.fields [name=${name}]`, form).value = offer[name] ?? '';
  });
  offer.schedule.forEach(addPeriod);
  offer.tiers.forEach(addTier);
  form.offer = offer;
  $('#offer-title').textContent = `Change ${offer.supplier} ${offer.name}`;
  $('#offer-title').scrollIntoView({ block: 'start' });
  $('.fields [name=price]', form).focus({ preventScroll: true });
}

async function saveOffer(form) {
  const read = (root) => Object.fromEntries($$('input, select', root).map(({ name, type, value }) => [name, type === 'number' ? (value === '' ? null : Number(value)) : value]));
  const json = {
    ...read($('.fields', form)),
    schedule: $$('.period', form).map(read).map(({ start, end, ...period }) => ({ ...period, hours: [start, end] })),
    tiers: $$('.tier', form).map(read),
  };
  const id = form.offer?.id;
  await api(id ? `offers/${id}` : 'offers', { method: id ? 'PUT' : 'POST', json });
  form.reset();
  showSuppliers();
  $('#suppliers').scrollIntoView();
}

function renderSuppliers(result, data, name) {
  result.replaceChildren();
  const { current, consumed, paid, average_usage: usage } = data;
  if (!data.offers.length) {
    result.append(element('p', { className: 'card' }, 'There are no readings with prices for this period.'));
    return;
  }
  const type = $('#offer-type').value;
  const offers = data.offers.filter((offer) => offer.suitable && (!type || offerType(offer) === type));
  const unsuitable = data.offers.filter((offer) => !offer.suitable && (!type || offerType(offer) === type));
  const note = (text) => element('p', { className: 'note' }, text);
  const label = (offer) => [offer.supplier, offer.name].filter(Boolean).join(' ');
  const best = offers[0];

  if (best) {
    let text = `${label(best)} is the cheapest offer for this consumption: ${number(best.monthly)} € per month.`;
    if (current) {
      const saving = current.monthly - best.monthly;
      text = saving > 0.005
        ? `${label(best)} is the cheapest offer, ${number(saving)} € per month less than your current contract.`
        : `Your current contract is cheaper than all these offers. The closest is ${label(best)}, ${number(Math.abs(saving))} € per month more.`;
    }
    result.append(element('p', { className: 'headline' }, text));
  }
  if (data.neto) result.append(element('p', {}, `With NETO ${number(paid, 0)} of ${number(consumed, 0)} kWh are left to pay for. Before changing the supplier check that it accepts NETO accounting, because leaving it deletes the saved electricity.`));
  if (data.support) result.append(element('p', {}, 'The state support for protected users is not subtracted here. It also covers the grid fees, so if it is larger than your bill, a cheaper offer saves less than shown. Before changing the supplier check that it provides the support, because the unused part is not transferred.'));
  if (!current) result.append(note('Enter the prices of your current contract in Settings to compare the offers with it.'));
  if (data.unpriced_hours) result.append(note(`${number(data.unpriced_hours, 0)} hours without a Nord Pool price are not included.`));
  if (data.months_without_balancing.length) result.append(note(`The balancing capacity fee is not entered for ${data.months_without_balancing.join(', ')}. Add it in Settings.`));
  if (data.months < 11) result.append(note('Consumption and Nord Pool prices change during the year, so choose 12 months for a reliable comparison.'));

  const rows = [...offers, ...(current ? [current] : [])].sort((a, b) => a.cost - b.cost);
  const exitFee = (fee) => (fee === null ? '–' : fee ? `up to ${number(fee)}` : 'none');
  const cells = (offer) => [
    offer.supplier, offer.name, { number: describePrice(offer) }, { number: number(offer.used_fee) },
    { number: number(offer.monthly) }, offer === current || !current ? { number: '' } : signed(offer.monthly - current.monthly),
    offer === current ? '' : exitFee(offer.exit_fee), offer.note];
  const columns = ['Supplier', 'Offer', 'Price, ct/kWh', 'Fee, €', 'Cost, €/month', 'Difference, €', 'Leaving early, €', 'Notes'];
  const list = table(columns, rows.map(cells));
  const getButtons = (offer) => {
    const change = element('button', { type: 'button' }, 'Edit');
    change.addEventListener('click', () => fillOffer(offer));
    if (!offer.id) return [change];
    const remove = element('button', { type: 'button' }, offer.replaces ? 'Undo' : 'Delete');
    remove.addEventListener('click', () => confirm(offer.replaces ? `Undo your changes of ${label(offer)}?` : `Delete the offer ${label(offer)}?`) && attempt(async () => {
      await api(`offers/${offer.id}`, { method: 'DELETE' });
      if ($('#offer-form').offer?.id === offer.id) $('#offer-form').reset();
      showSuppliers();
    }));
    return [change, remove];
  };
  $$('tbody tr', list).forEach((row, i) => {
    if (rows[i] === current) row.className = 'current';
    else row.cells[1].append(...getButtons(rows[i]));
  });
  const csv = element('button', { type: 'button' }, 'Download CSV');
  csv.addEventListener('click', () => download(`${name}.csv`, ['Supplier', 'Offer', 'Type', 'Price or markup, ct/kWh', 'Fee, EUR/month', 'Cost, EUR/month', 'Cost of period, EUR', 'Notes'],
    rows.map((offer) => [offer.supplier, offer.name, OFFER_TYPES[offerType(offer)], offer.used_price, offer.used_fee, offer.monthly, offer.cost, offer.note])));

  result.append(element('div', { className: 'card' },
    element('h2', {}, 'Offers'),
    element('div', { className: 'table-wrap offers' }, list),
    element('p', { className: 'muted' }, `Costs of ${number(paid, 0)} kWh (${number(usage, 0)} kWh per month) with VAT, the monthly fee and the balancing capacity fee. Grid fees are not included, because they are the same with all suppliers. Fixed prices are the ones offered now, Nord Pool prices are from the selected months and can be different in the future.`),
    ...(unsuitable.length ? [element('p', { className: 'muted offers' }, 'Not shown, because they are for a different consumption: ', ...unsuitable.flatMap((offer, i) => {
      const limits = [offer.min_usage !== null && `from ${offer.min_usage}`, offer.max_usage !== null && `up to ${offer.max_usage}`].filter(Boolean).join(' ');
      return [`${i ? ', ' : ''}${label(offer)} (${limits} kWh per month)`, ...getButtons(offer)];
    }), '.')] : []),
    element('p', { className: 'muted' }, 'The included offers are from ', element('a', { href: 'https://www.energija24.lv/', target: '_blank', rel: 'noreferrer' }, 'energija24.lv'), ` on ${longDate(data.offers_date)}. Check the price and the terms with the supplier before signing, and the fee for leaving your current contract.`),
    csv));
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
    await loadTariffs();
  } finally {
    button.disabled = false;
    button.textContent = text;
  }
}

function showMeters() {
  const rows = meters.map((meter) => {
    const input = element('input', { value: meter.name ?? '', placeholder: meter.id, maxLength: 100, ariaLabel: `Name of ${meter.id}` });
    const neto = element('input', { type: 'checkbox', checked: meter.neto });
    const button = element('button', {}, 'Save');
    const form = element('form', { className: 'filters' }, element('label', {}, meter.id, input), element('label', {}, neto, 'NETO accounting'), button,
      element('span', { className: 'muted' }, meter.first ? `${longDate(meter.first)} – ${longDate(meter.last)}` : 'No readings'));
    form.addEventListener('submit', (event) => {
      event.preventDefault();
      attempt(async () => {
        await api(`meters/${encodeURIComponent(meter.id)}`, { method: 'PUT', json: { name: input.value, neto: neto.checked } });
        await loadMeters();
      });
    });
    return form;
  });
  $('#meters').replaceChildren(...(rows.length ? rows : [element('p', { className: 'muted' }, 'Meters are added when their readings are imported.')]));
}


function showTaxes() {
  const { elements } = $('#tariff-form');
  $$('#tariff-form small').forEach((hint) => {
    const { value } = $('input', hint.parentElement);
    const withTax = Number(value) * (1 + Number(elements.vat.value) / 100);
    hint.textContent = value && Number(value) ? `${number(withTax, 3)} with VAT` : '';
  });
  elements.fixed_price.required = elements.contract.value === 'fixed';
}

function showSupport() {
  const { support } = $('#tariff-form').elements;
  support.disabled = !$('#has-support').checked;
  support.parentElement.hidden = support.disabled;
}

function showConnection() {
  $$('.connection').forEach((label) => { label.hidden = !$('#plan').value; });
}

// Only the amounts are saved, so find the plan and the connection that match them
function findPlan({ grid_price: price, grid_fee: fee }) {
  const same = (a, b) => Math.abs(a - b) < 0.001;
  for (const [name, plan] of Object.entries(plans)) {
    for (const phases of ['1', '3']) {
      const amperes = [...$('#amperes').options].find(({ value }) => same(plan.price, price) && same(plan[phases] * Number(value), fee));
      if (amperes) return { name, phases, amperes: amperes.value };
    }
  }
  return null;
}

function selectPlan() {
  const { elements } = $('#tariff-form');
  const found = findPlan({ grid_price: Number(elements.grid_price.value), grid_fee: Number(elements.grid_fee.value) });
  $('#plan').value = found?.name ?? '';
  if (found) {
    $('#phases').value = found.phases;
    $('#amperes').value = found.amperes;
  }
  showConnection();
}

function fillPlan() {
  showConnection();
  const plan = plans[$('#plan').value];
  if (!plan) return;
  const { elements } = $('#tariff-form');
  elements.grid_price.value = plan.price;
  elements.grid_fee.value = Number((plan[$('#phases').value] * Number($('#amperes').value)).toFixed(2));
  showTaxes();
}

function fillTariff(tariff) {
  const form = $('#tariff-form');
  form.reset();
  Object.entries(tariff).forEach(([name, value]) => { form.elements[name].value = value ?? ''; });
  $('#has-support').checked = tariff.support > 0;
  if (!tariff.support) form.elements.support.value = '';
  showSupport();
  selectPlan();
  showTaxes();
}

function showTariffs(tariffs) {
  const url = (tariff) => `meters/${encodeURIComponent(state.meter)}/tariffs/${tariff.valid_from}`;
  const rows = tariffs.map((tariff) => {
    const edit = element('button', { type: 'button' }, 'Edit');
    edit.addEventListener('click', () => { fillTariff(tariff); $('#tariff-form').scrollIntoView(); });
    const remove = element('button', { type: 'button' }, 'Delete');
    remove.addEventListener('click', () => {
      if (confirm(`Delete the prices valid from ${longDate(tariff.valid_from)}?`)) attempt(async () => showTariffs(await api(url(tariff), { method: 'DELETE' })));
    });
    return [longDate(tariff.valid_from), tariff.contract === 'fixed' ? 'Fixed price' : 'Nord Pool',
      ...['fixed_price', 'fixed_fee', 'markup', 'dynamic_fee', 'grid_price', 'grid_fee'].map((name) => ({ number: number(tariff[name], name.endsWith('fee') ? 2 : 3) })),
      { number: tariff.support ? number(tariff.support) : '–' },
      { number: element('span', { className: 'actions' }, edit, remove) }];
  });
  $('#tariffs').replaceChildren(rows.length
    ? table(['Valid from', 'Contract', 'Fixed, ct/kWh', 'Fixed fee, €', 'Markup, ct/kWh', 'Nord Pool fee, €', 'Grid, ct/kWh', 'Grid fee, €', 'State support, €', ''], rows)
    : element('p', { className: 'muted' }, 'No prices are entered for this meter.'));
  const meter = meters.find(({ id }) => id === state.meter);
  if (tariffs.length) fillTariff({ ...tariffs.at(-1) });
  else fillTariff({ valid_from: meter?.first ?? '' });
}

function showBalancing(prices) {
  $('#balancing').replaceChildren(table(['Month', 'ct/kWh'], Object.entries(prices).reverse().map(([month, price]) => [month, { number: number(price, 3) }])));
}

async function saveBalancing(form) {
  const { month, price } = form.elements;
  showBalancing(await api(`balancing/${encodeURIComponent(month.value)}`, { method: 'PUT', json: { price: Number(price.value) } }));
  form.reset();
}

async function loadTariffs() {
  $('#tariff-form button').disabled = !state.meter;
  showTariffs(state.meter ? await api(`meters/${encodeURIComponent(state.meter)}/tariffs`) : []);
}

async function saveTariff() {
  const { valid_from: validFrom, ...values } = Object.fromEntries(new FormData($('#tariff-form')));
  const tariff = Object.fromEntries(Object.entries(values).map(([name, value]) => [name, name === 'contract' || name.endsWith('balancing') ? value : value === '' ? null : Number(value)]));
  showTariffs(await api(`meters/${encodeURIComponent(state.meter)}/tariffs/${validFrom}`, { method: 'PUT', json: tariff }));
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
  const page = ['dashboard', 'costs', 'suppliers', 'custom', 'sql', 'settings'].find((name) => location.hash === `#${name}`) ?? 'dashboard';
  $$('main > section').forEach((section) => { section.hidden = section.id !== page; });
  $$('nav a').forEach((link) => (link.hash === `#${page}` ? link.setAttribute('aria-current', 'page') : link.removeAttribute('aria-current')));
  showError();
  if (page === 'dashboard') showDashboard();
  if (page === 'costs') showCosts();
  if (page === 'suppliers') showSuppliers();
  if (page === 'custom') showCustom();
  if (page === 'settings') attempt(() => Promise.all([loadTariffs(), api('balancing').then(showBalancing)]));
}

function showOptions() {
  localStorage.setItem('edisplay', JSON.stringify({ meter: state.meter, type: state.type, price: state.price, connections: state.connections }));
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

$('#grid-connection').append(...['1', '3'].flatMap((phases) => [...$('#amperes').options].map(({ value }) => element('option', { value: `${phases}-${value}` }, `${phases} phase${phases === '3' ? 's' : ''}, ${value} A`))));
$('#grid-connection').addEventListener('change', (event) => {
  if (event.target.value) state.connections[state.meter] = event.target.value;
  else delete state.connections[state.meter];
  showOptions();
  showCosts();
});
[['costs', showCosts], ['suppliers', showSuppliers]].forEach(([page, show]) => {
  const selects = [$(`#${page}-from`), $(`#${page}-to`)];
  selects.forEach((select) => select.addEventListener('change', () => {
    if (selects[0].value > selects[1].value) selects.forEach((other) => { other.value = select.value; });
    show();
  }));
});
$('#offer-type').addEventListener('change', showSuppliers);
$('#offer-form').addEventListener('reset', clearOffer);
$('#offer-schedule > button').addEventListener('click', () => addPeriod());
$('#offer-tiers > button').addEventListener('click', () => addTier());
$('#offer-form').addEventListener('submit', (event) => { event.preventDefault(); attempt(() => saveOffer(event.target)); });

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

$('#tariff-form').addEventListener('input', showTaxes);
$('#has-support').addEventListener('change', showSupport);
$$('#plan, #phases, #amperes').forEach((select) => select.addEventListener('change', fillPlan));
$$('[name=grid_price], [name=grid_fee]').forEach((input) => input.addEventListener('input', selectPlan));
$('#balancing-form').addEventListener('submit', (event) => { event.preventDefault(); attempt(() => saveBalancing(event.target)); });
$('#tariff-form').addEventListener('submit', (event) => { event.preventDefault(); attempt(saveTariff); });

window.addEventListener('hashchange', showPage);
window.addEventListener('resize', () => $$('.chart').forEach((node) => echarts.getInstanceByDom(node)?.resize()));
matchMedia('(prefers-color-scheme: dark)').addEventListener('change', redraw);

attempt(async () => {
  plans = await api('plans');
  await loadMeters();
  showOptions();
  showPage();
});
