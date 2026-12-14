'use strict';

const content = document.querySelector('#manage-content');
const message = document.querySelector('#manage-message');
const tabs = document.querySelector('#manage-tabs');
const title = document.querySelector('#manage-title');
const theme = document.querySelector('#theme');
const logout = document.querySelector('#logout');
const authBanner = document.querySelector('#manage-auth-banner');
const scheme = window.matchMedia('(prefers-color-scheme: dark)');
document.documentElement.dataset.theme = localStorage.getItem('arm-theme') || (scheme.matches ? 'dark' : 'light');
theme.addEventListener('click', () => {
  const next = document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark';
  document.documentElement.dataset.theme = next;
  localStorage.setItem('arm-theme', next);
});
const tabNames = {monitor:'ホーム',library:'作品',recordings:'録画',archive:'録画ライブラリ',review:'確認',settings:'設定'};
const preferenceNames = policyNames;
let authInfo = {sessions:[]}, authMode = 'password', csrf = '', state = null, tab = 'monitor', poll = null, channelFocus = null;
const escape = value => String(value ?? '').replace(/[&<>"']/g, ch => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'})[ch]);
const jst = new Intl.DateTimeFormat('ja-JP', {timeZone:'Asia/Tokyo',month:'numeric',day:'numeric',
  weekday:'short',hour:'2-digit',minute:'2-digit',hourCycle:'h23'});
const when = value => {
  const date = new Date(value);
  return value && !Number.isNaN(date.getTime()) ? jst.format(date) : '未確認';
};
const notify = (text, error = false, busy = false) => { message.textContent = text; message.dataset.error = error; message.dataset.busy = busy; };
const status = value => ({
  'dry-run':'プレビューのみ（予約は書き込みません）',trial:'試験運用（承認済みの枠を予約します）',auto:'自動録画（対象の枠を自動で予約します）',running:'処理中',done:'完了',error:'エラー',
  started_or_past:'放送開始済み・過去の放送', excluded:'録画対象外（アニメ以外・情報番組等）', other:'アニメ対象外', anime:'判定未完了', candidate:'録画候補',alternative:'代替放送枠',reserved:'予約済み',recorded:'録画完了（変換前）',
  recording:'録画中',encoding:'変換中',collected:'収録済み',completed:'収録済み',review:'確認待ち',
  failed:'録画失敗',waiting_rerun:'再放送待ち',operator_review:'話数の確認待ち',
  operator_excluded:'録画対象外',access_review:'受信・契約の確認待ち',channel_excluded:'チャンネル対象外',
  available:'受信可', unavailable:'受信不可', unknown:'未確認', free:'無料',subscribed:'契約あり',unsubscribed:'契約なし',
  confirmed:'確認済み',uncertain:'予約結果未確認',cancelled:'取消済み',
})[value] || value;
const recording = value => ({uncollected:'未収録',reserved:'予約済み',recording:'録画中',success:'録画完了',failed:'録画失敗',corrupt:'ファイル破損',deleted:'意図的削除',review:'確認待ち'})[value] || value;
const encoding = value => ({not_started:'未実施',queued:'待機中',running:'変換中',success:'変換成功',failed:'変換失敗',cancelled:'変換取消',not_applicable:'対象外'})[value] || value;
const panel = (title, body, cls = 'tone-sky', icon = ({recordings:'🎬',review:'🔎',settings:'⚙️',library:'📚'})[tab] || '✨') => `<section class="card manage-panel ${icon ? 'fun-card ' : ''}${cls}"><h2>${icon ? `<span class="fun-icon" aria-hidden="true">${icon}</span>` : ''}${escape(title)}</h2>${body}</section>`;
const button = (title, action, disabled = false) => `<button type="button" data-action="${action}" ${disabled ? 'disabled' : ''}>${escape(title)}</button>`;
const select = (name, label, options, current = '') => `<label>${label}<select name="${name}">${options.map(([v,t]) =>
  `<option value="${escape(v)}" ${v === current ? 'selected' : ''}>${escape(t)}</option>`).join('')}</select></label>`;
const input = (name, title, value = '', type = 'text', attrs = '') => `<label>${title}<input name="${name}" type="${type}" value="${escape(value)}"${attrs ? ` ${attrs}` : ''}></label>`;

async function api(path, payload) {
  const response = await fetch('/admin/' + path, payload === undefined ? {cache:'no-store'} : {
    method:'POST', headers:{'Content-Type':'application/json','X-ARMs-CSRF':csrf}, body:JSON.stringify(payload)
  });
  const data = await response.json();
  if (!response.ok) {
    if (response.status === 401 && path !== 'login') await showLogin();
    const error = new Error(typeof data.detail === 'string' ? data.detail : '入力内容を確認してください。');
    error.status = response.status;
    error.outcome = data.outcome;
    throw error;
  }
  return data;
}

function loginForm() {
  clearTimeout(poll);
  csrf = '';
  title.textContent = 'ARMs';
  tabs.hidden = logout.hidden = authBanner.hidden = true;
  const account = authMode === 'users' ? '<label>ユーザーID<input name="login" required maxlength="64" autocomplete="username" autocapitalize="none" spellcheck="false"></label>' : '';
  content.innerHTML = panel('管理者ログイン', `<form class="manage-form" data-form="login">${account}<label>パスワード<input name="password" type="password" required autocomplete="current-password"></label><div><button type="submit">ログイン</button></div></form>`);
}
// The login form depends on the current mode (shared password or ID and password); ask the server which one applies.
async function showLogin() {
  try { authMode = (await (await fetch('/admin/session', {cache:'no-store'})).json()).mode || authMode; } catch { /* keep the last known mode */ }
  loginForm();
}
// After a login change the session is new: pick up the open-mode token or return to the login form.
async function resume(text) {
  const session = await api('session');
  authMode = session.mode || authMode;
  if (!session.authenticated) { loginForm(); notify(text); return; }
  csrf = session.csrf;
  await load();
  notify(text);
}

async function load() {
  clearTimeout(poll);
  const next = await api('state');
  authInfo = await api('sessions');
  authMode = authInfo.mode || authMode;
  if (!state || next.revision >= state.revision) state = next;
  const open = authInfo.login_enabled === false;
  tabs.hidden = false;
  logout.hidden = open;
  authBanner.hidden = !open;
  render();
  if (state.job.status === 'running') poll = setTimeout(checkJob, 1200);
}

async function checkJob() {
  try {
    const next = await api('state');
    if (next.job.status === 'running') {
      poll = setTimeout(checkJob, 1200);
      return;
    }
    if (state && next.revision < state.revision) return;
    state = next;
    const job = state.job;
    const count = job.result?.booking?.submitted?.filter(row => row.state === 'reserved').length;
    if (job.status === 'error') notify(job.error, true);
    else if (job.operation === 'dry-run') {
      const found = state.broadcasts.filter(row => row.simulation?.state === 'selected').length;
      notify(state.preview?.status === 'tuners_unavailable' ? 'プレビューが完了しました。チューナー情報を取得できず、予約される予定は選べませんでした。' : `プレビューが完了しました。予約される予定は${found}件です（予約は書き込まれていません）。`);
    } else if (job.operation === 'approve') notify(count ? `録画予約を${count}件作成しました。` : '新規予約はありません。ホームで判定を確認できます。');
    render();
    if (job.operation === 'dry-run' && tab === 'monitor') document.querySelector('[data-preview-result]')?.scrollIntoView({block:'start', behavior:'smooth'});
  } catch (error) {
    notify(error.message, true);
  }
}

function render() {
  for (const control of tabs.querySelectorAll('button')) control.setAttribute('aria-current', control.dataset.tab === tab);
  title.textContent = tabNames[tab];
  content.dataset.screen = tab;
  if (tab === 'library') return workLibrary.mount();
  if (tab === 'archive') return recordedLibrary.mount();
  content.innerHTML = ({monitor, recordings, review, settings})[tab]();
  // Arriving from a "set up this channel" link keeps the channel list filtered, even if a background reload redraws the tab.
  const query = tab === 'settings' && channelFocus ? content.querySelector('#channel-settings input[name=query]') : null;
  if (query) { query.value = channelFocus; query.dispatchEvent(new Event('input', {bubbles:true})); }
}

const autoFields = {
  AUTO_HORIZON_HOURS:'予約対象期間（時間）', AUTO_DAILY_COUNT:'1日の録画上限（件）',
  AUTO_DAILY_MINUTES:'1日の録画時間上限（分）', AUTO_DAILY_TS_GB:'1日の推定TS上限（GB）',
  AUTO_QUEUE_LIMIT:'待機・変換中の上限（件）', AUTO_MIN_FREE_GB:'最低空き容量（GB）',
  AUTO_MIN_FREE_PERCENT:'最低空き容量（総容量の％）',
};
const holdReasons = {
  emergency_stop:'予約停止中', discord_paused:'Discordで一時停止中', auto_disabled:'自動録画オフ', worker_monitor_missing:'ワーカー監視が未設定',
  worker_monitor_invalid:'監視結果を確認できません', worker_monitor_stale:'監視結果の期限切れ',
  worker_nfs_unavailable:'NFS異常', worker_not_running:'ワーカー停止',
  worker_unhealthy:'ワーカーまたはVAAPI異常', encode_failed:'エンコード異常',
  pending_not_picked_up:'キュー滞留', working_not_progressing:'変換進捗の停止',
  storage_low:'NAS空き容量不足', storage_unavailable_or_low:'NAS接続または空き容量不足',
  worker_queue_limit:'待機・変換中の上限', outside_booking_horizon:'予約対象期間外',
  daily_recording_count:'日別の件数上限', daily_recording_duration:'日別の録画時間上限',
  daily_ts_capacity:'日別の推定TS上限',
  identity_requires_review:'話数・作品の確認待ち', channel_unavailable:'受信・契約が未確認', too_close_to_start:'放送開始まで時間がない',
  existing_episode:'同じ話が予約・収録済み', tuner_or_schedule_conflict:'チューナーの空きがない（他の予約と重なる）',
};

function autoSafety(safety) {
  if (!safety) return '';
  const {monitor, limits, days, last_booking: booking} = safety;
  const reasons = [...new Set([booking.gate, ...Object.values(booking.skipped || {})])]
    .filter(reason => holdReasons[reason]).map(reason => holdReasons[reason]);
  const amount = (value, divisor) => value == null ? '不明' : (value / divisor).toFixed(2);
  return panel('自動録画の安全制御', `
    <p>新規予約 ${safety.reason ? '保留' : '許可（候補ごとに上限を確認）'}</p>
    <p>保留理由 ${escape(holdReasons[safety.reason] || 'なし')}</p>
    <p>ワーカー ${monitor.worker === 'running' ? '稼働中' : monitor.worker ? '停止' : '未確認'} · 待機 ${escape(monitor.pending ?? '不明')}件 · 変換中 ${escape(monitor.working ?? '不明')}件</p>
    <p>監視更新 ${escape(when(monitor.checked_at))}${monitor.reason === "worker_monitor_stale" ? "（期限切れ）" : ""} · NAS空き ${escape(gib(monitor.free_bytes, 1))}</p>
    ${reasons.length ? `<p>最終同期の保留理由 ${escape(reasons.join('・'))}</p>` : ''}
    <div class="manage-list">${Object.entries(days).map(([day,row]) => `<div class="manage-row">
      <strong>${escape(day)}（JST）</strong><small>${row.count} / ${limits.AUTO_DAILY_COUNT}件 ·
      ${amount(row.duration_ms,60000)} / ${limits.AUTO_DAILY_MINUTES}分 ·
      ${amount(row.ts_bytes,1e9)} / ${limits.AUTO_DAILY_TS_GB} GB（上限と同じ単位: 10億バイト）</small></div>`).join('')}</div>`, 'tone-coral wide', '🛡️');
}

function monitor() {
  const job = state.job;
  const enabled = state.settings.MODE === 'auto' && !state.stopped && state.can_auto && !state.settings.DISCORD_PAUSED;
  const next = state.next_recording;
  const context = {now:new Date(), holdReasons, subscriptionLabel};
  const view = homeDashboard;
  return '<div class="manage-home fun-home">' + view.hero(state, context) + view.kpis(state, context) + panel('自動録画',
    `<p class="manage-state"><strong>${enabled ? 'オン' : 'オフ'}</strong>
     ${state.auto_safety.reason && (enabled || state.settings.DISCORD_PAUSED) ? escape(holdReasons[state.auto_safety.reason] || '新規予約を保留中') : ''}</p>
     <div class="manage-actions">${enabled ? button('自動録画を停止', 'stop') : button('自動録画を開始', 'start-auto', !state.can_auto || !state.can_book)}
     ${button('録画予定のプレビュー', 'dry-run', job.status === 'running')}${button('最新情報に更新', 'sync', job.status === 'running')}</div>`, 'tone-mint', '🤖') +
    panel('次の録画', `<p>${next ? escape([episodeName(next.name),next.channel,when(next.start_at)].filter(Boolean).join(' · ')) : '予定なし'}</p>
       <p class="sub">最終同期 ${escape(state.last_sync ? when(state.last_sync) : '未同期')}</p>`, 'tone-sun', '⏭️') +
    view.previewPanel(state, context) + view.schedulePanel(state, context) + view.resultsPanel(state) +
    view.capacityPanel(state) + view.storagePanel(state) + view.encodingPanel(state) + view.serverPanel(state) + view.channelsPanel(state, context) +
    autoSafety(state.auto_safety) +
    (job.status !== 'idle' ? panel('最新の処理', `<p>${escape(status(job.status))}</p>${job.error ? `<p>${escape(job.error)}</p>` : ''}`, 'tone-sky', '🧾') : '') + '</div>';
}

// A list row shows only name, channel, time and state; identification and evidence sit behind a disclosure.
function rowLabel(row) {
  return `<strong class="row-name">${escape(episodeName(row.name))}</strong><small>${escape(row.channel)} · ${escape(when(row.start_at))} · ${escape(status(row.decision))}</small>`;
}
function rowDetail(row, extra = []) {
  const lines = [`識別 ${row.identity.title || '作品名未確定'} · ${row.identity.episode ? `第${row.identity.episode}話` : '話数未確定'}`,
    row.evidence?.length ? [...new Set(row.evidence)].map(reasonText).join(' · ') : '',
    row.preference ? `録画方針 ${preferenceNames[row.preference.value] || row.preference.value} · ${reasonText(row.preference.reason)}` : '',
    row.simulation?.state === 'selected' ? 'プレビューで選択' : '',
    row.simulation?.reason ? `保留 ${holdReasons[row.simulation.reason] || row.simulation.reason}` : '',
    row.primary_id ? `主枠 #${row.primary_id}` : '', ...extra].filter(Boolean);
  return `<details class="row-detail"><summary>判定の根拠</summary>${lines.map(line => `<small>${escape(line)}</small>`).join('')}</details>`;
}

// A recording only counts as verified once its files were checked; until then it is "完了（未検証）".
const bookingResult = row => row.recording_state === 'success' && !completionBasis(row).verified ? '録画完了（未検証）' : recording(row.recording_state);

function recordings() {
  const options = state.broadcasts.map(row => `<div class="manage-row ${['candidate','alternative'].includes(row.decision) ? 'selectable' : 'unselectable'}" data-pid="${escape(row.program_id)}" data-search="${escape(episodeName(row.name))}"><input id="select-${escape(row.program_id)}" name="selected" value="${row.program_id}" type="checkbox" aria-label="${escape(episodeName(row.name))}" ${['candidate','alternative'].includes(row.decision) ? '' : 'disabled'}><div class="row-body"><label for="select-${escape(row.program_id)}">${rowLabel(row)}</label>${['candidate','alternative'].includes(row.decision) ? '' : `<small class="selection-reason">${escape(status(row.decision) || '状態未確認')}のため選択できません</small>${accessHint(row)}`}${rowDetail(row)}</div></div>`).join('');
  return panel('候補・代替放送枠・重複判定', `<form class="manage-form" data-form="approve">
      ${input('query','番組名で絞り込む','','search')}
      <div class="manage-list">${options || '同期後に候補が表示されます。'}</div>
      ${state.run && state.revision !== state.synced_revision ? '<p class="sub">変更を反映するにはホームで最新EPGと同期してください。</p>' : ''}
      <div class="manage-actions"><button type="submit" ${state.can_book && !state.stopped && state.revision === state.synced_revision ? '' : 'disabled'}>選択した放送枠を予約承認</button>${button('作品・話数の判定を修正', 'to-library')}</div></form>`) +
    panel('ARMsの予約と録画結果', state.bookings.map(row => `<div class="manage-row"><div><strong>${escape(episodeName(row.name))}</strong><small>${escape(bookingResult(row))} · ${escape(encoding(row.encoding_state))} · 予約 #${escape(row.reserve_id || '未確定')}</small>
      ${row.recording_state === 'success' ? `<small>完了の根拠 ${escape(completionBasis(row).text)}</small>` : ''}
      ${row.ts_bytes || row.mp4_bytes || row.qnap_worker ? `<small>TS ${escape(gib(row.ts_bytes))}${row.ts_integrity_verified === true ? '（確認済み）' : ''} · MP4 ${escape(gib(row.mp4_bytes))}</small>` : ''}
      <div class="manage-actions">${row.state === 'reserved' && state.can_book && state.stopped && row.reserve_id ? button('予約を取り消す', 'cancel-' + row.reserve_id) : ''}
      ${['failed','corrupt'].includes(row.recording_state) && row.reserve_id ? button('再収集を指定', 'retry-' + row.reserve_id) : ''}
      ${row.recording_state === 'review' && row.reserve_id && !row.ts_bytes && !row.mp4_bytes ? button('意図的削除として記録', 'deleted-' + row.reserve_id) : ''}</div></div></div>`).join('') || '台帳に結果がありません。');
}

// Rows waiting for reception/contract confirmation point to the channel settings where that is set.
function accessHint(row) {
  return row.decision === 'access_review' ? `<small class="access-hint">受信・契約が未確認の局です。契約ありなどの設定は<button type="button" class="link-button" data-action="to-channels" data-channel="${escape(row.channel || '')}">設定タブのチャンネル設定</button>で行えます。</small>` : '';
}

function review() {
  const items = state.broadcasts.filter(row => row.identity.confidence === 'low' ||
    ['operator_review','access_review'].includes(row.decision));
  const pending = (state.season || []).filter(row => row.state === 'unanswered');
  return panel('新作の録画方針', pending.map(row => `<div class="manage-row"><div><strong>${escape(row.title)}</strong>
    <small>${row.source === 'epg' ? 'EPGで検知' : '外部情報のみ · 受信未確認'} · ${escape(row.start ? when(row.start) : '放送予定未確認')}</small>
    <div class="manage-actions"><button type="button" data-review-work="${escape(row.work)}">作品を開く</button></div></div></div>`).join('') || '確認待ちの新作はありません。') +
    panel('識別・受信の確認', `<div class="manage-list">${items.map(row => `<div class="manage-row"><div class="row-body">
      ${rowLabel(row)}${accessHint(row)}${rowDetail(row)}</div></div>`).join('') || '確認待ちはありません。'}</div>
      <div class="manage-actions">${button('識別情報を修正','to-library')}</div>`);
}

function subscriptionLabel(row) {
  const subscription = row.policy?.subscription || row.subscription;
  const free = subscription === 'free' || (subscription === 'unknown' &&
    ((row.type || row.channel_type) === 'GR' || (row.observed_free > 0 && !row.observed_paid)));
  return free ? '無料' : subscription === 'subscribed' ? '契約あり' : subscription === 'unsubscribed' ? '契約なし' : '未確認';
}
// Channel list filters. Rows that fail a filter are hidden, and bulk selection and "apply" only ever reach rows that are
// both selected and shown, so a selection hidden by a filter is never changed by accident.
const channelTypeNames = [['GR','地デジ'],['BS','BS'],['CS','CS'],['other','その他']];
const channelFilterDefaults = () => ({query:'', types:[], subscription:'', reception:'', enabled:''});
let channelFilter = channelFilterDefaults(), channelSelected = new Set();
const channelTypeKey = row => ['GR','BS','CS'].includes(row.type) ? row.type : 'other';
const subscriptionKey = row => ({'無料':'free','契約あり':'subscribed','契約なし':'unsubscribed'})[subscriptionLabel(row)] || 'unknown';
// The stored policy is newer than the last sync's assessment, and "auto" means the synced value applies.
const channelReception = row => row.policy?.reception && row.policy.reception !== 'auto' ? row.policy.reception : (row.reception || 'unknown');
const channelEnabled = row => !row.policy?.excluded;
function channelMatches(row, filter) {
  const query = filter.query.trim().toLocaleLowerCase();
  return (!query || String(row.name ?? '').toLocaleLowerCase().includes(query))
    && (!filter.types.length || filter.types.includes(channelTypeKey(row)))
    && (!filter.subscription || subscriptionKey(row) === filter.subscription)
    && (!filter.reception || channelReception(row) === filter.reception)
    && (!filter.enabled || (filter.enabled === 'on') === channelEnabled(row));
}
function channelScope(rows = state.channels, filter = channelFilter, selected = channelSelected) {
  const visibleIds = new Set(rows.filter(row => channelMatches(row, filter)).map(row => String(row.id)));
  const known = new Set(rows.map(row => String(row.id)));
  const chosen = [...selected].filter(id => known.has(id));
  const applyIds = chosen.filter(id => visibleIds.has(id));
  return {total:rows.length, shown:visibleIds.size, selected:chosen.length, applying:applyIds.length,
    hidden:chosen.length - applyIds.length, applyIds, visibleIds};
}
const channelSummary = scope => `全${scope.total}局 · 表示中${scope.shown}局 · 選択中${scope.selected}局（表示中${scope.applying}局・非表示${scope.hidden}局）`;
const channelWarning = scope => `フィルターで隠れている選択が${scope.hidden}局あります。適用されるのは表示中の選択${scope.applying}局だけです。`;
const channelSubmitLabel = scope => scope.applying ? `表示中の選択${scope.applying}局に適用` : '適用するチャンネルを選択してください';
function channelRow(row, visible, picked) {
  const id = String(row.id), p = row.policy || {};
  return `<div class="manage-row" data-channel-id="${escape(id)}" ${visible ? '' : 'hidden'}><input id="channel-${escape(id)}" name="selected" value="${escape(id)}" type="checkbox" ${picked ? 'checked' : ''}><div class="row-body"><label for="channel-${escape(id)}"><strong>${escape(row.name)}</strong>
      <small>${escape(row.type)} · ${p.excluded ? '無効' : '有効'} · 受信 ${escape(status(channelReception(row)))} · 契約 ${escape(subscriptionLabel(row))} · 実視聴 ${escape(status(p.viewing || 'unknown'))}</small></label></div></div>`;
}
function channels() {
  const f = channelFilter, rows = state.channels;
  const known = new Set(rows.map(row => String(row.id)));
  channelSelected = new Set([...channelSelected].filter(id => known.has(id)));
  const scope = channelScope();
  const types = channelTypeNames.filter(([key]) => key !== 'other' || rows.some(row => channelTypeKey(row) === 'other'));
  const all = ['','すべて'];
  const unchanged = ['','変更しない'];
  return panel('チャンネルを選択して設定', `<form class="manage-form" data-form="channels">
      <fieldset class="channel-types"><legend>種別（複数選択可）</legend>${types.map(([key, name]) =>
        `<label class="channel-chip"><input name="filter-type" value="${key}" type="checkbox" ${f.types.includes(key) ? 'checked' : ''}> ${name}</label>`).join('')}</fieldset>
      <div class="manage-fields">${select('filter-subscription','契約状態で絞り込む',[all,['unknown','未確認'],['subscribed','契約あり'],['unsubscribed','契約なし'],['free','無料']],f.subscription)}
      ${select('filter-reception','受信状態で絞り込む',[all,['unknown','未確認'],['available','受信可'],['unavailable','受信不可']],f.reception)}
      ${select('filter-enabled','有効・無効で絞り込む',[all,['on','有効'],['off','無効']],f.enabled)}</div>
      ${input('query','チャンネル名で絞り込む',f.query,'search')}
      <div class="manage-actions channel-bulk"><button type="button" data-action="channel-select-visible">表示中をすべて選択</button>
        <button type="button" data-action="channel-clear">選択解除</button>
        <button type="button" data-action="channel-filter-reset">絞り込みをリセット</button></div>
      <p class="channel-summary" data-channel-summary role="status" aria-live="polite">${escape(channelSummary(scope))}</p>
      <p class="channel-warning" data-channel-warning role="alert" ${scope.hidden ? '' : 'hidden'}><span data-channel-warning-text>${escape(channelWarning(scope))}</span>
        <button type="button" data-action="channel-clear-hidden">隠れた選択を解除</button></p>
      <div class="manage-list">${rows.map(row => channelRow(row, scope.visibleIds.has(String(row.id)), channelSelected.has(String(row.id)))).join('')}
        <p class="channel-empty" data-channel-empty ${rows.length && !scope.shown ? '' : 'hidden'}>条件に合うチャンネルがありません。</p>
        ${rows.length ? '' : '<p>同期後にチャンネルが表示されます。</p>'}</div>
      <div class="manage-fields">${select('included','録画対象',[unchanged,['true','有効'],['false','無効']])}
      ${select('reception','受信状態',[unchanged,['auto','自動'],['available','受信可'],['unavailable','受信不可'],['unknown','未確認']])}
      ${select('subscription','契約状態',[unchanged,['subscribed','契約あり'],['unsubscribed','契約なし'],['unknown','未確認']])}
      ${select('viewing','実視聴確認',[unchanged,['confirmed','確認済み'],['failed','視聴不可'],['unknown','未確認']])}</div>
      <div><button type="submit" data-channel-submit ${scope.applying ? '' : 'disabled'}>${escape(channelSubmitLabel(scope))}</button></div></form>`);
}
function readChannelFilter(form) {
  const data = new FormData(form);
  channelFilter = {query:String(data.get('query') ?? ''), types:data.getAll('filter-type').map(String),
    subscription:String(data.get('filter-subscription') ?? ''), reception:String(data.get('filter-reception') ?? ''),
    enabled:String(data.get('filter-enabled') ?? '')};
}
// Re-evaluates visibility, checkboxes and the counts without redrawing, so typing and focus are not interrupted.
function refreshChannels(form) {
  const scope = channelScope();
  for (const row of form.querySelectorAll('[data-channel-id]')) {
    row.hidden = !scope.visibleIds.has(row.dataset.channelId);
    row.querySelector('input[name=selected]').checked = channelSelected.has(row.dataset.channelId);
  }
  form.querySelector('[data-channel-summary]').textContent = channelSummary(scope);
  const warning = form.querySelector('[data-channel-warning]');
  warning.hidden = !scope.hidden;
  warning.querySelector('[data-channel-warning-text]').textContent = channelWarning(scope);
  const empty = form.querySelector('[data-channel-empty]');
  if (empty) empty.hidden = !state.channels.length || scope.shown > 0;
  const submit = form.querySelector('[data-channel-submit]');
  submit.textContent = channelSubmitLabel(scope);
  submit.disabled = !scope.applying;
}
function channelEvent(event) {
  const form = event.target.closest?.('form[data-form=channels]');
  if (!form) return false;
  if (event.target.name === 'selected') {
    channelSelected[event.target.checked ? 'add' : 'delete'](event.target.value);
    refreshChannels(form);
  } else if (event.target.name === 'query' || event.target.name?.startsWith('filter-')) {
    readChannelFilter(form);
    refreshChannels(form);
  }
  return true;
}
function channelAction(action, form) {
  const scope = channelScope();
  if (action === 'channel-select-visible') for (const id of scope.visibleIds) channelSelected.add(id);
  else if (action === 'channel-clear') channelSelected.clear();
  else if (action === 'channel-clear-hidden') channelSelected = new Set(scope.applyIds);
  else if (action === 'channel-filter-reset') {
    channelFilter = channelFilterDefaults();
    form.closest('#channel-settings').innerHTML = channels();
    return;
  }
  refreshChannels(form);
}
// What the confirmation shows: the changes, how many channels they reach and how many hidden selections are left out.
function channelConfirmation(scope, fields) {
  const names = {reception:['受信状態', {auto:'自動',available:'受信可',unavailable:'受信不可',unknown:'未確認'}],
    subscription:['契約状態', {subscribed:'契約あり',unsubscribed:'契約なし',unknown:'未確認'}],
    viewing:['実視聴確認', {confirmed:'確認済み',failed:'視聴不可',unknown:'未確認'}]};
  const changes = Object.entries(names).filter(([key]) => fields[key]).map(([key, [label, values]]) => `${label}を「${values[fields[key]]}」`);
  if (typeof fields.included === 'boolean') changes.push(`録画対象を「${fields.included ? '有効' : '無効'}」`);
  return `表示中の選択${scope.applying}局に、${changes.join('、')}に変更します。` +
    (scope.hidden ? `\nフィルターで隠れている選択${scope.hidden}局は変更されません。` : '') + '\nよろしいですか？';
}

const notificationFields = {
  DISCORD_NOTIFY_PREMIERES:'新作の通知',
  DISCORD_NOTIFY_SUCCESS:'録画・変換成功の即時通知',
  DISCORD_NOTIFY_FAILURE:'録画・変換失敗の即時通知',
  DISCORD_NOTIFY_STORAGE:'容量の通知',
  DISCORD_NOTIFY_CAPACITY:'録画ストレージ使用率アラート',
  DISCORD_NOTIFY_INCIDENT:'障害の通知',
  DISCORD_NOTIFY_RECOVERY:'復旧の通知',
  DISCORD_NOTIFY_CONFLICT:'録画枠の競合確認の通知',
};

function securitySettings() {
  const on = authInfo.login_enabled !== false, mode = authInfo.mode || 'password', users = authInfo.users || [];
  const who = authInfo.current_user;
  const loginPanel = on ? panel('ログイン', `<p>ログインは有効です。${who ? `ログイン中のユーザー: <strong>${escape(who)}</strong>` : ''}</p>
    <form data-form="login-off" class="manage-form"><p>オフにすると、この管理画面のURLにアクセスできる人は誰でも、ログインなしで録画の設定や操作ができます。必要なときは、ここからオンに戻せます。</p>
    <label>現在のパスワード（確認用）<input name="current_password" type="password" required maxlength="512" autocomplete="current-password"></label>
    <button type="submit">ログインをオフにする</button></form>`, 'tone-sky', '🔐')
    : panel('ログイン', `<p><strong>ログインはオフです。</strong>この管理画面のURLにアクセスできる人は誰でも操作できます。</p>
    <form data-form="login-on" class="manage-form"><p>オンに戻すと、${users.length ? 'ユーザーのIDとパスワード' : '共通のパスワード'}でのログインが必要になります。</p>
    <button type="submit">ログインをオンに戻す</button></form>`, 'tone-sky', '🔓');
  const confirmField = on ? `<label>あなたの現在のパスワード（確認用）<input id="user-confirm" name="confirm_password" type="password" maxlength="512" autocomplete="current-password"></label>
    <p class="sub">ユーザーの登録・削除・パスワード再設定の前に、このパスワードを確認します。</p>` : '';
  const intro = mode === 'password'
    ? '<p>現在は共通のパスワードでログインしています。最初のユーザーを登録すると、IDとパスワードでのログインに切り替わり、共通のパスワードではログインできなくなります（登録した本人のログインは続き、他のログインは終了します）。</p>'
    : mode === 'users' ? '<p>登録したユーザーのIDとパスワードでログインします。ユーザーは全員、同じ管理権限を持ちます。</p>'
    : `<p>ログインがオフのため、確認用のパスワードなしで登録・削除できます。${users.length ? '' : '最初のユーザーを登録すると、ログインをオンにしたときにIDとパスワードが必要になります。'}</p>`;
  const list = users.map(user => `<div class="manage-row user-row"><div class="row-body"><strong>${escape(user.login)}</strong>${user.current ? '（ログイン中）' : ''}
      <small>登録 ${escape(when(user.created_at * 1000))}</small>
      <details class="row-detail"><summary>パスワードを再設定</summary><form data-form="user-password" class="manage-form"><input type="hidden" name="login" value="${escape(user.login)}">
      <label>新パスワード（16文字以上）<input name="new_password" type="password" required minlength="16" maxlength="512" autocomplete="new-password"></label>
      <button type="submit">再設定する</button></form></details></div>
      ${user.current && on ? '' : `<form data-form="user-delete" class="manage-form"><input type="hidden" name="login" value="${escape(user.login)}"><button type="submit">削除</button></form>`}</div>`).join('');
  const userPanel = panel('ユーザー管理', intro + confirmField + (list ? `<div class="manage-list">${list}</div>` : '<p>登録済みのユーザーはいません。</p>') +
    `<form data-form="user-add" class="manage-form"><div class="manage-fields">
    <label>ユーザーID（英数字と . _ - で3〜32文字）<input name="login" required minlength="3" maxlength="32" pattern="[A-Za-z0-9][A-Za-z0-9._\\-]{2,31}" autocomplete="username" autocapitalize="none" spellcheck="false"></label>
    <label>パスワード（16文字以上）<input name="password" type="password" required minlength="16" maxlength="512" autocomplete="new-password"></label></div>
    <button type="submit">ユーザーを登録</button></form>`, 'tone-sky', '👥');
  const passwordPanel = panel('パスワード変更', authInfo.password_change_available ? `<form data-form="password" class="manage-form">
    ${who ? `<p>ユーザー「${escape(who)}」のパスワードを変更します。</p>` : ''}
    <label>現在のパスワード<input name="current_password" type="password" required maxlength="512" autocomplete="current-password"></label>
    <label>新パスワード（16文字以上）<input name="new_password" type="password" required minlength="16" maxlength="512" autocomplete="new-password"></label>
    <p>変更後、このセッション以外はログアウトします。</p><button type="submit">パスワードを変更</button></form>` : mode === 'users'
      ? '<p>認証設定ファイルを読み込めないため、変更できません。</p>'
      : '<p>画面からの変更にはADMIN_PASSWORD_FILEでの起動と、保存先ディレクトリの書き込み権限が必要です。</p>');
  const sessionPanel = panel('ログイン中のセッション', (authInfo.sessions || []).map(row => `<form data-form="revoke-session" class="manage-form"><input type="hidden" name="id" value="${escape(row.id)}"><p>${row.current ? 'このセッション' : '他のセッション'}${row.user ? ` · ${escape(row.user)}` : ''} · ログイン ${escape(when(row.created_at * 1000))} · 有効期限 ${escape(when(row.expires_at * 1000))}</p><button type="submit">${row.current ? 'このセッションをログアウト' : '失効させる'}</button></form>`).join(''));
  // The password and the sessions only exist while the login is on.
  return loginPanel + userPanel + (on ? passwordPanel + sessionPanel : '');
}

function settings() {
  const s = state.settings;
  const binary = [['true','はい'],['false','いいえ']];
  const version = panel('ARMs', `<p>v${escape(state.version || '不明')}</p>`);
  const attrs = Object.entries(state.catalog?.attributes || {});
  return securitySettings() + panel('嗜好設定', `<form data-form="attribute" class="manage-form"><div class="manage-fields">
     ${select('kind','分類',[['genre','ジャンル'],['age','対象年齢']])}
     ${input('title','分類名')}${select('interest','録画方針',[['normal','普通'],['priority','優先'],['exclude','除外']])}</div>
     <button type="submit">嗜好を保存</button></form>
     <ul>${attrs.map(([name, value]) => `<li>${escape(name.slice(name.indexOf(':')+1))} · ${escape({priority:'優先',normal:'普通',exclude:'除外'}[value])}</li>`).join('')}</ul>`) +
    panel('Discordと容量の通知', `<form data-form="notice-settings" class="manage-form"><div class="manage-fields">
     ${Object.entries(notificationFields).map(([key,label]) =>
       select(key,label,[['true','有効'],['false','無効']],String(s[key]))).join('')}
     ${select('SEASON_REMINDER','初回放送前の再通知',[['true','有効'],['false','無効']],String(s.SEASON_REMINDER))}
     ${select('DISCORD_MORNING_ENABLED','毎朝の録画予定サマリー',[['true','有効'],['false','無効']],String(s.DISCORD_MORNING_ENABLED))}
     ${input('DISCORD_MORNING_TIME','朝サマリーの送信時刻',s.DISCORD_MORNING_TIME,'time')}
     ${select('DISCORD_MORNING_EMPTY','予定が0件の日も朝サマリーを送る',[['true','送る'],['false','送らない']],String(s.DISCORD_MORNING_EMPTY))}
     ${select('DISCORD_DAILY_ENABLED','毎日の録画レポート',[['true','有効'],['false','無効']],String(s.DISCORD_DAILY_ENABLED))}
     ${input('DISCORD_DAILY_TIME','日報の時刻',s.DISCORD_DAILY_TIME,'time')}
     ${input('DISCORD_TIMEZONE','タイムゾーン',s.DISCORD_TIMEZONE)}
     ${input('STORAGE_CAUTION_PERCENT','NASの容量注意（空き率・％）',s.STORAGE_CAUTION_PERCENT,'number')}
     ${input('STORAGE_WARNING_PERCENT','NASの容量警告（空き率・％）',s.STORAGE_WARNING_PERCENT,'number')}</div>
     <h3>録画ストレージの使用率アラート</h3>
     <p class="sub">EPGStationの録画ストレージを「使用率」（使った割合）で判定します。上の「NASの容量注意・容量警告」は「空き率」（残りの割合）で、別の設定です。</p>
     <div class="manage-fields">
     ${input('CAPACITY_WARNING_PERCENT','使用率の警告％',s.CAPACITY_WARNING_PERCENT,'number','min="1" max="99" step="1" required')}
     ${input('CAPACITY_DANGER_PERCENT','使用率の危険％',s.CAPACITY_DANGER_PERCENT,'number','min="1" max="99" step="1" required')}</div>
     <p class="sub">危険％は警告％より大きくしてください。同じレベルが続く間の通知は24時間に1回までです。より高いレベル（警告から危険）に上がったときは、下がって再び上がった場合もすぐに通知します。使用率が警告％を下回るとリセットします。</p>
     <button type="submit">通知設定を保存</button></form>`) +
    '<div id="channel-settings">' + channels() + '</div>' + version + '<details class="card"><summary>詳細設定と操作履歴</summary>' + panel('録画エンジンの設定', `<form data-form="settings" class="manage-form">
     <div class="manage-fields">${input('EPG_URL','EPGStation',s.EPG_URL,'url')}${input('MIRAKURUN_URL','Mirakurun',s.MIRAKURUN_URL,'url')}
     ${input('SCAN_INTERVAL','同期間隔（秒）',s.SCAN_INTERVAL,'number')}${input('ENCODE_PROFILE','エンコードプロファイル',s.ENCODE_PROFILE)}
     ${input('NAS','ストレージのマウント先',s.NAS)}${input('NAS_EXPORT','NFSのエクスポート名',s.NAS_EXPORT)}
     ${input('MIN_FREE_GIB','基本の空き容量下限（GiB）',s.MIN_FREE_GIB,'number')}${select('RETAIN_TS','元TSを保持',binary,String(s.RETAIN_TS))}
     ${select('DUPLICATES','重複の照合',[['balanced','話数と作品情報も参照'],['strict','一致の証拠がある組み合わせだけ']],s.DUPLICATES)}
     ${select('UNKNOWN_EPISODES','話数未確定',[['review-auto','候補に残し手動承認'],['allow','識別根拠が弱い番組も自動対象'],['review','確認待ちとして残す']],s.UNKNOWN_EPISODES)}
     ${select('RERUNS','再放送',[['include','含める'],['exclude','再放送表記のある番組を除外']],s.RERUNS)}
     ${select('NEW_ONLY','新作を優先（既知の旧作を除外）',binary,String(s.NEW_ONLY))}</div>
     <div class="manage-fields">${Object.entries(autoFields).map(([key,label]) => input(key,label,s[key],'number')).join('')}</div>
     <div class="manage-actions"><strong>録画対象の放送波</strong>${[['GR','地デジ'],['BS','BS'],['CS','CS']].map(([v,t]) => `<label><input name="wave" value="${v}" type="checkbox" ${s.CHANNEL_TYPES.includes(v) ? 'checked' : ''}> ${t}</label>`).join('')}</div>
     <p class="sub">接続先とマウント先はホストに設定した許可リストから選べます。</p>
     <div><button type="submit">設定を保存</button></div></form>`) +
    panel('運用詳細', `<form class="manage-form" data-form="mode"><div class="manage-actions">
      ${select('mode','運用モード',[['dry-run','プレビューのみ'],...(state.can_book ? [['trial','試験運用']] : []),...(state.can_book && state.can_auto ? [['auto','自動録画']] : [])],s.MODE)}
      <button type="submit">変更</button></div></form>
      <div class="manage-actions">${button('手動予約の停止を解除', 'resume-manual', !state.can_book || !state.stopped)}${button('新規予約を停止','stop')}</div>
      <div class="manage-list">${state.audit.map(row => `<div class="manage-row">${escape(row.at)} · ${escape(auditText(row.action))}</div>`).join('')}</div>`) + '</details>';
}

const bool = value => value === 'true';
async function mergeWork(work, target, candidate = false) {
  const pair = state.duplicate_candidates?.find(row => row.source.id === work && row.target.id === target);
  const recommended = candidate && work.startsWith('epg:') && target.startsWith('syoboi:') &&
    pair?.recommended === true && pair.exact === true;
  const reverse = work.startsWith('syoboi:') && !target.startsWith('syoboi:');
  const question = recommended ? '' :
    `${reverse ? '警告：しょぼいカレンダーから逆方向に統合します。' : ''}続編・別クール・別作品の可能性があります。話数が衝突すると録り逃しにつながります。統合先の明示方針を優先して統合しますか？`;
  return await send('merge', {work, target}, question);
}

// The control that started the current operation shows progress and stays disabled until it finishes.
let activeControl = null, inFlight = false;
const busyText = {merge:'統合しています…', unmerge:'統合を取り消しています…', approve:'予約を依頼しています…', cancel:'取り消しています…',
  settings:'保存しています…', channels:'保存しています…', mode:'変更しています…', start:'開始しています…', stop:'停止しています…'};
const doneText = {merge:'統合しました。', unmerge:'統合を取り消しました。', settings:'設定を保存しました。', channels:'チャンネル設定を保存しました。',
  mode:'運用モードを変更しました。', start:'設定を変更しました。', stop:'新規予約を停止しました。', retry:'再収集を指定しました。',
  'mark-deleted':'意図的削除として記録しました。', work:'作品の設定を保存しました。', episode:'話数の設定を保存しました。',
  preference:'録画方針を保存しました。', series:'シリーズを保存しました。', classify:'分類を保存しました。', attribute:'属性を保存しました。',
  correct:'識別情報を修正しました。', split:'作品を分離しました。'};

function showBusy(operation) {
  const text = busyText[operation] || '処理しています…';
  notify(text, false, true);
  const control = activeControl;
  if (!control) return () => {};
  const original = control.innerHTML;
  control.disabled = true;
  control.setAttribute('aria-busy', 'true');
  control.classList.add('is-busy');
  control.innerHTML = `<span class="spinner" aria-hidden="true"></span>${escape(text)}`;
  content.setAttribute('aria-busy', 'true');
  return () => {
    control.disabled = false;
    control.removeAttribute('aria-busy');
    control.classList.remove('is-busy');
    control.innerHTML = original;
    content.removeAttribute('aria-busy');
  };
}

// A merge is already stored when the API answers; show it at once and let a background reload confirm it.
function applyMerged(work, target, revision) {
  const pair = state.duplicate_candidates?.find(row => row.source.id === work && row.target.id === target);
  state.revision = revision ?? state.revision;
  state.duplicate_candidates = (state.duplicate_candidates || []).filter(row => row.source.id !== work && row.target.id !== work);
  state.merge_history = [...(state.merge_history || []), {source:work, target, source_title:pair?.source.title || work,
    target_title:pair?.target.title || target, at:new Date().toISOString(), active:true}];
  return state.duplicate_candidates.length;
}

async function send(operation, fields = {}, question = '') {
  if (question && !window.confirm(question)) return;
  if (inFlight) { notify('前の操作を処理しています。完了までお待ちください。', false, true); return; }
  inFlight = true;
  const restore = showBusy(operation);
  try {
    const result = await api('command', {operation, revision:state.revision, ...(state.run ? {run:state.run} : {}), ...fields});
    if (operation === 'merge') {
      const left = applyMerged(fields.work, fields.target, result?.revision);
      restore();
      notify(`${doneText.merge}（重複候補は残り${left}組）`);
      render();
      load().catch(error => notify(`統合は保存済みです。最新の状態を読み込めませんでした: ${error.message}`, true));
      return;
    }
    if (result?.status === 'running') notify('受け付けました。処理中です…', false, true);
    await load();
    if (result?.status !== 'running') notify(doneText[operation] || '反映しました。');
    return true;
  } finally {
    restore();
    inFlight = false;
  }
}

tabs.addEventListener('click', event => {
  const next = event.target.closest('button[data-tab]')?.dataset.tab;
  if (next && next !== tab) {
    tab = next;
    channelFocus = null;
    render();
    if (next === 'library' || next === 'review' || next === 'settings') load().catch(error => notify(error.message,true));
  }
});
document.addEventListener('visibilitychange', () => {
  if (!document.hidden && csrf && tab === 'library') load().catch(error => notify(error.message,true));
});
logout.addEventListener('click', async () => {
  try { await api('logout', {}); notify('ログアウトしました。'); loginForm(); }
  catch (error) { notify(error.message,true); }
});
content.addEventListener('change', channelEvent);
content.addEventListener('input', event => {
  if (channelEvent(event)) return;
  if (event.target.name !== 'query') return;
  const query = event.target.value.toLocaleLowerCase();
  const root = event.target.form || event.target.closest('[data-search-root]');
  if (!root) return;
  for (const row of root.querySelectorAll('[data-search]')) row.hidden = !row.dataset.search.toLocaleLowerCase().includes(query);
});
content.addEventListener('click', async event => {
  const programJump = event.target.closest('[data-jump-program]')?.dataset.jumpProgram;
  if (programJump) { tab = 'recordings'; render(); const row = [...content.querySelectorAll('[data-pid]')].find(el => el.dataset.pid === programJump); row?.scrollIntoView({block:'center'}); row?.classList.add('focus-target'); return; }
  const jump = event.target.closest('[data-tab-jump]')?.dataset.tabJump;
  if (jump) { tab = jump; render(); load().catch(error => notify(error.message,true)); return; }
  const reviewWork = event.target.closest('[data-review-work]')?.dataset.reviewWork;
  if (reviewWork) { tab = 'library'; render(); workLibrary.open(reviewWork); return; }
  const action = event.target.dataset.action;
  if (!action) return;
  if (action === 'to-channels') {
    channelFocus = event.target.dataset.channel || null;
    channelFilter = channelFilterDefaults();
    tab = 'settings'; render();
    content.querySelector('#channel-settings')?.scrollIntoView({block:'start'});
    return;
  }
  if (action.startsWith('channel-')) { channelAction(action, event.target.closest('form')); return; }
  activeControl = event.target.closest('button');
  try {
    if (action === 'to-library') { tab = 'library'; render(); return; }
    if (action === 'dry-run') { await send(action); document.querySelector('[data-preview-result]')?.scrollIntoView({block:'nearest', behavior:'smooth'}); return; }
    if (action === 'refresh') return await load();
    if (action === 'start-auto') return await send('start',{mode:'auto'},'自動録画を開始しますか？ 確認後の定期同期で予約されます。');
    if (action === 'resume-manual') return await send('start',{mode:'dry-run'},'手動予約の停止を解除しますか？');
    if (action === 'stop') return await send('stop',{},'新規予約を停止しますか？ 既存の予約は残ります。');
    if (action.startsWith('cancel-')) return await send('cancel',{ids:[Number(action.slice(7))]},'ARMsが作成した予約を取り消しますか？');
    if (action.startsWith('deleted-')) return await send('mark-deleted',{ids:[Number(action.slice(8))]},'すでに削除済みの録画として記録しますか？');
    if (action.startsWith('retry-')) return await send('retry',{ids:[Number(action.slice(6))]},'この録画の再収集を指定しますか？');
    await send(action);
  } catch (error) { notify(error.message,true); }
  finally { activeControl = null; }
});
content.addEventListener('submit', async event => {
  event.preventDefault();
  const form = event.target;
  const values = new FormData(form);
  const get = name => values.get(name)?.toString().trim();
  const chosen = () => values.getAll('selected').map(Number);
  // Account changes re-check the signed-in administrator's own password, typed once in the user panel.
  const confirmation = () => { const typed = content.querySelector('#user-confirm')?.value; return typed ? {current_password:typed} : {}; };
  activeControl = event.submitter || form.querySelector('button[type=submit]');
  try {
    switch (form.dataset.form) {
      case 'login': {
        const result = await api('login', {password:values.get('password'), ...(values.get('login') ? {login:get('login')} : {})});
        csrf = result.csrf;
        notify('ログインしました。');
        return await load();
      }
      case 'login-off': {
        if (!window.confirm('ログインをオフにすると、このURLにアクセスできる人は誰でも管理操作ができます。オフにしますか？')) return;
        await api('login-enabled', {enabled:false, current_password:values.get('current_password')});
        return await resume('ログインをオフにしました。この画面は誰でも操作できます。');
      }
      case 'login-on': {
        await api('login-enabled', {enabled:true});
        return await resume('ログインをオンに戻しました。');
      }
      case 'user-add': {
        const first = authInfo.mode === 'password';
        if (first && !window.confirm('最初のユーザーを登録すると、共通のパスワードではログインできなくなります。登録したIDとパスワードを控えましたか？')) return;
        await api('users', {login:get('login'), password:values.get('password'), ...confirmation()});
        form.reset();
        notify(first ? 'ユーザーを登録しました。以後はIDとパスワードでログインします。' : 'ユーザーを登録しました。');
        return await load();
      }
      case 'user-delete': {
        if (!window.confirm(`ユーザー「${get('login')}」を削除しますか？ このユーザーのログインは終了します。`)) return;
        await api('users/delete', {login:get('login'), ...confirmation()});
        notify('ユーザーを削除しました。');
        return await load();
      }
      case 'user-password': {
        await api('users/password', {login:get('login'), new_password:values.get('new_password'), ...confirmation()});
        notify(`ユーザー「${get('login')}」のパスワードを再設定し、そのユーザーのセッションを失効しました。`);
        return await load();
      }
      case 'password': {
        await api('password', {current_password:values.get('current_password'), new_password:values.get('new_password')});
        form.reset();
        notify('パスワードを変更し、他のセッションを失効しました。');
        return await load();
      }
      case 'revoke-session': {
        await api('sessions/revoke', {id:get('id')});
        notify('セッションを失効しました。');
        return await load();
      }
      case 'mode': return await send('mode',{mode:get('mode')},'運用モードを変更しますか？');
      case 'approve': return await send('approve',{ids:chosen()},`選択した${chosen().length}件の録画予約を実行しますか？`);
      case 'scope': {
        const fields = {work:get('work'),...(values.has('included') ? {included:bool(get('included'))} : {})};
        return await send(get('episode') ? 'episode' : 'work', get('episode') ? {...fields,episode:get('episode'),...(get('season') ? {season:get('season')} : {})} : {...fields,...(get('title') ? {title:get('title')} : {})});
      }
      case 'correct': {
        const fields = {ids:[Number(get('id'))],reuse:values.has('reuse')};
        for (const key of ['title','season','episode','subtitle','target']) if (get(key)) fields[key] = get(key);
        return await send(values.has('split') ? 'split' : 'correct', fields, '放送枠の識別情報を修正しますか？');
      }
      case 'merge': return await mergeWork(get('work'), get('target'), values.has('candidate'));
      case 'unmerge': return await send('unmerge',{work:get('work')},'統合を取り消しますか？統合後に統合先へ追加した情報や設定は統合先に残ります。');
      case 'preference': return await send('preference',{work:get('work'),preference:get('preference'),scope:get('scope')});
      case 'series': return await send('series',{work:get('work'),...(get('target') ? {target:get('target')} : {title:get('title')}),preference:get('preference')});
      case 'classify': return await send('classify',{work:get('work'),kind:get('kind'),title:get('title'),evidence:get('evidence')});
      case 'notice-settings': {
        const fields = {};
        for (const key of ['DISCORD_DAILY_TIME','DISCORD_MORNING_TIME','DISCORD_TIMEZONE']) fields[key] = get(key);
        for (const key of ['STORAGE_CAUTION_PERCENT','STORAGE_WARNING_PERCENT','CAPACITY_WARNING_PERCENT','CAPACITY_DANGER_PERCENT']) fields[key] = Number(get(key));
        for (const key of ['SEASON_REMINDER','DISCORD_DAILY_ENABLED','DISCORD_MORNING_ENABLED','DISCORD_MORNING_EMPTY',...Object.keys(notificationFields)]) fields[key] = bool(get(key));
        return await send('settings',{settings:fields},'通知と容量の設定を保存しますか？');
      }
      case 'attribute': return await send('attribute',{kind:get('kind'),title:get('title'),interest:get('interest')});
      case 'channels': {
        // Only channels that are both selected and shown are changed; the count is confirmed first.
        const scope = channelScope();
        const fields = {ids:scope.applyIds.map(Number)};
        for (const key of ['reception','subscription','viewing']) if (get(key)) fields[key] = get(key);
        if (get('included')) fields.included = bool(get('included'));
        if (!scope.applying) { notify('適用するチャンネルを、表示中の一覧から選択してください。', true); return; }
        if (Object.keys(fields).length === 1) { notify('変更する項目（録画対象・受信状態・契約状態・実視聴確認）を選んでください。', true); return; }
        if (await send('channels', fields, channelConfirmation(scope, fields))) {
          channelSelected.clear();
          render();
          notify(`${scope.applying}局にチャンネル設定を適用しました。`);
        }
        return;
      }
      case 'settings': {
        const fields = {};
        for (const key of ['EPG_URL','MIRAKURUN_URL','ENCODE_PROFILE','NAS','NAS_EXPORT','DUPLICATES','UNKNOWN_EPISODES','RERUNS']) fields[key] = get(key);
        for (const key of ['SCAN_INTERVAL','MIN_FREE_GIB',...Object.keys(autoFields)]) fields[key] = Number(get(key));
        for (const key of ['RETAIN_TS','NEW_ONLY']) fields[key] = bool(get(key));
        fields.CHANNEL_TYPES = values.getAll('wave');
        return await send('settings',{settings:fields},'録画エンジンの設定を保存しますか？');
      }
    }
  } catch (error) { notify(error.message,true); }
  finally { activeControl = null; }
});
api('session').then(session => {
  authMode = session.mode || authMode;
  if (!session.authenticated) return loginForm();
  csrf = session.csrf;
  return load();
}).catch(error => notify(error.message,true));
