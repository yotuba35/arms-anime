// Display-only regression checks for UX Phase B; no browser, network, or recording operations.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const vocab = fs.readFileSync('arms/web/vocab.js', 'utf8');
const app = fs.readFileSync('arms/web/app.js', 'utf8').split('const systemTheme=')[0];
const context = vm.createContext({document:{querySelector:()=>({})}, Intl, CSS:{escape:x=>x}, location:{hash:''}});
vm.runInContext(vocab + app, context);
const run = expression => vm.runInContext(expression, context);
const bad = html => /undefined|null|NaN/.test(html);

// --- 6: completion basis and 完了（未検証）
assert.equal(run(`completionBasis({}).verified`), false);
assert(run(`completionBasis({}).text`).includes('EPGStationの録画情報のみで判定、ファイル検証は未実施'));
assert.equal(run(`completionBasis({integrity_verified:true}).verified`), true);
assert.equal(run(`completionBasis({evidence:['ts_and_encoded_mp4_size_duration_streams_verified']}).verified`), true);
assert.equal(run(`completionBasis({source:'archive'}).verified`), false);
assert.equal(run(`completionBasis({integrity_verified:false}).failed`), true);
const unverified = run(`stateBadge({state:'completed'})`);
assert(unverified.includes('完了（未検証）') && unverified.includes('pill warn'));
assert(run(`stateBadge({state:'completed',ts_integrity_verified:true})`).includes('>収録済み<'));
assert(run(`stateBadge({state:'reserved'})`).includes('予約済み'));
assert(run(`record({state:'completed',reserve_id:1})`).includes('EPGStationの録画情報のみで判定、ファイル検証は未実施'));
assert(!run(`record({state:'reserved'})`).includes('完了の根拠'));

// --- 1: closed rows show 日時・局・話数・状態
const closed = run(`record({name:'作品 #2',channel:'局A',start_at:'2026-12-12T18:00:00+09:00',state:'reserved',program_id:7})`);
const summary = closed.match(/<summary[\s\S]*?<\/summary>/)[0];
for (const part of ['12/12(土) 18:00', '局A', '作品 第2話', '予約済み']) assert(summary.includes(part), part);
assert(run(`record({name:'作品',channel:'局A',state:'reserved'})`).match(/<summary[\s\S]*?<\/summary>/)[0].includes('話数未確認'));
assert(run(`record({name:'作品',identity:{episode:'4'},state:'reserved'})`).match(/<summary[\s\S]*?<\/summary>/)[0].includes('第4話'));
assert(!bad(closed));

// --- 2: missing kinds in the library
const work = {title:'作品',year:'2026',era:'new',total:null,observed:4,collected:1,scheduled:1,missing:2,
  missing_kinds:{before_air:1,missed:1,rerun_wait:0,alt_reserved:0},
  seasons:[{season:'1',episodes:[
    {number:'1',variant:'standard',state:'collected'},
    {number:'2',variant:'standard',state:'missing',kind:'before_air',next_slot:{program_id:5,start_at:'2026-12-14T01:00:00+09:00',channel:'局B',tab:'scheduled'},alt_slot:{program_id:6,start_at:'2026-12-16T01:00:00+09:00',channel:'局C',tab:'alternatives'}},
    {number:'3',variant:'standard',state:'missing',kind:'missed',next_slot:null,alt_slot:null}]}]};
const card = run(`workCard(${JSON.stringify(work)})`);
for (const part of ['放送前', '取り逃し', '次の放送枠', '代替枠の候補', 'href="#recordings/scheduled/5"', 'href="#recordings/alternatives/6"', '内訳: 放送前 1話 · 取り逃し 1話', '未確認（放送予定が見つかっていません）']) assert(card.includes(part), part);
assert(!bad(card));
const review = run(`episodeRow(${JSON.stringify({number:'1',variant:'standard',state:'missing',kind:'before_air',next_slot:{program_id:8,start_at:'2026-12-14T01:00:00+09:00',channel:'局B',tab:null,decision:'access_review'},alt_slot:null})})`);
assert(review.includes('受信・契約の確認待ちのため予約対象外') && review.includes('href="#review/channels"'));
assert(run(`recordingsLink({decision:'operator_excluded',tab:null})`).includes('録画対象外に設定済み'));
assert.equal(run(`recordingsLink({decision:'candidate',tab:null})`), '');
assert(run(`library({})`).includes('未収録の種別'));
// Finished episodes say whether the files were verified, and why they count as complete.
const finishedWork = {title:'作品',year:'2026',era:'new',total:null,observed:3,collected:3,collected_unverified:2,scheduled:0,missing:0,missing_kinds:{},
  seasons:[{season:'1',episodes:[
    {number:'1',variant:'standard',state:'completed',proof:{integrity_verified:true,evidence:[]}},
    {number:'2',variant:'standard',state:'completed',proof:{integrity_verified:null,evidence:[],source:null}},
    {number:'3',variant:'standard',state:'collected',proof:{source:'archive',evidence:[]}}]}]};
