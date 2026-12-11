// UX Phase I: channel filters, bulk selection, apply scope, and the login / user-management panels.
// Offline: manage.js is evaluated in a sandbox with a tiny fake DOM. No network, no API writes.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync('arms/web/manage.js', 'utf8');
const cut = (from, to) => source.slice(source.indexOf(from), source.indexOf(to));

const ctx = vm.createContext({tab:'settings', state:{channels:[]}, authInfo:{}, policyNames:{}, console});
vm.runInContext(cut('const escape =', 'async function api('), ctx);
vm.runInContext(cut('function subscriptionLabel(row)', 'const notificationFields = {'), ctx);
vm.runInContext(cut('function securitySettings()', 'function settings()'), ctx);
const run = code => vm.runInContext(code, ctx);

// --- Fictional channels: type, subscription policy, reception, enabled -----------------------------------
const channel = (id, name, type, policy = {}, extra = {}) => ({id, name, type, reception:'unknown', subscription:'unknown', observed_free:0, observed_paid:0, policy, ...extra});
const rows = [
  channel(1, '架空放送', 'GR', {}, {reception:'available', observed_free:5}),                 // GR, subscription unknown -> shown as free
  channel(2, '架空BS1', 'BS', {}),                                                                 // BS unknown / unknown
  channel(3, '架空BS2', 'BS', {subscription:'subscribed', reception:'available'}),                 // BS subscribed
  channel(4, '架空BS3', 'BS', {excluded:true}),                                                    // BS unknown, disabled
  channel(5, '架空CS1', 'CS', {}),                                                                 // CS unknown / unknown
  channel(6, '架空CS2', 'CS', {subscription:'unsubscribed', reception:'unavailable'}),             // CS unsubscribed
  channel(7, '架空CS3', 'CS', {reception:'auto'}, {reception:'available'}),                        // policy auto -> synced value
  channel(8, '架空独自局', undefined, {}),                                                         // other
];
ctx.state = {channels:rows};
const ids = filter => rows.filter(row => run(`channelMatches(${JSON.stringify(row)}, ${JSON.stringify({query:'', types:[], subscription:'', reception:'', enabled:'', ...filter})})`)).map(row => row.id);

assert.deepEqual(ids({}), [1,2,3,4,5,6,7,8]);
assert.deepEqual(ids({types:['BS']}), [2,3,4]);
assert.deepEqual(ids({types:['BS','CS']}), [2,3,4,5,6,7]);
assert.deepEqual(ids({types:['other']}), [8]);
assert.deepEqual(ids({subscription:'unknown'}), [2,4,5,7,8]);
assert.deepEqual(ids({subscription:'free'}), [1]);
assert.deepEqual(ids({subscription:'subscribed'}), [3]);
assert.deepEqual(ids({subscription:'unsubscribed'}), [6]);
assert.deepEqual(ids({reception:'unknown'}), [2,4,5,8]);
assert.deepEqual(ids({reception:'available'}), [1,3,7]);   // "auto" policy shows the synced reception
assert.deepEqual(ids({reception:'unavailable'}), [6]);
assert.deepEqual(ids({enabled:'off'}), [4]);
assert.deepEqual(ids({enabled:'on'}), [1,2,3,5,6,7,8]);
assert.deepEqual(ids({query:'bs'}), [2,3,4]);                // name search is case-insensitive
assert.deepEqual(ids({query:'  架空cs  '}), [5,6,7]);
// Filters combine with each other and with the name search.
assert.deepEqual(ids({types:['BS','CS'], subscription:'unknown'}), [2,4,5,7]);
assert.deepEqual(ids({types:['BS','CS'], subscription:'unknown', reception:'unknown', enabled:'on'}), [2,5]);
assert.deepEqual(ids({types:['BS','CS'], subscription:'unknown', query:'cs'}), [5,7]);
assert.deepEqual(ids({types:['GR'], subscription:'unknown'}), []);

