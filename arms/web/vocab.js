'use strict';
// Display vocabulary shared by the read-only UI (/) and the management UI (/manage).
// Pure data and helpers only: nothing here reads the DOM, calls an API or writes anything.

const episodeName = value => typeof value === 'string' ? value.replace(/#(\d+(?:\.\d+)?)/g, '第$1話') : value;

// Recording policy names. Every screen uses these exact words.
const policyNames = {favorite:'お気に入り', priority:'優先', record:'録画', automatic:'おまかせ', low:'低優先', exclude:'除外'};

const reasonLabels = {
  // Same-broadcast / same-episode judgement
  episode_already_reserved_elsewhere:'同一話を別の放送枠で予約済み',
  same_broadcast_already_reserved:'同じ放送枠が予約済み',
  equivalent_episode_candidate:'既存候補と同一話',
  existing_recording:'収録済み・録画中の番組と一致',
  permanent_archive_metadata_and_size:'NAS の保存済みファイルと、メタデータ・サイズが一致',
  failed_recording_retry_candidate:'録画失敗の再収集候補',
  operator_work_master:'手動で指定した作品情報を使用',
  // How the episode number / subtitle was identified
  calendar_station_time_title:'しょぼいカレンダーの局・時刻・作品名が一致',
  episode_label:'話数表記を検出', subtitle:'サブタイトルを確認',
  'episode_source:epg_title':'EPG の番組名に話数あり', 'episode_source:epg_detail':'EPG の番組詳細に話数あり',
  'episode_source:calendar':'しょぼいカレンダーに話数あり', 'subtitle_source:calendar':'カレンダーにサブタイトルあり',
  'subtitle_source:epg_title':'EPG の番組名にサブタイトルあり', 'subtitle_source:epg_detail':'EPG の番組詳細にサブタイトルあり',
  // Why identification is uncertain
  calendar_no_station_and_time:'カレンダーに局・時刻の一致なし', calendar_title_mismatch:'カレンダーの作品名と不一致',
  calendar_duration_mismatch:'カレンダーの放送時間と不一致', calendar_edition_mismatch:'カレンダーの版（放送形態）と不一致',
  calendar_episode_mismatch:'カレンダーの話数と不一致', calendar_subtitle_mismatch:'カレンダーのサブタイトルと不一致',
  ambiguous_calendar_match:'カレンダーの候補が複数あり特定できない',
  episode_number_missing:'話数が見つからない', episode_missing_corroboration:'話数の裏付け不足',
  bundle_missing_number_or_subtitle:'複数話枠の内訳が不明', epg_episode_or_subtitle_conflict:'EPG 内で話数・字幕題が不一致',
  multiple_episodes:'1 枠に複数話を含む',
  anime_type_unconfirmed:'アニメ種別未確定', animation_text:'番組情報にアニメを示す語あり',
  theatrical_film_animation_unverified:'劇場アニメの可能性（未確認）',
  tokusatsu_or_anime_information:'特撮・アニメ情報番組のため対象外',
  // Reception / contract / availability
  no_epg_programs:'番組表データなし', subscription_unconfirmed:'契約未確認',
  subscription_or_decryption_unverified:'契約・復号の確認が未了',
  operator_subscription:'契約状態を手動で設定', operator_excluded:'手動で対象外に設定',
  epg_free_flag:'EPG の無料フラグあり', epg_paid_flag:'EPG の有料フラグあり',
  epg_free_flag_and_opening_mark:'EPG の無料フラグと「無料」表記あり', epg_free_flag_on_mixed_service:'EPG の無料フラグあり（有料混在局）',
  epg_flag_conflicts_with_opening_mark:'EPG のフラグと「無料」表記が食い違い', epg_access_flag_missing:'EPG に無料・有料の情報なし',
  channel_excluded:'チャンネルが対象外', reception_unavailable:'受信不可', reception_unconfirmed:'受信状態が未確認',
  broadcast_access_unconfirmed:'無料・有料の区別が未確認', operator_unsubscribed:'契約なしに設定',
  operator_subscribed:'契約ありに設定', free_access:'無料枠として確認',
  matching_epg_service_ready_and_tuner_supported:'番組表と対応チューナーを確認',
  // Recording ledger
  epgstation_record_observed:'EPGStation の録画情報を取得', durable_intent_before_post:'予約試行を台帳に記録',
  received_reserve_id:'EPGStation の予約IDを取得', nas_media_observed:'NAS のファイル情報を取得',
  ts_and_encoded_mp4_size_duration_streams_verified:'元TS と MP4 の長さ・サイズ・ストリームを確認',
  observation_updated:'観測情報を更新',
  playable_media_verified:'ファイルを検査し、再生できると確認', epgstation_recording:'EPGStation で録画中と観測',
  reservation_status_observed:'EPGStation の予約状態を観測', encode_activity_observed:'変換の進行を観測',
  ts_linked_waiting_for_encoding:'元TSを確認、変換の完了待ち', qnap_encode_cancelled:'QNAP の変換が取り消された',
  encoded_file_failed:'変換後ファイルの検査に失敗', encoded_file_unverified:'変換後ファイルは未検証',
  media_confirmation_needed:'ファイルの確認が必要', source_ts_integrity_failed:'元TSの検査に失敗',
  recording_error_counters:'録画のエラー数が基準を超えた', confirmed_recording_failure:'録画失敗を確認（再放送を待つ）',
  recorded_result_missing_or_unobservable:'録画結果を確認できない（記録なし、または観測不能）',
  post_outcome_not_proven:'予約送信の結果を確認できていない', cancellation_outcome_unverified:'取消の結果を確認できていない',
  multiple_matching_reservations:'一致する予約が複数ある', reservation_id_changed_with_same_marker:'同じ印の予約IDが変わった',
  reservation_missing_before_broadcast:'放送前に予約が見つからない', stop_observed_before_post:'予約停止中のため送信しなかった',
  operator_requested_future_cancellation:'予約の取消を依頼', operator_cancelled_future_reservation:'予約を取り消した',
  operator_marked_deleted:'意図的削除として記録', operator_deleted_recording:'録画ライブラリから削除', epgstation_record_already_absent:'EPGStation側に録画がないため削除済みとして記録', operator_requested_recollection:'再収集を指定',
  // Operator / policy reasons
  broadcast_type_excluded:'放送波が対象外', operator_scope_excluded:'録画範囲の設定により対象外',
  episode_number_review:'話数の確認待ち', older_work_excluded:'旧作のため対象外', rerun_excluded:'再放送のため対象外',
  episode_excluded:'この話は除外に設定', episode_record:'この話は録画に設定', work_preference:'作品の録画方針',
  series_preference:'シリーズの録画方針', attribute_preference:'ジャンル・年齢の録画方針',
  conflict_choice_priority:'競合確認で優先に設定', conflict_choice_alternate:'競合確認で代替枠を選択',
};
const reasonsOfSameJudgement = new Set(['episode_already_reserved_elsewhere', 'same_broadcast_already_reserved',
  'equivalent_episode_candidate', 'existing_recording', 'permanent_archive_metadata_and_size']);
const reasonsOfEpisode = code => code === 'calendar_station_time_title' || code === 'episode_label' || code === 'subtitle' ||
  code.startsWith('episode_source:') || code.startsWith('subtitle_source:');

// Internal evidence codes are never shown raw: unknown codes are labelled as "other" with the code kept in brackets.
function reasonText(code) {
  if (code === null || code === undefined || code === '') return '未確認';
  if (reasonLabels[code]) return reasonLabels[code];
  if (/^epg_genre:/.test(code)) return `EPG のジャンル区分あり（${code.slice(10)}）`;
  if (/^(episode|subtitle)_source:$/.test(code)) return '取得元は記録されていません';
  if (/^(episode|subtitle)_source:/.test(code)) return `${code.startsWith('episode') ? '話数' : 'サブタイトル'}の取得元あり（${code.split(':')[1]}）`;
  // Free text written by the source (not an internal code) is shown as it is.
  if (!/^[a-z0-9_:.,-]+$/i.test(code)) return code;
  return `その他の根拠（${code}）`;
}
// 'same' = why two airings were judged to be the same episode; 'episode' = how the episode number was identified.
function reasonGroup(code) {
  return reasonsOfSameJudgement.has(code) ? 'same' : reasonsOfEpisode(code) ? 'episode' : 'other';
}
function splitReasons(codes) {
  const groups = {same:[], episode:[], other:[]};
  for (const code of new Set(codes || [])) groups[reasonGroup(code)].push(reasonText(code));
  return groups;
}

// Operation-log action names shown in the management UI.
const auditNames = {
  settings:'設定を保存', mode:'運用モードを変更', start:'自動録画を開始', stop:'新規予約を停止', approve:'予約を承認',
  cancel:'予約を取り消し', retry:'再収集を指定', 'mark-deleted':'意図的削除として記録', preference:'録画方針を変更',
  preferences:'録画方針を一括変更', series:'シリーズ設定を変更', classify:'分類を変更', channels:'チャンネル設定を変更',
  attribute:'嗜好設定を変更', episode:'話ごとの録画対象を変更', work:'作品設定を変更', correct:'識別情報を修正',
  split:'作品を分離', merge:'作品を統合', unmerge:'作品の統合を取り消し', login:'ログイン', logout:'ログアウト', login_on:'ログインを有効化', login_off:'ログインを無効化',
  user_add:'ユーザーを登録', user_delete:'ユーザーを削除', user_password:'ユーザーのパスワードを変更', sync:'最新情報に更新', 'dry-run':'録画予定のプレビュー',
  recorded_delete:'録画を削除',
};
const auditText = action => auditNames[action] || `その他の操作（${action ?? '不明'}）`;

// Storage sizes are always shown in GiB (1024³ bytes), never as raw bytes.
function gib(value, digits = 2) {
  if (typeof value !== 'number' || !Number.isFinite(value)) return '未確認';
  const size = value / 1024 ** 3;
  if (value > 0 && size < 0.01) return '0.01 GiB 未満';
  return `${size.toLocaleString('ja-JP', {minimumFractionDigits: digits, maximumFractionDigits: digits})} GiB`;
}

// Why a recording is called "complete", and whether anything verified the files.
// Order matters: file verification beats NAS metadata, which beats the EPGStation record alone.
function completionBasis(row) {
  const evidence = row.evidence || [];
  const fullCheck = evidence.includes('ts_and_encoded_mp4_size_duration_streams_verified');
  if (fullCheck || row.integrity_verified === true || row.ts_integrity_verified === true) {
    return {verified:true, short:'ファイル検証済み',
      text:fullCheck ? 'ファイル検証済み（元TS・MP4 の長さ/サイズ/ストリームを確認）' : 'ファイル検証済み（整合性を確認）'};
  }
  if (row.integrity_verified === false) return {verified:false, failed:true, short:'検査不合格', text:'ファイル検証で不合格'};
  if (row.source === 'archive' || evidence.includes('permanent_archive_metadata_and_size') || evidence.includes('nas_media_observed')) {
    return {verified:false, short:'NASの記録で判定', text:'NAS の保存済みファイル情報（サイズ・メタデータ）で判定、再生・長さの検証は未実施'};
  }
  return {verified:false, short:'EPGStationの記録のみ', text:'EPGStationの録画情報のみで判定、ファイル検証は未実施'};
}
const finishedStates = ['completed', 'collected'];
const isFinished = row => finishedStates.includes(row.state || row.decision || row.status);

const demoNote = 'デモでは外部サービスに接続しません。';

// Cause shown when Mirakurun / EPGStation cannot be read (set by the read-only probe).
const failureNames = {timeout:'応答がありません（タイムアウト）', unreachable:'接続できません（停止中、またはネットワーク・URL の不一致）',
  invalid_response:'応答の形式が想定と異なります'};
function failureText(reason) {
  if (!reason) return '原因を確認できません';
  const http = /^http_(\d+)$/.exec(reason);
  return http ? `HTTP ${http[1]} エラーを返しました` : failureNames[reason] || '原因を確認できません';
}
function tunerNotice(data) {
  if (data.demo) return `${demoNote}チューナー使用状況は表示されません。`;
  const mirakurun = data.connection?.mirakurun;
  if (!mirakurun) return 'Mirakurun への接続状態を確認できませんでした。';
  if (!mirakurun.ok) return `Mirakurun に接続できません: ${failureText(mirakurun.reason)}。`;
  return 'Mirakurun には接続できましたが、チューナーが登録されていません。';
}

// Why an episode is not recorded yet.
const missingKinds = {before_air:'放送前', missed:'取り逃し', rerun_wait:'再放送待ち', alt_reserved:'代替予約済み'};
const missingHints = {
  before_air:'まだ放送されていません', missed:'放送されましたが収録できていません',
  rerun_wait:'再放送の枠を待っています', alt_reserved:'主枠は収録できず、代替の枠を予約済みです',
};

// State of a primary -> alternative pair.
const pairStates = {secured:'確保済み', waiting:'待機', not_needed:'不要（主枠の収録完了）'};
