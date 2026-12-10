'use strict';

const pages = {
  dashboard:['ダッシュボード','録画予定とシステムの状態'],
  library:['作品ライブラリ','作品・シーズン別の収録状況'],
  recordings:['録画管理','録画予定、履歴、代替放送枠'],
  review:['確認・重複排除','照合根拠と確認が必要な放送枠'],
  trial:['試験運用','承認された試験録画の進捗'],
  system:['システム','接続状態と読み取り専用の設定情報'],
};
const labels = {reserved:'予約済み',recording:'録画中',recorded:'録画完了（変換前）',encoding:'変換中',completed:'収録済み',
  collected:'収録済み',failed:'録画失敗',waiting_rerun:'再放送待ち',review:'確認待ち',uncertain:'予約結果未確認',
  cancel_uncertain:'取消結果未確認',rejected:'予約拒否',cancelled:'取消済み',submitting:'予約送信中',
  alternative:'代替枠',missing:'未収録',unknown:'不明',available:'受信可',unavailable:'受信不可',
  dry_run:'プレビューのみ（予約は書き込みません）',manual:'手動予約',trial:'試験運用（承認済みの枠を予約します）',auto:'自動録画（対象の枠を自動で予約します）',monitoring:'監視稼働中',finished:'試験終了',
  stale:'監視情報が古い',snapshot:'同期結果あり',high:'高信頼',medium:'中信頼',low:'低信頼'};