// --- Scope: apply only to rows that are selected AND shown -----------------------------------------------
const scope = (filter, selected) => run(`(() => { const s = channelScope(state.channels, ${JSON.stringify({query:'', types:[], subscription:'', reception:'', enabled:'', ...filter})}, new Set(${JSON.stringify(selected)})); return {...s, visibleIds:[...s.visibleIds]}; })()`);
let s = scope({types:['BS']}, ['2','3','5','6','999']);        // 5, 6 are hidden by the filter; 999 does not exist
assert.deepEqual([s.total, s.shown, s.selected, s.applying, s.hidden], [8, 3, 4, 2, 2]);
assert.deepEqual(JSON.parse(JSON.stringify(s.applyIds)), ['2','3']);
assert.equal(run(`channelSummary(${JSON.stringify(s)})`), '全8局 · 表示中3局 · 選択中4局（表示中2局・非表示2局）');
assert(run(`channelWarning(${JSON.stringify(s)})`).includes('隠れている選択が2局'));
assert(run(`channelWarning(${JSON.stringify(s)})`).includes('表示中の選択2局だけ'));
assert.equal(run(`channelSubmitLabel(${JSON.stringify(s)})`), '表示中の選択2局に適用');
s = scope({types:['GR']}, ['2','3']);                         // everything selected is hidden: nothing can be applied
assert.equal(s.applying, 0); assert.equal(s.hidden, 2);
assert(run(`channelSubmitLabel(${JSON.stringify(s)})`).includes('選択してください'));

// --- Completion scenario: unconfirmed BS/CS only -> select all shown -> "subscribed" -------------------------
const done = scope({types:['BS','CS'], subscription:'unknown'}, ['2','4','5','7']);
assert.deepEqual(JSON.parse(JSON.stringify(done.applyIds)), ['2','4','5','7']);
const confirmation = run(`channelConfirmation(${JSON.stringify(done)}, {subscription:'subscribed'})`);
assert(confirmation.includes('表示中の選択4局') && confirmation.includes('契約状態を「契約あり」') && !confirmation.includes('隠れている'));
const withHidden = run(`channelConfirmation(${JSON.stringify(scope({types:['BS']}, ['2','5']))}, {subscription:'subscribed', included:false})`);
assert(withHidden.includes('表示中の選択1局') && withHidden.includes('録画対象を「無効」') && withHidden.includes('隠れている選択1局は変更されません'));

// --- Rendered form ----------------------------------------------------------------------------------------
ctx.channelFilter = run('channelFilterDefaults()');
run("channelSelected = new Set(['2','5'])");
let html = run('channels()');
assert(!/\sstyle=/.test(html), 'inline style attributes are blocked by the CSP');
for (const text of ['表示中をすべて選択', '選択解除', '絞り込みをリセット', '種別（複数選択可）', '契約状態で絞り込む', '受信状態で絞り込む', '有効・無効で絞り込む', 'チャンネル名で絞り込む', 'その他'])
  assert(html.includes(text), text);
for (const type of ['GR', 'BS', 'CS']) assert(html.includes(`name="filter-type" value="${type}"`));
assert(html.includes('全8局 · 表示中8局 · 選択中2局（表示中2局・非表示0局）'));
assert(html.includes('data-channel-warning role="alert" hidden'));
assert(html.includes('表示中の選択2局に適用') && !/data-channel-submit disabled/.test(html));
assert(/data-channel-id="2" ><input id="channel-2" name="selected" value="2" type="checkbox" checked>/.test(html));
// A filter that hides selected rows renders them hidden and shows the warning.
run("channelFilter = {query:'', types:['BS'], subscription:'', reception:'', enabled:''}");
html = run('channels()');
assert(/data-channel-id="5" hidden>/.test(html) && /data-channel-id="2" >/.test(html));
assert(!html.includes('data-channel-warning role="alert" hidden'));
assert(html.includes('隠れている選択が1局あります'));
run("channelSelected = new Set(); channelFilter = {query:'', types:['GR'], subscription:'unknown', reception:'', enabled:''}");
html = run('channels()');
assert(/data-channel-submit disabled>/.test(html) && html.includes('適用するチャンネルを選択してください'));
assert(!/data-channel-empty hidden/.test(html), 'empty-result message shows when no channel matches');
assert(html.includes('受信 受信可') && !html.includes('受信 auto'), 'an "auto" policy shows the synced reception');
ctx.state = {channels:[]};
assert(run('channels()').includes('同期後にチャンネルが表示されます'));
ctx.state = {channels:rows};

