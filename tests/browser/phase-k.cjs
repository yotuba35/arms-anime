// Phase K display regression checks: recording storage usage card and notice settings. No browser, network, or recording operations.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const read = file => fs.readFileSync('arms/web/' + file, 'utf8');
const sandbox = vm.createContext({});
vm.runInContext(read('vocab.js') + '\n' + read('manage-home.js') + '\nthis.home = homeDashboard;', sandbox);
const home = sandbox.home;

const GiB = 1024 ** 3;
const limits = {warning_percent:80, danger_percent:90, notify:true};
const reading = (used, level, extra = {}) => ({ok:true, reason:'ok', name:'recorded', total_bytes:1000 * GiB, used_bytes:used * 10 * GiB,
  free_bytes:(100 - used) * 10 * GiB, used_percent:used, observed_at:'2026-12-14T16:00:00+09:00', level, ...limits, ...extra});
const failed = (reason, extra = {}) => ({ok:false, reason, level:'unknown', ...limits,
  ...(reason === 'not_checked' ? {} : {observed_at:'2026-12-14T16:00:00+09:00'}), ...extra});
const clean = html => {
  assert(!/undefined|null|NaN/.test(html), 'no placeholder values: ' + html);
  assert(!/\sstyle=/.test(html), 'inline style attributes are blocked by the CSP');
  return html;
};
const card = capacity => clean(home.capacityPanel(capacity === undefined ? {} : {capacity}));

// --- 1: readable usage at each level
for (const [used, level, label, tone] of [[42.5, 'ok', '余裕あり', 'ok'], [80, 'warning', '警告', 'warn'], [93.4, 'danger', '危険', 'bad']]) {
  const html = card(reading(used, level));
  assert(html.includes('録画ストレージ（EPGStation）') && html.includes('<svg class="donut"') && html.includes(`使用率${used.toFixed(1)}%`), level);
  assert(html.includes(`<span class="fun-pill ${tone}">${label}</span>`) && html.includes(`class="seg-${tone}"`), level);
  assert(html.includes('空き') && html.includes('総容量 1,000.0 GiB') && html.includes('警告 80% · 危険 90%'));
  assert(html.includes('確認 12/14(月) 16:00') && html.includes('Discordアラート オン') && html.includes('録画先「recorded」'));
  assert(html.includes('x1="80.00"') && html.includes('x1="90.00"'), 'threshold marks');
}
assert(card(reading(42.5, 'ok', {notify:false})).includes('Discordアラート オフ'));
assert(card(reading(100, 'danger')).includes('使用率100%'));
assert(card(reading(0, 'ok')).includes('使用率0.0%'));

// --- 2: every failure is shown as unconfirmed, with its own explanation and no invented numbers
const explanations = {not_checked:'まだ確認していません', fetch_failed:'取得できませんでした', invalid_response:'応答が想定と異なる', storage_not_found:'録画先が見つかりません'};
for (const [reason, text] of Object.entries(explanations)) {
  const html = card(failed(reason));
  assert(html.includes('未確認') && html.includes(text), reason);
  assert(!html.includes('<svg') && !html.includes('GiB') && !html.includes('余裕あり'), reason);
  assert(html.includes('警告 80% · 危険 90%') && html.includes('Discordアラート オン'), reason);
  assert(html.includes(reason === 'not_checked' ? '確認 未確認' : '確認 12/14(月) 16:00'), reason);
}
assert(card(failed('something_new')).includes('原因を確認できません'));
assert(card(failed('constructor')).includes('原因を確認できません'), 'prototype names are not reasons');
// A state without the field (older data, test stubs) must not crash, and must not guess thresholds or the alert.
const missing = card(undefined);
assert(missing.includes('未確認') && !missing.includes('閾値：') && !missing.includes('Discordアラート'));
assert(card({ok:true, reason:'ok', level:'ok'}).includes('使用率を確認できません'), 'ok without numbers is not trusted');

// --- 3: server strings are escaped
const hostile = card(reading(50, 'ok', {name:'<img src=x onerror=alert(1)>"\''}));
assert(!hostile.includes('<img') && hostile.includes('&lt;img src=x onerror=alert(1)&gt;&quot;&#39;'));
assert(!card(failed('<script>x</script>')).includes('<script>'));

// --- 4: the NAS card is a separate source and says so
const nas = clean(home.storagePanel({storage_health:{capacity:1000 * GiB, free:420 * GiB, floor:100 * GiB, projected_free:380 * GiB, forecast_days:30, status:'ok'},
  capacity:reading(93.4, 'danger')}));
assert(nas.includes('NASストレージ') && nas.includes('空き42パーセント') && !nas.includes('93.4'));
assert(home.storagePanel({}).includes('NASストレージ') && home.storagePanel({}).includes('容量を確認できません'));