const finishedCard = run(`workCard(${JSON.stringify(finishedWork)})`);
for (const part of ['（うち完了・未検証 2話）', '完了（未検証）', 'EPGStationの録画情報のみで判定、ファイル検証は未実施', 'NAS の保存済みファイル情報', 'ファイル検証済み']) assert(finishedCard.includes(part), part);
assert.equal((finishedCard.match(/完了（未検証）/g) || []).length, 2); // the two unverified episodes
assert(finishedCard.includes('>収録済み<'));
assert(!bad(finishedCard));
// Candidates are a tab of 録画管理, so a library link to them lands on a row.
assert(run(`recordings()`).includes('録画候補'));
assert(run(`recordingTabs`).includes('candidates'));
assert(run(`record({name:'作品 #3',channel:'局A',start_at:'2026-12-18T01:00:00+09:00',decision:'candidate',program_id:11})`).includes('録画候補（未予約）'));
assert(run(`record({name:'作品 #3',decision:'candidate',program_id:11})`).includes('予約なし'));

// --- 3: pairs
const pair = state => run(`alternativeRow(${JSON.stringify({program_id:3,name:'作品 #2',channel:'局B',start_at:'2026-12-14T01:00:00+09:00',
  pair:{state,primary:{program_id:2,channel:'局A',start_at:'2026-12-12T18:00:00+09:00',status:'reserved',tab:'scheduled'},alternative_reserved:state==='secured'}})})`);
const waiting = pair('waiting');
for (const part of ['主枠', '代替', '予約済み', '予約なし・待機中', '待機', 'href="#recordings/scheduled/2"', '局A', '局B']) assert(waiting.includes(part), part);
assert(pair('secured').includes('確保済み') && pair('secured').includes('予約あり'));
assert(pair('not_needed').includes('不要（主枠の収録完了）'));
assert(run(`alternativeRow({program_id:3,name:'作品',pair:null})`).includes('主枠未確認'));

// --- 4: duplicates tab
const known = {program_id:1,name:'作品 #1',channel:'局B',start_at:'2026-12-13T00:00:00+09:00',decision:'alternative',evidence:['equivalent_episode_candidate','episode_label','episode_source:epg_title','calendar_station_time_title','epg_genre:0'],
  related_slot:{program_id:2,channel:'局A',start_at:'2026-12-12T18:00:00+09:00',reserve_id:701,tab:'scheduled'}};
const unknown = {program_id:9,name:'作品 #9',channel:'局B',start_at:'2026-12-13T00:00:00+09:00',decision:'recorded',evidence:['existing_recording'],related_slot:null,related_file:null};
const tab = run(`duplicatesTab(${JSON.stringify([known, unknown])})`);
for (const part of ['12/12(土) 18:00 局A（予約ID 701）', 'href="#recordings/scheduled/2"', '同一と判定した理由', '話数特定の根拠', '対応先 未確認', '対応先あり', '重複排除に入っている理由',
  '同一話が収録済みと判定されましたが、対応する録画の記録を特定できていません']) assert(tab.includes(part), part);
assert(tab.indexOf('対応先あり') < tab.indexOf('作品 第1話') && tab.indexOf('作品 第1話') < tab.indexOf('対応先 未確認'));
assert(tab.indexOf('対応先 未確認') < tab.indexOf('作品 第9話'));
assert(!/episode_source|calendar_station_time_title|equivalent_episode_candidate/.test(tab));
const groups = run(`splitReasons(['equivalent_episode_candidate','episode_source:epg_title','weird_new_code'])`);
assert.deepEqual(JSON.parse(JSON.stringify(groups)), {same:['既存候補と同一話'], episode:['EPG の番組名に話数あり'], other:['その他の根拠（weird_new_code）']});
assert(!bad(tab));

