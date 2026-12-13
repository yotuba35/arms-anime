'use strict';

// Phase J: recording library. Lists what ARMs recorded, links to EPGStation's player and deletes through EPGStation.
const recordedLibrary = (() => {
  const statusNames = {complete:'録画完了', in_progress:'録画中・変換中', failed:'録画失敗', review:'確認待ち', deleted:'削除済み'};
  const filterNames = [['', 'すべて'], ['complete', '録画完了'], ['in_progress', '録画中・変換中'], ['failed', '録画失敗'], ['review', '確認待ち'], ['deleted', '削除済み']];
  const blockText = {
    host_disabled:'ホストで録画の削除が無効です（検証環境などでは ARMS_ADMIN_ALLOW_BOOKING=1 が必要）',
    no_recorded_id:'EPGStationの録画IDがまだ確認できていないため削除できません',
    in_progress:'録画中または変換中のため削除できません',
    already_deleted:'',
  };
  const linkText = {
    no_recorded_id:'再生リンクなし: EPGStationの録画IDがまだ確認できていません',
    deleted:'削除済みのため再生できません',
    no_url:'再生リンクなし: EPGStationのURL（ARMS_EPG_PUBLIC_URL）が未設定です',
  };
  const view = {query:'', status:''};
  let data = null, root = null, token = 0, pending = null, busy = false;
  const safeLink = url => typeof url === 'string' && /^https?:\/\//i.test(url) ? url : null;
  const episodeLabel = row => row.episode ? `第${row.episode}話` : (/#\d/.test(row.name || '') ? '' : '話数未確認');
  const heading = row => [row.work || '作品名未確認', episodeLabel(row)].filter(Boolean).join(' ');
  const sizeText = row => row.total_bytes == null ? '容量未確認'
    : `${row.status === 'deleted' ? '削除前 ' : ''}${gib(row.total_bytes)}${row.ts_bytes != null && row.mp4_bytes != null ? `（TS ${gib(row.ts_bytes)} · MP4 ${gib(row.mp4_bytes)}）` : ''}`;

  function matches(row) {
    const query = view.query.normalize('NFKC').toLocaleLowerCase().trim();
    const names = `${row.work || ''} ${row.name || ''} ${row.subtitle || ''}`.normalize('NFKC').toLocaleLowerCase();
    return (!query || names.includes(query)) && (!view.status || row.status === view.status);
  }

  function itemHtml(row) {
    const url = safeLink(row.link);
    const play = url
      ? `<a class="rec-play" href="${escape(url)}" target="_blank" rel="noopener noreferrer">▶ EPGStationで再生<span class="sr-only">（新しいタブで開きます）</span></a>`
      : `<small class="rec-reason" data-rec-link-reason="${escape(row.link_reason || 'no_url')}">${escape(linkText[row.link_reason] || linkText.no_url)}</small>`;
    const block = row.delete_block;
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

  function listHtml() {
    const rows = data.rows.filter(matches);
    const total = data.rows.length;
    if (!total) return '<p class="rec-empty">まだ録画履歴がありません。ARMsが録画した番組がここに並びます。</p>';
    if (!rows.length) return '<p class="rec-empty">条件に合う録画がありません。</p>';
    return rows.map(itemHtml).join('');
  }

  function summaryText() {
    const c = data.counts;
    const kept = data.rows.filter(row => row.status !== 'deleted' && row.total_bytes != null).reduce((sum, row) => sum + row.total_bytes, 0);
    const shown = data.rows.filter(matches).length;
    return `全${data.rows.length}件（表示${shown}件） · 録画完了${c.complete}件 · 進行中${c.in_progress}件 · 失敗・確認待ち${c.failed + c.review}件 · 削除済み${c.deleted}件 · 保存中の容量 ${gib(kept)}`;
  }

  function notices() {
    const lines = [];
    if (!data.can_delete) lines.push(`<p class="rec-notice" data-rec-guard role="note">🔒 ${escape(blockText.host_disabled)}。この画面では削除ボタンを使えません。</p>`);
    if (!data.public_url) lines.push('<p class="rec-notice" role="note">EPGStationのURLが未設定のため、再生リンクを作れません。ARMS_EPG_PUBLIC_URL を設定してください。</p>');
    else if (data.link_source === 'derived') lines.push('<p class="rec-notice" data-rec-derived role="note">ARMS_EPG_PUBLIC_URL が未設定のため、ARMsが使っているEPGStationのURLからリンクを作っています。ブラウザから開けない場合は公開URLを設定してください。</p>');
    return lines.join('');
  }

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

  function paint() {
    if (!root || !data) return;
    root.querySelector('[data-rec-notices]').innerHTML = notices();
    root.querySelector('[data-rec-summary]').textContent = summaryText();
    root.querySelector('[data-rec-list]').innerHTML = listHtml();
  }

  function dialogHtml(row, error = '') {
    const line = (label, value) => `<div><dt>${escape(label)}</dt><dd>${escape(value)}</dd></div>`;
    return `<h3 id="rec-dialog-title">この録画を削除しますか？</h3>
      <dl class="rec-facts">${line('作品名', row.work || '作品名未確認')}${line('話数', episodeLabel(row) || '話数未確認')}
        ${line('放送日時', row.start_at ? when(row.start_at) : '未確認')}${line('容量', sizeText(row))}${line('保存先', row.save_path || '未確認')}${line('録画ID', String(row.recorded_id ?? '未確認'))}</dl>
      <p class="rec-warning" role="note">EPGStationから録画データ（映像ファイル）が削除されます。<strong>元に戻せません。</strong>ARMsの履歴には「削除済み」として残り、同じ話は自動では再録画されません。</p>
      <p class="rec-error" data-rec-error role="alert" ${error ? '' : 'hidden'}>${escape(error)}</p>
      <div class="manage-actions"><button type="button" data-rec-cancel autofocus>キャンセル</button><button type="button" class="rec-danger" data-rec-confirm ${busy ? 'disabled' : ''}>削除する</button></div>`;
  }

  function openDialog(row) {
    const dialog = root.querySelector('[data-rec-dialog]');
    pending = row;
    dialog.innerHTML = dialogHtml(row);
    if (typeof dialog.showModal === 'function') dialog.showModal(); else dialog.setAttribute('open', '');
  }
  function closeDialog() {
    const dialog = root?.querySelector('[data-rec-dialog]');
    pending = null;
    if (!dialog) return;
    if (typeof dialog.close === 'function' && dialog.open) dialog.close(); else dialog.removeAttribute('open');
  }

  async function confirmDelete() {
    if (!pending || busy) return;
    const row = pending;
    busy = true;
    const button = root.querySelector('[data-rec-confirm]');
    if (button) { button.disabled = true; button.textContent = '削除中…'; }
    try {
      const result = await api('recorded/delete', {token:row.token, recorded_id:row.recorded_id, confirm:true});
      data = result;
      busy = false;
      closeDialog();
      paint();
      notify(`「${episodeName(heading(row))}」を削除しました。ARMsの履歴には「削除済み」として残しています。`);
    } catch (error) {
      busy = false;
      // A failed delete changes nothing: keep the dialog open with the reason, and the list as it was.
      const dialog = root?.querySelector('[data-rec-dialog]');
      if (dialog && pending) dialog.innerHTML = dialogHtml(row, `${error.message}（録画は削除されていません）`);
      notify(error.message, true);
    }
  }

  async function reload() {
    const mine = ++token;
    try {
      const next = await api('recorded');
      if (mine !== token || !root?.isConnected) return;
      data = next;
      paint();
    } catch (error) {
      if (mine !== token || !root?.isConnected) return;
      root.querySelector('[data-rec-list]').innerHTML = `<p class="rec-empty" role="alert">録画履歴を読み込めませんでした: ${escape(error.message)}</p>`;
      notify(error.message, true);
    }
  }

  function bind() {
    root.addEventListener('input', event => {
      if (event.target.name === 'rec-query') view.query = event.target.value;
      else return;
      paint();
    });
    root.addEventListener('change', event => {
      if (event.target.name !== 'rec-status') return;
      view.status = event.target.value;
      paint();
    });
    root.addEventListener('click', event => {
      const target = event.target.closest('button');
      if (!target) return;
      if (target.dataset.recReload !== undefined) { reload(); return; }
      if (target.dataset.recDelete) {
        const row = data?.rows.find(item => item.token === target.dataset.recDelete);
        if (row && !row.delete_block && data.can_delete) openDialog(row);
      } else if (target.dataset.recCancel !== undefined) closeDialog();
      else if (target.dataset.recConfirm !== undefined) confirmDelete();
    });
    root.querySelector('[data-rec-dialog]').addEventListener('close', () => { if (!busy) pending = null; });
  }

  function mount() {
    content.innerHTML = screen();
    root = content.querySelector('.manage-panel');
    data = null; pending = null; busy = false;
    root.querySelector('[data-rec-summary]').textContent = '読み込み中…';
    bind();
    reload();
  }

  return {mount, matches, view};
})();
