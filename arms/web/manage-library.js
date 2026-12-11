'use strict';

const workLibrary = (() => {
  const icons = {favorite:'★', priority:'↑', record:'●', automatic:'✦', low:'↓', exclude:'⊘'};
  const labels = policyNames;
  const filters = {all:'すべて', favorite:'お気に入り', priority:'優先', record:'録画対象', automatic:'おまかせ',
    exclude:'除外', unanswered:'未設定・未回答', season:'今期の新作', collected:'収録済み', uncollected:'未収録', frame:'枠名・総称'};
  const view = {query:'', filter:'all', genre:'', series:'', sort:'title', page:0, selected:new Set(), expanded:new Set(), detail:null, returnY:0};
  const feedback = new Map();
  const contentByWork = new Map();
  let queue = Promise.resolve(), index, indexedState, root, selectedDetail, renderedDetailState, mutation = 0;
  const pageSize = 12;
  const jpcollator = new Intl.Collator('ja', {numeric:true, sensitivity:'base'});
  const normalized = term => String(term || '').normalize('NFKC').toLocaleLowerCase();
  const epkey = (season, number) => JSON.stringify([season || '', number]);
  const chosenPolicy = work => work.policy ?? (work.legacy.included === false ? 'exclude' : work.legacy.included === true ? 'record' : '');
  const scopeText = work => work.scope === 'first' ? '第1話のみ' : '全話';
  const attr = escapeValue => escape(escapeValue);
  const validArtwork = path => /^\/ui\/assets\/[\w/.-]+\.(?:png|webp|jpe?g|avif)$/i.test(path || '') && !path.includes('..');
  const verified = episode => typeof episode === 'string' && /^\d+(?:\.\d+)?$/.test(episode);
  const knownBroadcast = row => verified(row.identity.episode) && row.identity.confidence !== 'low' &&
    !row.identity.episode_conflict && !row.identity.bundled;

  function works() {
    if (indexedState === state) return index;
    const catalog = state.catalog || {};
    const byId = new Map();
    const mergedTitles = new Map();
    for (const [old, target] of Object.entries(state.aliases || {})) {
      const title = state.original_titles?.[old] || state.works?.[old]?.title || catalog.works?.[old]?.title;
      if (!title) continue;
      if (!mergedTitles.has(target)) mergedTitles.set(target, []);
      mergedTitles.get(target).push(title);
    }
    const frames = new Set(state.frame_works || []);
    const add = (id, title) => {
      if (!id) return;
      id = state.aliases?.[id] || id;
      if (!byId.has(id)) {
        const entry = catalog.works?.[id] || {}, legacy = state.works?.[id] || {};
        const sources = Object.entries(catalog.observations?.[id] || {});
        const observations = sources.map(([,data]) => data);
        const facts = observations.flatMap(source => source.facts || []);
        const genres = [...new Set(facts.filter(f => f.kind === 'genre' && f.confidence === 'high').map(f => f.value))];
        const ages = [...new Set(facts.filter(f => f.kind === 'age' && f.confidence === 'high').map(f => f.value))];
        byId.set(id, {id, legacy, ...entry, frame:frames.has(id),
          title:legacy.title || entry.title || title || id, editable:Boolean(catalog.works?.[id] || state.works?.[id]),
          genres, ages, facts, aliases:[...new Set([...(mergedTitles.get(id) || []), ...observations.flatMap(s =>
            [s.alias,s.title,...(s.aliases || [])])].filter(name => name && name !== (legacy.title || entry.title || title)))],
          summary:sources.find(([,data]) => data.summary),
          overview:state.program_overviews?.[id],
          image:observations.map(o => o.artwork || o.image).find(validArtwork),
          broadcasts:[], bookings:[], history:[], seasonRows:[], episodeCatalog:[], episodes:new Map()});
      }
      return byId.get(id);
    };
    for (const [id, work] of Object.entries(catalog.works || {})) if (!state.aliases?.[id]) add(id, work.title);
    for (const [id, work] of Object.entries(state.works || {})) if (!state.aliases?.[id]) add(id, work.title);
    for (const row of state.season || []) add(row.work,row.title)?.seasonRows.push(row);
    for (const row of state.broadcasts || []) add(row.work_id,row.identity.title)?.broadcasts.push(row);
    for (const row of state.bookings || []) byId.get(state.aliases?.[row.work_id] || row.work_id)?.bookings.push(row);
    for (const row of state.library_history || []) {
      const work = add(row.work,row.title);
      if (work) {
        work.history.push(row);
        work.editable ||= row.editable;
      }
    }
    for (const row of state.library_episodes || []) byId.get(row.work)?.episodeCatalog.push(row);
    for (const work of byId.values()) {
      const episode = (season, number) => {
        const key = epkey(season, number);
        if (!work.episodes.has(key)) work.episodes.set(key, {season:season || '', number, state:'missing'});
        return work.episodes.get(key);
      };
      for (const row of work.episodeCatalog) {
        if (verified(row.number)) episode(row.season,row.number).subtitle = row.subtitle;
      }
      for (const row of work.broadcasts) {
        if (!knownBroadcast(row)) continue;
        const ep = episode(row.identity.season, row.identity.episode);
        ep.subtitle ||= row.identity.subtitle;
        if (row.decision === 'reserved' && ep.state !== 'collected') ep.state = 'reserved';
        if (['recorded','collected'].includes(row.decision)) ep.state = 'collected';
      }
      for (const row of work.history) {
        if (!verified(row.episode)) continue;
        const ep = episode(row.season, row.episode);
        ep.subtitle ||= row.subtitle;
        if (['success','recorded','collected'].includes(row.status)) ep.state = 'collected';
      }
      work.collected = [...work.episodes.values()].filter(ep => ep.state === 'collected').length;
      work.search = normalized([work.title,...work.aliases, ...work.broadcasts.map(row => row.identity.title || '')].join(' '));
    }
    indexedState = state;
    index = byId;
    return index;
  }

  function options(values, current) {
    return values.map(([value,label]) => `<option value="${attr(value)}" ${value === current ? 'selected' : ''}>${escape(label)}</option>`).join('');
  }

  function renderFilterOptions() {
    for (const [name, values, label] of [
      ['genre', [...new Set([...works().values()].flatMap(w => w.genres))].sort(jpcollator.compare).map(t => [t,t]), 'すべてのジャンル'],
      ['series', Object.entries(state.catalog?.series || {}).map(([id,s]) => [id,s.title]), 'すべてのシリーズ'],
    ]) {
      root.querySelector(`[name="${name}"]`).innerHTML = options([['',label],...values], view[name]);
    }
  }

  function visibleWorks() {
    const terms = normalized(view.query).trim().split(/\s+/);
    const filtered = [...works().values()].filter(work => {
      const policy = chosenPolicy(work);
      const inherited = state.catalog?.series?.[work.series]?.policy;
      if (!terms.every(term => work.search.includes(term)) || (view.genre && !work.genres.includes(view.genre)) ||
          (view.series && work.series !== view.series)) return false;
      // Block names and generic labels stay out of the work list; they have their own filter.
      if (work.frame !== (view.filter === 'frame')) return false;
      switch (view.filter) {
        case 'frame': return true;
        case 'all': return true;
        case 'record': return ['favorite','priority','record','low'].includes(policy) ||
          ((!policy || policy === 'automatic') && ['favorite','priority','record','low'].includes(inherited));
        case 'automatic': return policy === 'automatic';
        case 'unanswered': return !policy || work.seasonRows.some(row => row.state === 'unanswered');
        case 'season': return work.seasonRows.length > 0;
        case 'collected': return work.collected > 0 || work.history.some(row => ['success','recorded','collected'].includes(row.status));
        case 'uncollected': return [...work.episodes.values()].some(row => row.state === 'missing');
        default: return policy === view.filter;
      }
    });
    return filtered.sort((a,b) => (view.sort === 'collected' ? b.collected - a.collected :
      view.sort === 'upcoming' ? upcoming(a) - upcoming(b) : 0) || jpcollator.compare(a.title,b.title));
  }

  function upcoming(work) {
    return work.broadcasts.reduce((min,row) => {
      const date = Date.parse(row.start_at);
      return date >= Date.now() && date < min ? date : min;
    }, Infinity);
  }

  function policyButtons(work, large = false) {
    const current = chosenPolicy(work);
    return `<div class="work-policies ${large ? 'work-policies-detail' : ''}" role="group" aria-label="${attr(work.title)}の録画方針">${Object.entries(labels).map(([key,label]) =>
      `<button type="button" data-policy="${key}" data-work="${attr(work.id)}" aria-pressed="${current === key}" ${work.editable ? '' : 'disabled'}><span class="work-policy-icon" data-icon="${icons[key]}" aria-hidden="true"></span> ${label}</button>`).join('')}</div>`;
  }

  function artwork(work, large = false) {
    if (work.image) return `<img class="work-art ${large ? 'work-art-large' : ''}" alt="" src="${attr(work.image)}" loading="lazy">`;
    const color = [...work.title].reduce((sum, char) => sum+char.codePointAt(0), 0) % 6;
    return `<div class="work-art work-art-fallback ${large ? 'work-art-large' : ''}" data-color="${color}" aria-hidden="true"><span>${escape([...work.title.trim()].slice(0,1).join(''))}</span></div>`;
  }

  function notice(work) {
    const entry = feedback.get(work.id);
    if (!entry) return '';
    return `<span class="work-feedback" data-state="${entry.status}" role="status">${escape(entry.text)}${entry.retry ?
      ` <button class="work-link" type="button" data-retry="${attr(work.id)}">再試行</button>` : ''}</span>`;
  }

  function episodeLabel(data) {
    const episodes = data.episodes || [];
    const season = data.season ? `シーズン${data.season} · ` : '';
    return episodes.length ? `${season}第${episodes.join('・')}話` : `${season}話数未確認`;
  }

  function cardOverview(work, index) {
    const overview = work.overview;
    if (!overview?.brief) return `<p class="sub work-description">${overview?.ambiguous ? '複数の放送版の概要は作品詳細で確認できます。' : '番組概要なし'}</p>`;
    const expanded = view.expanded.has(work.id);
    return `<div class="work-preview" data-expanded="${expanded}">
      <p class="sub">${escape(overview.brief_kind === 'intro' ? '作品紹介（EPG）' : `番組概要（EPG） · ${episodeLabel(overview)}`)}</p>
      <p class="work-description" id="work-brief-${index}">${escape(overview.brief)}</p>
      <button type="button" class="work-link work-preview-toggle" data-overview="${attr(work.id)}"
        aria-controls="work-brief-${index}" aria-expanded="${expanded}" ${expanded || overview.brief.length > 55 ? '' : 'hidden'}>${expanded ? '折りたたむ' : 'もっと見る'}</button>
    </div>`;
  }

  function card(work, index) {
    const series = state.catalog?.series?.[work.series];
    const info = [work.frame ? '枠名・総称（作品としては扱いません）' : '', ...(work.genres.length ? work.genres : work.overview?.genres || []).slice(0,2), series?.title].filter(Boolean).join(' · ');
    return `<article class="work-card" data-card="${attr(work.id)}" data-active="${view.detail === work.id}">
      <div class="work-card-head">${artwork(work)}
        <div class="work-card-heading"><h3><button class="work-title" type="button" data-open="${attr(work.id)}">${escape(work.title)}</button></h3>
        <p class="sub">${escape(info || 'ジャンル未確認')}</p><p class="work-recorded">収録済み <strong>${work.collected}</strong> 話 ${work.scope === 'first' ? ' · 第1話のみ' : ''}
        ${chosenPolicy(work) ? '' : ' · 未設定'}</p></div>
        <label class="work-check" title="一括変更に選択"><input type="checkbox" data-select-work="${attr(work.id)}" aria-label="${attr(work.title)}を選択"
          ${view.selected.has(work.id) ? 'checked' : ''} ${work.editable ? '' : 'disabled'}></label>
      </div>
      ${cardOverview(work,index)}
      ${policyButtons(work)}
      <div class="work-card-foot">${notice(work)}<button class="work-link" type="button" data-open="${attr(work.id)}">詳細 <span aria-hidden="true">›</span></button></div>
    </article>`;
  }

  function drawList({filtersChanged = false, preserve = true} = {}) {
    const focus = document.activeElement;
    const target = preserve && focus.closest?.('.work-card');
    const y = window.scrollY;
    const id = target?.dataset?.card;
    const control = id && ['policy','open','retry','selectWork','overview'].find(name => focus.dataset[name]);
    const controlValue = control && focus.dataset[control];
    const found = visibleWorks();
    const last = Math.max(0, Math.ceil(found.length / pageSize) - 1);
    view.page = Math.min(view.page, last);
    const shown = found.slice(view.page * pageSize, (view.page+1)*pageSize);
    root.querySelector('.work-grid').innerHTML = shown.map(card).join('') ||
      '<p class="work-empty">条件に一致する作品がありません。</p>';
    root.querySelector('.work-frame-note').hidden = view.filter !== 'frame';
    root.querySelector('.work-count').textContent = found.length ? `${found.length.toLocaleString('ja-JP')}作品 · ${view.page*pageSize+1}〜${view.page*pageSize+shown.length}件目` : '0作品';
    root.querySelector('.work-pagination').innerHTML = last ?
      `<button type="button" data-page="-1" ${view.page ? '' : 'disabled'}>‹ 前へ</button><span>${view.page+1} / ${last+1}</span>
      <button type="button" data-page="1" ${view.page < last ? '' : 'disabled'}>次へ ›</button>` : '';
    if (filtersChanged) for (const el of root.querySelectorAll('[data-work-filter]')) el.setAttribute('aria-pressed', el.dataset.workFilter === view.filter);
    bulkBar();
    if (id && controlValue) {
      const element = [...root.querySelectorAll('[data-card]')].find(el => el.dataset.card === id);
      [...(element?.querySelectorAll('button,input') || [])].find(el => el.dataset[control] === controlValue)?.focus({preventScroll:true});
    }
    if (preserve && window.scrollY !== y) window.scrollTo(0,y);
  }

  function bulkBar() {
    root.querySelector('.work-bulk').hidden = !view.selected.size;
    root.querySelector('.work-selected-count').textContent = `${view.selected.size}作品を選択`;
  }

  function fieldset(label, content) {
    return `<section class="work-detail-section"><h3>${label}</h3>${content}</section>`;
  }

  function programMarkup(row, index) {
    const credits = (row.sections || []).filter(section => section.kind === 'credits');
    const blocks = (row.sections || []).filter(section => section.kind !== 'credits');
    const includedInDetails = blocks.some(part => part.kind === 'intro' && part.text === row.description);
    const section = part => {
      const heading = {intro:'作品紹介', story:'番組詳細', detail:'番組詳細'}[part.kind];
      const label = heading && heading !== part.label ? `${heading} · ${part.label}` : part.label;
      return `<div class="work-content-block"><h4>${escape(label)}</h4><p>${escape(part.text)}</p></div>`;
    };
    const variant = ({movie:'劇場版',special:'特別編',ova:'OVA',edited:'再編集版',dubbed:'吹替版',subtitled:'字幕版'})[row.variant];
    const heading = [episodeLabel(row),row.subtitle,row.year && `${row.year}年版`,variant].filter(Boolean).join(' · ');
    return `<details class="work-program" ${index === 0 ? 'open' : ''}><summary>${escape(heading)}<span class="sub">${escape(when(row.start_at))} · ${escape(row.channel || '放送局未確認')}</span></summary>
      <p class="sub">${escape(row.source)}${row.genres?.length ? ` · ${escape(row.genres.join('・'))}` : ''}</p>
      ${includedInDetails ? '' : `<div class="work-content-block"><h4>番組概要</h4><p>${escape(row.description || '番組概要なし')}</p></div>`}
      ${blocks.map(section).join('')}
      ${credits.length ? `<details class="work-credits"><summary>出演者・スタッフ</summary>${credits.map(section).join('')}</details>` : ''}
    </details>`;
  }

  function drawPrograms(id) {
    const target = root?.querySelector('.work-programs');
    if (!target || id !== view.detail || !root.isConnected) return;
    const entry = contentByWork.get(id);
    if (!entry || !entry.rows.length) {
      target.innerHTML = entry?.failed ? '<p role="alert">番組概要を取得できませんでした。</p><button type="button" data-content-more="0">再試行</button>'
        : entry?.pending || !entry ? '<p class="sub" role="status">番組情報を読み込み中…</p>' : '<p class="sub">番組概要なし</p>';
      return;
    }
    const opened = new Set([...target.querySelectorAll('.work-program')].filter(node => node.open).map(node => node.dataset.item));
    const hadRows = target.querySelector('.work-program') !== null;
    target.innerHTML = entry.rows.map(programMarkup).join('') + (entry.next === null ? '' :
      `<button type="button" data-content-more="${entry.next}" ${entry.pending ? 'disabled' : ''}>${entry.failed ? '再試行' : '他の放送を表示'}</button>`);
    [...target.querySelectorAll('.work-program')].forEach((node,index) => {
      node.dataset.item = String(index);
      if (hadRows) node.open = opened.has(node.dataset.item);
    });
  }

  async function getPrograms(id, offset = 0) {
    let entry = contentByWork.get(id);
    const scan = state.run;
    if (entry?.pending || (!offset && entry?.scan === scan && !entry.failed)) return;
    if (!offset || !entry) {
      entry = {rows:[], next:null, scan};
      contentByWork.set(id,entry);
    }
    entry.pending = true;
    entry.failed = false;
    drawPrograms(id);
    try {
      const result = await api('work-content?' + new URLSearchParams({work:id,offset}));
      entry.rows.push(...result.rows);
      entry.next = result.next;
    } catch (_) {
      entry.failed = true;
    } finally {
      entry.pending = false;
      drawPrograms(id);
    }
  }

  function seriesForm(work) {
    if (!work.editable) return '';
    const current = state.catalog?.series?.[work.series];
    return `<details><summary>シリーズ設定</summary>
      <form data-form="series" class="manage-form"><input type="hidden" name="work" value="${attr(work.id)}">
      ${select('target','シリーズ',[['','新しく作成'], ...Object.entries(state.catalog?.series || {}).map(([id,row]) => [id,row.title])],work.series)}
      ${input('title','新規シリーズ名')}${select('preference','シリーズの録画方針',Object.entries(labels),current?.policy || 'automatic')}
      <button type="submit">シリーズ設定を保存</button></form></details>`;
  }

  function controls(work) {
    const programs = work.broadcasts.map(row => [String(row.program_id),`${row.name} · ${when(row.start_at)}`]);
    const targets = [['','選択'],...[...works().values()].filter(target => target.id !== work.id).map(target => [target.id,target.title])];
    return `<details class="work-advanced"><summary>詳細設定</summary>
      <details><summary>ジャンル・対象年齢の確認</summary>
      ${work.facts.map(f => `<p class="sub">${escape(f.value)} · ${escape(f.evidence)}</p>`).join('')}
      <form data-form="classify" class="manage-form"><input type="hidden" name="work" value="${attr(work.id)}">
      ${select('kind','分類',[['genre','ジャンル'],['age','対象年齢']])}
      ${input('title','分類名')}${input('evidence','確認根拠')}<button type="submit">分類を保存</button></form></details>
      <details><summary>作品名・話数・重複判定の修正</summary>
      <form data-form="scope" class="manage-form"><input type="hidden" name="work" value="${attr(work.id)}">
      ${input('title','正式な作品名',work.title)}<button type="submit">作品名を保存</button></form>
      ${programs.length ? `<form data-form="correct" class="manage-form">${select('id','放送枠',programs)}
      ${input('title','正式名称')}${input('season','シーズン')}${input('episode','話数')}${input('subtitle','サブタイトル')}
      ${select('target','同一作品の対応先',targets)}
      <label><input type="checkbox" name="reuse"> 同じ番組表表記にも再利用</label>
      <label><input type="checkbox" name="split"> 別作品に分離する</label>
      <button type="submit">識別情報を保存</button></form>` : '<p class="sub">修正できる放送枠はありません。</p>'}
      <form data-form="merge" class="manage-form"><input type="hidden" name="work" value="${attr(work.id)}">
      ${select('target','統合先の作品',targets)}<button type="submit">この作品を統合</button></form>
      </details></details>`;
  }

  // Why an episode is not recorded yet, using the broadcasts and history already in the management state.
  function missingKind(work, ep) {
    if (ep.state === 'collected') return {};
    const sameEpisode = (season, number) => (season || '') === (ep.season || '') && String(number) === String(ep.number);
    const airings = work.broadcasts.filter(row => sameEpisode(row.identity.season, row.identity.episode));
    const now = Date.now();
    const future = airings.filter(row => Date.parse(row.start_at) >= now && ['candidate','alternative','reserved'].includes(row.decision))
      .sort((a,b) => a.start_at.localeCompare(b.start_at));
    const past = work.history.filter(row => sameEpisode(row.season, row.episode));
    const attempts = work.bookings.filter(row => sameEpisode(row.identity?.season, row.identity?.episode));
    const rerun = past.some(row => row.status === 'waiting_rerun') || attempts.some(row => row.state === 'waiting_rerun');
    const failed = past.some(row => ['failed','corrupt','waiting_rerun'].includes(row.status)) ||
      attempts.some(row => ['failed','waiting_rerun'].includes(row.state)) ||
      airings.some(row => row.decision === 'started_or_past');
    const kind = ep.state === 'reserved' ? (failed ? 'alt_reserved' : '') : rerun ? 'rerun_wait' : failed ? 'missed' : future.length ? 'before_air' : 'missed';
    const next = future.find(row => row.decision === 'reserved') || future[0];
    return {kind, next, alt: future.find(row => row !== next)};
  }
  function slotLine(label, row) {
    return row ? `<small>${label} ${escape(when(row.start_at))} · ${escape(row.channel)} <button type="button" class="work-link" data-jump-program="${row.program_id}">録画タブで見る ›</button></small>` : '';
  }

  function detail(force = false) {
    const node = root.querySelector('.work-detail');
    const work = works().get(view.detail);
    node.hidden = !work;
    root.classList.toggle('has-detail', Boolean(work));
    if (!work || (!force && node.childElementCount && selectedDetail === view.detail && renderedDetailState === state)) return;
    const openSections = selectedDetail === view.detail ? [...node.querySelectorAll('details')].map(d => d.open) : [];
    selectedDetail = view.detail;
    renderedDetailState = state;
    const related = [...works().values()].filter(row => work.series && row.series === work.series && row.id !== work.id);
    const future = work.broadcasts.filter(row => Date.parse(row.start_at) >= Date.now())
      .sort((a,b) => a.start_at.localeCompare(b.start_at));
    const eps = [...work.episodes.values()].sort((a,b) => jpcollator.compare(a.season,b.season) || jpcollator.compare(a.number,b.number));
    const listedEpisodes = eps.map(ep => {
      const key = JSON.stringify([work.id,ep.season,ep.number]);
      const included = state.episodes?.[key];
      const why = missingKind(work, ep);
      return `<li><div>${ep.season ? `<span class="sub">S${escape(ep.season)} </span>` : ''}<b>第${escape(ep.number)}話</b> ${escape(ep.subtitle)}
        <span class="pill ${ep.state === 'collected' ? 'ok' : ep.state === 'reserved' ? 'warn' : ''}">${why.kind ? missingKinds[why.kind] : {collected:'収録済み',reserved:'予約済み',missing:'未収録'}[ep.state]}</span>
        ${why.kind ? `<span class="sub">${escape(missingHints[why.kind])}</span>${slotLine('次の放送枠', why.next) || '<small>次の放送枠は未確認</small>'}${slotLine('代替枠の候補', why.alt)}` : ''}</div>
        <div class="work-episode-actions" role="group" aria-label="第${attr(ep.number)}話の録画対象">
        <button type="button" data-episode="true" data-season="${attr(ep.season)}" data-number="${attr(ep.number)}" aria-pressed="${included === true}">録画</button>
        <button type="button" data-episode="false" data-season="${attr(ep.season)}" data-number="${attr(ep.number)}" aria-pressed="${included === false}">除外</button></div></li>`;
    }).join('');
    const history = [...work.history].sort((a,b) => b.start - a.start);
    const inherited = state.catalog?.series?.[work.series];
    const moreRows = (rows, builder) => {
      if (!rows.length) return '<p class="sub">確認できる情報はありません。</p>';
      const head=rows.slice(0,6).map(builder).join('');
      return `<ul class="work-data">${head}</ul>${rows.length > 6 ? `<details><summary>残り${rows.length-6}件を表示</summary><ul class="work-data">${rows.slice(6).map(builder).join('')}</ul></details>` : ''}`;
    };
    node.innerHTML = `<button type="button" class="work-link work-back" data-close-detail>‹ 作品一覧に戻る</button>
      <div class="work-detail-intro">${artwork(work,true)}<div>
        <p class="work-detail-series">${escape(inherited?.title || work.genres[0] || '')}</p>
        <h2 tabindex="-1" id="work-detail-title">${escape(work.title)}</h2>
        <p class="sub">収録済み ${work.collected}話 · 総話数不明</p>
      </div></div>
      ${fieldset('録画方針', `${policyButtons(work,true)}<div class="work-scope" role="group" aria-label="録画範囲">
        ${[['all','全話'],['first','第1話のみ']].map(([key,label]) => `<button type="button" data-scope="${key}" aria-pressed="${(work.scope || 'all') === key}" ${work.editable ? '' : 'disabled'}>${label}</button>`).join('')}</div>
        <p class="sub">シリーズ方針 ${escape(labels[inherited?.policy] || '未設定')}</p><div class="work-detail-notice">${notice(work)}</div>${seriesForm(work)}`)}
      ${fieldset('作品情報', `<div class="tags">${work.genres.map(genre => `<span class="pill">${escape(genre)}</span>`).join('')}<span class="pill">対象年齢 ${escape(work.ages.length === 1 ? work.ages[0] : '未確認')}</span></div>
        ${work.summary ? `<div class="work-content-block"><h4>作品紹介 <span class="sub">（${escape(work.summary[0] === 'wikidata' ? 'Wikidata' : work.summary[0])}）</span></h4><p>${escape(work.summary[1].summary)}</p></div>` : ''}${work.aliases.length ? `<p class="sub">別名 ${escape(work.aliases.join('、'))}</p>` : ''}
        ${related.length ? `<h4>関連作品</h4>${related.map(row => `<button type="button" class="work-link" data-open="${attr(row.id)}">${escape(row.title)}</button>`).join('')}` : ''}`)}
      ${fieldset('EPGの番組概要・詳細', '<div class="work-programs"></div>')}
      ${fieldset('エピソード', listedEpisodes ? `<ul class="work-data">${listedEpisodes}</ul>` : '<p class="sub">話数を確認できるエピソードはありません。</p>')}
      ${fieldset('今後の放送', moreRows(future,row => `<li><div>${escape(row.name)}<span class="sub">${escape(row.channel)} · ${escape(when(row.start_at))}</span></div><span class="pill">${escape(status(row.decision))}</span></li>`))}
      ${fieldset('録画履歴', moreRows(history,row => `<li><div>${escape(row.name || work.title)}<span class="sub">${escape(row.channel)} · ${escape(when(row.start))}</span></div><span class="pill">${escape(recording(row.status) || status(row.status))}</span></li>`))}
      ${controls(work)}`;
    [...node.querySelectorAll('details')].forEach((section,i) => {section.open = Boolean(openSections[i]);});
    drawPrograms(work.id);
    getPrograms(work.id);
  }

  function open(id) {
    if (!works().has(id)) return;
    if (!view.detail) view.returnY = window.scrollY;
    view.detail = id;
    drawList();
    detail();
    const heading=root.querySelector('#work-detail-title');
    heading.focus({preventScroll:true});
    const panel = root.querySelector('.work-detail');
    if (window.matchMedia('(max-width: 880px)').matches || panel.getBoundingClientRect().top < 0) {
      panel.scrollIntoView({block:'start'});
    }
  }

  function close() {
    const previous = view.detail;
    if (!previous) return;
    view.detail = null;
    drawList({preserve:false});
    detail();
    window.scrollTo(0,view.returnY);
    const button = [...root.querySelectorAll('.work-title')].find(el => el.dataset.open === previous);
    (button || root.querySelector('[name="work-query"]')).focus({preventScroll:true});
  }

  function refresh() {
    if (tab !== 'library' || !root?.isConnected) return;
    drawList();
    const node = root.querySelector('.work-detail');
    const work = works().get(view.detail);
    if (work && !node.hidden) {
      const target = node.querySelector('.work-detail-notice');
      if (target) target.innerHTML = notice(work);
      for (const b of node.querySelectorAll('[data-policy]')) b.setAttribute('aria-pressed', String(b.dataset.policy === chosenPolicy(work)));
      for (const b of node.querySelectorAll('[data-scope]')) b.setAttribute('aria-pressed', String(b.dataset.scope === (work.scope || 'all')));
    }
  }

  function save(ids, value, scope, batch = false) {
    const version = ++mutation;
    const setNotice = (id, outcome) => {
      if ((feedback.get(id)?.version || 0) <= version) feedback.set(id,{version,...outcome});
    };
    for (const id of ids) setNotice(id,{status:'pending',text:'保存中…'});
    refresh();
    const run = async () => {
      if (!csrf) return;
      const previous = state;
      const current = works().get(ids[0]);
      const policy = value || (current ? chosenPolicy(current) : '') || 'automatic';
      const range = scope || (!batch && current ? current.scope || 'all' : undefined);
      try {
        const result = await api('command', {operation:batch?'preferences':'preference', revision:state.revision,
          ...(batch ? {works:ids} : {work:ids[0]}), preference:policy, ...(range ? {scope:range} : {})});
        if (previous === state || result.revision >= state.revision) {
          state.revision = result.revision;
          for (const id of ids) {
            const item = state.catalog.works[id] ||= {title:works().get(id)?.title || id};
            Object.assign(item,{policy,scope:range || item.scope || 'all'});
          }
          indexedState = null;
        }
        for (const id of ids) setNotice(id,{status:'saved',text:'保存しました'});
        if (batch) {
          for (const id of ids) view.selected.delete(id);
          root.querySelector('.work-bulk-notice').textContent = `${ids.length}作品の録画方針を保存しました。`;
        }
      } catch (error) {
        if (error.status === 409) {
          try { state = await api('state'); } catch (_) { /* preserve the last confirmed selection */ }
        }
        const retry = () => save(ids,value,scope,batch);
        for (const id of ids) setNotice(id,{status:'error',text:error.message || '保存できませんでした。',retry});
        if (batch) root.querySelector('.work-bulk-notice').textContent = `${ids.length}作品の変更を保存できませんでした。選択は保持されています。`;
      } finally {
        refresh();
      }
    };
    queue = queue.then(run);
  }

  function wire() {
    root.addEventListener('input', event => {
      if (event.target.name !== 'work-query') return;
      view.query = event.target.value;
      view.page = 0;
      drawList({preserve:false});
    });
    root.addEventListener('change', event => {
      const target = event.target;
      const id = target.dataset.selectWork;
      if (id) {
        if (target.checked && view.selected.size >= 100) {target.checked = false; notify('一括変更は100作品まで選択できます。',true); return;}
        if (target.checked) view.selected.add(id); else view.selected.delete(id);
        bulkBar();
      } else if (['series','genre','sort'].includes(target.name) && target.closest('.work-filters')) {
        view[target.name] = target.value;
        view.page = 0;
        drawList({preserve:false});
      }
    });
    root.addEventListener('click', event => {
      const btn = event.target.closest('button');
      if (!btn) return;
      const {open:id, policy, work, scope, workFilter, page, bulk, retry, episode, season, number} = btn.dataset;
      if (btn.dataset.overview) {
        const key = btn.dataset.overview;
        const expanded = !view.expanded.has(key);
        if (expanded) view.expanded.add(key); else view.expanded.delete(key);
        btn.closest('.work-preview').dataset.expanded = expanded;
        btn.setAttribute('aria-expanded', expanded);
        btn.textContent = expanded ? '折りたたむ' : 'もっと見る';
      }
      if (btn.dataset.contentMore && view.detail) getPrograms(view.detail,Number(btn.dataset.contentMore));
      if (id) open(id);
      if (btn.hasAttribute('data-close-detail')) close();
      if (policy && works().has(work)) save([work],policy);
      if (scope && works().has(view.detail)) {
        save([view.detail],null,scope);
      }
      if (workFilter) {view.filter = workFilter; view.page = 0; drawList({filtersChanged:true,preserve:false});}
      if (page) {
        view.page += Number(page);
        drawList({preserve:false});
        root.querySelector('.work-count').scrollIntoView({block:'start'});
      }
      if (btn.hasAttribute('data-clear-selection')) {view.selected.clear(); drawList();}
      if (bulk && view.selected.size && window.confirm(`${view.selected.size}作品の録画方針を「${labels[bulk]}」に変更しますか？ 既存予約は維持されます。`)) save([...view.selected],bulk,undefined,true);
      if (retry) feedback.get(retry)?.retry?.();
      if (episode && view.detail) send('episode',{work:view.detail,episode:number,season:season || undefined,included:episode === 'true'})
        .catch(error => notify(error.message,true));
    });
    root.addEventListener('keydown', event => {
      if (event.key === 'Escape' && view.detail) close();
    });
  }

  function duplicates() {
    const summary = row => `<p><b>${escape(row.title)}</b> <code>${escape(row.id)}</code><br>観測 ${row.episodes}話 · 収録 ${row.collected}話 · 最終放送 ${escape(when(row.latest))}<br>方針 ${escape(labels[row.policy] || '未設定')} · ${row.scope === 'first' ? '第1話のみ' : '全話'}</p>`;
    const mergeForm = (source, target, label) => `<form data-form="merge"><input type="hidden" name="candidate" value="1"><input type="hidden" name="work" value="${attr(source.id)}"><input type="hidden" name="target" value="${attr(target.id)}"><button type="submit">${escape(label)}</button></form>`;
    const candidates = state.duplicate_candidates || [];
    const history = state.merge_history || [];
    const candidateCard = pair => `<article class="card"><p>${escape(pair.reason)}</p>${summary(pair.source)}<p>↓ 統合先 ${pair.recommended ? '（推奨：しょぼいカレンダー）' : '（確認してください）'}</p>${summary(pair.target)}${mergeForm(pair.source,pair.target,'この組を統合')}<details><summary>統合先と統合元を入れ替える</summary><p>残る作品（統合先）: ${escape(pair.source.title)} (${escape(pair.source.id)})。統合元: ${escape(pair.target.title)} (${escape(pair.target.id)})。</p><p>しょぼいカレンダー作品をEPG作品に寄せると、安定した作品IDを統合先に使えないため推奨しません。</p>${mergeForm(pair.target,pair.source,'上記の統合先へ入れ替えて統合')}</details></article>`;
    return `<section class="card manage-panel fun-card tone-sun"><h2><span class="fun-icon" aria-hidden="true">🔎</span>重複作品の候補 (${candidates.length})</h2><p class="sub">同名でも別作品・続編の場合があります。話数と収録状況をご確認ください。統合先の明示方針を優先し、未設定なら統合元を引き継ぎます。</p>
      ${candidates.slice(0,3).map(candidateCard).join('') || '<p>現在、重複候補はありません。</p>'}
      ${candidates.length > 3 ? `<details><summary>残り ${candidates.length - 3}組の候補を表示</summary>${candidates.slice(3).map(candidateCard).join('')}</details>` : ''}
      <details><summary>統合履歴 (${history.length})</summary><p class="sub">取り消しで元の話・収録履歴・観測データ・方針を再表示します。統合後に統合先へ追加された情報は統合先に残ります。関連する統合は新しい順に取り消してください。</p>${[...history].reverse().map(row => `<article><p>${escape(row.source_title || row.source)} → ${escape(row.target_title || row.target)} · ${escape(when(row.at))} · ${row.active ? '統合中' : '取り消し済み'}</p>${row.active ? `<form data-form="unmerge"><input type="hidden" name="work" value="${attr(row.source)}"><button type="submit">統合を取り消す</button></form>` : ''}</article>`).join('') || '<p>履歴はありません。旧版の統合は取り消し対象外です。</p>'}</details></section>`;
  }

  function mount() {
    if (!root?.isConnected) {
      content.innerHTML = `<div class="work-library">
        <div class="work-list-side">
          <p class="work-role fun-work-intro"><strong>作品は、検知した番組の台帳です。</strong>録画方針（録画・優先・除外など）と収録履歴は作品ごとにここで決まり、以後の放送を録画するかの判定に使われます。<br>「○月スタートアニメ」のような枠名・総称は作品に含めず、絞り込みの「枠名・総称」にまとめています。</p>
          <div class="work-duplicates"></div>
          <section class="work-toolbar" aria-label="作品を絞り込む">
            <label class="work-search"><span aria-hidden="true">⌕</span><input type="search" name="work-query" aria-label="作品名・別名で検索" placeholder="作品名・別名で検索" value="${attr(view.query)}"></label>
            <div class="work-filter-chips">${Object.entries(filters).map(([key,label])=>`<button type="button" data-work-filter="${key}" aria-pressed="${view.filter===key}" ${key === 'record' ? 'title="お気に入り・優先・録画・低優先のいずれかを設定した作品"' : ''}>${label}</button>`).join('')}</div>
            <div class="work-filters"><label>ジャンル<select name="genre"></select></label><label>シリーズ<select name="series"></select></label>
              <label>並び順<select name="sort">${options([['title','作品名順'],['collected','収録済み話数順'],['upcoming','放送が近い順']],view.sort)}</select></label></div>
          </section>
          <div class="work-bulk" hidden><strong class="work-selected-count"></strong><div class="work-bulk-actions">
          ${['exclude','favorite','record','automatic'].map(key=>`<button type="button" data-bulk="${key}">${icons[key]} ${labels[key]}</button>`).join('')}
          <button type="button" class="work-link" data-clear-selection>選択を解除</button></div></div>
          <div class="work-list-heading"><h2>作品一覧</h2><p class="sub work-bulk-notice" role="status"></p><p class="sub work-count"></p></div>
          <p class="sub work-frame-note" hidden>「○月スタートアニメ」「新番組」などの枠名・総称です。通常の作品一覧には含めていません。新しく検知した場合も作品として登録しません（放送枠の録画判定は従来どおりです）。</p>
          <div class="work-grid"></div><div class="work-pagination" aria-label="作品一覧のページ"></div>
        </div><aside class="work-detail" aria-labelledby="work-detail-title" hidden></aside></div>`;
      root = content.querySelector('.work-library');
      wire();
    }
    root.querySelector('.work-duplicates').innerHTML = duplicates();
    renderFilterOptions();
    drawList();
    detail();
  }
  return {mount,open};
})();