// --- 5: dashboard links
const dashboard = run(`dashboard(${JSON.stringify({upcoming:[],active:[],counts:{completed:1,works:1,duplicates:2,failures:3,unidentified:4,detected_works:5},storage:{},service:'snapshot',mode:'dry_run',demo:true})})`);
for (const href of ['#library/collected', '#review/duplicates', '#review/failed', '#review/unidentified']) assert(dashboard.includes(`href="${href}"`), href);
assert(dashboard.includes('収録済みがある作品') && !dashboard.includes('収集作品'));
assert(!bad(dashboard));

// --- 7: trial
const trial = run(`trial({episodes:[{primary:{},attempt:{reserve_id:701,state:'completed'},events:[],observation:{},alternatives:[],proof:[]}],approval_run:4})`);
assert(trial.includes('台帳イベント未取得') && trial.includes('試験運用: 成功') && trial.includes('承認元プレビュー ID 4'));
assert.equal((trial.match(/試験運用: /g) || []).length, 1);
assert(!trial.includes('>試験成功<') && !trial.includes('>未検証<'));
assert(run(`trial({episodes:[{primary:{},attempt:{state:'reserved'},events:[{time_ms:1,state:'reserved',reason:'received_reserve_id'}],observation:{},alternatives:[],proof:[]}]})`).includes('EPGStation の予約IDを取得'));
assert(run(`system({settings:{},channels:[],calendar:{},events:[]})`).includes('台帳イベント未取得'));

// --- 8: tuner wording
assert(run(`tunerList({demo:true,tuners:[]})`).includes('デモでは外部サービスに接続しません'));
assert(run(`tunerList({tuners:[],connection:{mirakurun:{ok:false,reason:'unreachable'}}})`).includes('Mirakurun に接続できません'));
assert(run(`tunerList({tuners:[],connection:{mirakurun:{ok:false,reason:'timeout'}}})`).includes('タイムアウト'));
assert(run(`tunerList({tuners:[],connection:{mirakurun:{ok:false,reason:'http_503'}}})`).includes('HTTP 503'));
assert(run(`tunerList({tuners:[],connection:{mirakurun:{ok:true}}})`).includes('チューナーが登録されていません'));
assert(run(`tunerList({tuners:[],connection:{}})`).includes('確認できませんでした'));
assert(run(`checkConnections({demo:true})`).includes('デモでは外部サービスに接続しません'));
assert(run(`checkConnections({connection:{epg:{ok:false,reason:'http_500'},mirakurun:{ok:false,reason:'unreachable'}}})`).includes('原因: HTTP 500'));

// --- 9: vocabulary
assert.equal(run(`reasonText('episode_source:epg_title')`), 'EPG の番組名に話数あり');
assert(!run(`reasonText('brand_new_code')`).startsWith('brand'));
assert.equal(run(`gib(2180451387)`), '2.03 GiB');
assert.equal(run(`gib(0)`), '0.00 GiB');
assert.equal(run(`gib(null)`), '未確認');
assert.equal(run(`gib(1024*1024*1024*840, 1)`), '840.0 GiB');
assert.equal(run(`auditText('settings')`), '設定を保存');
assert(run(`auditText('zzz')`).startsWith('その他の操作'));
assert.deepEqual(JSON.parse(JSON.stringify(run(`policyNames`))), {favorite:'お気に入り', priority:'優先', record:'録画', automatic:'おまかせ', low:'低優先', exclude:'除外'});

// manage UI sources use the shared names and units
const manage = fs.readFileSync('arms/web/manage.js', 'utf8');
const library = fs.readFileSync('arms/web/manage-library.js', 'utf8');
assert(manage.includes('policyNames') && library.includes('policyNames'));
assert(!manage.includes("'録画する'") && !library.includes('優先録画'));
assert(!/\$\{escape\(row\.(ts|mp4)_bytes[^}]*\)\} B/.test(manage));
assert(manage.includes('gib(row.ts_bytes)') && manage.includes('auditText(row.action)'));

// --- 10: tap targets
for (const file of ['style.css', 'manage.css', 'manage-library.css']) {
  const css = fs.readFileSync('arms/web/' + file, 'utf8');
  assert(/max-width:760px\),\(pointer:coarse\)\{[\s\S]*min-height:44px/.test(css), file);
}
console.log('UX Phase B display regression checks passed');