// --- 5: the home screen shows both cards, with or without state.capacity
const manage = read('manage.js');
const cut = (from, to) => { const a = manage.indexOf(from), b = manage.indexOf(to, a); assert(a >= 0 && b > a, from); return manage.slice(a, b); };
const screen = vm.createContext({homeDashboard:home, holdReasons:{}, subscriptionLabel:() => '未確認', autoSafety:() => '', panel:() => '', button:() => '',
  status:value => value, when:value => value || '未確認', escape:value => String(value ?? ''), episodeName:value => value, Date,
  state:{job:{status:'idle'}, settings:{}, auto_safety:{monitor:{}}}});
vm.runInContext(cut('function monitor()', '// A list row shows'), screen);
let page = vm.runInContext('monitor()', screen);
assert(page.includes('録画ストレージ（EPGStation）') && page.includes('NASストレージ'));
screen.state.capacity = reading(80, 'warning');
page = vm.runInContext('monitor()', screen);
assert(page.includes('使用率80.0%'));

// --- 6: settings form and submission include the three new values
const ui = vm.createContext({state:{version:'0', audit:[], can_book:false, can_auto:false, stopped:false,
  settings:{DISCORD_NOTIFY_CAPACITY:true, CAPACITY_WARNING_PERCENT:80, CAPACITY_DANGER_PERCENT:90, STORAGE_CAUTION_PERCENT:30,
    STORAGE_WARNING_PERCENT:20, CHANNEL_TYPES:[]}},
  securitySettings:() => '', channels:() => '', auditText:value => value, autoFields:{}, preferenceNames:{}, tab:'settings'});
vm.runInContext(cut('const escape =', 'const jst') + cut('const panel =', 'async function api(') +
  cut('const notificationFields = {', 'function securitySettings()') + cut('function settings()', 'const bool = value'), ui);
const settingsPage = vm.runInContext('settings()', ui);
const form = settingsPage.slice(settingsPage.indexOf('data-form="notice-settings"'), settingsPage.indexOf('</form>', settingsPage.indexOf('data-form="notice-settings"')));
clean(form);
assert(/録画ストレージ使用率アラート<select name="DISCORD_NOTIFY_CAPACITY">\s*<option value="true" selected>/.test(form));
assert(/使用率の警告％<input name="CAPACITY_WARNING_PERCENT" type="number" value="80" min="1" max="99" step="1" required>/.test(form));
assert(/使用率の危険％<input name="CAPACITY_DANGER_PERCENT" type="number" value="90" min="1" max="99" step="1" required>/.test(form));
assert(form.includes('NASの容量注意（空き率・％）') && form.includes('NASの容量警告（空き率・％）') && form.includes('使った割合'));
assert(form.includes('24時間に1回') && form.includes('再び上がった場合もすぐに通知') && form.includes('下回るとリセット'));
assert(!/\sstyle=/.test(settingsPage));

// Submit what the rendered form holds and look at the payload.
const values = {};
for (const [, name, options] of form.matchAll(/<select name="(\w+)">([\s\S]*?)<\/select>/g))
  values[name] = (options.match(/value="([^"]*)" selected/) || options.match(/value="([^"]*)"/))[1];
for (const [, name, value] of form.matchAll(/<input name="(\w+)" type="\w+" value="([^"]*)"/g)) values[name] = value;
values.DISCORD_NOTIFY_CAPACITY = 'false';
values.CAPACITY_WARNING_PERCENT = '75';
let submit, sent;
const submitting = vm.createContext({FormData:class { constructor() {} get(name) { return values[name] ?? null; } getAll() { return []; } has(name) { return name in values; } },
  content:{addEventListener:(_, handler) => { submit = handler; }, querySelector:() => null},
  send:async (operation, payload) => { sent = {operation, payload}; }, notify:message => { throw new Error(message); }, activeControl:null});
vm.runInContext(cut('const notificationFields = {', 'function securitySettings()') + cut('const bool = value', 'async function mergeWork(') +
  cut("content.addEventListener('submit'", "api('session').then"), submitting);
(async () => {
  await submit({preventDefault() {}, submitter:{}, target:{dataset:{form:'notice-settings'}}});
  assert.equal(sent.operation, 'settings');
  const fields = sent.payload.settings;
  assert.strictEqual(fields.DISCORD_NOTIFY_CAPACITY, false);
  assert.strictEqual(fields.CAPACITY_WARNING_PERCENT, 75);
  assert.strictEqual(fields.CAPACITY_DANGER_PERCENT, 90);
  assert.strictEqual(fields.STORAGE_WARNING_PERCENT, 20);

  for (const name of ['manage.html', 'index.html']) assert(!read(name).includes('phase-j-') && read(name).includes('?v=phase-k-20261214'), name);
  console.log('Phase K display regression checks passed');
})().catch(error => { console.error(error); process.exitCode = 1; });
