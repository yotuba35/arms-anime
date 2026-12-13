'use strict';

// Phase J: recording library. Lists what ARMs recorded, links to EPGStation's player and deletes through EPGStation.
// The delete dialog is driven by `createController`, which owns all state and never touches the DOM, so every
// asynchronous answer can be checked against the dialog and screen it belongs to (and is unit-tested in tests/js).
const recordedLibrary = (() => {
  const statusNames = {complete:'録画完了', in_progress:'録画中・変換中', failed:'録画失敗', review:'確認待ち', deleted:'削除済み'};
  const filterNames = [['', 'すべて'], ['complete', '録画完了'], ['in_progress', '録画中・変換中'], ['failed', '録画失敗'], ['review', '確認待ち'], ['deleted', '削除済み']];
  const blockText = {
    host_disabled:'ホストで録画の削除が無効です（検証環境などでは ARMS_ADMIN_ALLOW_BOOKING=1 が必要）',
    no_recorded_id:'EPGStationの録画IDがまだ確認できていないため削除できません',
    in_progress:'録画中または変換中のため削除できません',
    busy:'別の録画の削除を処理中です。完了までお待ちください',
    already_deleted:'',
  };
  const linkText = {
    no_recorded_id:'再生リンクなし: EPGStationの録画IDがまだ確認できていません',
    deleted:'削除済みのため再生できません',
    no_url:'再生リンクなし: EPGStationのURL（ARMS_EPG_PUBLIC_URL）が未設定です',
  };
  const view = {query:'', status:''};
  const safeLink = url => typeof url === 'string' && /^https?:\/\//i.test(url) ? url : null;
  const episodeLabel = row => row.episode ? `第${row.episode}話` : (/#\d/.test(row.name || '') ? '' : '話数未確認');
  const heading = row => [row.work || '作品名未確認', episodeLabel(row)].filter(Boolean).join(' ');
  const sizeText = row => row.total_bytes == null ? '容量未確認'
    : `${row.status === 'deleted' ? '削除前 ' : ''}${gib(row.total_bytes)}${row.ts_bytes != null && row.mp4_bytes != null ? `（TS ${gib(row.ts_bytes)} · MP4 ${gib(row.mp4_bytes)}）` : ''}`;

  // "Not deleted" is only claimed when the server proved it (or never ran the request). A lost connection, a 5xx
  // or an unreadable follow-up leaves the outcome unknown: the recording may already be gone.
  function describe(error) {
    const detail = error?.message || '原因を取得できませんでした';
    const status = error?.status;
    const unchanged = error?.outcome === 'unchanged' || (!error?.outcome && status >= 400 && status < 500);
    if (unchanged) return {kind:'unchanged', text:`${detail}（録画は削除されていません）`};
    return {kind:'unknown', text:`削除の結果を確認できませんでした。実際には削除されている可能性があります。EPGStationで録画が残っているか確認してください。ARMsの履歴への反映も確認できません。「閉じて一覧を更新」で最新の状態を読み込んでください。（${detail}）`};
  }

  function createController(deps) {
    const s = {data:null, pending:null, inflight:null, screen:0, ids:0, loads:0};
    async function load() {
      const mine = ++s.loads, screen = s.screen;
      try {
        const next = await deps.api('recorded');
        if (mine !== s.loads || screen !== s.screen) return;
        s.data = next;
        deps.onList();
      } catch (error) {
        if (mine !== s.loads || screen !== s.screen) return;
        deps.onLoadError(error);
      }
    }
    // A new screen (tab change or redraw) starts clean, but a delete still on its way stays tracked in `inflight`.
    function mount() {
      s.screen += 1;
      s.pending = null;
      s.data = null;
      return load();
    }
    function open(token) {
      if (s.inflight) { deps.notify(blockText.busy, true); return false; }
      const row = s.data?.rows.find(item => item.token === token);
      if (!row || row.delete_block || !s.data.can_delete) return false;
      s.pending = {id: ++s.ids, row, result: null};
      deps.onDialog();
      return true;
    }
    function cancel() {
      if (s.inflight) return false;
      const was = s.pending;
      s.pending = null;
      deps.onDialog();
      if (was?.result?.kind === 'unknown') load();
      return true;
    }
    async function confirm(id) {
      const dialog = s.pending;
      if (!dialog || dialog.id !== id || s.inflight || dialog.result?.kind === 'unknown') return false;
      const op = {id: dialog.id, row: dialog.row, screen: s.screen};
      s.inflight = op;
      dialog.result = null;
      deps.onList();
      deps.onDialog();
      let reply = null, failure = null;
      try {
        reply = await deps.api('recorded/delete', {token: op.row.token, recorded_id: op.row.recorded_id, confirm: true});
      } catch (error) {
        failure = error;
      }
      s.inflight = null;
      const sameScreen = op.screen === s.screen;
      const sameDialog = sameScreen && s.pending?.id === op.id;
      if (!failure) {
        deps.notify(`「${episodeName(heading(op.row))}」を削除しました。ARMsの履歴には「削除済み」として残しています。`);
        if (sameScreen) { s.loads += 1; s.data = reply; if (sameDialog) s.pending = null; }
        else if (deps.isActive()) load();
      } else {
        const outcome = describe(failure);
        deps.notify(outcome.text, true);
        if (sameDialog) s.pending.result = outcome;
        else if (outcome.kind === 'unknown' && deps.isActive()) load();
      }
      deps.onList();
      deps.onDialog();
      return !failure;
    }
    return {state: s, load, mount, open, cancel, confirm};
  }

  function matches(row) {
    const query = view.query.normalize('NFKC').toLocaleLowerCase().trim();
    const names = `${row.work || ''} ${row.name || ''} ${row.subtitle || ''}`.normalize('NFKC').toLocaleLowerCase();
    return (!query || names.includes(query)) && (!view.status || row.status === view.status);
  }

  function itemHtml(row, busy) {
    const url = safeLink(row.link);
    const play = url
      ? `<a class="rec-play" href="${escape(url)}" target="_blank" rel="noopener noreferrer">▶ EPGStationで再生<span class="sr-only">（新しいタブで開きます）</span></a>`
      : `<small class="rec-reason" data-rec-link-reason="${escape(row.link_reason || 'no_url')}">${escape(linkText[row.link_reason] || linkText.no_url)}</small>`;
    const block = row.delete_block || (busy ? 'busy' : null);
    const remove = row.status === 'deleted'
      ? `<small class="rec-reason">${row.deleted_at ? `${escape(when(row.deleted_at))}に` : ''}EPGStationから削除しました。履歴だけ残しています</small>`
      : `<button type="button" class="rec-delete" data-rec-delete="${escape(row.token)}" ${block ? 'disabled' : ''}>🗑 削除…</button>${block ? `<small class="rec-reason" data-rec-delete-reason="${escape(block)}">${escape(blockText[block] || '現在は削除できません')}</small>` : ''}`;
    const when_ = row.start_at ? when(row.start_at) : '放送日時未確認';
    return `<article class="manage-row rec-item" data-status="${escape(row.status)}" data-rec-token="${escape(row.token)}">
      <div class="row-body">
        <div class="rec-head"><strong class="row-name">${escape(episodeName(heading(row)))}</strong><span class="rec-pill" data-status="${escape(row.status)}">${escape(statusNames[row.status] || row.status)}</span></div>
        ${row.subtitle ? `<small>${escape(row.subtitle)}</small>` : ''}
        <small>${escape(when_)} · ${escape(row.channel || 'チャンネル未確認')}</small>
        <small>${escape(sizeText(row))}${row.encoding_state && row.encoding_state !== 'not_applicable' && row.status !== 'deleted' ? ` · 変換 ${escape(encoding(row.encoding_state))}` : ''}</small>
        <small class="rec-path">保存先 ${escape(row.save_path || '未確認')}${row.recorded_id ? ` · 録画ID ${escape(row.recorded_id)}` : ''}</small>
        <div class="rec-actions">${play}${remove}</div>
      </div></article>`;
  }

  function listHtml(data, busy) {
    const rows = data.rows.filter(matches);
    if (!data.rows.length) return '<p class="rec-empty">まだ録画履歴がありません。ARMsが録画した番組がここに並びます。</p>';
    if (!rows.length) return '<p class="rec-empty">条件に合う録画がありません。</p>';
    return rows.map(row => itemHtml(row, busy)).join('');
  }

  function summaryText(data) {
    const c = data.counts;
    const kept = data.rows.filter(row => row.status !== 'deleted' && row.total_bytes != null).reduce((sum, row) => sum + row.total_bytes, 0);
    const shown = data.rows.filter(matches).length;
    return `全${data.rows.length}件（表示${shown}件） · 録画完了${c.complete}件 · 進行中${c.in_progress}件 · 失敗・確認待ち${c.failed + c.review}件 · 削除済み${c.deleted}件 · 保存中の容量 ${gib(kept)}`;
  }

  function notices(data) {
    const lines = [];
    if (!data.can_delete) lines.push(`<p class="rec-notice" data-rec-guard role="note">🔒 ${escape(blockText.host_disabled)}。この画面では削除ボタンを使えません。</p>`);
    if (!data.public_url) lines.push('<p class="rec-notice" role="note">EPGStationのURLが未設定のため、再生リンクを作れません。ARMS_EPG_PUBLIC_URL を設定してください。</p>');
    else if (data.link_source === 'derived') lines.push('<p class="rec-notice" data-rec-derived role="note">ARMS_EPG_PUBLIC_URL が未設定のため、ARMsが使っているEPGStationのURLからリンクを作っています。ブラウザから開けない場合は公開URLを設定してください。</p>');
    return lines.join('');
  }

  // The dialog is drawn from one `pending` object only, so what is shown is always what "削除する" sends.
  function dialogHtml(pending, busy) {
    const row = pending.row, result = pending.result;
    const line = (label, value) => `<div><dt>${escape(label)}</dt><dd>${escape(value)}</dd></div>`;
    const url = safeLink(row.link);
    const unknown = result?.kind === 'unknown';
    const check = unknown && url ? `<p><a class="rec-play" data-rec-check href="${escape(url)}" target="_blank" rel="noopener noreferrer">EPGStationで録画を確認する<span class="sr-only">（新しいタブで開きます）</span></a></p>` : '';
    return `<h3 id="rec-dialog-title">この録画を削除しますか？</h3>
      <dl class="rec-facts">${line('作品名', row.work || '作品名未確認')}${line('話数', episodeLabel(row) || '話数未確認')}
        ${line('放送日時', row.start_at ? when(row.start_at) : '未確認')}${line('容量', sizeText(row))}${line('保存先', row.save_path || '未確認')}${line('録画ID', String(row.recorded_id ?? '未確認'))}</dl>
      <p class="rec-warning" role="note">EPGStationから録画データ（映像ファイル）が削除されます。<strong>元に戻せません。</strong>ARMsの履歴には「削除済み」として残り、同じ話は自動では再録画されません。</p>
      ${busy ? '<p class="rec-progress" data-rec-progress role="status">削除を実行しています。完了するまでこの画面を閉じないでください…</p>' : ''}
      ${result ? `<p class="rec-error" data-rec-error="${escape(result.kind)}" role="alert">${escape(result.text)}</p>${check}` : ''}
      <div class="manage-actions"><button type="button" data-rec-cancel ${busy ? 'disabled' : ''}>${unknown ? '閉じて一覧を更新' : 'キャンセル'}</button>${unknown ? '' : `<button type="button" class="rec-danger" data-rec-confirm data-rec-op="${escape(pending.id)}" ${busy ? 'disabled' : ''}>${busy ? '削除中…' : '削除する'}</button>`}</div>`;
  }

  // --- DOM glue ------------------------------------------------------------------------------------------------
  let root = null;
  function repaintList() {
    const data = controller.state.data;
    if (!data || !root?.isConnected) return;
    root.querySelector('[data-rec-notices]').innerHTML = notices(data);
    root.querySelector('[data-rec-summary]').textContent = summaryText(data);
    root.querySelector('[data-rec-list]').innerHTML = listHtml(data, !!controller.state.inflight);
  }
  const controller = createController({
    api: (path, payload) => api(path, payload),
    notify: (text, error) => notify(text, error),
    isActive: () => !!root?.isConnected,
    onList: () => repaintList(),
    onDialog() {
      const dialog = root?.isConnected ? root.querySelector('[data-rec-dialog]') : null;
      if (!dialog) return;
      const {pending, inflight} = controller.state;
      if (pending) {
        dialog.innerHTML = dialogHtml(pending, !!inflight);
        if (!dialog.open) { if (typeof dialog.showModal === 'function') dialog.showModal(); else dialog.setAttribute('open', ''); }
      } else {
        if (dialog.open && typeof dialog.close === 'function') dialog.close(); else dialog.removeAttribute('open');
        dialog.innerHTML = '';
      }
    },
    onLoadError(error) {
      if (!root?.isConnected) return;
      root.querySelector('[data-rec-list]').innerHTML = `<p class="rec-empty" role="alert">録画履歴を読み込めませんでした: ${escape(error.message)}</p>`;
      notify(error.message, true);
    },
  });

  function screen() {
    return panel('録画ライブラリ', `
      <p class="sub">ARMsが録画した番組の履歴です。再生と削除は EPGStation を通して行います。</p>
      <div data-rec-notices></div>
      <div class="manage-fields rec-toolbar">
        <label>作品名で絞り込む<input name="rec-query" type="search" value="${escape(view.query)}" autocomplete="off"></label>
        <label>状態<select name="rec-status">${filterNames.map(([v, t]) => `<option value="${v}" ${v === view.status ? 'selected' : ''}>${escape(t)}</option>`).join('')}</select></label>
        <div class="manage-actions"><button type="button" data-rec-reload>最新の状態に更新</button></div>
      </div>
      <p class="rec-summary" data-rec-summary role="status" aria-live="polite"></p>
      <div class="rec-list" data-rec-list></div>
      <dialog class="rec-dialog" data-rec-dialog aria-labelledby="rec-dialog-title"></dialog>`, 'tone-coral wide', '📼');
  }

  function bind() {
    root.addEventListener('input', event => {
      if (event.target.name !== 'rec-query') return;
      view.query = event.target.value;
      repaintList();
    });
    root.addEventListener('change', event => {
      if (event.target.name !== 'rec-status') return;
      view.status = event.target.value;
      repaintList();
    });
    root.addEventListener('click', event => {
      const target = event.target.closest('button');
      if (!target) return;
      if (target.dataset.recReload !== undefined) controller.load();
      else if (target.dataset.recDelete) controller.open(target.dataset.recDelete);
      else if (target.dataset.recCancel !== undefined) controller.cancel();
      else if (target.dataset.recConfirm !== undefined) controller.confirm(Number(target.dataset.recOp));
    });
    const dialog = root.querySelector('[data-rec-dialog]');
    // Escape or any other native close goes through the same rule as the cancel button: not while a delete runs.
    dialog.addEventListener('cancel', event => { event.preventDefault(); controller.cancel(); });
    dialog.addEventListener('close', () => {
      const {pending, inflight} = controller.state;
      if (!pending) return;
      if (inflight) { if (typeof dialog.showModal === 'function' && !dialog.open) dialog.showModal(); } else controller.cancel();
    });
  }

  function mount() {
    content.innerHTML = screen();
    root = content.querySelector('.manage-panel');
    root.querySelector('[data-rec-summary]').textContent = '読み込み中…';
    bind();
    return controller.mount();
  }

  return {mount, matches, view, createController, dialogHtml, describe, listHtml};
})();