// --- Fake DOM: filter events, bulk buttons ------------------------------------------------------------------
const element = (props = {}) => ({hidden:false, textContent:'', disabled:false, ...props});
const rowEls = rows.map(row => { const input = {checked:false}; return element({dataset:{channelId:String(row.id)}, input, querySelector: () => input}); });
const warningText = element(), warning = element({querySelector: () => warningText});
const els = {'[data-channel-summary]':element(), '[data-channel-warning]':warning, '[data-channel-empty]':element(), '[data-channel-submit]':element()};
const form = {querySelectorAll: () => rowEls, querySelector: selector => els[selector], closest: () => form};
const fields = {};
ctx.form = form;
ctx.FormData = class { constructor() {} get(name) { return fields[name] ?? null; } getAll(name) { return [].concat(fields[name] ?? []); } };
const visible = () => rowEls.filter(el => !el.hidden).map(el => el.dataset.channelId);
const checked = () => rowEls.filter(el => el.input.checked).map(el => el.dataset.channelId);
const fire = (name, value, checkedState) => ctx.__event = {target:{name, value, checked:checkedState, closest: () => form}};
run("channelFilter = channelFilterDefaults(); channelSelected = new Set();");

Object.assign(fields, {'filter-type':['BS','CS'], 'filter-subscription':'unknown'});
fire('filter-subscription', 'unknown'); assert.equal(run('channelEvent(__event)'), true);
assert.deepEqual(visible(), ['2','4','5','7','8'].filter(id => id !== '8'));
assert.equal(els['[data-channel-summary]'].textContent, '全8局 · 表示中4局 · 選択中0局（表示中0局・非表示0局）');
assert.equal(els['[data-channel-submit]'].disabled, true);
// 表示中をすべて選択
run("channelAction('channel-select-visible', form)");
assert.deepEqual(checked(), ['2','4','5','7']);
assert.equal(els['[data-channel-submit]'].disabled, false);
assert.equal(els['[data-channel-submit]'].textContent, '表示中の選択4局に適用');
assert.equal(warning.hidden, true);
// Narrow the filter: the two selections that disappear are counted as hidden, not applied.
Object.assign(fields, {'filter-type':['CS']});
fire('filter-type', 'CS'); run('channelEvent(__event)');
assert.deepEqual(visible(), ['5','7']);
assert.equal(els['[data-channel-submit]'].textContent, '表示中の選択2局に適用');
assert.equal(warning.hidden, false);
assert(warningText.textContent.includes('隠れている選択が2局'));
assert.deepEqual(JSON.parse(JSON.stringify(run('channelScope().applyIds'))), ['5','7']);
// 隠れた選択を解除 keeps only the shown ones; 選択解除 clears everything.
run("channelAction('channel-clear-hidden', form)");
assert.deepEqual(checked(), ['5','7']); assert.equal(warning.hidden, true);
Object.assign(fields, {'filter-type':['BS']});
fire('filter-type', 'BS'); run('channelEvent(__event)');
assert.equal(els['[data-channel-submit]'].disabled, true); assert.equal(warning.hidden, false);
run("channelAction('channel-clear', form)");
assert.deepEqual(checked(), []); assert.equal(run('channelSelected.size'), 0);
// Manual (un)ticking of one row updates the selection and the counts.
fire('selected', '2', true); run('channelEvent(__event)');
assert.equal(els['[data-channel-summary]'].textContent, '全8局 · 表示中3局 · 選択中1局（表示中1局・非表示0局）'.replace('表示中3局', `表示中${visible().length}局`));
fire('selected', '2', false); run('channelEvent(__event)');
assert.equal(run('channelSelected.size'), 0);
// Name search combines with the other filters; events outside the channel form are ignored.
Object.assign(fields, {'filter-type':['BS','CS'], query:'cs1'});
fire('query', 'cs1'); run('channelEvent(__event)');
assert.deepEqual(visible(), ['5']);
ctx.__event = {target:{name:'query', closest: () => null}};
assert.equal(run('channelEvent(__event)'), false);

// --- Source-level guards ------------------------------------------------------------------------------------
const submit = cut("case 'channels': {", "case 'settings': {");
assert(submit.includes('scope.applyIds') && !submit.includes('chosen()'), 'channel apply must use selected-and-shown ids only');
assert(submit.includes('channelConfirmation(scope, fields)'), 'channel apply asks for confirmation with the count');
assert(source.includes("action.startsWith('channel-')") && source.includes("content.addEventListener('change', channelEvent)"));
assert(!/data-search="\$\{escape\(row\.name\)\}"/.test(cut('function channelRow(', 'function channels()')), 'channel rows are filtered by channelMatches, not the generic search');

