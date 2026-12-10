"""Discord display vocabulary, checked against web/vocab.js by regression tests."""
import re

POLICY_NAMES = {"favorite": "お気に入り", "priority": "優先", "record": "録画",
                "automatic": "おまかせ", "low": "低優先", "exclude": "除外"}
CHOICES = {"series": "録画（シリーズ）", "priority": "優先", "first": "録画（第1話だけ）",
           "ignore": "除外（興味なし）", "later": "あとで"}
CONFLICT_CHOICES = {"a": "A優先", "b": "B優先", "both": "両方代替枠で"}
LATER_HINT = "現在の方針は変更しません。未回答の作品は初回放送の24時間前以降、初回通知から4時間以上経過すると、再通知が有効な場合に1回だけ通知します。放送予定が未確認の場合は再通知しません。"
IGNORE_HINT = "この作品の新作・初回放送前の通知は停止します。Webで方針を変更できます。別作品として検知した続編は別の通知対象です。"
REASON_LABELS = {
    "episode_already_reserved_elsewhere": "同一話を別の放送枠で予約済み",
    "same_broadcast_already_reserved": "同じ放送枠が予約済み",
    "equivalent_episode_candidate": "既存候補と同一話",
    "existing_recording": "収録済み・録画中の番組と一致",
    "permanent_archive_metadata_and_size": "NAS の保存済みファイルと、メタデータ・サイズが一致",
    "failed_recording_retry_candidate": "録画失敗の再収集候補",
    "operator_work_master": "手動で指定した作品情報を使用",
    "calendar_station_time_title": "しょぼいカレンダーの局・時刻・作品名が一致",
    "episode_label": "話数表記を検出",
    "subtitle": "サブタイトルを確認",
    "episode_source:epg_title": "EPG の番組名に話数あり",
    "episode_source:epg_detail": "EPG の番組詳細に話数あり",
    "episode_source:calendar": "しょぼいカレンダーに話数あり",
    "subtitle_source:calendar": "カレンダーにサブタイトルあり",
    "subtitle_source:epg_title": "EPG の番組名にサブタイトルあり",
    "subtitle_source:epg_detail": "EPG の番組詳細にサブタイトルあり",
    "calendar_no_station_and_time": "カレンダーに局・時刻の一致なし",
    "calendar_title_mismatch": "カレンダーの作品名と不一致",
    "calendar_duration_mismatch": "カレンダーの放送時間と不一致",
    "calendar_edition_mismatch": "カレンダーの版（放送形態）と不一致",
    "calendar_episode_mismatch": "カレンダーの話数と不一致",
    "calendar_subtitle_mismatch": "カレンダーのサブタイトルと不一致",
    "ambiguous_calendar_match": "カレンダーの候補が複数あり特定できない",
    "episode_number_missing": "話数が見つからない",
    "episode_missing_corroboration": "話数の裏付け不足",
    "bundle_missing_number_or_subtitle": "複数話枠の内訳が不明",
    "epg_episode_or_subtitle_conflict": "EPG 内で話数・字幕題が不一致",
    "multiple_episodes": "1 枠に複数話を含む",
    "anime_type_unconfirmed": "アニメ種別未確定",
    "animation_text": "番組情報にアニメを示す語あり",
    "theatrical_film_animation_unverified": "劇場アニメの可能性（未確認）",
    "tokusatsu_or_anime_information": "特撮・アニメ情報番組のため対象外",
    "no_epg_programs": "番組表データなし",
    "subscription_unconfirmed": "契約未確認",
    "subscription_or_decryption_unverified": "契約・復号の確認が未了",
    "operator_subscription": "契約状態を手動で設定",
    "operator_excluded": "手動で対象外に設定",
    "epg_free_flag": "EPG の無料フラグあり",
    "epg_paid_flag": "EPG の有料フラグあり",
    "epg_free_flag_and_opening_mark": "EPG の無料フラグと「無料」表記あり",
    "epg_free_flag_on_mixed_service": "EPG の無料フラグあり（有料混在局）",
    "epg_flag_conflicts_with_opening_mark": "EPG のフラグと「無料」表記が食い違い",
    "epg_access_flag_missing": "EPG に無料・有料の情報なし",
    "channel_excluded": "チャンネルが対象外",
    "reception_unavailable": "受信不可",
    "reception_unconfirmed": "受信状態が未確認",
    "broadcast_access_unconfirmed": "無料・有料の区別が未確認",
    "operator_unsubscribed": "契約なしに設定",
    "operator_subscribed": "契約ありに設定",
    "free_access": "無料枠として確認",
    "matching_epg_service_ready_and_tuner_supported": "番組表と対応チューナーを確認",
    "epgstation_record_observed": "EPGStation の録画情報を取得",
    "durable_intent_before_post": "予約試行を台帳に記録",
    "received_reserve_id": "EPGStation の予約IDを取得",
    "nas_media_observed": "NAS のファイル情報を取得",
    "observation_updated": "観測情報を更新",
    "playable_media_verified": "ファイルを検査し、再生できると確認",
    "epgstation_recording": "EPGStation で録画中と観測",
    "reservation_status_observed": "EPGStation の予約状態を観測",
    "encode_activity_observed": "変換の進行を観測",
    "ts_linked_waiting_for_encoding": "元TSを確認、変換の完了待ち",
    "qnap_encode_cancelled": "QNAP の変換が取り消された",
    "encoded_file_failed": "変換後ファイルの検査に失敗",
    "encoded_file_unverified": "変換後ファイルは未検証",
    "media_confirmation_needed": "ファイルの確認が必要",
    "source_ts_integrity_failed": "元TSの検査に失敗",
    "recording_error_counters": "録画のエラー数が基準を超えた",
    "confirmed_recording_failure": "録画失敗を確認（再放送を待つ）",
    "recorded_result_missing_or_unobservable": "録画結果を確認できない（記録なし、または観測不能）",
    "post_outcome_not_proven": "予約送信の結果を確認できていない",
    "cancellation_outcome_unverified": "取消の結果を確認できていない",
    "multiple_matching_reservations": "一致する予約が複数ある",
    "reservation_id_changed_with_same_marker": "同じ印の予約IDが変わった",
    "reservation_missing_before_broadcast": "放送前に予約が見つからない",
    "stop_observed_before_post": "予約停止中のため送信しなかった",
    "operator_requested_future_cancellation": "予約の取消を依頼",
    "operator_cancelled_future_reservation": "予約を取り消した",
    "operator_marked_deleted": "意図的削除として記録",
    "operator_requested_recollection": "再収集を指定",
    "broadcast_type_excluded": "放送波が対象外",
    "operator_scope_excluded": "録画範囲の設定により対象外",
    "episode_number_review": "話数の確認待ち",
    "older_work_excluded": "旧作のため対象外",
    "rerun_excluded": "再放送のため対象外",
    "episode_excluded": "この話は除外に設定",
    "episode_record": "この話は録画に設定",
    "work_preference": "作品の録画方針",
    "series_preference": "シリーズの録画方針",
    "attribute_preference": "ジャンル・年齢の録画方針",
    "conflict_choice_priority": "競合確認で優先に設定",
    "conflict_choice_alternate": "競合確認で代替枠を選択"
}


def policy_text(row):
    label = POLICY_NAMES.get(row.get("policy"), "未設定")
    return label + ("（第1話だけ）" if row.get("scope") == "first" else "")


def reason_text(code):
    if not code:
        return "未確認"
    if code in REASON_LABELS:
        return REASON_LABELS[code]
    if code.startswith("epg_genre:"):
        return f"EPG のジャンル区分あり（{code[10:]}）"
    if code in {"episode_source:", "subtitle_source:"}:
        return "取得元は記録されていません"
    if code.startswith(("episode_source:", "subtitle_source:")):
        label = "話数" if code.startswith("episode") else "サブタイトル"
        return f"{label}の取得元あり（{code.split(':')[1]}）"
    return f"その他の根拠（{code}）" if re.fullmatch(r"[a-z0-9_:.,-]+", code, re.I) else code
