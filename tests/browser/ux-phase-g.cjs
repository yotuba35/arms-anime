// UX Phase G display regression checks: preview result, schedule, charts. No browser, network, or recording operations.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const read = file => fs.readFileSync('arms/web/' + file, 'utf8');
const sandbox = vm.createContext({});
vm.runInContext(read('vocab.js') + '\n' + read('manage-home.js') + '\nthis.home = homeDashboard;', sandbox);
const home = sandbox.home;
const holdReasons = {tuner_or_schedule_conflict:'チューナーの空きがない（他の予約と重なる）', channel_unavailable:'受信・契約が未確認'};
const subscriptionLabel = row => row.sub || '未確認';
const NOW = new Date('2026-12-12T12:00:00+09:00');
const ctx = {now:NOW, holdReasons, subscriptionLabel};
const at = (hours, minutes = 0) => new Date(NOW.getTime() + hours * 3600000 + minutes * 60000).toISOString();

function broadcast(id, title, simulation, extra = {}) {
  return {program_id:id, name:`${title} #1`, channel:'テスト局', decision:'candidate', start_at:'2026-12-13T01:00:00+09:00', end_at:'2026-12-13T01:30:00+09:00',
    identity:{title, episode:'1', subtitle:'はじまり', confidence:'high'}, simulation, ...extra};
}
const base = () => ({run:5, last_sync:'2026-12-12T00:18:58+09:00', job:{status:'idle'}, stopped:false, broadcasts:[], season:[], bookings:[], channels:[], upcoming:[],
  preview:{run:5, generated_at:'2026-12-12T00:18:58+09:00', mode:'dry_run', status:'dry_run'}, server:{}, storage_health:{}, auto_safety:{monitor:{}}});
const every = html => assert(!/\sstyle=/.test(html), 'inline style attributes are blocked by the CSP: ' + html.slice(0, 120));

// --- 1: running -> result without a reload, and the result content
{
  const state = base();
  state.job = {status:'running', operation:'dry-run'};
  const running = home.previewPanel(state, ctx);
  assert(running.includes('プレビューを作成しています') && running.includes('data-preview-result') && running.includes('spinner'));
  assert(!running.includes('予約される予定</h3>'));
  state.job = {status:'done', operation:'dry-run'};
  state.broadcasts = [
    broadcast(1, '星降る港', {state:'selected'}), broadcast(2, '月灯り郵便', {state:'selected'}, {start_at:'2026-12-12T23:30:00+09:00', end_at:'2026-12-13T00:30:00+09:00', channel:'別の局'}),
    broadcast(3, '重なる番組', {state:'unallocated', reason:'tuner_or_schedule_conflict'}), broadcast(4, '未確認の局', {state:'unallocated', reason:'channel_unavailable'}),
    broadcast(5, '代替', {state:'alternate'}), broadcast(6, '対象外', undefined)];
  const done = home.previewPanel(state, ctx);
  assert(!done.includes('spinner') && done.includes('data-preview-result'));
  assert(done.includes('予約は書き込まれていません') && done.includes('実行 12/12(土) 00:18'));
  assert(done.includes('<b>2</b><span>件が予約される予定') && done.includes('<b>2</b><span>件が保留') && done.includes('<b>1時間30分</b>'));
  assert(done.includes('星降る港') && done.includes('第1話「はじまり」') && done.includes('別の局'));
  assert(done.indexOf('月灯り郵便') < done.indexOf('星降る港'), 'selected rows are ordered by start time');
  assert(done.includes('重なる番組') && done.includes('チューナーの空きがない') && done.includes('受信・契約が未確認'));
  assert(!done.includes('>代替<') && !done.includes('>対象外<'), 'alternates and unsimulated rows are neither reserved nor held');
  assert(!done.includes('undefined') && !done.includes('null') && !done.includes('NaN'));
  every(done);
  const model = home.previewModel(state);
  assert.equal(model.selected.length, 2); assert.equal(model.held.length, 2); assert.equal(model.minutes, 90);
}

// --- 2: zero is never shown as "nothing to reserve" when the tuners could not be read
{
  const state = base();
  state.preview.status = 'tuners_unavailable';
  state.broadcasts = [broadcast(4, '未確認の局', {state:'unallocated', reason:'channel_unavailable'})];
  const html = home.previewPanel(state, ctx);
  assert(html.includes('予約される予定を選べませんでした') && html.includes('Mirakurun') && html.includes('0件は「予定なし」ではありません'));
  const none = base();
  assert(home.previewPanel(none, ctx).includes('新しく予約される予定はありません'));
  const empty = {...base(), run:null, preview:{}};
  assert(home.previewPanel(empty, ctx).includes('まだ結果がありません'));
}

