'use strict';
// Home dashboard of the management UI. Pure rendering: it receives the admin state and returns HTML.
// Nothing here reads the DOM, calls an API or writes anything. Charts are inline SVG (no library, no inline style:
// the CSP forbids it), so every size is an SVG attribute and every colour is a CSS class.

const homeDashboard = (() => {
  const esc = value => String(value ?? '').replace(/[&<>"']/g, ch => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'})[ch]);
  const DAY = 86400000;
  const parts = (format, ms) => Object.fromEntries(format.formatToParts(new Date(ms)).map(part => [part.type, part.value]));
  const dayFormat = new Intl.DateTimeFormat('en-CA', {timeZone:'Asia/Tokyo', year:'numeric', month:'2-digit', day:'2-digit'});
  const labelFormat = new Intl.DateTimeFormat('ja-JP', {timeZone:'Asia/Tokyo', month:'numeric', day:'numeric', weekday:'short'});
  const clockFormat = new Intl.DateTimeFormat('ja-JP', {timeZone:'Asia/Tokyo', hour:'2-digit', minute:'2-digit', hourCycle:'h23'});
  const dayKey = ms => { const p = parts(dayFormat, ms); return `${p.year}-${p.month}-${p.day}`; };
  const dayLabel = ms => { const p = parts(labelFormat, ms); return `${p.month}/${p.day}(${p.weekday})`; };
  const clock = ms => { const p = parts(clockFormat, ms); return `${p.hour}:${p.minute}`; };
  const stamp = ms => `${dayLabel(ms)} ${clock(ms)}`;
  const valid = value => Number.isFinite(value);
  const parse = value => value ? Date.parse(value) : NaN;
  const minutesText = minutes => {
    const total = Math.round(minutes);
    return total >= 60 ? `${Math.floor(total / 60)}時間${total % 60 ? `${total % 60}分` : ''}` : `${total}分`;
  };
  const count = (rows, test) => rows.reduce((sum, row) => sum + (test(row) ? 1 : 0), 0);

  // ---- building blocks -------------------------------------------------------------------------------------
  const card = (cls, icon, title, body, extra = '') =>
    `<section class="card manage-panel fun-card ${cls}"><h2><span class="fun-icon" aria-hidden="true">${icon}</span>${esc(title)}${extra}</h2>${body}</section>`;
  const previewCard = (title, body) => card('tone-grape wide', '✨', title, body).replace('<section ', '<section data-preview-result ');
  const pill = (text, tone = '') => `<span class="fun-pill ${tone}">${esc(text)}</span>`;

  // Horizontal stacked bar. parts: [{n, tone, label}]
  function segmentBar(items, summary) {
    const total = items.reduce((sum, item) => sum + item.n, 0);
    let x = 0;
    const rects = total ? items.filter(item => item.n > 0).map(item => {
      const width = item.n / total * 100;
      const rect = `<rect class="seg-${item.tone}" x="${x.toFixed(2)}" y="0" width="${width.toFixed(2)}" height="10"/>`;
      x += width;
      return rect;
    }).join('') : '';
    return `<svg class="seg-bar" viewBox="0 0 100 10" preserveAspectRatio="none" role="img" aria-label="${esc(summary)}"><rect class="seg-none" x="0" y="0" width="100" height="10"/>${rects}</svg>`;
  }
  const legend = items => `<ul class="legend">${items.map(item =>
    `<li><i class="dot seg-${item.tone}" aria-hidden="true"></i>${esc(item.label)} <b>${esc(item.n)}</b></li>`).join('')}</ul>`;
  const summaryOf = items => items.map(item => `${item.label}${item.n}`).join('、');

  // Ring chart. items: [{n, tone}] with n in percent of the whole ring.
  function donut(items, big, small, summary) {
    let offset = 25;
    const rings = items.filter(item => item.n > 0).map(item => {
      const length = Math.min(100, Math.max(0, item.n));
      const ring = `<circle class="ring seg-${item.tone}" cx="21" cy="21" r="15.9155" fill="none" stroke-width="5" stroke-dasharray="${length.toFixed(2)} ${(100 - length).toFixed(2)}" stroke-dashoffset="${offset.toFixed(2)}"/>`;
      offset -= length;
      return ring;
    }).join('');
    return `<svg class="donut" viewBox="0 0 42 42" role="img" aria-label="${esc(summary)}"><circle class="ring seg-none" cx="21" cy="21" r="15.9155" fill="none" stroke-width="5"/>${rings}<text class="donut-big" x="21" y="22.4" text-anchor="middle">${esc(big)}</text><text class="donut-small" x="21" y="27.4" text-anchor="middle">${esc(small)}</text></svg>`;
  }

  // ---- data ------------------------------------------------------------------------------------------------
  const upcoming = state => (state.upcoming || []).filter(row => valid(row.start_ms ?? parse(row.start_at)))
    .map(row => ({...row, start_ms:row.start_ms ?? parse(row.start_at), end_ms:row.end_ms ?? (row.end_at ? parse(row.end_at) : null)}));
  const isRunning = (row, now) => row.start_ms <= now && valid(row.end_ms) && row.end_ms > now;
  function schedule(state, now) {
    const list = upcoming(state).filter(row => isRunning(row, now) || row.start_ms >= now);
    const today = dayKey(now), tomorrow = dayKey(now + DAY), weekEnd = dayKey(now + 7 * DAY);
    const bucket = row => {
      const key = dayKey(row.start_ms);
      return isRunning(row, now) || key === today ? 'today' : key === tomorrow ? 'tomorrow' : key <= weekEnd ? 'week' : 'later';
    };
    const groups = {today:[], tomorrow:[], week:[], later:[]};
    for (const row of list) groups[bucket(row)].push(row);
    return {groups, today, tomorrow, total:list.length, running:list.filter(row => isRunning(row, now))};
  }
  const reviewItems = state => (state.broadcasts || []).filter(row => row.identity?.confidence === 'low' ||
    ['operator_review', 'access_review'].includes(row.decision));
  const pendingSeasons = state => (state.season || []).filter(row => row.state === 'unanswered');
  const reviewCount = state => reviewItems(state).length + pendingSeasons(state).length;
  const candidateCount = state => count(state.broadcasts || [], row => ['candidate', 'alternative'].includes(row.decision));
  const accessCount = state => count(state.broadcasts || [], row => row.decision === 'access_review');

  // ---- panels ----------------------------------------------------------------------------------------------
  function hero(state, ctx) {
    const now = ctx.now.getTime();
    const plan = schedule(state, now);
    const hour = Number(parts(new Intl.DateTimeFormat('ja-JP', {timeZone:'Asia/Tokyo', hour:'2-digit', hourCycle:'h23'}), now).hour);
    const greeting = hour < 5 ? 'こんばんは' : hour < 11 ? 'おはようございます' : hour < 18 ? 'こんにちは' : 'こんばんは';
    const running = plan.running[0];
    const todayCount = plan.groups.today.length, tomorrowCount = plan.groups.tomorrow.length;
    const next = plan.groups.today.concat(plan.groups.tomorrow, plan.groups.week, plan.groups.later).find(row => !isRunning(row, now));
    let line;
    if (running) line = `いま録画中：${episodeName(running.name) || '番組名未確認'}（${clock(running.end_ms)}まで）`;
    else if (todayCount) line = `今日は${todayCount}本の録画が待っています。`;
    else if (tomorrowCount) line = `今日の録画はお休み。明日は${tomorrowCount}本の予定です。`;
    else line = next ? `次の録画は ${stamp(next.start_ms)}。` : '録画の予約はまだありません。プレビューで次の予定をのぞいてみましょう。';
    const mood = running ? 'is-rec' : plan.total ? 'is-ready' : 'is-idle';
    const chips = [state.stopped ? pill('予約停止中', 'warn') : '',
      state.last_sync ? pill(`最終同期 ${stamp(Date.parse(state.last_sync))}`) : pill('未同期', 'warn')].join('');
    return `<section class="fun-hero wide ${mood}" aria-label="今日のようす">
      <svg class="mascot" viewBox="0 0 64 64" role="img" aria-label="録画ようすのマスコット"><line class="mascot-ant" x1="22" y1="12" x2="28" y2="21"/><line class="mascot-ant" x1="42" y1="12" x2="36" y2="21"/>
        <rect class="mascot-body" x="8" y="20" width="48" height="36" rx="10"/><rect class="mascot-screen" x="13" y="25" width="38" height="26" rx="7"/>
        <g class="mascot-eyes"><circle cx="25" cy="36" r="2.6"/><circle cx="39" cy="36" r="2.6"/></g><path class="mascot-mouth" d="M26 43 Q32 48 38 43"/>
        <circle class="mascot-rec" cx="50" cy="26" r="3.2"/></svg>
      <div class="fun-hero-text"><p class="fun-hero-hello">${greeting}！</p><h2>${esc(line)}</h2><div class="fun-chips">${chips}</div></div></section>`;
  }

  function kpis(state, ctx) {
    const plan = schedule(state, ctx.now.getTime());
    const tile = (tone, icon, number, label, jump = '') => {
      const inner = `<span class="kpi-icon" aria-hidden="true">${icon}</span><b class="kpi-num">${esc(number)}</b><span class="kpi-label">${esc(label)}</span>`;
      return jump ? `<button type="button" class="kpi ${tone}" data-tab-jump="${jump}">${inner}</button>` : `<div class="kpi ${tone}">${inner}</div>`;
    };
    return `<div class="kpis wide" role="group" aria-label="きょうの数字">${tile('tone-mint', '🎬', plan.groups.today.length, '今日の録画')}${tile('tone-sky', '🌙', plan.groups.tomorrow.length, '明日の録画')}${tile('tone-sun', '👀', reviewCount(state), '確認待ち', 'review')}${tile('tone-grape', '📝', candidateCount(state), '録画候補', 'recordings')}</div>`;
  }

  function item(row, now) {
    const running = isRunning(row, now);
    const end = valid(row.end_ms) ? `–${clock(row.end_ms)}` : '';
    const badges = [running ? pill('録画中', 'rec') : '', row.source === 'epgstation' ? pill('EPGStation予約', '') : ''].join('');
    return `<li class="sched-item ${running ? 'is-running' : ''}"><div class="sched-time"><b>${clock(row.start_ms)}</b><small>${esc(end)}</small></div>
      <div class="sched-body"><strong class="row-name">${esc(episodeName(row.name) || '番組名未確認')}</strong><small>${esc(row.channel || '局未確認')}${valid(row.start_ms) ? ` · ${dayLabel(row.start_ms)}` : ''}</small>${badges ? `<div class="fun-chips">${badges}</div>` : ''}</div></li>`;
  }
  function schedulePanel(state, ctx) {
    const now = ctx.now.getTime();
    const plan = schedule(state, now);
    const group = (title, rows, empty, limit = 99) => `<div class="sched-group"><h3>${esc(title)}<span>${rows.length}本</span></h3>
      ${rows.length ? `<ul class="sched-list">${rows.slice(0, limit).map(row => item(row, now)).join('')}</ul>
      ${rows.length > limit ? `<details class="sched-more"><summary>ほか${rows.length - limit}本を表示</summary><ul class="sched-list">${rows.slice(limit).map(row => item(row, now)).join('')}</ul></details>` : ''}`
      : `<p class="sub sched-empty">${esc(empty)}</p>`}</div>`;
    return card('tone-mint', '📅', '録画予定', `
      ${group(`今日 ${dayLabel(now)}`, plan.groups.today, '今日の録画はありません')}
      ${group(`明日 ${dayLabel(now + DAY)}`, plan.groups.tomorrow, '明日の録画はありません')}
      ${group('今週（7日以内）', plan.groups.week, '今週のそれ以降の予定はありません', 6)}
      <p class="sub">ARMsの予約と、最終同期時点のEPGStationの予約です。${plan.groups.later.length ? `さらに先の予定が${plan.groups.later.length}本あります。` : ''}</p>`);
  }

  // The result of 「録画予定のプレビュー」: what would be reserved and what is held back. Display only.
  function previewModel(state) {
    const rows = state.broadcasts || [];
    const byStart = (a, b) => parse(a.start_at) - parse(b.start_at) || String(a.program_id).localeCompare(String(b.program_id));
    const selected = rows.filter(row => row.simulation?.state === 'selected').sort(byStart);
    const held = rows.filter(row => row.simulation?.state === 'unallocated').sort(byStart);
    const minutes = selected.reduce((sum, row) => {
      const span = (parse(row.end_at) - parse(row.start_at)) / 60000;
      return sum + (valid(span) && span > 0 ? span : 0);
    }, 0);
    return {selected, held, minutes};
  }
  const episodeText = identity => {
    const episodes = identity?.episodes?.length ? identity.episodes : identity?.episode ? [identity.episode] : [];
    const subtitle = identity?.subtitle ? `「${identity.subtitle}」` : '';
    return episodes.length ? `第${episodes.join('・')}話${subtitle}` : '話数未確定';
  };
  const showName = row => row.identity?.title || episodeName(row.name) || '番組名未確認';
  function previewPanel(state, ctx) {
    const job = state.job || {};
    const head = '録画予定のプレビュー結果';
    if (job.status === 'running' && ['dry-run', 'sync', 'periodic'].includes(job.operation)) {
      const label = job.operation === 'dry-run' ? 'プレビューを作成しています…' : '最新の情報を読み込んでいます…';
      return previewCard(head, `<p class="pv-running" role="status"><span class="spinner" aria-hidden="true"></span>${label}</p>
        <p class="sub">EPGと現在の予約を読み、予約を書き込まずに計算しています。終わると、この場所に結果が出ます。</p>`);
    }
    if (job.status === 'error' && job.operation === 'dry-run') {
      return previewCard(head, `<p class="pv-error" role="alert">プレビューに失敗しました：${esc(job.error || '原因を確認できません')}</p>
        <p class="sub">予約は書き込まれていません。</p>`);
    }
    const preview = state.preview || {};
    if (!state.run || !preview.generated_at) {
      return previewCard(head, '<p>まだ結果がありません。「録画予定のプレビュー」を押すと、予約を書き込まずに、これから予約される予定がここに表示されます。</p>');
    }
    const {selected, held, minutes} = previewModel(state);
    const at = Date.parse(preview.generated_at);
    const dry = preview.mode === 'dry_run';
    const origin = dry ? pill('予約は書き込まれていません', 'ok') : pill(`運用モード「${preview.mode === 'auto' ? '自動録画' : preview.mode === 'trial' ? '試験運用' : preview.mode || '不明'}」の同期結果`, 'warn');
    const tunerless = preview.status === 'tuners_unavailable';
    const reasons = {};
    for (const row of held) { const key = row.simulation.reason || 'unknown'; reasons[key] = (reasons[key] || 0) + 1; }
    const reasonName = code => ctx.holdReasons[code] || `その他（${code}）`;
    const summary = `<div class="pv-summary"><div class="pv-num"><b>${selected.length}</b><span>件が予約される予定</span></div>
      <div class="pv-num"><b>${selected.length ? esc(minutesText(minutes)) : '—'}</b><span>合計の録画時間</span></div>
      <div class="pv-num"><b>${held.length}</b><span>件が保留</span></div></div>`;
    const notice = tunerless ? `<p class="pv-warn" role="status"><strong>予約される予定を選べませんでした。</strong>録画サーバーのチューナー情報（Mirakurun）を取得できなかったためです。0件は「予定なし」ではありません。</p>` :
      !selected.length ? '<p class="pv-warn" role="status">今回の条件では、新しく予約される予定はありません。</p>' : '';
    const selectedList = selected.length ? `<ul class="pv-list" aria-label="予約される予定">${selected.map(row => `<li class="pv-row"><strong class="row-name">${esc(showName(row))}</strong>
      <small>${esc(row.channel || '局未確認')} · ${valid(parse(row.start_at)) ? `${stamp(parse(row.start_at))}${valid(parse(row.end_at)) ? `–${clock(parse(row.end_at))}` : ''}` : '日時未確認'} · ${esc(episodeText(row.identity))}</small></li>`).join('')}</ul>` : '';
    const heldList = held.length ? `<ul class="pv-list" aria-label="保留">${held.map(row => `<li class="pv-row"><strong class="row-name">${esc(showName(row))}</strong>
      <small>${esc(reasonName(row.simulation.reason))}</small></li>`).join('')}</ul>` : '<p class="sub">保留はありません。</p>';
    const reasonChips = Object.entries(reasons).sort((a, b) => b[1] - a[1]).map(([code, n]) => pill(`${reasonName(code)} ${n}`)).join('');
    return previewCard(head, `
      <div class="pv-meta"><span>実行 ${valid(at) ? stamp(at) : '日時未確認'}</span>${origin}</div>
      ${summary}${notice}
      <div class="pv-columns"><div><h3>予約される予定 <span class="count">${selected.length}件</span></h3>${selectedList || '<p class="sub">なし</p>'}</div>
      <div><h3>保留 <span class="count">${held.length}件</span></h3>${reasonChips ? `<div class="fun-chips">${reasonChips}</div>` : ''}${heldList}</div></div>
      ${dry ? '<p class="sub">この結果は計算だけで、EPGStationへの予約は書き込まれていません。</p>' : '<p class="sub">「録画予定のプレビュー」を押すと、予約を書き込まずに計算し直せます。</p>'}`);
  }

  // A recording only counts as verified once its files were checked (same rule as the recordings tab: completionBasis()).
  const recordingKind = row => row.recording_state === 'success' && !completionBasis(row).verified ? 'unverified' : row.recording_state;
  const recordingTones = {reserved:'info', recording:'rec', success:'ok', unverified:'unv', failed:'bad', corrupt:'bad', review:'warn', uncollected:'mute', deleted:'mute'};
  const resultIcons = {success:'✅', unverified:'☑️', failed:'❌', corrupt:'❌', review:'⚠️', recording:'🔴', reserved:'🕒', uncollected:'💤', deleted:'🗑️'};
  const resultNames = {success:'録画完了', unverified:'録画完了（未検証）', failed:'録画失敗', corrupt:'ファイル破損', review:'確認待ち', recording:'録画中', reserved:'予約済み', uncollected:'未収録', deleted:'意図的削除'};
  // Newest result first. The ledger lists rows in the order they were reserved, which is not the order they finished.
  const resultTime = row => [row.end_ms, row.start_ms].find(value => valid(value)) ?? -Infinity;
  const recentResults = (rows, limit = 5) => rows.map((row, index) => ({row, index})).filter(({row}) => row.recording_state !== 'reserved')
    .sort((a, b) => resultTime(b.row) - resultTime(a.row) || b.index - a.index).slice(0, limit).map(({row}) => row);
  function resultsPanel(state) {
    const rows = state.bookings || [];
    if (!rows.length) return card('tone-coral', '🎞️', '録画の結果', '<p>台帳に録画の記録がまだありません。</p>');
    const tally = {info:0, rec:0, ok:0, unv:0, bad:0, warn:0, mute:0};
    for (const row of rows) tally[recordingTones[recordingKind(row)] || 'mute'] += 1;
    const items = [{n:tally.info, tone:'info', label:'予約済み'}, {n:tally.rec, tone:'rec', label:'録画中'}, {n:tally.ok, tone:'ok', label:'完了（検証済み）'},
      {n:tally.unv, tone:'unv', label:'完了（未検証）'}, {n:tally.bad, tone:'bad', label:'失敗・破損'}, {n:tally.warn, tone:'warn', label:'確認待ち'}, {n:tally.mute, tone:'mute', label:'その他'}];
    const recent = recentResults(rows);
    return card('tone-coral', '🎞️', '録画の結果', `
      <p class="sub">ARMsが記録した録画 ${rows.length}件の内訳</p>
      ${segmentBar(items, `録画の内訳：${summaryOf(items.filter(i => i.n))}`)}${legend(items.filter(i => i.n))}
      ${recent.length ? `<h3>最近の結果</h3><ul class="recent-list">${recent.map(row => { const kind = recordingKind(row); const at = resultTime(row);
        return `<li><span aria-hidden="true">${resultIcons[kind] || '•'}</span>
        <div><strong class="row-name">${esc(episodeName(row.name) || '番組名未確認')}</strong><small>${esc(resultNames[kind] || kind)}${valid(at) ? ` · ${stamp(at)}` : ''}</small></div></li>`; }).join('')}</ul>` : ''}`);
  }

  const encodingTones = {queued:'info', running:'rec', success:'ok', failed:'bad', cancelled:'bad'};
  function encodingPanel(state) {
    const rows = state.bookings || [];
    const tally = {info:0, rec:0, ok:0, bad:0};
    for (const row of rows) if (encodingTones[row.encoding_state]) tally[encodingTones[row.encoding_state]] += 1;
    const items = [{n:tally.info, tone:'info', label:'待機中'}, {n:tally.rec, tone:'rec', label:'変換中'}, {n:tally.ok, tone:'ok', label:'変換成功'}, {n:tally.bad, tone:'bad', label:'失敗・取消'}];
    const monitor = state.auto_safety?.monitor || {};
    const busy = tally.info + tally.rec;
    const workerLine = valid(monitor.pending) || valid(monitor.working)
      ? `<p class="sub">ワーカーの監視値：待機 ${esc(monitor.pending ?? '不明')}件 · 変換中 ${esc(monitor.working ?? '不明')}件</p>` : '';
    return card('tone-sun', '⚙️', '変換の状況', `
      <p class="enc-lead">${busy ? `<b>${busy}件</b>が変換の順番待ち・変換中です。` : '変換待ちはありません ✨'}</p>
      ${items.some(i => i.n) ? `${segmentBar(items, `変換の内訳：${summaryOf(items.filter(i => i.n))}`)}${legend(items.filter(i => i.n))}` : '<p class="sub">変換の記録はまだありません。</p>'}
      <p>変換ワーカー ${monitor.worker === 'running' ? pill('稼働中', 'ok') : monitor.worker ? pill('停止', 'bad') : pill('未確認', 'warn')}</p>${workerLine}`);
  }

  const storageLevels = {ok:['余裕あり', 'ok'], caution:['注意', 'warn'], warning:['警告', 'warn'], danger:['危険', 'bad'], unknown:['未確認', '']};
  // The NAS card: free space of the storage ARMs itself mounts. EPGStation's recording storage is a separate card.
  const nasTitle = 'NASストレージ';
  const nasSource = '<p class="sub">ARMsがマウントしている保存先（NAS）の空き容量です。</p>';
  function storagePanel(state) {
    const health = state.storage_health || {};
    if (!(health.capacity > 0) || !valid(health.free)) {
      return card('tone-sky', '💾', nasTitle, '<p>容量を確認できません。</p><p class="sub">保存先（NAS）が未設定、または監視結果がありません。</p>');
    }
    const cap = health.capacity, free = Math.min(cap, Math.max(0, health.free));
    const freePct = free / cap * 100;
    const [levelText, levelTone] = storageLevels[health.status] || storageLevels.unknown;
    const tone = health.status === 'danger' ? 'bad' : health.status === 'warning' || health.status === 'caution' ? 'warn' : 'ok';
    const ring = donut([{n:100 - freePct, tone}], `${Math.round(freePct)}%`, '空き', `ストレージ：空き${Math.round(freePct)}パーセント（${gib(free, 1)} / ${gib(cap, 1)}）`);
    const pending = valid(health.projected_free) ? Math.min(free, Math.max(0, free - health.projected_free)) : 0;
    const bar = [{n:cap - free, tone}, {n:pending, tone:'info'}, {n:free - pending, tone:'none'}];
    const floorPct = valid(health.floor) ? Math.min(100, Math.max(0, (cap - health.floor) / cap * 100)) : null;
    const markerBar = `<svg class="seg-bar has-floor" viewBox="0 0 100 10" preserveAspectRatio="none" role="img" aria-label="容量の内訳：使用済み、予約・変換の見込み、空き。安全停止の下限は${esc(gib(health.floor, 1))}">
      <rect class="seg-none" x="0" y="0" width="100" height="10"/>${(() => { let x = 0; return bar.filter(i => i.n > 0 && i.tone !== 'none').map(i => { const w = i.n / cap * 100; const r = `<rect class="seg-${i.tone}" x="${x.toFixed(2)}" y="0" width="${w.toFixed(2)}" height="10"/>`; x += w; return r; }).join(''); })()}
      ${floorPct == null ? '' : `<line class="floor-line" x1="${floorPct.toFixed(2)}" y1="-1" x2="${floorPct.toFixed(2)}" y2="11"/>`}</svg>`;
    return card('tone-sky', '💾', nasTitle, `${nasSource}
      <div class="storage-main">${ring}<div class="storage-facts"><p>${pill(levelText, levelTone)}</p><p><b>${esc(gib(free, 1))}</b> 空き</p><p class="sub">総容量 ${esc(gib(cap, 1))}</p></div></div>
      ${markerBar}
      <ul class="legend"><li><i class="dot seg-${tone}" aria-hidden="true"></i>使用済み</li><li><i class="dot seg-info" aria-hidden="true"></i>予約・変換の見込み</li><li><i class="dot floor-dot" aria-hidden="true"></i>安全停止の下限</li></ul>
      <p class="sub">自動録画の停止下限 ${esc(gib(health.floor, 1))} · 見込みの空き ${esc(gib(health.projected_free, 1))} · 安全停止まで ${health.forecast_days == null ? '予測不能' : `${esc(health.forecast_days)}日`}</p>`);
  }

  // EPGStation's recording storage (state.capacity). Unlike the NAS card this is a usage rate, not a free rate.
  const capacityReasons = {
    not_checked:'まだ確認していません。「最新情報に更新」を押すと確認します。',
    fetch_failed:'EPGStationから容量の情報を取得できませんでした。EPGStationが起動しているか、接続先の設定を確認してください。',
    invalid_response:'EPGStationの応答が想定と異なるため、使用率を計算できません。EPGStationのバージョンと録画先の状態を確認してください。',
    storage_not_found:'EPGStationのストレージ一覧に、ARMsの録画先が見つかりません。EPGStationの録画先の名前を確認してください。',
  };
  function capacityPanel(state) {
    const capacity = state.capacity || {ok:false, reason:'not_checked'};
    const readable = capacity.ok === true && valid(capacity.used_percent) && valid(capacity.free_bytes) && capacity.total_bytes > 0;
    const [levelText, levelTone] = storageLevels[readable ? capacity.level : 'unknown'] || storageLevels.unknown;
    const limits = valid(capacity.warning_percent) && valid(capacity.danger_percent);
    const at = parse(capacity.observed_at);
    const alert = typeof capacity.notify === 'boolean' ? `<div class="fun-chips">${pill(`Discordアラート ${capacity.notify ? 'オン' : 'オフ'}`, capacity.notify ? 'ok' : '')}</div>` : '';
    const meta = `${limits ? `<p class="sub">使用率の閾値：警告 ${esc(capacity.warning_percent)}% · 危険 ${esc(capacity.danger_percent)}%</p>` : ''}
      <p class="sub">${readable && capacity.name ? `録画先「${esc(capacity.name)}」 · ` : ''}確認 ${valid(at) ? stamp(at) : '未確認'}</p>${alert}`;
    const panel = body => card('tone-mint', '🗄️', '録画ストレージ（EPGStation）', `<p class="sub">EPGStationが録画を書き込むストレージの使用率です。</p>${body}`);
    if (!readable) {
      const reason = capacity.ok === true ? 'invalid_response' : capacity.reason;
      return panel(`<p>${pill(levelText, 'warn')} 使用率を確認できません。</p>
        <p class="pv-warn">${Object.hasOwn(capacityReasons, reason) ? capacityReasons[reason] : '原因を確認できません。'}</p>
        <p class="sub">確認できない間は、新しい使用率アラートを作りません。</p>${meta}`);
    }
    const used = Math.min(100, Math.max(0, capacity.used_percent));
    const usedText = `${used === 100 ? 100 : used.toFixed(1)}%`;
    const tone = levelTone || 'mute';
    const marks = limits ? [capacity.warning_percent, capacity.danger_percent].map(value =>
      `<line class="floor-line" x1="${Number(value).toFixed(2)}" y1="-1" x2="${Number(value).toFixed(2)}" y2="11"/>`).join('') : '';
    const barLabel = `使用率${usedText}${limits ? `。警告の閾値${capacity.warning_percent}%、危険の閾値${capacity.danger_percent}%` : ''}`;
    return panel(`
      <div class="storage-main">${donut([{n:used, tone}], usedText, '使用', `録画ストレージ：使用率${usedText}、${levelText}`)}<div class="storage-facts"><p>${pill(levelText, levelTone)}</p><p><b>${esc(gib(capacity.free_bytes, 1))}</b> 空き</p><p class="sub">総容量 ${esc(gib(capacity.total_bytes, 1))}</p></div></div>
      <svg class="seg-bar has-floor" viewBox="0 0 100 10" preserveAspectRatio="none" role="img" aria-label="${esc(barLabel)}"><rect class="seg-none" x="0" y="0" width="100" height="10"/><rect class="seg-${tone}" x="0" y="0" width="${used.toFixed(2)}" height="10"/>${marks}</svg>
      <ul class="legend"><li><i class="dot seg-${tone}" aria-hidden="true"></i>使用済み</li><li><i class="dot seg-none" aria-hidden="true"></i>空き</li>${limits ? '<li><i class="dot floor-dot" aria-hidden="true"></i>警告・危険の閾値</li>' : ''}</ul>
      ${meta}`);
  }

  const tunerNames = {GR:'地デジ', BS:'BS', CS:'CS'};
  function serverPanel(state) {
    const server = state.server || {}, monitor = state.auto_safety?.monitor || {};
    const row = (icon, name, text, tone = '') => `<li class="srv-row ${tone}"><span class="srv-icon" aria-hidden="true">${icon}</span><div><strong>${esc(name)}</strong><small>${esc(text)}</small></div></li>`;
    const tuners = Array.isArray(server.tuners) ? server.tuners : null;
    const kinds = {};
    for (const types of tuners || []) { const name = (types || []).map(t => tunerNames[t] || t).join('・') || '種別不明'; kinds[name] = (kinds[name] || 0) + 1; }
    const chips = tuners?.length ? `<div class="fun-chips tuners">${Object.entries(kinds).map(([name, n]) => pill(`📻 ${name} ×${n}`)).join('')}</div>` : '';
    const rows = [
      server.epg_version ? row('✅', 'EPGStation', `接続できました（v${server.epg_version}・最終同期時点）`, 'ok') : row('❓', 'EPGStation', '接続状態を確認できません'),
      tuners ? (tuners.length ? row('✅', 'チューナー（Mirakurun）', `利用できるチューナー ${tuners.length}基`, 'ok') : row('⚠️', 'チューナー（Mirakurun）', '利用できるチューナーが登録されていません', 'warn'))
        : row('⚠️', 'チューナー（Mirakurun）', '取得できませんでした（最終同期時点）。予約の選定ができません。', 'warn'),
      server.storage?.ok ? row('✅', '保存先（NAS）', '接続できます', 'ok') : row(server.storage?.reason === 'storage_not_configured' ? '➖' : '⚠️', '保存先（NAS）',
        server.storage?.reason === 'storage_not_configured' ? '未設定です' : server.storage?.reason ? '確認が必要です' : '確認できません', server.storage?.reason === 'storage_not_configured' ? '' : 'warn'),
      monitor.worker === 'running' ? row('✅', '変換ワーカー', '稼働中', 'ok') : monitor.worker ? row('⚠️', '変換ワーカー', '停止しています', 'warn') : row('❓', '変換ワーカー', '監視結果がありません'),
    ];
    const reserved = valid(server.existing_reservations) ? `<p class="sub">EPGStationの予約 ${esc(server.existing_reservations)}件${valid(server.reservation_conflicts) ? ` · 競合 ${esc(server.reservation_conflicts)}件` : ''}</p>` : '';
    return card('tone-sky', '📡', '録画サーバー', `<ul class="srv-list">${rows.join('')}</ul>${chips}${reserved}
      <p class="sub">最終同期時点の情報です（画面を開いた時点のライブ確認ではありません）。取得できない項目は表示しません。</p>`);
  }

  const receptionTones = {available:'ok', unavailable:'bad', unknown:'mute'};
  function channelsPanel(state, ctx) {
    const all = state.channels || [];
    const active = all.filter(row => !(row.policy?.excluded) && row.in_scope !== false);
    if (!all.length) return card('tone-grape', '📺', 'チャンネルの受信', '<p>同期後にチャンネルが表示されます。</p>');
    const effective = row => { const set = row.policy?.reception; return set && set !== 'auto' ? set : row.reception || 'unknown'; };
    const tally = {ok:0, bad:0, mute:0};
    const lines = ['GR', 'BS', 'CS'].map(type => {
      const rows = active.filter(row => row.type === type);
      const t = {ok:0, bad:0, mute:0};
      for (const row of rows) { const tone = receptionTones[effective(row)] || 'mute'; t[tone] += 1; tally[tone] += 1; }
      const items = [{n:t.ok, tone:'ok', label:'受信可'}, {n:t.bad, tone:'bad', label:'受信不可'}, {n:t.mute, tone:'mute', label:'未確認'}];
      return rows.length ? `<div class="ch-line"><span class="ch-name">${tunerNames[type]}<small>${rows.length}局</small></span>${segmentBar(items, `${tunerNames[type]}の受信：${summaryOf(items.filter(i => i.n))}`)}</div>` : '';
    }).join('');
    const items = [{n:tally.ok, tone:'ok', label:'受信可'}, {n:tally.bad, tone:'bad', label:'受信不可'}, {n:tally.mute, tone:'mute', label:'未確認'}];
    const contract = {subscribed:0, free:0, unsubscribed:0, unknown:0};
    for (const row of active) {
      const label = ctx.subscriptionLabel(row);
      contract[label === '契約あり' ? 'subscribed' : label === '無料' ? 'free' : label === '契約なし' ? 'unsubscribed' : 'unknown'] += 1;
    }
    const waiting = accessCount(state);
    return card('tone-grape', '📺', 'チャンネルの受信', `
      <p class="sub">録画対象 ${active.length}局${all.length - active.length ? `（無効・対象外 ${all.length - active.length}局）` : ''}</p>
      <div class="ch-lines">${lines}</div>${legend(items)}
      <p class="ch-contract">契約：${[['契約あり', contract.subscribed], ['無料', contract.free], ['契約なし', contract.unsubscribed], ['未確認', contract.unknown]].map(([name, n]) => `${esc(name)} <b>${n}</b>`).join(' · ')}</p>
      ${waiting ? `<p class="pv-warn">受信・契約の確認待ちの放送が <b>${waiting}件</b> あります。</p>` : ''}
      <div class="manage-actions"><button type="button" data-action="to-channels">チャンネル設定を開く</button></div>`);
  }

  return {hero, kpis, schedulePanel, previewPanel, previewModel, resultsPanel, encodingPanel, capacityPanel, storagePanel, serverPanel, channelsPanel,
    schedule, reviewCount, candidateCount, accessCount, card, dayKey, minutesText, recentResults};
})();
