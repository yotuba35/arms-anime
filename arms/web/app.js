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
  alternative:'代替枠',candidate:'録画候補（未予約）',started_or_past:'放送開始済み',missing:'未収録',unknown:'不明',available:'受信可',unavailable:'受信不可',
  dry_run:'プレビューのみ（予約は書き込みません）',manual:'手動予約',trial:'試験運用（承認済みの枠を予約します）',auto:'自動録画（対象の枠を自動で予約します）',monitoring:'監視稼働中',finished:'試験終了',
  stale:'監視情報が古い',snapshot:'同期結果あり',high:'高信頼',medium:'中信頼',low:'低信頼'};
const content = document.querySelector('#content');
const safe = (value) => String(value ?? '').replace(/[&<>"']/g, x => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[x]));
const text = (value) => value === null || value === undefined || value === '' || (typeof value === 'number' && !Number.isFinite(value)) ? '未確認' : safe(value);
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
  return `<header class="page-title fun-page-title"><span class="fun-buddy" aria-hidden="true"></span><div><h1>${safe(name)}</h1><p>${safe(description)}</p></div><div class="tags">${tags}</div></header>`;
}
function card(title, body, action='') {
  return `<section class="card fun-card tone-sky"><div class="section-head"><h2><span class="fun-icon" aria-hidden="true">✨</span>${safe(title)}</h2>${action}</div>${body}</section>`;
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
const datedSlot = slot => slot ? `${formatDate(slot.start_at)} ${text(slot.channel)}` : '未確認';
// "第N話" for the one-line rows; unknown episode numbers are said so instead of being left out.
function episodeTag(row) {
  if (/第\d+(?:\.\d+)?話/.test(String(episodeName(row.name) ?? ''))) return '';
  const list = row.identity?.episodes?.length ? row.identity.episodes : row.identity?.episode ? [row.identity.episode] : [];
  return list.length ? `第${safe(list.join('・'))}話` : '話数未確認';
}
// A finished recording is only called "収録済み" once the files were verified; otherwise it says why not.
function stateBadge(row) {
  const state = row.state || row.decision;
  if (!finishedStates.includes(state)) return statePill(state);
  const basis = completionBasis(row);
  if (basis.failed) return `<span class="pill bad" title="${safe(basis.text)}">${safe(basis.short)}</span>`;
  return `<span class="pill ${basis.verified ? 'ok' : 'warn'}" title="${safe(basis.text)}">${basis.verified ? '収録済み' : '完了（未検証）'}</span>`;
}
// Closed rows always carry "日時 · 局 · 話数 · 状態" on one line.
function oneLine(row) {
  return `<span class="when">${formatDate(row.start_at)}</span><span class="station">${text(row.channel)}</span>
    <b class="work">${text(episodeName(row.name))}</b>${episodeTag(row) ? `<span class="ep">${episodeTag(row)}</span>` : ''}${stateBadge(row)}`;
}
function shortRow(row) {
  return `<div class="row"><div><b>${text(episodeName(row.name))}</b><p class="sub">${safe(timing(row))} · ${text(row.channel)}</p></div>${stateBadge(row)}</div>`;
}
function checkConnections(data) {
  if (data.demo) return `<p class="sub">${safe(demoNote)}</p>`;
  const c = data.connection || {};
  const cause = value => value && !value.ok ? `<p class="sub">原因: ${safe(failureText(value.reason))}</p>` : '';
  return list([
    ['EPGStation',c.epg?.ok ? `接続済み ${c.epg.version || ''}` : '接続不可',c.epg?.ok,cause(c.epg)],
    ['Mirakurun',c.mirakurun?.ok ? '接続済み' : '接続不可', c.mirakurun?.ok,cause(c.mirakurun)],
    ['QNAP',data.storage?.filesystem ? 'NFS の観測あり' : 'NFS 未確認',!!data.storage?.filesystem,''],
  ].map(([name,value,ok,why])=>`<div class="row"><strong>${name}</strong>${pill(value,ok?'ok':'warn')}</div>${why}`));
}
function dashboard(data) {
  const next = data.upcoming[0];
  // Each metric opens the screen (and tab) where its items are listed.
  const metrics = [['収録済みの話数',data.counts.completed,'#library/collected'],['収録済みがある作品',data.counts.works,'#library/collected'],
    ['重複回避',data.counts.duplicates,'#review/duplicates'],['録画失敗・再放送待ち',data.counts.failures,'#review/failed'],
    ['話数未確定・低信頼',data.counts.unidentified,'#review/unidentified']];
  return heading(...pages.dashboard, statePill(data.service)+pill(data.mode,'ok')+pill('検出 '+count(data.counts.detected_works)+' 作品')) +
    (data.data_stale ? '<p class="replica-warning" role="status">データが古くなっています。最後に正常取得した情報を表示しています。</p>' : '') +
    `<section class="hero"><div><p class="hero-label">次回録画</p><h2>${next?text(episodeName(next.name)):'予定はありません'}</h2>
    <p class="hero-time">${next?`${safe(timing(next))} · ${text(next.channel)}`:'EPG と予約台帳の同期結果を表示しています。'}</p></div>
    <a href="#recordings">録画予定 ↗</a></section>` +
    `<div class="metrics grid">${metrics.map(([name,value,href])=>`<a class="metric" href="${href}"><small>${safe(name)}</small><strong>${count(value)}</strong><em>一覧を見る ›</em></a>`).join('')}</div>` +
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
    <option value="missing">未収録あり</option></select></label>
    <label>未収録の種別<select id="kind"><option value="">すべて</option>${Object.entries(missingKinds).map(([k,v])=>`<option value="${k}">${v}</option>`).join('')}</select></label>
    <label>初出年<select id="era"><option value="">すべて</option>
    <option value="new">新作</option><option value="old">旧作</option><option value="unknown">初出年不明</option></select></label></div>
    <p class="sub" id="matches" aria-live="polite"></p><div class="library-grid grid" id="works"></div><div id="more-works" class="load-more"></div>`;
}
const eraNames = {new:'新作',old:'旧作',unknown:'初出年不明'};
// Airings ARMs does not record have no row in 録画管理; say why and point to where they can be handled.
const notRecordable = {
  access_review:['受信・契約の確認待ちのため予約対象外','#review/channels','受信未確認の局を見る ›'],
  operator_review:['話数の確認待ちのため予約対象外','#review/unidentified','話数・識別を見る ›'],
  operator_excluded:['録画対象外に設定済み'], channel_excluded:['対象外のチャンネル'],
};
const recordingsLink = (slot, label='録画管理の該当行 ›') => {
  if (slot?.tab) return `<a class="jump" href="#recordings/${safe(slot.tab)}/${safe(slot.program_id)}">${safe(label)}</a>`;
  const [why, href, text] = notRecordable[slot?.decision] || [];
  return why ? `<span class="not-recordable">${safe(why)}</span>${href ? ` <a class="jump" href="${href}">${safe(text)}</a>` : ''}` : '';
};
const kindPill = kind => `<span class="pill ${['missed','rerun_wait'].includes(kind) ? 'warn' : ''}" title="${safe(missingHints[kind] || '')}">${safe(missingKinds[kind])}</span>`;
function episodeRow(episode) {
  const slots = episode.kind ? `<p class="sub slot-line"><span>次の放送枠</span> ${episode.next_slot ? `${datedSlot(episode.next_slot)} ${recordingsLink(episode.next_slot)}` : '未確認（放送予定が見つかっていません）'}</p>
    <p class="sub slot-line"><span>代替枠の候補</span> ${episode.alt_slot ? `${datedSlot(episode.alt_slot)} ${recordingsLink(episode.alt_slot)}` : 'なし'}</p>` : '';
  // A finished episode says whether its files were verified, and on what basis it is called complete.
  const finished = finishedStates.includes(episode.state);
  const proof = finished ? {state:episode.state, ...(episode.proof || {})} : null;
  return `<div class="episode"><div class="row"><span>第${safe(episode.number)}話${episode.subtitle?' · '+safe(episode.subtitle):''}${episode.variant==='standard'?'':' · '+safe(episode.variant)}</span>${episode.kind ? kindPill(episode.kind) : finished ? stateBadge(proof) : statePill(episode.state)}</div>${finished ? basisNote(proof) : ''}${slots}</div>`;
}
function workCard(work) {
  const detail = work.seasons.map(season=>`<section><h3>${season.season==='unknown'?'シーズン表記なし':`シーズン ${safe(season.season)}`}</h3>
    ${list(season.episodes.map(episodeRow),'確認できた話数がありません。')}</section>`).join('');
  const kinds = Object.entries(missingKinds).filter(([kind])=>work.missing_kinds?.[kind]>0).map(([kind,label])=>`${label} ${count(work.missing_kinds[kind])}話`);
  return `<details class="card work"><summary><div class="tags">${pill(eraNames[work.era])}${work.year?pill(work.year+'年'):''}</div><h2 class="title-text">${safe(work.title)}</h2>
    <p class="sub">総話数 ${work.total === null ? '不明' : count(work.total)} · 把握済み ${count(work.observed)}話</p>
    <progress aria-label="把握済み話数に対する収録進捗" value="${Number.isFinite(work.collected)?work.collected:0}" max="${Number.isFinite(work.observed)?Math.max(work.observed,1):1}"></progress>
    <p class="sub">収録済み ${count(work.collected)}話${work.collected_unverified>0?`（うち完了・未検証 ${count(work.collected_unverified)}話）`:''}　予約済み ${count(work.scheduled)}話　未収録 ${count(work.missing)}話</p>
    ${kinds.length?`<p class="sub kinds">内訳: ${safe(kinds.join(' · '))}</p>`:''}</summary><div class="details stack">${detail}</div></details>`;
}
function setupLibrary(data, route={}) {
  const search=document.querySelector('#search'), filter=document.querySelector('#filter'), era=document.querySelector('#era'), kind=document.querySelector('#kind');
  if(['collected','scheduled','missing'].includes(route.sub))filter.value=route.sub;
  let limit=24;
  const normalize=s=>s.normalize('NFKC').toLowerCase().replace(/\s/g,'');
  function draw() {
    const found=data.works.filter(w=>normalize(w.title).includes(normalize(search.value))&&(!filter.value||w[filter.value]>0)&&(!era.value||w.era===era.value)&&(!kind.value||w.missing_kinds?.[kind.value]>0));
    document.querySelector('#matches').textContent=`${count(found.length)} 作品 · 進捗は把握済みの話数で集計`;
    document.querySelector('#works').innerHTML=found.length?found.slice(0,limit).map(workCard).join(''):'<p class="empty">検索条件に合う作品がありません。</p>';
    document.querySelector('#more-works').innerHTML=found.length>limit?button('さらに表示','id="more"'):'';
    document.querySelector('#more')?.addEventListener('click',()=>{limit+=24;draw()});
  }
  [search,filter,era,kind].forEach(el=>el.addEventListener(el===search?'input':'change',()=>{limit=24;draw()}));draw();
}
function tabs(titles,name) {
  return `<div class="tabs" aria-label="${safe(name)}">${titles.map((title,i)=>`<button type="button" data-tab="${i}" aria-pressed="${i===0}">${safe(title)}</button>`).join('')}</div><div id="tab-content"></div>`;
}
// ids: tab names usable in the URL hash (#recordings/alternatives/1003); the first tab is the default.
function bindTabs(draw, ids=[], route={}) {
  const controls=[...document.querySelectorAll('[data-tab]')];
  controls.forEach((control,i)=>control.addEventListener('click',()=>{
    controls.forEach(el=>el.setAttribute('aria-pressed',String(el===control)));
    document.querySelector('#tab-content').innerHTML=draw(i);
    bindMore();
  }));
  const start=Math.max(0,ids.indexOf(route.sub));
  controls[start]?.click();
  reveal(route.target);
}
// Jump to the row for a program in the open tab, expanding deferred rows when it is further down the list.
function reveal(program) {
  if(!program)return;
  const find=()=>[...document.querySelectorAll('#tab-content [data-pid]')].find(el=>el.dataset.pid===String(program));
  let target=find();
  if(!target){
    for(const more of document.querySelectorAll('#tab-content details.load-more')){
      const box=more.lastElementChild;
      if(!box.childElementCount&&defers.has(more.dataset.defer))box.innerHTML=defers.get(more.dataset.defer)();
      more.open=true;
      if((target=find()))break;
    }
  }
  if(!target){document.querySelector('#tab-content')?.insertAdjacentHTML('afterbegin','<p class="empty" role="status">リンク先の行は、この一覧では見つかりませんでした。</p>');return;}
  if(target.tagName==='DETAILS')target.open=true;
  target.classList.add('focus-target');
  target.scrollIntoView({block:'center'});
}
function reasonList(row) {
  return (row.evidence || []).length ? `<details><summary>判定根拠</summary><ul class="small-list">${[...new Set(row.evidence)].map(reason=>`<li>${safe(reasonText(reason))}</li>`).join('')}</ul></details>`:'';
}
// Two kinds of evidence, never mixed: why slots were judged the same, and how the episode number was found.
function reasonGroups(row, sameTitle='同一と判定した理由', episodeTitle='話数特定の根拠') {
  const groups=splitReasons(row.evidence);
  const part=(title,items,empty)=>`<h4>${safe(title)}</h4>${items.length?`<ul class="small-list">${items.map(x=>`<li>${safe(x)}</li>`).join('')}</ul>`:`<p class="sub">${safe(empty)}</p>`}`;
  return `<div class="reason-groups">${part(sameTitle,groups.same,'同一判定の根拠は記録されていません')}${part(episodeTitle,groups.episode,'話数特定の根拠は記録されていません')}
    ${groups.other.length?part('その他の根拠',groups.other,''):''}</div>`;
}
function infoFor(row) {
  const job=row.qnap_worker || {};
  const drop=row.epg_drop_counts || {};
  const items = [['予約ID',row.reserve_id ?? ((row.state||row.decision)==='candidate' ? '予約なし' : null)],['識別信頼度',status(row.identity?.confidence)]];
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
function basisNote(row) {
  if(!finishedStates.includes(row.state||row.decision))return '';
  const basis=completionBasis(row);
  return `<p class="basis ${basis.verified?'':'unverified'}"><b>完了の根拠</b> ${safe(basis.text)}</p>`;
}
function record(row) {
  const drop=row.epg_drop_counts;
  return `<details class="record" data-pid="${safe(row.program_id)}"><summary class="line">${oneLine(row)}</summary><div class="record-detail">
  ${basisNote(row)}${kv(infoFor(row))}${drop?kv([['エラー',drop.errorCnt],['スクランブル',drop.scramblingCnt]]):''}
  ${reasonList(row)}${link(row.link)}</div></details>`;
}
const defers=new Map();
function paged(items, draw, empty='データはありません。', limit=18, id='main') {
  if(!items.length)return `<p class="empty">${safe(empty)}</p>`;
  defers.set(id,()=>items.slice(limit).map(draw).join(''));
  return `${items.slice(0,limit).map(draw).join('')}${items.length>limit?`<details class="load-more" data-defer="${safe(id)}"><summary>残り ${count(items.length-limit)} 件</summary><div data-deferred></div></details>`:''}`;
}
const deferred=(items,draw,empty,id)=>paged(items,draw,empty,18,id);
function bindMore() {
  document.querySelectorAll('details.load-more[data-defer]').forEach(more=>more.addEventListener('toggle',function(){
    if(this.open&&this.lastElementChild.childElementCount===0)this.lastElementChild.innerHTML=defers.get(this.dataset.defer)?.()||'';
  }));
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
function tunerList(data) {
  const tuners=data.tuners||[];
  if(!tuners.length)return `<p class="empty" role="status">${safe(tunerNotice(data))}</p>`;
  return list(tuners.map(row=>`<div class="row"><strong>${text(row.name)} <span class="sub">${safe((row.types||[]).join(' / '))}</span></strong>
  ${pill(row.isFault?'異常':!row.isAvailable?'利用不可':row.isFree?'空き':row.isUsing?'使用中':'不明',row.isFree?'ok':'warn')}</div>`));
}
function recordings() {return heading(...pages.recordings)+card('チューナー使用状況','<div id="tuners"></div>')+
  `<div class="tab-wrap"></div>`+tabs(['録画予定','カレンダー','録画履歴','代替放送枠','録画候補'],'録画管理');}
// One alternative slot next to its primary slot: "主枠 … → 代替 …" with the pair's state.
function slotLine(slot) {
  if(!slot)return '<span class="unconfirmed">未確認</span>';
  return `${safe(formatDate(slot.start_at))} ${text(slot.channel)}`;
}
function alternativeRow(row) {
  const pair=row.pair, primary=pair?.primary, own=row.slot||row;
  const jump=primary?.tab&&primary.program_id!=null?`<a class="jump" href="#recordings/${safe(primary.tab)}/${safe(primary.program_id)}">主枠の行へ ›</a>`:'';
  const primaryStatus=primary?pill(primary.status,['reserved','recording'].includes(primary.status)?'ok':''):'';
  const altStatus=!pair?'':pair.state==='secured'?pill('予約あり','ok'):pair.state==='not_needed'?'<span class="pill">予約なし・不要</span>':'<span class="pill">予約なし・待機中</span>';
  return `<section class="record pair" data-pid="${safe(row.program_id)}">
    <div class="line"><span class="when">${formatDate(row.start_at)}</span><span class="station">${text(row.channel)}</span><b class="work">${text(episodeName(row.name))}</b>
      ${episodeTag(row)?`<span class="ep">${episodeTag(row)}</span>`:''}<span class="pill ${pair?.state==='secured'?'ok':''}">${safe(pair?pairStates[pair.state]:'主枠未確認')}</span></div>
    <div class="pair-grid"><div class="pair-slot"><small>主枠</small><p>${primary?slotLine(primary):'<span class="unconfirmed">未確認（対応する主枠を特定できていません）</span>'} ${primaryStatus}</p>${jump}</div>
      <span class="arrow" aria-hidden="true">→</span>
      <div class="pair-slot"><small>代替</small><p>${slotLine(own)} ${altStatus}</p></div></div>
    ${reasonList(row)}${link(row.link)}</section>`;
}
const recordingTabs=['scheduled','calendar','history','alternatives','candidates'], reviewTabs=['duplicates','unidentified','failed','channels'];
function setupRecordings(data, route={}) {
  document.querySelector('#tuners').innerHTML=tunerList(data);
  bindTabs(i=>[()=>deferred(data.scheduled,record,undefined,'scheduled'),()=>'<div id="calendar"></div>',()=>deferred(data.history,record,undefined,'history'),
    ()=>deferred(data.alternatives,alternativeRow,undefined,'alternatives'),
    ()=>`<p class="sub">放送予定のうち、まだ予約していない候補です。</p>${deferred(data.candidates||[],record,'予約していない録画候補はありません。','candidates')}`][i](),recordingTabs,route);
  document.querySelector('[data-tab="1"]').addEventListener('click',()=>{
    const root=document.querySelector('#calendar');
    function draw(offset){
      root.innerHTML=calendar(data.scheduled,offset);
      root.querySelector('#week-prev')?.addEventListener('click',()=>draw(offset-1));
      root.querySelector('#week-next')?.addEventListener('click',()=>draw(offset+1));
    }
    draw(0);
  });
  if(document.querySelector('[data-tab="1"]').getAttribute('aria-pressed')==='true')document.querySelector('[data-tab="1"]').click();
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
// Why a slot sits in the duplicate list, from the decision the planner made for it.
const duplicateWhy = {
  recorded:'同一話が収録済みのため、予約の対象外です', collected:'同一話が NAS に保存済みのため、予約の対象外です',
  encoding:'同一話を変換中のため、予約の対象外です', recording:'同一話を録画中のため、予約の対象外です',
  alternative:'同一話の主枠が別にあるため、代替枠として扱っています', reserved:'同一話を別の放送枠で予約済みのため、予約を重ねません',
};
const duplicateUnknownWhy = {
  recorded:'同一話が収録済みと判定されましたが、対応する録画の記録を特定できていません',
  collected:'同一話が NAS に保存済みと判定されましたが、対応する保存先を特定できていません',
  encoding:'同一話の変換中と判定されましたが、対応する録画の記録を特定できていません',
  recording:'同一話の録画中と判定されましたが、対応する録画の記録を特定できていません',
  alternative:'同一話の代替枠と判定されましたが、主枠を特定できていません',
  reserved:'同一話を別の放送枠で予約済みと判定されましたが、その予約を特定できていません',
};
// "日時 · 局（予約ID n）" with a link to the primary row in 録画管理.
function targetLine(row) {
  const slot=row.related_slot;
  if(slot){
    const ids=slot.reserve_id!=null?`予約ID ${slot.reserve_id}`:slot.recorded_id!=null?`録画ID ${slot.recorded_id}`:'予約IDなし';
    const jump=slot.tab&&slot.program_id!=null?` <a class="jump" href="#recordings/${safe(slot.tab)}/${safe(slot.program_id)}">主枠の行へ ›</a>`:'';
    return `${safe(formatDate(slot.start_at))} ${text(slot.channel)}（${safe(ids)}）${jump}`;
  }
  return row.related_file?`NAS の保存済みファイル（${safe(row.related_file)}）`:'<span class="unconfirmed">未確認</span>';
}
const hasTarget=row=>Boolean(row.related_slot||row.related_file);
function duplicateRow(row) {
  const known=hasTarget(row);
  return `<section class="record dupe" data-pid="${safe(row.program_id)}"><div class="row"><b>${text(episodeName(row.name))}</b>${statePill(row.decision)}</div>
    <p class="sub">${safe(timing(row))} · ${text(row.channel)}</p>
    <p class="target"><b>対応先</b> ${targetLine(row)}</p>
    <p class="why"><b>重複排除に入っている理由</b> ${safe((known?duplicateWhy:duplicateUnknownWhy)[row.decision]||'同一話の別の枠と判定されました')}</p>
    ${reasonGroups(row)}${link(row.link)}</section>`;
}
function duplicatesTab(rows) {
  const known=rows.filter(hasTarget), unknown=rows.filter(row=>!hasTarget(row));
  return `<section class="dupe-group"><h3>対応先あり <span class="sub">${count(known.length)} 件</span></h3>${deferred(known,duplicateRow,'対応先を確認できた重複排除の枠はありません。','dupe-known')}</section>
    <section class="dupe-group dupe-unknown"><h3>対応先 未確認 <span class="sub">${count(unknown.length)} 件</span></h3>
    <p class="sub">重複と判定されたものの、対応する予約・録画の記録をこの画面のデータから特定できていない枠です。各行に、重複タブにある理由を示しています。</p>
    ${deferred(unknown,duplicateRow,'対応先が未確認の枠はありません。','dupe-unknown')}</section>`;
}
function setupReview(data, route={}) {
  const unclear=row=>`<section class="record" data-pid="${safe(row.program_id)}"><div class="row"><b>${text(episodeName(row.name))}</b>${statePill(row.identity?.confidence)}</div>
    <p class="sub">${safe(timing(row))} · ${text(row.channel)}</p><p>${safe(reasonText(row.unresolved_reason))}</p>${reasonList(row)}${link(row.link)}</section>`;
  bindTabs(i=>[()=>duplicatesTab(data.duplicates),()=>deferred(data.unidentified,unclear,undefined,'unidentified'),
    ()=>deferred(data.failed,record,undefined,'failed'),()=>deferred(data.channels,channel,undefined,'channels')][i](),reviewTabs,route);
}
// Trial: results use the same words as the rest of the UI (試験運用 / 収録済み / 未検証).
const trialResult = state => state==='completed' ? ['試験運用: 成功','ok'] : ['failed','waiting_rerun','rejected'].includes(state) ? ['試験運用: 失敗','bad'] : ['試験運用: 結果待ち',''];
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
    const [result,tone]=trialResult(state);
    // One pill for the outcome; the state pill is only added while it says something the outcome does not.
    const pills=`<span class="pill ${tone}">${result}</span>${state&&state!=='completed'?statePill(state):''}${state==='completed'?stateBadge(group.attempt):''}`;
    const trace=group.events.length?`<ul class="trace">${group.events.map(e=>`<li>${formatDate(e.time_ms)} · ${safe(status(e.state))} · ${safe(reasonText(e.reason))}</li>`).join('')}</ul>`
      :'<p class="sub">台帳イベント未取得</p>';
    return `<section class="card"><div class="row"><div><h2 class="title-text">${text(episodeName(row.name))}</h2><p class="sub">${safe(timing(row))} · ${text(row.channel)}</p></div><div class="tags">${pills}</div></div>
      ${stepsHtml}
      <p class="sub">${safe(evidence)}</p>${alts}
      <details><summary>録画品質・履歴</summary>${basisNote(group.attempt||{})}${kv(infoFor(row))}${reasonList(row)}${trace}</details>${link(row.link)}
      </section>`;
  });
  return heading(...pages.trial,pill(data.approval_run?('承認元プレビュー ID ' + data.approval_run):'承認記録なし'))+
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
      ${card('最近の台帳ログ',list(data.events.map(e=>`<p>${formatDate(e.time_ms)} · ${safe(status(e.state))}</p><p class="sub">${safe(reasonText(e.reason))}</p>`),'台帳イベント未取得'))}
      </div></div>`;
}

const renders = {dashboard,library,recordings,review,trial,system};
const setup = {library:setupLibrary,recordings:setupRecordings,review:setupReview,system:bindMore};
let sequence=0,current=null;
// Links look like #recordings/alternatives/1003: screen / tab (or filter) / row to jump to.
function route() {
  const [view='',sub='',target='']=location.hash.slice(1).split('/').map(part=>{try{return decodeURIComponent(part)}catch{return part}});
  return {view:pages[view]?view:'dashboard',sub,target,raw:view};
}
async function navigate(focus=false) {
  const where=route();
  if(where.raw==='content')return;
  const view=where.view;
  const pending=++sequence;
  current=view;
  document.title=pages[view][0]+' · ARMs';
  document.querySelector('#breadcrumb').textContent=pages[view][0];
  document.querySelectorAll('nav a').forEach(a=>a.hash.split('/')[0]==='#'+view?a.setAttribute('aria-current','page'):a.removeAttribute('aria-current'));
  content.dataset.screen=view;
  content.setAttribute('aria-busy','true');
  try {
    const response=await fetch('/ui/api/'+view,{cache:'no-store'});
    if(!response.ok)throw new Error(response.status);
    const data=await response.json();
    if(pending!==sequence)return;
    document.querySelector('#demo-notice').hidden=!data.demo;
    content.innerHTML=renders[view](data);
    setup[view]?.(data,where);
    if(focus&&!where.target){window.scrollTo(0,0);content.focus({preventScroll:true});}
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