// --- 3: a non-preview run is labelled as such and never claims that nothing was written
{
  const state = base();
  state.preview.mode = 'auto';
  const html = home.previewPanel(state, ctx);
  assert(html.includes('自動録画') && !html.includes('予約は書き込まれていません'));
  state.job = {status:'error', operation:'dry-run', error:'EPGStationに接続できません'};
  const failed = home.previewPanel(state, ctx);
  assert(failed.includes('プレビューに失敗しました') && failed.includes('EPGStationに接続できません') && failed.includes('予約は書き込まれていません'));
}

// --- 4: schedule groups today / tomorrow / this week; running is flagged; nothing is invented
{
  const state = base();
  state.upcoming = [
    {name:'録画中の番組 #4', channel:'局A', start_ms:NOW.getTime() - 600000, end_ms:NOW.getTime() + 1200000, source:'arms'},
    {name:'夜の番組 #2', channel:'局B', start_ms:NOW.getTime() + 9 * 3600000, end_ms:NOW.getTime() + 9.5 * 3600000, source:'arms'},
    {name:'明日の番組 #1', channel:'局C', start_ms:NOW.getTime() + 24 * 3600000, end_ms:NOW.getTime() + 24.5 * 3600000, source:'arms'},
    {name:'手動予約', channel:'局D', start_ms:NOW.getTime() + 4 * 24 * 3600000, end_ms:null, source:'epgstation'},
    {name:'ずっと先', channel:'局E', start_ms:NOW.getTime() + 11 * 24 * 3600000, end_ms:null, source:'arms'},
    {name:'終わった番組', channel:'局F', start_ms:NOW.getTime() - 7200000, end_ms:NOW.getTime() - 3600000, source:'arms'}];
  const plan = home.schedule(state, NOW.getTime());
  assert.equal(JSON.stringify(plan.groups.today.map(r => r.name)), JSON.stringify(['録画中の番組 #4', '夜の番組 #2']));
  assert.equal(JSON.stringify(plan.groups.tomorrow.map(r => r.name)), JSON.stringify(['明日の番組 #1']));
  assert.equal(JSON.stringify(plan.groups.week.map(r => r.name)), JSON.stringify(['手動予約']));
  assert.equal(JSON.stringify(plan.groups.later.map(r => r.name)), JSON.stringify(['ずっと先']));
  const html = home.schedulePanel(state, ctx);
  assert(html.includes('録画中') && html.includes('第4話') && html.includes('EPGStation予約') && html.includes('さらに先の予定が1本'));
  assert(html.includes('今日 12/12(土)') && html.includes('明日 12/13(日)') && !html.includes('終わった番組'));
  every(html);
  const hero = home.hero(state, ctx);
  assert(hero.includes('いま録画中') && hero.includes('is-rec'));
  const kpi = home.kpis(state, ctx);
  assert(kpi.includes('<b class="kpi-num">2</b><span class="kpi-label">今日の録画') && kpi.includes('data-tab-jump="review"') && kpi.includes('data-tab-jump="recordings"'));
  const quiet = base();
  assert(home.schedulePanel(quiet, ctx).includes('今日の録画はありません') && home.hero(quiet, ctx).includes('録画の予約はまだありません'));
  // The JST day boundary decides today/tomorrow, not the viewer's clock.
  const late = new Date('2026-12-12T23:50:00+09:00');
  const edge = {...base(), upcoming:[{name:'日付をまたぐ', channel:'局', start_ms:late.getTime() + 20 * 60000, end_ms:late.getTime() + 50 * 60000, source:'arms'}]};
  assert.equal(home.schedule(edge, late.getTime()).groups.tomorrow.length, 1);
}

// --- 5: charts are SVG with text alternatives, no inline style, and degrade when data is missing
{
  const state = base();
  state.storage_health = {capacity:1000 * 1024 ** 3, free:420 * 1024 ** 3, floor:100 * 1024 ** 3, projected_free:380 * 1024 ** 3, forecast_days:30, status:'ok'};
  const html = home.storagePanel(state);
  assert(html.includes('<svg class="donut"') && html.includes('空き42パーセント') && html.includes('余裕あり') && html.includes('floor-line'));
  assert(html.includes('安全停止まで 30日') && html.includes('総容量'));
  every(html);
  state.storage_health.status = 'danger';
  assert(home.storagePanel(state).includes('危険'));
  assert(home.storagePanel(base()).includes('容量を確認できません'));
  const odd = base(); odd.storage_health = {capacity:100, free:500, floor:10, projected_free:900};
  every(home.storagePanel(odd));
  assert(!/NaN|undefined/.test(home.storagePanel(odd)));

  const results = base();
  results.bookings = [{name:'A #1', recording_state:'success', encoding_state:'success'}, {name:'B #2', recording_state:'failed', encoding_state:'failed'},
    {name:'C #3', recording_state:'recording', encoding_state:'queued'}, {name:'D #4', recording_state:'reserved', encoding_state:'not_started'},
    {name:'E #5', recording_state:'success', encoding_state:'running'}];
  const recorded = home.resultsPanel(results);
  assert(recorded.includes('<svg class="seg-bar"') && recorded.includes('role="img"') && recorded.includes('最近の結果') && recorded.includes('❌'));
  assert(!recorded.includes('D 第4話') && recorded.indexOf('E 第5話') < recorded.indexOf('A 第1話'), 'recent results list the newest first and skip merely reserved rows');
  const encoded = home.encodingPanel(results);
  assert(encoded.includes('<b>2件</b>が変換の順番待ち・変換中') && encoded.includes('失敗・取消'));
  every(recorded + encoded);
  assert(home.encodingPanel(base()).includes('変換待ちはありません'));
  assert(home.resultsPanel(base()).includes('記録がまだありません'));
}