// --- Login mode, accounts and the login-off notice -----------------------------------------------------------
const info = extra => { ctx.authInfo = {sessions:[{id:'safe-id', current:true, created_at:1, expires_at:2, user:null}], password_change_available:true, ...extra}; return run('securitySettings()'); };
ctx.when = value => String(value);
let sharedMode = info({login_enabled:true, mode:'password', users:[]});
assert(sharedMode.includes('data-form="login-off"') && sharedMode.includes('data-form="user-add"') && sharedMode.includes('data-form="password"'));
assert(sharedMode.includes('最初のユーザーを登録すると') && sharedMode.includes('共通のパスワードではログインできなくなります'));
assert(sharedMode.includes('data-form="revoke-session"') && sharedMode.includes('autocomplete="username"') && sharedMode.includes('id="user-confirm"'));
assert(!sharedMode.includes('data-form="user-delete"') && !sharedMode.includes('data-form="login-on"'));

const usersMode = info({login_enabled:true, mode:'users', current_user:'ken', password_change_available:true,
  users:[{login:'ken', created_at:1, current:true}, {login:'<img src=x>', created_at:2, current:false}],
  sessions:[{id:'a', current:true, created_at:1, expires_at:2, user:'ken'}]});
assert(usersMode.includes('ログイン中のユーザー: <strong>ken</strong>') && usersMode.includes('ユーザー「ken」のパスワードを変更します'));
assert.equal((usersMode.match(/data-form="user-delete"/g) || []).length, 1, 'the signed-in user cannot delete themselves');
assert.equal((usersMode.match(/data-form="user-password"/g) || []).length, 2);
assert(!usersMode.includes('<img src=x>') && usersMode.includes('&lt;img src=x&gt;'), 'user IDs are escaped');
assert(!usersMode.includes('最初のユーザーを登録すると'), 'the shared-password migration note only shows before the first account');
assert(!/arms-scrypt|"password":/.test(usersMode));
const damaged = info({login_enabled:true, mode:'users', users:[{login:'ken', created_at:1, current:true}], password_change_available:false, current_user:'ken'});
assert(damaged.includes('認証設定ファイルを読み込めない') && !damaged.includes('ADMIN_PASSWORD_FILE'));

// With the login off, the password and session panels are not shown; accounts can still be managed.
const openMode = info({login_enabled:false, mode:'open', current_user:null, users:[{login:'ken', created_at:1, current:false}], password_change_available:false, sessions:[]});
assert(openMode.includes('ログインはオフです') && openMode.includes('data-form="login-on"') && openMode.includes('ユーザーのIDとパスワード'));
assert(!openMode.includes('data-form="password"') && !openMode.includes('data-form="revoke-session"') && !openMode.includes('ログイン中のセッション'));
assert(!openMode.includes('data-form="login-off"') && !openMode.includes('id="user-confirm"'));
assert(openMode.includes('data-form="user-add"') && openMode.includes('data-form="user-delete"'), 'accounts stay manageable while the login is off');
assert(info({login_enabled:false, mode:'open', users:[], sessions:[]}).includes('共通のパスワード'));
// Old payloads without the new fields behave as before (login on, shared password).
ctx.authInfo = {password_change_available:true, sessions:[{id:'safe-id', current:true, created_at:1, expires_at:2}]};
assert(run('securitySettings()').includes('data-form="password"'));

// Login form: ID field only when accounts exist; banner only while the login is off.
const loginSandbox = vm.createContext({clearTimeout, authMode:'password', poll:null, csrf:'x', panel:(a, b) => b, title:{}, tabs:{}, logout:{}, authBanner:{}, content:{}});
vm.runInContext(cut('function loginForm()', 'async function showLogin()'), loginSandbox);
vm.runInContext('loginForm()', loginSandbox);
assert(!loginSandbox.content.innerHTML.includes('name="login"') && loginSandbox.content.innerHTML.includes('name="password"'));
vm.runInContext("authMode = 'users'; loginForm()", loginSandbox);
assert(loginSandbox.content.innerHTML.includes('name="login"') && loginSandbox.content.innerHTML.includes('autocomplete="username"'));
assert(loginSandbox.authBanner.hidden === true && loginSandbox.logout.hidden === true);
assert(source.includes("logout.hidden = open") && source.includes("authBanner.hidden = !open"));
const html5 = fs.readFileSync('arms/web/manage.html', 'utf8');
assert(html5.includes('id="manage-auth-banner"') && /id="manage-auth-banner"[^>]*hidden/.test(html5) && !/\sstyle=/.test(html5));
assert(fs.readFileSync('arms/web/vocab.js', 'utf8').includes("user_add:'ユーザーを登録'"));
console.log('UX Phase I channel filter, bulk selection and account regression checks passed');
