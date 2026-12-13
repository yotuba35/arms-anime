'use strict';
// Operation-regression tests for the Phase J delete dialog. They load the real manage-recorded.js and vocab.js
// and drive the controller with answers that arrive when the test says so (no DOM, no network).
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const web = path.join(__dirname, '..', '..', 'arms', 'web');
const read = name => fs.readFileSync(path.join(web, name), 'utf8');

function load() {
  const sandbox = {
    escape: value => String(value ?? '').replace(/[&<>"']/g, ch => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'})[ch]),
    when: value => `@${value}`, encoding: value => value, panel: (title, body) => body, notify() {}, api() {},
    content: {}, console,
  };
  const context = vm.createContext(sandbox);
  vm.runInContext(read('vocab.js') + '\n;this.episodeName = episodeName; this.gib = gib;', context);
  return vm.runInContext(read('manage-recorded.js') + '\n;recordedLibrary', context);
}

const GIB = 1024 ** 3;
const row = (token, recordedId, extra = {}) => ({
  token, name: `番組${token} #1`, work: `番組${token}`, episode: '1', subtitle: null, channel: '架空放送', start_at: '2026-12-01T00:00:00+09:00',
  status: 'complete', recording_state: 'success', encoding_state: 'success', recorded_id: recordedId, ts_bytes: GIB, mp4_bytes: GIB,
  total_bytes: 2 * GIB, save_path: `recorded/ARMs/${token}`, link: `https://tv.example.test/#/recorded/detail/${recordedId}`,
  link_reason: null, deleted_at: null, delete_block: null, ...extra,
});
const payload = (...rows) => ({rows, counts: {complete: rows.length, in_progress: 0, failed: 0, review: 0, deleted: 0}, can_delete: true, public_url: 'https://tv.example.test', link_source: 'public'});
const failure = (message, extra) => Object.assign(new Error(message), extra);

// A fake backend whose answers are released by the test, in any order.
function harness() {
  const library = load();
  const calls = [], notes = [], waiting = [];
  const paints = {list: 0, dialog: 0};
  let active = true;
  const deps = {
    api(route, body) {
      calls.push({route, body});
      if (route === 'recorded') return Promise.resolve(harness.listing);
      return new Promise((resolve, reject) => waiting.push({resolve, reject, body}));
    },
    notify: (text, error) => notes.push({text, error: !!error}),
    isActive: () => active, onList: () => paints.list++, onDialog: () => paints.dialog++, onLoadError() {},
  };
  const controller = library.createController(deps);
  return {library, controller, calls, notes, waiting, paints, setActive: value => { active = value; }};
}
harness.listing = payload(row('A', 5), row('B', 6));
const deletes = h => h.calls.filter(call => call.route === 'recorded/delete');
// Objects built inside the vm context have another Object prototype; compare them as plain JSON.
const plain = value => JSON.parse(JSON.stringify(value));
const shown = h => h.library.dialogHtml(h.controller.state.pending, !!h.controller.state.inflight);

test('the dialog cannot be closed or switched to another recording while a delete is running', async () => {
  const h = harness();
  await h.controller.mount();
  assert.ok(h.controller.open('A'));
  const sending = h.controller.confirm(h.controller.state.pending.id);
  // Cancel and "open B" during the request are both refused, so what is shown stays the target of the request.
  assert.equal(h.controller.cancel(), false);
  assert.equal(h.controller.open('B'), false);
  assert.equal(h.controller.state.pending.row.token, 'A');
  assert.match(shown(h), /data-rec-cancel disabled/);
  assert.match(shown(h), /data-rec-confirm[^>]*disabled/);
  assert.equal(h.notes.at(-1).error, true);
  h.waiting[0].reject(failure('EPGStationが削除を受け付けませんでした', {status: 422, outcome: 'unchanged'}));
  await sending;
  // The error belongs to A, the dialog still shows A, and confirming again sends A (never B).
  assert.equal(h.controller.state.pending.row.token, 'A');
  assert.match(shown(h), /番組A/);
  assert.doesNotMatch(shown(h), /番組B/);
  assert.match(shown(h), /録画は削除されていません/);
  h.controller.confirm(h.controller.state.pending.id);
  assert.deepEqual(plain(deletes(h).map(call => call.body)), [
    {token: 'A', recorded_id: 5, confirm: true}, {token: 'A', recorded_id: 5, confirm: true}]);
});

test('the delete buttons of every row are disabled while one delete is running', async () => {
  const h = harness();
  await h.controller.mount();
  h.controller.open('A');
  h.controller.confirm(h.controller.state.pending.id);
  const html = h.library.listHtml(h.controller.state.data, true);
  assert.equal((html.match(/data-rec-delete="/g) || []).length, 2);
  assert.equal((html.match(/data-rec-delete="[^"]*"\s+disabled/g) || []).length, 2);
  assert.match(html, /data-rec-delete-reason="busy"/);
});

test('a confirm from an old dialog (stale operation id) sends nothing', async () => {
  const h = harness();
  await h.controller.mount();
  h.controller.open('A');
  const oldId = h.controller.state.pending.id;
  h.controller.cancel();
  h.controller.open('B');
  assert.equal(await h.controller.confirm(oldId), false);
  assert.equal(deletes(h).length, 0);
  h.controller.confirm(h.controller.state.pending.id);
  assert.deepEqual(plain(deletes(h).map(call => call.body.token)), ['B']);
});

test('cancel and reopen before sending always targets the row that is shown', async () => {
  const h = harness();
  await h.controller.mount();
  h.controller.open('A');
  h.controller.cancel();
  assert.equal(h.controller.state.pending, null);
  h.controller.open('B');
  assert.match(shown(h), /番組B/);
  h.controller.confirm(h.controller.state.pending.id);
  assert.deepEqual(plain(deletes(h).map(call => call.body)), [{token: 'B', recorded_id: 6, confirm: true}]);
});

test('leaving the tab during a delete: the late answer does not touch the new screen, and no second delete can start', async () => {
  const h = harness();
  await h.controller.mount();
  h.controller.open('A');
  const sending = h.controller.confirm(h.controller.state.pending.id);
  await h.controller.mount();  // another tab, then back to the library
  assert.equal(h.controller.state.pending, null);
  assert.equal(h.controller.open('B'), false);  // still refused: A has not finished
  const dialogPaints = h.paints.dialog;
  h.waiting[0].reject(failure('EPGStationが削除を受け付けませんでした', {status: 422, outcome: 'unchanged'}));
  await sending;
  assert.equal(h.controller.state.pending, null);  // the failure was not drawn into a dialog of the new screen
  assert.ok(h.paints.dialog >= dialogPaints);
  assert.equal(h.notes.at(-1).error, true);
  assert.ok(h.controller.open('B'));  // free again
});

test('a delete that succeeds after the tab was left reloads the list instead of trusting a stale answer', async () => {
  const h = harness();
  await h.controller.mount();
  h.controller.open('A');
  const sending = h.controller.confirm(h.controller.state.pending.id);
  await h.controller.mount();
  harness.listing = payload(row('B', 6));
  const loads = h.calls.filter(call => call.route === 'recorded').length;
  h.waiting[0].resolve({ok: true, ...payload(row('A', 5, {status: 'deleted', link: null, delete_block: 'already_deleted'}), row('B', 6))});
  await sending;
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(h.calls.filter(call => call.route === 'recorded').length, loads + 1);
  assert.match(h.notes.at(-1).text, /削除しました/);
  harness.listing = payload(row('A', 5), row('B', 6));
});

test('a successful delete closes the dialog and shows the new list', async () => {
  const h = harness();
  await h.controller.mount();
  h.controller.open('A');
  const sending = h.controller.confirm(h.controller.state.pending.id);
  h.waiting[0].resolve({ok: true, ...payload(row('A', 5, {status: 'deleted', link: null}), row('B', 6))});
  assert.equal(await sending, true);
  assert.equal(h.controller.state.pending, null);
  assert.equal(h.controller.state.data.rows[0].status, 'deleted');
  assert.equal(h.notes.at(-1).error, false);
});

test('a lost reply is shown as an unknown outcome, never as "not deleted"', async () => {
  for (const error of [failure('EPGStationへ接続できませんでした', {status: 502, outcome: 'unknown'}),
                       new TypeError('Failed to fetch'), failure('サーバーエラー', {status: 500})]) {
    const h = harness();
    await h.controller.mount();
    h.controller.open('A');
    const sending = h.controller.confirm(h.controller.state.pending.id);
    h.waiting[0].reject(error);
    await sending;
    const html = shown(h);
    assert.match(html, /data-rec-error="unknown"/);
    assert.match(html, /削除されている可能性があります/);
    assert.match(html, /EPGStationで録画が残っているか確認/);
    assert.match(html, /ARMsの履歴への反映も確認できません/);
    assert.doesNotMatch(html, /履歴はまだ変更していません/);  // the server may have deleted and updated the ledger before the reply was lost
    assert.doesNotMatch(html, /削除されていません/);
    assert.doesNotMatch(h.notes.at(-1).text, /削除されていません/);
    assert.match(html, /data-rec-check href="https:\/\/tv\.example\.test\/#\/recorded\/detail\/5" target="_blank" rel="noopener noreferrer"/);
    assert.doesNotMatch(html, /data-rec-confirm/);  // no blind retry of a delete whose result is unknown
    assert.equal(await h.controller.confirm(h.controller.state.pending.id), false);
    assert.equal(deletes(h).length, 1);
    // Closing re-reads the library so the list reflects whatever really happened.
    const loads = h.calls.filter(call => call.route === 'recorded').length;
    h.controller.cancel();
    assert.equal(h.calls.filter(call => call.route === 'recorded').length, loads + 1);
  }
});

test('a rejection the server proved harmless is shown as "not deleted" and can be retried', async () => {
  for (const error of [failure('録画IDが履歴と一致しません', {status: 422, outcome: 'unchanged'}),
                       failure('ログインしてください', {status: 401}),
                       failure('同期中です', {status: 409, outcome: 'unchanged'})]) {
    const h = harness();
    await h.controller.mount();
    h.controller.open('A');
    const sending = h.controller.confirm(h.controller.state.pending.id);
    h.waiting[0].reject(error);
    await sending;
    assert.match(shown(h), /data-rec-error="unchanged"/);
    assert.match(shown(h), /録画は削除されていません/);
    assert.match(shown(h), /data-rec-confirm/);
  }
});

test('the dialog shows the details of the recording that will be sent', async () => {
  const h = harness();
  await h.controller.mount();
  h.controller.open('B');
  const html = shown(h);
  for (const text of ['番組B', '第1話', '2.00 GiB', 'recorded/ARMs/B', '6', '元に戻せません', '再録画されません']) assert.ok(html.includes(text), text);
});

test('error classification: only a server-proven or pre-handler rejection claims "not deleted"', () => {
  const {describe} = load();
  assert.equal(describe(failure('x', {status: 422, outcome: 'unchanged'})).kind, 'unchanged');
  assert.equal(describe(failure('x', {status: 422})).kind, 'unchanged');
  assert.equal(describe(failure('x', {status: 502, outcome: 'unknown'})).kind, 'unknown');
  assert.equal(describe(failure('x', {status: 500})).kind, 'unknown');
  assert.equal(describe(new TypeError('network')).kind, 'unknown');
});

test('a reply lost after the server already deleted and updated the ledger: nothing claims the history is unchanged, and the refresh shows the truth', async () => {
  const h = harness();
  await h.controller.mount();
  h.controller.open('A');
  const sending = h.controller.confirm(h.controller.state.pending.id);
  // The server finished (EPGStation delete + ledger update), but the answer never reached the browser.
  harness.listing = payload(row('A', 5, {status: 'deleted', recording_state: 'deleted', link: null, delete_block: 'already_deleted', deleted_at: '2026-12-13T10:00:00+09:00'}), row('B', 6));
  h.waiting[0].reject(new TypeError('Failed to fetch'));
  await sending;
  const html = shown(h);
  assert.match(html, /data-rec-error="unknown"/);
  assert.match(html, /ARMsの履歴への反映も確認できません/);
  assert.match(html, /閉じて一覧を更新/);
  assert.doesNotMatch(html, /履歴はまだ変更していません|削除されていません/);
  assert.doesNotMatch(h.notes.at(-1).text, /履歴はまだ変更していません|削除されていません/);
  // Closing re-reads the library; the row now shows what really happened and cannot be deleted a second time.
  h.controller.cancel();
  await new Promise(resolve => setImmediate(resolve));
  const reloaded = h.controller.state.data.rows.find(item => item.token === 'A');
  assert.equal(reloaded.status, 'deleted');
  assert.equal(h.controller.open('A'), false);
  assert.equal(deletes(h).length, 1);
  harness.listing = payload(row('A', 5), row('B', 6));
});