// --- 6: server and channels show only what was reported
{
  const state = base();
  state.server = {epg_version:'2.10.0', tuners:null, storage:{ok:false, reason:'storage_not_configured'}, existing_reservations:2, reservation_conflicts:0};
  const down = home.serverPanel(state);
  assert(down.includes('v2.10.0') && down.includes('取得できませんでした') && down.includes('未設定です') && down.includes('EPGStationの予約 2件'));
  assert(!down.includes('📻'), 'no tuner chips when tuners could not be read');
  state.server.tuners = [['GR'], ['BS', 'CS']];
  state.auto_safety.monitor = {worker:'running'};
  const up = home.serverPanel(state);
  assert(up.includes('利用できるチューナー 2基') && up.includes('地デジ ×1') && up.includes('BS・CS ×1') && up.includes('稼働中'));
  assert(home.serverPanel(base()).includes('接続状態を確認できません'));
  every(down + up);

  const channels = base();
  channels.channels = [
    {id:1, name:'局1', type:'GR', reception:'available', in_scope:true, policy:{}, sub:'無料'}, {id:2, name:'局2', type:'GR', reception:'unknown', in_scope:true, policy:{reception:'unavailable'}, sub:'未確認'},
    {id:3, name:'局3', type:'BS', reception:'unknown', in_scope:true, policy:{}, sub:'契約あり'}, {id:4, name:'局4', type:'CS', reception:'available', in_scope:true, policy:{excluded:true}},
    {id:5, name:'局5', type:'CS', reception:'available', in_scope:false, policy:{}}];
  channels.broadcasts = [{decision:'access_review', identity:{}}, {decision:'candidate', identity:{}}];
  const html = home.channelsPanel(channels, ctx);
  assert(html.includes('録画対象 3局（無効・対象外 2局）') && html.includes('受信・契約の確認待ちの放送が <b>1件</b>') && html.includes('data-action="to-channels"'));
  assert(html.includes('地デジ') && html.includes('BS') && !html.includes('CS<small>'));
  assert(/契約：契約あり <b>1<\/b> · 無料 <b>1<\/b> · 契約なし <b>0<\/b> · 未確認 <b>1<\/b>/.test(html));
  every(html);
}

// --- 7: names from the outside are escaped everywhere
{
  const state = base();
  const hostile = '<img src=x onerror=alert(1)>';
  state.broadcasts = [broadcast(1, hostile, {state:'selected'})];
  state.upcoming = [{name:hostile, channel:hostile, start_ms:NOW.getTime() + 3600000, end_ms:NOW.getTime() + 7200000, source:'arms'}];
  state.bookings = [{name:hostile, recording_state:'failed', encoding_state:'failed'}];
  for (const html of [home.previewPanel(state, ctx), home.schedulePanel(state, ctx), home.resultsPanel(state), home.hero(state, ctx)]) assert(!html.includes('<img'), html.slice(0, 200));
}