const reasons = {
  calendar_station_time_title:'しょぼいカレンダーの局・時刻・作品名が一致',
  episode_already_reserved_elsewhere:'同一話を別の放送枠で予約済み',
  same_broadcast_already_reserved:'同じ放送枠が予約済み',
  equivalent_episode_candidate:'既存候補と同一話',
  existing_recording:'収録済み・録画中の番組と一致',
  episode_label:'話数表記を検出', subtitle:'サブタイトルを確認',
  'episode_source:epg_title':'EPG の番組名に話数あり', 'episode_source:epg_detail':'EPG の番組詳細に話数あり',
  'episode_source:calendar':'しょぼいカレンダーに話数あり', 'subtitle_source:calendar':'カレンダーにサブタイトルあり',
  calendar_no_station_and_time:'カレンダーに局・時刻の一致なし', calendar_title_mismatch:'カレンダーの作品名と不一致',
  episode_number_missing:'話数が見つからない', episode_missing_corroboration:'話数の裏付け不足',
  bundle_missing_number_or_subtitle:'複数話枠の内訳が不明', epg_episode_or_subtitle_conflict:'EPG 内で話数・字幕題が不一致',
  anime_type_unconfirmed:'アニメ種別未確定', no_epg_programs:'番組表データなし', subscription_unconfirmed:'契約未確認',
  matching_epg_service_ready_and_tuner_supported:'番組表と対応チューナーを確認',
  epgstation_record_observed:'EPGStation の録画情報を取得', durable_intent_before_post:'予約試行を台帳に記録',
  received_reserve_id:'EPGStation の予約IDを取得', nas_media_observed:'NAS のファイル情報を取得',
  ts_and_encoded_mp4_size_duration_streams_verified:'元TS と MP4 の長さ・サイズ・ストリームを確認',
};
const content = document.querySelector('#content');
const safe = (value) => String(value ?? '').replace(/[&<>"']/g, x => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[x]));
const text = (value) => value === null || value === undefined || value === '' || (typeof value === 'number' && !Number.isFinite(value)) ? '未確認' : safe(value);
const episodeName = value => typeof value === 'string' ? value.replace(/#(\d+(?:\.\d+)?)/g, '第$1話') : value;
const count = (value) => Number.isFinite(value) ? value.toLocaleString('ja-JP') : '—';
const status = (value) => labels[value] || value || '未確認';
const workerState = (value) => ({done:'変換完了',working:'変換中',queued:'待機中',failed:'変換失敗',cancelled:'中止',ambiguous:'照合待ち'})[value] || value;
function pill(value, color='') { return `<span class="pill ${color}">${safe(status(value))}</span>`; }
const statePill = value => pill(value,
  ['completed','collected','monitoring','available','high'].includes(value) ? 'ok' :
  ['failed','rejected'].includes(value) ? 'bad' :
  ['waiting_rerun','review','uncertain','stale','low'].includes(value) ? 'warn' : '');
function formatDate(value, kind='full') {
  if (!value) return '未確認';
  const date = new Date(value);
  if (!Number.isFinite(+date)) return '未確認';
  const calendar = {month:'numeric',day:'numeric',weekday:'short'};
  const clock = {hour:'2-digit',minute:'2-digit',hourCycle:'h23'};
  return new Intl.DateTimeFormat('ja-JP',{timeZone:'Asia/Tokyo',...(kind==='date'?calendar:kind==='time'?clock:{...calendar,...clock})}).format(date);
}
const dateKey = d => new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Tokyo',year:'numeric',month:'2-digit',day:'2-digit'}).format(new Date(d));
function bytes(value) {
  if (!Number.isFinite(value)) return '未確認';
  const scale = value >= 1024**4 ? [1024**4,'TiB'] : value >= 1024**3 ? [1024**3,'GiB'] : value >= 1024**2 ? [1024**2,'MiB'] : [1,'B'];
  return `${(value/scale[0]).toLocaleString('ja-JP',{maximumFractionDigits:2})} ${scale[1]}`;
}
function link(url, label='EPGStation ↗') {
  return /^https?:\/\//.test(url || '') ? `<a href="${safe(url)}" target="_blank" rel="noopener">${safe(label)}</a>` : '';
}
function heading(name, description, tags='') {
  return `<header class="page-title"><div><h1>${safe(name)}</h1><p>${safe(description)}</p></div><div class="tags">${tags}</div></header>`;
}
function card(title, body, action='') {
  return `<section class="card"><div class="section-head"><h2>${safe(title)}</h2>${action}</div>${body}</section>`;
}
function list(items, empty='データはありません。') {
  return items.length ? `<ul class="rows">${items.map(s=>`<li>${s}</li>`).join('')}</ul>` : `<p class="empty">${safe(empty)}</p>`;
}
function kv(items) {
  return `<dl class="kv">${items.map(([k,v])=>`<div><dt>${safe(k)}</dt><dd>${text(v)}</dd></div>`).join('')}</dl>`;
}
function timing(row) {
  return `${formatDate(row.start_at)}${row.end_at ? '–'+formatDate(row.end_at,'time') : ''}`;
}
function shortRow(row) {
  return `<div class="row"><div><b>${text(episodeName(row.name))}</b><p class="sub">${safe(timing(row))} · ${text(row.channel)}</p></div>${statePill(row.state)}</div>`;
}
function checkConnections(data) {
  if (data.demo) return '<p class="sub">デモでは外部サービスに接続しません。</p>';
  const c = data.connection || {};
  return list([
    ['EPGStation',c.epg?.ok ? `接続済み ${c.epg.version || ''}` : '接続不可',c.epg?.ok],
    ['Mirakurun',c.mirakurun?.ok ? '接続済み' : '接続不可', c.mirakurun?.ok],
    ['QNAP',data.storage?.filesystem ? 'NFS の観測あり' : 'NFS 未確認',!!data.storage?.filesystem],
  ].map(([name,value,ok])=>`<div class="row"><strong>${name}</strong>${pill(value,ok?'ok':'warn')}</div>`));
}
function dashboard(data) {
  const next = data.upcoming[0];
  const metrics = [['収録済み',data.counts.completed],['収録済み作品',data.counts.works],['重複回避',data.counts.duplicates],
    ['録画失敗・再放送待ち',data.counts.failures],['話数未確定・低信頼',data.counts.unidentified]];
  return heading(...pages.dashboard, statePill(data.service)+pill(data.mode,'ok')+pill('検出 '+count(data.counts.detected_works)+' 作品')) +
    (data.data_stale ? '<p class="replica-warning" role="status">データが古くなっています。最後に正常取得した情報を表示しています。</p>' : '') +
    `<section class="hero"><div><p class="hero-label">次回録画</p><h2>${next?text(episodeName(next.name)):'予定はありません'}</h2>
    <p class="hero-time">${next?`${safe(timing(next))} · ${text(next.channel)}`:'EPG と予約台帳の同期結果を表示しています。'}</p></div>
    <a href="#recordings">録画予定 ↗</a></section>` +
    `<div class="metrics grid">${metrics.map(([name,value])=>`<section class="metric"><small>${safe(name)}</small><strong>${count(value)}</strong></section>`).join('')}</div>` +
    `<div class="dashboard-grid grid"><div class="stack">
    ${card('録画予定',list(data.upcoming.map(shortRow),'予約台帳に今後の予定はありません。'),'<a href="#recordings">すべて表示</a>')}
    ${card('録画・変換中',list(data.active.map(shortRow),'現在、録画・変換中の番組はありません。'))}
    </div><div class="stack">${card('API・共有の接続',checkConnections(data))}
    ${card('ストレージと同期',kv([['NAS 空き',bytes(data.storage.free_bytes)],['容量下限',bytes(data.storage.minimum_free_bytes)],
      ['データ最終更新',formatDate(data.data_updated_at)],['最終同期',formatDate(data.last_sync)],['次回同期（目安）',formatDate(data.next_sync)],['最終監視',formatDate(data.last_observation)] ]))}
    </div></div>`;
}
function button(text, attrs='') {return `<button class="control" type="button" ${attrs}>${safe(text)}</button>`;}
function library(data) {
  return heading(...pages.library) + `<div class="filters"><input id="search" aria-label="作品名検索" type="search" placeholder="作品名を検索">
    <label>収録状況<select id="filter"><option value="">すべて</option><option value="collected">収録済みあり</option><option value="scheduled">予約済みあり</option>
    <option value="missing">未収録あり</option></select></label><label>初出年<select id="era"><option value="">すべて</option>
    <option value="new">新作</option><option value="old">旧作</option><option value="unknown">初出年不明</option></select></label></div>
    <p class="sub" id="matches" aria-live="polite"></p><div class="library-grid grid" id="works"></div><div id="more-works" class="load-more"></div>`;
}
const eraNames = {new:'新作',old:'旧作',unknown:'初出年不明'};
function workCard(work) {
  const detail = work.seasons.map(season=>`<section><h3>${season.season==='unknown'?'シーズン表記なし':`シーズン ${safe(season.season)}`}</h3>
    ${list(season.episodes.map(episode => `<div class="row"><span>第${safe(episode.number)}話${episode.subtitle?' · '+safe(episode.subtitle):''}${episode.variant==='standard'?'':' · '+safe(episode.variant)}</span>${statePill(episode.state)}</div>`),'確認できた話数がありません。')}</section>`).join('');
  return `<details class="card work"><summary><div class="tags">${pill(eraNames[work.era])}${work.year?pill(work.year+'年'):''}</div><h2 class="title-text">${safe(work.title)}</h2>
    <p class="sub">総話数 ${work.total === null ? '不明' : count(work.total)} · 把握済み ${count(work.observed)}話</p>
    <progress aria-label="把握済み話数に対する収録進捗" value="${Number.isFinite(work.collected)?work.collected:0}" max="${Number.isFinite(work.observed)?Math.max(work.observed,1):1}"></progress>
    <p class="sub">収録済み ${count(work.collected)}話　予約済み ${count(work.scheduled)}話　未収録 ${count(work.missing)}話</p></summary><div class="details stack">${detail}</div></details>`;
}
function setupLibrary(data) {
  const search=document.querySelector('#search'), filter=document.querySelector('#filter'), era=document.querySelector('#era');
  let limit=24;
  const normalize=s=>s.normalize('NFKC').toLowerCase().replace(/\s/g,'');
  function draw() {
    const found=data.works.filter(w=>normalize(w.title).includes(normalize(search.value))&&(!filter.value||w[filter.value]>0)&&(!era.value||w.era===era.value));
    document.querySelector('#matches').textContent=`${count(found.length)} 作品 · 進捗は把握済みの話数で集計`;
    document.querySelector('#works').innerHTML=found.length?found.slice(0,limit).map(workCard).join(''):'<p class="empty">検索条件に合う作品がありません。</p>';
    document.querySelector('#more-works').innerHTML=found.length>limit?button('さらに表示','id="more"'):'';
    document.querySelector('#more')?.addEventListener('click',()=>{limit+=24;draw()});
  }
  [search,filter,era].forEach(el=>el.addEventListener(el===search?'input':'change',()=>{limit=24;draw()}));draw();
}
function tabs(titles,name) {
  return `<div class="tabs" aria-label="${safe(name)}">${titles.map((title,i)=>`<button type="button" data-tab="${i}" aria-pressed="${i===0}">${safe(title)}</button>`).join('')}</div><div id="tab-content"></div>`;
}
function bindTabs(draw) {
  const controls=[...document.querySelectorAll('[data-tab]')];
  controls.forEach((control,i)=>control.addEventListener('click',()=>{
    controls.forEach(el=>el.setAttribute('aria-pressed',String(el===control)));
    document.querySelector('#tab-content').innerHTML=draw(i);
    bindMore();
  }));controls[0]?.click();
}
function reasonList(row) {
  return (row.evidence || []).length ? `<details><summary>判定根拠</summary><ul class="small-list">${[...new Set(row.evidence)].map(reason=>`<li>${safe(reasons[reason]||reason)}</li>`).join('')}</ul></details>`:'';
}
function infoFor(row) {
  const job=row.qnap_worker || {};
  const drop=row.epg_drop_counts || {};
  const items = [['予約ID',row.reserve_id],['識別信頼度',status(row.identity?.confidence)]];
  const hasMedia = ['recorded','encoding','completed','collected'].includes(row.state || row.decision)
    || row.recorded_id != null || row.ts_bytes != null || row.media_details?.ts != null;
  if (hasMedia) items.push(['録画ID',row.recorded_id],
    ['録画実尺（秒）',row.media_details?.ts?.seconds ?? job.source_seconds],
    ['ドロップ数',drop.dropCnt],['TS 容量',bytes(row.ts_bytes ?? row.files?.find(x=>x.type==='ts')?.size)]);
  if (job.state || row.mp4_bytes != null || row.files?.some(x=>x.type==='encoded')) items.push(
    ['MP4 容量',bytes(row.mp4_bytes ?? row.files?.find(x=>x.type==='encoded')?.size)],
    ['QNAP 変換',workerState(job.state)],['変換時間（秒）',job.elapsed_seconds]);
  if (hasMedia) items.push(['整合性',row.integrity_verified===true?'確認済み':row.integrity_verified===false?'検査不合格':'未確認']);
  return items;
}
function record(row) {
  const drop=row.epg_drop_counts;
  return `<details class="record"><summary>${text(episodeName(row.name))} ${statePill(row.state||row.decision)}</summary><div class="record-detail">
  <p class="sub">${safe(timing(row))} · ${text(row.channel)}</p>${kv(infoFor(row))}${drop?kv([['エラー',drop.errorCnt],['スクランブル',drop.scramblingCnt]]):''}
  ${reasonList(row)}${link(row.link)}</div></details>`;
}
function paged(items, draw, empty='データはありません。', limit=18) {
  if(!items.length)return `<p class="empty">${safe(empty)}</p>`;
  return `${items.slice(0,limit).map(draw).join('')}${items.length>limit?`<details class="load-more"><summary>残り ${count(items.length-limit)} 件</summary><div data-deferred></div></details>`:''}`;
}
let deferRender;
function deferred(items,draw) {
  deferRender=()=>items.slice(18).map(draw).join('');
  return paged(items,draw);
}
function bindMore() {
  document.querySelector('[data-deferred]')?.parentElement.addEventListener('toggle',function(){
    if(this.open&&this.lastElementChild.childElementCount===0)this.lastElementChild.innerHTML=deferRender();
  });
}
function calendar(rows, offset=0) {
  if(!rows.length)return '<p class="empty">録画予定がありません。</p>';
  const first=new Date(rows[0].start_at);
  const day=new Date(+new Date(dateKey(first)+'T00:00:00+09:00')+offset*7*86400000);
  const last=new Date(rows.at(-1).start_at);
  const controls=`<div class="filters">${button('前の週',`id="week-prev" ${offset===0?'disabled':''}`)}
    <strong>${formatDate(day,'date')} から7日間</strong>${button('次の週',`id="week-next" ${+day+7*86400000>+last?'disabled':''}`)}</div>`;
  return controls + `<div class="calendar">${Array.from({length:7},(_,i)=>{
    const date=new Date(+day+i*86400000), slots=rows.filter(r=>dateKey(r.start_at)===dateKey(date));
    return `<section><h3>${safe(formatDate(date,'date'))}</h3>${slots.length?slots.map(row=>`<p>${formatDate(row.start_at,'time')} ${text(episodeName(row.name))}</p>`).join(''):'<p class="quiet">予定なし</p>'}</section>`;
  }).join('')}</div>`;
}
function tunerList(tuners) {
  return list(tuners.map(row=>`<div class="row"><strong>${text(row.name)} <span class="sub">${safe((row.types||[]).join(' / '))}</span></strong>
  ${pill(row.isFault?'異常':!row.isAvailable?'利用不可':row.isFree?'空き':row.isUsing?'使用中':'不明',row.isFree?'ok':'warn')}</div>`),'チューナー情報を取得できません。');
}
function recordings() {return heading(...pages.recordings)+card('チューナー使用状況','<div id="tuners"></div>')+
  `<div class="tab-wrap"></div>`+tabs(['録画予定','カレンダー','録画履歴','代替放送枠'],'録画管理');}
function setupRecordings(data) {
  document.querySelector('#tuners').innerHTML=tunerList(data.tuners);
  bindTabs(i=>[()=>deferred(data.scheduled,record),()=>'<div id="calendar"></div>',()=>deferred(data.history,record),
    ()=>deferred(data.alternatives,record)][i]());
  document.querySelector('[data-tab="1"]').addEventListener('click',()=>{
    const root=document.querySelector('#calendar');
    function draw(offset){
      root.innerHTML=calendar(data.scheduled,offset);
      root.querySelector('#week-prev')?.addEventListener('click',()=>draw(offset-1));
      root.querySelector('#week-next')?.addEventListener('click',()=>draw(offset+1));
    }
    draw(0);
  });
}
function review(data) {
  return heading(...pages.review)+tabs([`重複排除 ${count(data.duplicates.length)}`,`話数・識別 ${count(data.unidentified.length)}`,
    `失敗・再放送待ち ${count(data.failed.length)}`,`受信未確認 ${count(data.channels.length)}`],'確認・重複排除');
}
function subscriptionLabel(row) {
  const subscription = row.policy?.subscription || row.subscription;
  const free = subscription === 'free' || (subscription === 'unknown' &&
    ((row.type || row.channel_type) === 'GR' || (row.observed_free > 0 && !row.observed_paid)));
  return free ? '無料' : subscription === 'subscribed' ? '契約あり' : subscription === 'unsubscribed' ? '契約なし' : '未確認';
}
function channel(row) {
  return `<details class="record"><summary>${text(row.name)} <span class="sub">${text(row.type)}</span> ${statePill(row.reception)}</summary>
    ${kv([['チャンネルID',row.id],['契約',subscriptionLabel(row)],
    ['録画対象',row.excluded?'対象外':'対象'],['無料 / 有料の観測',`${text(row.observed_free)} / ${text(row.observed_paid)}`]])}${reasonList(row)}</details>`;
}
function setupReview(data) {
  const dupe=row=>`<section class="record"><div class="row"><b>${text(episodeName(row.name))}</b>${statePill(row.decision)}</div>
    <p class="sub">${safe(timing(row))} · ${text(row.channel)}</p><p>対応先 ${text(episodeName(row.related))}</p>${reasonList(row)}${link(row.link)}</section>`;
  const unclear=row=>`<section class="record"><div class="row"><b>${text(episodeName(row.name))}</b>${statePill(row.identity?.confidence)}</div>
    <p class="sub">${safe(timing(row))} · ${text(row.channel)}</p><p>${text(reasons[row.unresolved_reason]||row.unresolved_reason)}</p>${reasonList(row)}${link(row.link)}</section>`;
  bindTabs(i=>[()=>deferred(data.duplicates,dupe),()=>deferred(data.unidentified,unclear),
    ()=>deferred(data.failed,record),()=>deferred(data.channels,channel)][i]());
}
function trial(data) {
  const steps=['reserved','recording','recorded','encoding','completed'];
  const items=data.episodes.map(group=>{
    const row=group.attempt||group.primary, state=group.attempt?.state;
    const observations=new Set(group.events.map(e=>e.state));
    if(state)observations.add(state);
    const stepsHtml=`<ol class="steps" aria-label="観測した状態遷移">${steps.map(step=>
      `<li class="${observations.has(step)?'done':''}">${observations.has(step)?'✓ ':''}${status(step)}</li>`).join('')}</ol>`;
    const evidence=group.observation.duplicate_reservations===true?'重複予約を観測':group.observation.duplicate_reservations===false?'観測時に重複なし':'重複確認待ち';
    const alts=group.alternatives.map(slot=>{
      const observed=group.observation.alternatives?.find(a=>a.program_id===slot.program_id);
      const proven=group.proof.some(p=>p.program_id===slot.program_id);
      return `<div class="alt"><b>代替枠 · ${text(slot.channel)}</b><p class="sub">${safe(timing(slot))}</p>
      ${pill(proven?'収録済みになった後の抑止を確認':observed?.live_reservation?'予約あり':observed?'予約なしを観測':'未観測',proven?'ok':'')}${' '+link(slot.link)}</div>`;
    }).join('');
    return `<section class="card"><div class="row"><div><h2 class="title-text">${text(episodeName(row.name))}</h2><p class="sub">${safe(timing(row))} · ${text(row.channel)}</p></div><div class="tags">
      ${pill(state==='completed'?'試験成功':['failed','waiting_rerun','rejected'].includes(state)?'試験失敗':'未検証',state==='completed'?'ok':'')}${statePill(state)}</div></div>
      ${stepsHtml}
      <p class="sub">${safe(evidence)}</p>${alts}
      <details><summary>録画品質・履歴</summary>${kv(infoFor(row))}${reasonList(row)}
      <ul class="trace">${group.events.map(e=>`<li>${formatDate(e.time_ms)} · ${safe(status(e.state))} · ${safe(reasons[e.reason]||e.reason)}</li>`).join('')}</ul></details>${link(row.link)}
      </section>`;
  });
  return heading(...pages.trial,pill(data.approval_run?('プレビュー実行ID ' + data.approval_run):'承認記録なし'))+
    `<p class="sub tab-wrap">最終観測 ${formatDate(data.last_observation)} ${data.final_available?'<a href="/ui/trial-report">最終レポート ↗</a>':''}</p>
     <div class="stack">${items.join('')||'<p class="empty">試験記録はありません。</p>'}</div>`;
}
function system(data) {
  const cfg=data.settings;
  return heading(...pages.system,statePill(data.service))+
    `<div class="dashboard-grid grid"><div class="stack">${card('運用設定',kv([['運用モード',status(data.mode)],['UI',cfg.ui],['監視側 ARMs',cfg.worker],
      ['自動録画',cfg.auto?'有効':'無効'],['同期間隔',Number.isFinite(data.interval)?data.interval+' 秒':'未確認'],['容量下限',bytes(cfg.min_free)],['変換プロファイル',cfg.encode],['元TS',cfg.retain_ts?'保持':'未設定'],
      ['試験の累積上限',Number.isFinite(cfg.trial_limit)?cfg.trial_limit+' 試行':'未確認'],['予約停止マーカー',data.stopped?'あり':'なし']])+
      '<p class="sub">試験運用は承認済みの通常無料枠を対象に、空き容量・チューナー・既存予約を照合します。受信不可・除外局・契約未確認の有料枠は対象外です。</p>')}
      ${card('チャンネル設定',`<div id="channel-list">${deferred(data.channels,channel)}</div>`)}
      </div><div class="stack">${card('API・共有の接続',checkConnections(data))}
      ${card('警告・カレンダー照合',list([...(data.warnings||[]),...(data.calendar.errors||[]).map(e=>e.command+' · '+e.message)].map(s=>text(s)),'最新スキャンに警告はありません。'))}
      ${card('最近の台帳ログ',list(data.events.map(e=>`<p>${formatDate(e.time_ms)} · ${safe(status(e.state))}</p><p class="sub">${safe(reasons[e.reason]||e.reason)}</p>`),'台帳イベントはありません。'))}
      </div></div>`;
}

const renders = {dashboard,library,recordings,review,trial,system};
const setup = {library:setupLibrary,recordings:setupRecordings,review:setupReview,system:bindMore};
let sequence=0,current=null;
async function navigate(focus=false) {
  const hash=location.hash.slice(1);
  if(hash==='content')return;
  const view=pages[hash]?hash:'dashboard';
  const pending=++sequence;
  current=view;
  document.title=pages[view][0]+' · ARMs';
  document.querySelector('#breadcrumb').textContent=pages[view][0];
  document.querySelectorAll('nav a').forEach(a=>a.hash==='#'+view?a.setAttribute('aria-current','page'):a.removeAttribute('aria-current'));
  content.setAttribute('aria-busy','true');
  try {
    const response=await fetch('/ui/api/'+view,{cache:'no-store'});
    if(!response.ok)throw new Error(response.status);
    const data=await response.json();
    if(pending!==sequence)return;
    document.querySelector('#demo-notice').hidden=!data.demo;
    content.innerHTML=renders[view](data);
    setup[view]?.(data);
    if(focus){window.scrollTo(0,0);content.focus({preventScroll:true});}
  } catch(error) {
    if(pending!==sequence)return;
    content.innerHTML=heading(...pages[view])+card('読み取り状況',`<p class="empty" role="alert">同期結果を読み込めませんでした。</p>${button('再読み込み','id="retry"')}`);
    document.querySelector('#retry').addEventListener('click',()=>navigate());
  } finally {
    if(pending===sequence)content.removeAttribute('aria-busy');
  }
}
const systemTheme=matchMedia('(prefers-color-scheme: dark)');
function theme(value) {
  document.documentElement.dataset.theme=value;
  document.querySelector('#theme').setAttribute('aria-label',value==='dark'?'ライトモードに切り替え':'ダークモードに切り替え');
}
theme(localStorage.getItem('arm-theme')||(systemTheme.matches?'dark':'light'));
systemTheme.addEventListener('change',event=>{if(!localStorage.getItem('arm-theme'))theme(event.matches?'dark':'light');});
document.querySelector('#theme').addEventListener('click',()=>{
  const value=document.documentElement.dataset.theme==='dark'?'light':'dark';
  localStorage.setItem('arm-theme',value);theme(value);
});
document.querySelector('#refresh').addEventListener('click',()=>navigate());
window.addEventListener('hashchange',()=>navigate(true));
window.setInterval(()=>{if(!document.hidden&&current==='dashboard')navigate();},60000);
navigate();

fetch('/admin/session', {cache:'no-store'}).then(response => {
  if (response.ok) document.querySelector('#manage-link').hidden = false;
}).catch(() => {});

fetch('/ui/api/system', {cache:'no-store'}).then(r => r.ok ? r.json() : null).then(data => {
  if (data) document.querySelector('#ui-version').textContent = data.settings?.ui ? 'v' + data.settings.ui : 'バージョン未確認';
}).catch(() => {});
