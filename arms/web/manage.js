'use strict';

const content = document.querySelector('#manage-content');
const message = document.querySelector('#manage-message');
const tabs = document.querySelector('#manage-tabs');
const logout = document.querySelector('#logout');
const scheme = window.matchMedia('(prefers-color-scheme: dark)');
document.documentElement.dataset.theme = localStorage.getItem('arm-theme') || (scheme.matches ? 'dark' : 'light');
let csrf = '', state = null, tab = 'monitor', poll = null;
const escape = value => String(value ?? '').replace(/[&<>"']/g, ch => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'})[ch]);
const notify = (text, error = false) => { message.textContent = text; message.dataset.error = error; };
const status = value => ({
  'dry-run':'Dry Run',trial:'Trial',auto:'Auto',running:'処理中',done:'完了',error:'エラー',
  candidate:'録画候補',alternative:'代替放送枠',reserved:'予約済み',recorded:'録画済み',
  recording:'録画中',encoding:'変換中',collected:'収録済み',completed:'収録完了',review:'確認待ち',
  failed:'録画失敗',waiting_rerun:'再放送待ち',operator_review:'話数の確認待ち',
  operator_excluded:'録画対象外',access_review:'受信・契約の確認待ち',channel_excluded:'チャンネル対象外',
  available:'受信可', unavailable:'受信不可', unknown:'未確認', subscribed:'契約あり',unsubscribed:'契約なし',
  confirmed:'確認済み',uncertain:'予約結果未確認',cancelled:'取消済み',
})[value] || value;
const recording = value => ({uncollected:'未収録',reserved:'予約済み',recording:'録画中',success:'録画成功',failed:'録画失敗',corrupt:'ファイル破損',deleted:'意図的削除',review:'確認待ち'})[value] || value;
const encoding = value => ({not_started:'未実施',queued:'待機中',running:'変換中',success:'変換成功',failed:'変換失敗',cancelled:'変換取消',not_applicable:'対象外'})[value] || value;
const panel = (title, body) => `<section class="card manage-panel"><h2>${escape(title)}</h2>${body}</section>`;
const button = (title, action, disabled = false) => `<button type="button" data-action="${action}" ${disabled ? 'disabled' : ''}>${escape(title)}</button>`;
const select = (name, label, options, current = '') => `<label>${label}<select name="${name}">${options.map(([v,t]) =>
  `<option value="${escape(v)}" ${v === current ? 'selected' : ''}>${escape(t)}</option>`).join('')}</select></label>`;
const input = (name, title, value = '', type = 'text') => `<label>${title}<input name="${name}" type="${type}" value="${escape(value)}"></label>`;

async function api(path, payload) {
  const response = await fetch('/admin/' + path, payload === undefined ? {cache:'no-store'} : {
    method:'POST', headers:{'Content-Type':'application/json','X-ARMs-CSRF':csrf}, body:JSON.stringify(payload)
  });
  const data = await response.json();
  if (!response.ok) {
    if (response.status === 401 && path !== 'login') loginForm();
    throw new Error(typeof data.detail === 'string' ? data.detail : '入力内容を確認してください。');
  }
  return data;
}

function loginForm() {
  clearTimeout(poll);
  csrf = '';
  tabs.hidden = logout.hidden = true;
  content.innerHTML = panel('管理者ログイン', '<form class="manage-form" data-form="login"><label>パスワード<input name="password" type="password" required autocomplete="current-password"></label><div><button type="submit">ログイン</button></div></form>');
}

async function load() {
  clearTimeout(poll);
  state = await api('state');
  tabs.hidden = logout.hidden = false;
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
    state = next;
    const job = state.job;
    const count = job.result?.booking?.submitted?.filter(row => row.state === 'reserved').length;
    if (job.status === 'error') notify(job.error, true);
    else if (job.operation === 'approve') notify(count ? `録画予約を${count}件作成しました。` : '新規予約はありません。運用画面で判定を確認できます。');
    render();
  } catch (error) {
    notify(error.message, true);
  }
}

function render() {
  for (const control of tabs.querySelectorAll('button')) control.setAttribute('aria-current', control.dataset.tab === tab);
  content.innerHTML = ({monitor, recordings, library, channels, settings})[tab]();
}

function monitor() {
  const job = state.job;
  const details = job.error || (job.result ? JSON.stringify(job.result.booking) : '');
  return panel('運用状況',
    `<p>モード <strong>${escape(status(state.settings.MODE))}</strong> · ${state.stopped ? '予約停止中' : '停止マーカーなし'}</p>
     <p>次回録画 ${state.next_recording ? escape([state.next_recording.name,state.next_recording.channel,state.next_recording.start_at].filter(Boolean).join(' · ')) : '予定なし'}</p>
     <p>最終同期 ${escape(state.last_sync || '未同期')}</p>
     <div class="manage-actions">${button('Dry Run', 'dry-run', job.status === 'running')}${button('最新EPGと同期', 'sync', job.status === 'running')}${button('再読み込み', 'refresh')}</div>
     <form class="manage-form" data-form="mode"><div class="manage-actions">${select('mode','運用モード',[['dry-run','Dry Run'],...(state.can_book ? [['trial','Trial']] : []),...(state.can_book && state.can_auto ? [['auto','Auto']] : [])],state.settings.MODE)}<button type="submit">変更</button></div></form>
     <div class="manage-actions">${button('自動録画を開始', 'start-auto', !state.can_auto || !state.can_book)}${button('自動録画を停止', 'stop')}${button('手動予約の停止を解除', 'resume-manual', !state.can_book || !state.stopped)}</div>
     ${job.status !== 'idle' ? `<p>最新の処理 ${escape(status(job.status))} · ${escape(job.operation)}</p><p class="sub">${escape(details)}</p>` : ''}`) +
    panel('操作履歴', `<div class="manage-list">${state.audit.map(row => `<div class="manage-row">${escape(row.at)} · ${escape(row.action)}</div>`).join('') || '操作履歴はまだありません。'}</div>`);
}

function rowLabel(row) {
  return `<strong>${escape(row.name)}</strong><small>${escape(row.channel)} · ${escape(row.start_at)} · ${escape(status(row.decision))}</small>
    <small>識別 ${escape(row.identity.title || '作品名未確定')} · ${row.identity.episode ? `第${escape(row.identity.episode)}話` : '話数未確定'}</small>`;
}

function recordings() {
  const options = state.broadcasts.map(row => `<label class="manage-row" data-search="${escape(row.name)}"><input name="selected" value="${row.program_id}" type="checkbox" ${['candidate','alternative'].includes(row.decision) ? '' : 'disabled'}><span>${rowLabel(row)}
    ${row.evidence?.length ? `<small>${escape(row.evidence.join(' · '))}</small>` : ''}${row.primary_id ? `<small>主枠 #${row.primary_id}</small>` : ''}</span></label>`).join('');
  return panel('候補・代替放送枠・重複判定', `<form class="manage-form" data-form="approve">
      ${input('query','番組名で絞り込む','','search')}
      <div class="manage-list">${options || '同期後に候補が表示されます。'}</div>
      ${state.run && state.revision !== state.synced_revision ? '<p class="sub">変更を反映するには運用タブで最新EPGと同期してください。</p>' : ''}
      <div class="manage-actions"><button type="submit" ${state.can_book && !state.stopped && state.revision === state.synced_revision ? '' : 'disabled'}>選択した放送枠を予約承認</button>${button('作品・話数の判定を修正', 'to-library')}</div></form>`) +
    panel('ARMsの予約と録画結果', state.bookings.map(row => `<div class="manage-row"><div><strong>${escape(row.name)}</strong><small>${escape(recording(row.recording_state))} · ${escape(encoding(row.encoding_state))} · 予約 #${escape(row.reserve_id || '未確定')}</small>
      ${row.ts_bytes || row.mp4_bytes || row.qnap_worker ? `<small>TS ${escape(row.ts_bytes ?? '未確認')} B${row.ts_integrity_verified === true ? '（確認済み）' : ''} · MP4 ${escape(row.mp4_bytes ?? '未確認')} B</small>` : ''}
      <div class="manage-actions">${row.state === 'reserved' && state.can_book && state.stopped && row.reserve_id ? button('予約を取り消す', 'cancel-' + row.reserve_id) : ''}
      ${['failed','corrupt'].includes(row.recording_state) && row.reserve_id ? button('再収集を指定', 'retry-' + row.reserve_id) : ''}
      ${row.recording_state === 'review' && row.reserve_id && !row.ts_bytes && !row.mp4_bytes ? button('意図的削除として記録', 'deleted-' + row.reserve_id) : ''}</div></div></div>`).join('') || '台帳に結果がありません。');
}

function library() {
  const masters = new Map(Object.entries(state.works).map(([id,row]) => [id,row.title || id]));
  for (const row of state.broadcasts) if (!masters.has(row.work_id)) masters.set(row.work_id, row.identity.title || row.work_id);
  const works = [['','選択'], ...masters];
  const programs = [['','選択'], ...state.broadcasts.map(row => [String(row.program_id), `${row.name} · ${row.channel} · ${row.start_at}`])];
  const inclusion = [['true','録画対象'],['false','除外']];
  return panel('作品・話数の録画対象', `<form data-form="scope" class="manage-form"><div class="manage-fields">
       ${select('work','作品',works)}${input('season','シーズン（指定がある場合）')}${input('episode','話数（空欄は作品全体）')}${select('included','録画設定',inclusion)}${input('title','作品全体の正式名称（任意）')}</div>
       <div><button type="submit">録画対象を保存</button></div></form>`) +
    panel('識別情報・重複の修正', `<form data-form="correct" class="manage-form">
       ${select('id','放送枠',programs)}
       <div class="manage-fields">${input('title','正式名称')}${input('season','シーズン')}${input('episode','話数')}${input('subtitle','サブタイトル')}${select('target','既存作品に合わせる',works)}</div>
       <label><input type="checkbox" name="reuse"> 同じ番組表表記にも再利用する</label>
       <label><input type="checkbox" name="split"> 別作品に分離する</label>
       <div><button type="submit">識別情報を保存</button></div></form>`) +
    panel('別名・作品の統合', `<form data-form="merge" class="manage-form"><div class="manage-fields">
       ${select('work','統合する作品',works)}${select('target','統合先の作品',works)}</div><div><button type="submit">作品を統合</button></div></form>`);
}

function channels() {
  const options = state.channels.map(row => {
    const p = row.policy || {};
    return `<label class="manage-row" data-search="${escape(row.name)}"><input name="selected" value="${row.id}" type="checkbox"><span><strong>${escape(row.name)}</strong>
      <small>${escape(row.type)} · ${p.excluded ? '無効' : '有効'} · 受信 ${escape(status(p.reception || row.reception))} · 契約 ${escape(status(p.subscription || row.subscription))} · 実視聴 ${escape(status(p.viewing || 'unknown'))}</small></span></label>`;
  }).join('');
  const unchanged = ['','変更しない'];
  return panel('チャンネルを選択して設定', `<form class="manage-form" data-form="channels">
      ${input('query','チャンネル名で絞り込む','','search')}<div class="manage-list">${options || '同期後にチャンネルが表示されます。'}</div>
      <div class="manage-fields">${select('included','録画対象',[unchanged,['true','有効'],['false','無効']])}
      ${select('reception','受信状態',[unchanged,['auto','自動'],['available','受信可'],['unavailable','受信不可'],['unknown','未確認']])}
      ${select('subscription','契約状態',[unchanged,['subscribed','契約あり'],['unsubscribed','契約なし'],['unknown','未確認']])}
      ${select('viewing','実視聴確認',[unchanged,['confirmed','確認済み'],['failed','視聴不可'],['unknown','未確認']])}</div>
      <div><button type="submit">選択チャンネルに適用</button></div></form>`);
}

function settings() {
  const s = state.settings;
  const binary = [['true','はい'],['false','いいえ']];
  return panel('録画エンジンの設定', `<form data-form="settings" class="manage-form">
     <div class="manage-fields">${input('EPG_URL','EPGStation',s.EPG_URL,'url')}${input('MIRAKURUN_URL','Mirakurun',s.MIRAKURUN_URL,'url')}
     ${input('SCAN_INTERVAL','同期間隔（秒）',s.SCAN_INTERVAL,'number')}${input('ENCODE_PROFILE','エンコードプロファイル',s.ENCODE_PROFILE)}
     ${input('NAS','ストレージのマウント先',s.NAS)}${input('NAS_EXPORT','NFSのエクスポート名',s.NAS_EXPORT)}
     ${input('MIN_FREE_GIB','最小空き容量（GiB）',s.MIN_FREE_GIB,'number')}${select('RETAIN_TS','元TSを保持',binary,String(s.RETAIN_TS))}
     ${select('DUPLICATES','重複の照合',[['balanced','話数と作品情報も参照'],['strict','一致の証拠がある組み合わせだけ']],s.DUPLICATES)}
     ${select('UNKNOWN_EPISODES','話数未確定',[['review-auto','候補に残し手動承認'],['allow','識別根拠が弱い番組も自動対象'],['review','確認待ちとして残す']],s.UNKNOWN_EPISODES)}
     ${select('RERUNS','再放送',[['include','含める'],['exclude','再放送表記のある番組を除外']],s.RERUNS)}
     ${select('NEW_ONLY','新作を優先（既知の旧作を除外）',binary,String(s.NEW_ONLY))}</div>
     <div class="manage-actions"><strong>録画対象の放送波</strong>${[['GR','地デジ'],['BS','BS'],['CS','CS']].map(([v,t]) => `<label><input name="wave" value="${v}" type="checkbox" ${s.CHANNEL_TYPES.includes(v) ? 'checked' : ''}> ${t}</label>`).join('')}</div>
     <p class="sub">接続先とマウント先はホストに設定した許可リストから選べます。</p>
     <div><button type="submit">設定を保存</button></div></form>`);
}

const bool = value => value === 'true';
async function send(operation, fields = {}, question = '') {
  if (question && !window.confirm(question)) return;
  await api('command', {operation, revision:state.revision, ...(state.run ? {run:state.run} : {}), ...fields});
  notify('操作を受け付けました。');
  await load();
}

tabs.addEventListener('click', event => {
  const next = event.target.dataset.tab;
  if (next) { tab = next; render(); }
});
logout.addEventListener('click', async () => {
  try { await api('logout', {}); notify('ログアウトしました。'); loginForm(); }
  catch (error) { notify(error.message,true); }
});
content.addEventListener('input', event => {
  if (event.target.name !== 'query') return;
  const query = event.target.value.toLocaleLowerCase();
  for (const row of event.target.form.querySelectorAll('[data-search]')) row.hidden = !row.dataset.search.toLocaleLowerCase().includes(query);
});
content.addEventListener('click', async event => {
  const action = event.target.dataset.action;
  if (!action) return;
  try {
    if (action === 'to-library') { tab = 'library'; render(); return; }
    if (action === 'refresh') return await load();
    if (action === 'start-auto') return await send('start',{mode:'auto'},'Autoを開始しますか？ 確認後の定期同期で予約されます。');
    if (action === 'resume-manual') return await send('start',{mode:'dry-run'},'手動予約の停止を解除しますか？');
    if (action === 'stop') return await send('stop',{},'新規予約を停止しますか？ 既存の予約は残ります。');
    if (action.startsWith('cancel-')) return await send('cancel',{ids:[Number(action.slice(7))]},'ARMsが作成した予約を取り消しますか？');
    if (action.startsWith('deleted-')) return await send('mark-deleted',{ids:[Number(action.slice(8))]},'すでに削除済みの録画として記録しますか？');
    if (action.startsWith('retry-')) return await send('retry',{ids:[Number(action.slice(6))]},'この録画の再収集を指定しますか？');
    await send(action);
  } catch (error) { notify(error.message,true); }
});
content.addEventListener('submit', async event => {
  event.preventDefault();
  const form = event.target;
  const values = new FormData(form);
  const get = name => values.get(name)?.toString().trim();
  const chosen = () => values.getAll('selected').map(Number);
  try {
    switch (form.dataset.form) {
      case 'login': {
        csrf = (await api('login',{password:values.get('password')})).csrf;
        notify('ログインしました。');
        return await load();
      }
      case 'mode': return await send('mode',{mode:get('mode')},'運用モードを変更しますか？');
      case 'approve': return await send('approve',{ids:chosen()},`選択した${chosen().length}件の録画予約を実行しますか？`);
      case 'scope': {
        const fields = {work:get('work'),included:bool(get('included'))};
        return await send(get('episode') ? 'episode' : 'work', get('episode') ? {...fields,episode:get('episode'),...(get('season') ? {season:get('season')} : {})} : {...fields,...(get('title') ? {title:get('title')} : {})});
      }
      case 'correct': {
        const fields = {ids:[Number(get('id'))],reuse:values.has('reuse')};
        for (const key of ['title','season','episode','subtitle','target']) if (get(key)) fields[key] = get(key);
        return await send(values.has('split') ? 'split' : 'correct', fields, '放送枠の識別情報を修正しますか？');
      }
      case 'merge': return await send('merge',{work:get('work'),target:get('target')},'この作品を統合しますか？');
      case 'channels': {
        const fields = {ids:chosen()};
        for (const key of ['reception','subscription','viewing']) if (get(key)) fields[key] = get(key);
        if (get('included')) fields.included = bool(get('included'));
        return await send('channels',fields);
      }
      case 'settings': {
        const fields = {};
        for (const key of ['EPG_URL','MIRAKURUN_URL','ENCODE_PROFILE','NAS','NAS_EXPORT','DUPLICATES','UNKNOWN_EPISODES','RERUNS']) fields[key] = get(key);
        for (const key of ['SCAN_INTERVAL','MIN_FREE_GIB']) fields[key] = Number(get(key));
        for (const key of ['RETAIN_TS','NEW_ONLY']) fields[key] = bool(get(key));
        fields.CHANNEL_TYPES = values.getAll('wave');
        return await send('settings',{settings:fields},'録画エンジンの設定を保存しますか？');
      }
    }
  } catch (error) { notify(error.message,true); }
});
api('session').then(session => {
  if (!session.authenticated) return loginForm();
  csrf = session.csrf;
  return load();
}).catch(error => notify(error.message,true));