// --- 9: unverified recordings are never called "完了"; recent results are ordered by result time
{
  const manage = read('manage.js');
  const context = vm.createContext({});
  const wording = manage.slice(manage.indexOf('const recording = value'), manage.indexOf('const encoding = value')) +
    manage.slice(manage.indexOf('const bookingResult'), manage.indexOf('\n', manage.indexOf('const bookingResult')));
  vm.runInContext(read('vocab.js') + '\n' + wording + '\nthis.bookingResult = bookingResult;', context);
  const T = NOW.getTime(), H = 3600000;
  const rec = (name, extra) => ({name, recording_state:'success', encoding_state:'success', start_ms:T - 30 * H, end_ms:T - 30 * H + 1800000, ...extra});
  const rows = [rec('検証済み #1', {integrity_verified:true}), rec('TS検証済み #2', {ts_integrity_verified:true}),
    rec('根拠つき #3', {evidence:['ts_and_encoded_mp4_size_duration_streams_verified']}), rec('未検証 #4', {}), rec('検査不合格 #5', {integrity_verified:false})];
  const html = home.resultsPanel({...base(), bookings:rows});
  assert(html.includes('完了（検証済み） <b>3</b>') && html.includes('完了（未検証） <b>2</b>'), 'verified and unverified are counted apart');
  assert(!/>完了 <b>/.test(html), 'there is no plain "完了" count');
  assert(html.includes('seg-unv') && html.includes('完了（未検証）2'));
  const line = number => {
    const found = html.match(new RegExp('<li><span aria-hidden="true">([^<]*)</span>\\s*<div><strong class="row-name">[^<]*第' + number + '話</strong><small>([^<]*)</small>'));
    assert(found, `row ${number} is listed`);
    return {icon:found[1], text:found[2]};
  };
  rows.forEach((row, index) => {
    const shown = line(index + 1);
    assert(shown.text.startsWith(context.bookingResult(row)), `${row.name}: "${shown.text}" must be worded like the recordings tab ("${context.bookingResult(row)}")`);
    assert.equal(shown.icon, index < 3 ? '✅' : '☑️', row.name);
  });
  assert(line(4).text.startsWith('録画完了（未検証）') && line(1).text.startsWith('録画完了 '));
  every(html);

  // The ledger lists rows in reservation order; the newest result must come first and must not fall out of the list.
  const ledger = [
    {name:'最新の結果 #1', recording_state:'failed', start_ms:T - 1 * H, end_ms:T - 0.5 * H},
    {name:'二番目 #2', recording_state:'success', integrity_verified:true, start_ms:T - 3 * H, end_ms:T - 2.5 * H},
    {name:'予約済み #9', recording_state:'reserved', start_ms:T + 5 * H, end_ms:T + 5.5 * H},
    ...[10, 9, 8, 7, 6, 5].map((days, n) => ({name:`古い結果 #${n + 3}`, recording_state:'success', integrity_verified:true, start_ms:T - days * 24 * H, end_ms:T - days * 24 * H + 1800000})),
    {name:'時刻なし #20', recording_state:'failed'}];
  const names = list => JSON.stringify(Array.from(list, row => row.name));
  assert.equal(names(home.recentResults(ledger)), names([ledger[0], ledger[1], ledger[8], ledger[7], ledger[6]]));
  const panel = home.resultsPanel({...base(), bookings:ledger});
  assert(panel.indexOf('最新の結果') < panel.indexOf('二番目') && panel.indexOf('二番目') < panel.indexOf('古い結果'));
  assert(!panel.includes('予約済み 第9話</strong>') && !panel.includes('時刻なし 第20話</strong>'), 'reserved rows and rows without a time stay out of the list');
  assert(panel.includes('12/12(土) 11:30'), 'the result time is shown');
  // reserved first but finished last, and the reverse
  const swapped = [{name:'先に予約 #1', recording_state:'success', integrity_verified:true, start_ms:T - 8 * H, end_ms:T - 7.5 * H},
    {name:'後に予約 #2', recording_state:'success', integrity_verified:true, start_ms:T - 5 * H, end_ms:T - 4.5 * H},
    {name:'さらに後 #3', recording_state:'success', integrity_verified:true, start_ms:T - 9 * H, end_ms:T - 0.2 * H}];
  assert.equal(names(home.recentResults(swapped)), names([swapped[2], swapped[1], swapped[0]]));
}

// --- 8: wiring and styles
{
  const manage = read('manage.js'), css = read('manage-home.css'), page = read('manage.html');
  assert(page.includes('manage-home.js') && page.includes('manage-home.css'));
  assert(manage.includes('homeDashboard') && manage.includes("data-action=\"to-channels\"") && manage.includes('id="channel-settings"'));
  assert(manage.includes("identity_requires_review") && manage.includes('tuner_or_schedule_conflict'));
  assert(manage.includes('プレビューが完了しました'), 'completion is announced without a reload');
  assert(/prefers-reduced-motion:no-preference\)\{[\s\S]*animation/.test(css), 'motion only when allowed');
  assert(!/<script[^>]*src=["']https?:/.test(page) && !/https?:\/\//.test(read('manage-home.js') + css), 'no external libraries or fonts');
  assert(css.includes('max-width:760px') && css.includes('repeat(2,minmax(0,1fr))'));
  assert(!/style=/.test(read('manage-home.js')), 'the dashboard renderer never writes inline styles');
  // Selection and booking paths keep their old behaviour.
  assert(manage.includes("send('approve'"));
}
console.log('UX Phase G display regression checks passed');
