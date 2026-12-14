# ARMs Phase L 準備仕様

作成日: 2026-12-14。状態: 実装前の提案仕様。
調査基準: main `0892bde5dd51b812d3da371675d0461c32101fae`（Phase Jを含む）。

## 0. 範囲・前提

本PRは調査と仕様書作成のみ。以下のAPI・DDL・UIは将来の実装案であり、今回のコード・DB・設定変更ではない。録画・予約・取消・削除命令、Discord実送信、本番操作は行わない。秘密情報を成果物へ含めない。

調査は既存コード・文書とEPGStation v2.10.0公開ソースに基づく。実機EPGStation、Discord、本番DBへは接続していない。390pxの指摘もコード調査に基づき、ブラウザでの再現確認済みとはしない。将来の検証は架空DB・偽API・外部通信なしを基本とする。

Phase Kは別作業。調査時に共有作業ツリーへ現れた未コミット変更は根拠から除外した。実装前にマージ後の通知経路・設定・DB移行番号を照合する。Phase Kの完成や本番反映を仮定しない。

関連: [Phase J](phase-j-library.md)、[Discord](discord.md)、[朝サマリー](discord-phase-c2.md)。[共有申し送り](https://app.notion.com/p/42459f0446a981fd80d6d1b6c9133e71)にあるEPGStation連携優先、新規API追加時のプロキシ許可リスト確認も考慮する。本番状態は今回未確認。

## 1. 録画失敗アラート

### 目的・現状

異常を「どの番組で、何が観測され、どこを確認すべきか」が分かる形で通知する。失敗通知自体は既存機能なので、その詳細化と検知漏れ・重複の補強を行う。

| 根拠（基準コミット） | 確認内容 |
| --- | --- |
| `arms/service.py` collect | `GET /api/recorded`、`GET /api/recording`をページ取得し、録画中フラグを付与 |
| `arms/results.py` reconcile / check_record | 台帳と照合し`epg_drop_counts`を保存。録画・変換を別軸で判定。終了後30分の猶予、録画不在はreview |
| `arms/store.py` recording_history / publish | 録画ID別metadataをupsertする取得履歴。独立した失敗イベント履歴ではない |
| `arms/notices.py` materialize_status / signal | 録画failed/corrupt、変換failed/cancelledをresult通知。token・軸別の永続抑制。開始48時間以内に限定 |
| `arms/notices.py` notification_enabled、`arms/discord_bot.py`、`arms/discord_routes.py` | 失敗通知は既定有効。outbox・lease・送達照合・宛先分離を共有 |

EPGStation v2.10.0の公開根拠:

- [APIスキーマ](https://github.com/l3tnun/EPGStation/blob/v2.10.0/api.yml)の`Record.dropLog`は`dropCnt`・`errorCnt`・`scramblingCnt`を持つ。[録画一覧](https://github.com/l3tnun/EPGStation/blob/v2.10.0/src/model/service/api/recorded.ts)・[録画中一覧](https://github.com/l3tnun/EPGStation/blob/v2.10.0/src/model/service/api/recording.ts)を既存ページ取得で利用できる。
- [RecordedHistory](https://github.com/l3tnun/EPGStation/blob/v2.10.0/src/db/entities/RecordedHistory.ts)は番組名・局ID・終了日時を持つが、失敗理由の履歴ではない。[RecorderModel](https://github.com/l3tnun/EPGStation/blob/v2.10.0/src/model/operator/recording/RecorderModel.ts)の準備失敗は内部イベントで、公開GETによる失敗履歴取得とは確認できない。
- 初期範囲ではEPGStationのDB直読・ログ解析・hookを導入しない。録画開始前の準備失敗は網羅できない。実環境のバージョンとドロップ検査設定は実装前に確認する。

### 要件・判定

ARMs台帳所有の録画のみ対象。録画終了後、必要なページ取得がすべて成功した最新同期を判定根拠とする。途中失敗や古いキャッシュから正常復帰を確定しない。

| 観測 | 通知・扱い |
| --- | --- |
| 録画中 | 最終品質通知を保留 |
| 録画軸failed/corrupt | 既存resultを拡充し「録画失敗／録画データ異常」。理由・根拠を併記 |
| 録画軸success、いずれかのカウンタが正の整数 | 「受信品質に注意」。有効MP4があってもドロップを隠さず、再生不能とは断定しない |
| すべて観測済みの0、品質success | 品質注意なし。成功通知は既存設定に従う |
| カウンタ欠落・null・負値・文字列・不正型 | 該当値は「未確認」。0へ補完しない。有効な正値が別にあれば注意対象 |
| 録画不在、API不通、不完全ページ、NAS不通 | 失敗断定せず既存review／監視異常へ。終了+30分の猶予を維持 |
| 変換のみ失敗・取消 | 録画失敗と区別して既存変換resultを維持 |

カウンタ・観測日時・理由コードを台帳から表示用データへ渡す。通知追加のために録画品質・再予約の判定ロジックを変更しない。

本文は作品、話数（不明は未確認）、局、放送日時・タイムゾーン、異常区分、3カウンタ、次の確認、ARMsライブラリとEPGStation詳細リンク。公開URLの既存検証を使い、不明なIDからリンクを作らない。保存パス・生例外・認証情報を載せず、Discordメンションを無効化する。長文でも確認リンクを残す。

### 統合・通知抑制

- 同一録画・録画軸のresultへ失敗と品質注意を集約し、既存`result:{token}:0`との二重生成を禁止。既存result宛先、`DISCORD_NOTIFY_FAILURE`、outbox・lease・receipt・送達照合を共有する。品質注意も失敗通知設定に従うと画面に明記する。
- 判定を`ok / quality_warning / failed / corrupt`へ正規化。数値増加だけでは再通知しない。注意→失敗の重大化は1回通知する。変換は別軸と分かる本文にする。
- 導入時の最初の完全同期では、終了済みかつ最終判定を確定できた既存行だけをbaseline化し、過去分を送らない。予約済み・録画中・結果未確定の既存行は引き続き追跡し、終了後に初めて確定した異常は7日以内なら通知する。導入後に追加された所有台帳行も同じ条件で対象にする。
- 開始48時間制限を終了・初回確定観測基準へ変更する。終了から7日以内に初めて確定した異常を送信し、7日超は一覧表示のみとする。長時間番組と停止後の追跡を改善しつつ通知集中を防ぐ。境界はUTC epochで比較し、7日超の見逃しを運用上の制限として示す。
- 反復同期・再起動・OFF→ONで同じ異常を再送しない。OFF中の確定結果も観測済みにする。異常→正常は異常通知の送達確認済み、かつ`DISCORD_NOTIFY_RECOVERY`有効時だけ1回通知する。未観測を復旧としない。
- 永続状態としてbaseline完了時刻と各録画の初回最終判定を追加保持する案。既存signals/outboxは保持する。移行時に送達未確定の旧通知があれば照合完了まで置換通知を保留する。
- OFF時はpendingをobsoleteへ、leased/checkは照合を維持。429のbackoff、応答喪失時の通知ID照合、403等の手動確認は既存基盤を使う。外部送達の厳密なexactly-onceを保証とは表現しない。

### テスト方針・完了条件

架空SQLite・HTTPモックで、0／各カウンタ異常／欠損・不正型／録画中→終了／MP4正常+ドロップ／TS破損／録画不在／ページ途中失敗／NAS不通を検証する。baseline（導入時の予約済み・録画中・終了済み未確定を含む）、48時間超の番組、7日境界、遅延観測、再起動、OFF→ON、重大化・復旧、録画と変換の区別も検証する。

既存`tests/test_discord_notification_settings.py`、`tests/test_v030.py`、`tests/test_phase2.py`、`tests/test_discord_shutdown.py`を回帰対象とし、429、送達後応答喪失、lease失効、履歴照合を確認する。EPGStationへのHTTPはGETのみとassertし、録画・削除・Discord実送信を0件にする。

完了条件: 判定表・抑制の回帰が通る、同一観測でoutboxを二重生成しない、導入時の過去分一斉通知がない、観測不能を失敗・復旧へ誤変換しない、秘密情報を含まない。実機送信確認は別途承認された工程とする。

### 工数感・リスク

実装・テスト・レビューで2.5〜4人日（永続baseline・遅延観測を含む）。ドロップ検査無効、遅れて確定する値、照合不能、Phase Kの通知経路との競合が主リスク。カウンタは再生品質の完全な指標ではなく、準備失敗も網羅できない。未知値保持・review表示で断定を避ける。

## 2. 視聴済み管理

### 目的・現状

収録済みの話から、まだ見ていないものを見つけられるようにする。視聴状態は収録・録画方針・削除状態と独立させる。

Phase J録画ライブラリは`arms/recorded_library.py`・`arms/web/manage-recorded.js`、作品ライブラリは`arms/web/manage-library.js`で別画面。`arms/admin_engine.py`の`library_history()`は確度high/medium、非結合・非競合の話を投影する。`arms/preferences.py`に作品・シーズン・話数キーがあり、作品UIも`[season, number]`で再放送をまとめる。視聴状態は現状存在しない。

### 要件・UI案

- Phase Jカードに収録状態と別の「未視聴／視聴済み／識別未確認」と「視聴済みにする／未視聴に戻す」を設け、作品詳細の話一覧にも同じ状態を投影する。
- 同じ作品・シーズン・話数の複数録画で共有。録画IDや表示タイトルからキーを生成しない。既存identityによる単独話のみ操作可能。低確度・話数欠落・競合・複数話結合は理由を示して操作不可。特番・小数話数も既存識別を使用する。
- 再生リンクを開いただけでは視聴済みにしない。自動進捗連携、ユーザー別履歴、一括マークは初期範囲外。複数ログインユーザー間でも共通の状態と明記する。
- フィルタは「すべて／未視聴／視聴済み／識別未確認」。検索・録画状態とAND。識別未確認を未視聴に混ぜない。削除済みの包含は既存録画状態フィルタで制御する。
- 作品の「未視聴あり」は収録済みかつ識別可能な未視聴話が1件以上。未収録・未放送は含めない。「視聴済み3話／収録済み5話」等の観測件数を表示し、不明な総話数から全話完了を推定しない。
- 削除後も視聴記録を保持。マークで再予約・収録判定・削除可否を変更しない。
- 44×44px以上の操作を再生の近くへ置き、削除とは8px以上離す。文言・チェック・`aria-pressed`を使い色だけに依存しない。保存中は同一話の操作を無効化。フィルタから行が消えたら成功メッセージへフォーカスを移す。

### DBスキーマ・API案

`recording_history.metadata`や録画台帳payloadへ混在させず専用テーブルを追加。現行`user_version=5`の次番号候補は6だが、Phase K等のマージ後に採番する。

```sql
CREATE TABLE episode_watch_state (
  work_id TEXT NOT NULL,
  season TEXT NOT NULL,
  episode TEXT NOT NULL,
  watched INTEGER NOT NULL CHECK (watched IN (0, 1)),
  updated_at TEXT NOT NULL,
  version INTEGER NOT NULL DEFAULT 1,
  PRIMARY KEY (work_id, season, episode)
);
```

未登録は未視聴・内部版0。シーズン未設定は既存と同じ空文字。視聴済みの推測バックフィルはしない。時刻はサーバーUTC。元作品IDを保持して可逆統合へ対応するため、canonical IDへの破壊的移動や削除cascadeをしない。書込時に作品・識別キーの存在と適格性を検証する。

- Phase J行へ`watch_key`、`watched`、`watch_version`、`watch_block_reason`を追加。APIの`watch_version`は全ケースで不透明な文字列とし、内部整数版を直接契約にしない。
- `POST /admin/recorded/watch`案: `{token, watched: true, expected_version: "opaque-version"}`。tokenからサーバーが識別を再取得。再送で反転するtoggleではなくboolean設定にする。
- 作品詳細は`POST /admin/library/watch`案: `{work_id, season, episode, watched, expected_version}`。既存エピソードの識別を検証して同じ保存関数へ渡す。
- 成功は最新状態・版・件数。同じ値への再送は最新値で成功、異なる値の版競合は409、未知・曖昧対象や不正boolは422。通信断は結果不明として再読込。タブ移動後の古い応答を描画しない。
- 管理画面のアクセス制御、Host/Origin/CSRFを継承し、ログイン有効時は認証必須。録画操作許可フラグには依存しない。新規POSTのプロキシ許可リストも確認する。
- 視聴専用版を使い、`admin_config.revision`や録画方針を変更しない。トランザクションで比較・更新。監査にはキーと変更後状態のみを残す。

#### 作品統合・分離

既存`arms/merge.py`はaliasによる可逆統合。元作品の行を保持し、統合表示では同一シーズン・話数のいずれかが視聴済みなら視聴済みとする。統合中の操作はその時点のalias群の適格な同一話へ一括適用する。未視聴に戻した後に古い元行が状態を復活させない。

API版はalias集合・識別キー・各内部版を含む不透明な比較値。集合変更もトランザクション内で検査し409にする。分離後は各元作品の状態を表示し、統合中の操作は自動で巻き戻さない。この挙動を統合・分離UIで説明する。識別訂正やalias追加時、不明な話へ状態を自動移送しない。

### テスト方針・完了条件

架空DBで新規作成、v5移行、再移行、同一話の複数録画、シーズン差、小数話、曖昧識別拒否、削除後保持、統合・分離・alias変更、認証/CSRF、版競合・冪等性を検証。録画台帳・設定revisionが不変、EPGStationアクセス0件を確認する。

JSで連打、失敗、応答喪失、遅延応答、フィルタからの行除去、検索とのAND、フォーカスを検証。`tests/test_phase_j_library.py`、`tests/js/recorded_library.test.js`、`tests/test_library_admin.py`、`tests/test_duplicate_merge.py`を回帰対象とする。

完了条件: 再起動・同期後も保持、同一話へ共有、曖昧行の更新拒否、定義どおりの未視聴抽出、録画・削除・方針へ影響なし、移行・競合・統合テストと390px操作確認が通ること。差し戻しは追加テーブルを残して旧コードへ戻す案とし、データ破棄を要求しない。

### 工数感・リスク

DB/API 1〜1.5人日、両ライブラリUI 1〜1.5人日、識別・統合・競合検証1人日、計3〜4人日。誤同定、統合・分離後の誤共有、未視聴と未収録の混同が主リスク。手動操作・識別ガード・独立表示で抑える。自動進捗や一括操作は別見積り。

## 3. モバイル仕上げ（390px）

### 目的・課題洗い出し

既存対応を維持し、Phase Jと視聴操作を誤タップ・本文の横溢れなく利用可能にする。下表は基準コミットのコード調査であり、はみ出し量の実測結果ではない。

| 優先度 | 根拠・課題 | 改善要件 |
| --- | --- | --- |
| P1 | `manage.html:33`以降は6タブだが`manage.css:33`の固定ナビは5列。設定が次行になる構造。本文下余白84pxと高さの整合未保証 | 640px以下を明示的な3列×2段へ。ナビ高さと本文余白を共通定義＋safe-areaで揃え、最終行・フォーカスを隠さない |
| P1 | `manage-recorded.css:24`の`.manage-panel .rec-delete`は40px。汎用44px指定より詳細度が高く、`manage-recorded.js:123`のボタンはmanage-actions外 | モバイル／coarse pointerの録画カード操作を44×44px以上に揃え、削除確認を維持 |
| P1 | `manage-library.css:63,66`の話数行は横flexで操作群は縮まない。視聴操作追加で本文圧迫・横溢れのリスク | 640px以下は本文と操作群を縦積み。操作も折返し可、本文はmin-width:0と長文折返し |
| P2 | `manage.css`のcheckboxは22px。行44pxでもlabel自体は44px保証なし。`manage.js:207,275`等で入力とlabelが分離 | label込み44px以上にしfor/idを保持。詳細操作への誤伝播を防ぐ |
| P2 | `manage-library.css:20,53`の見出し・件数・通知、ページ送りは折返しなし | 長い件数・エラー文は別行へ。ボタン間隔8px以上 |
| P2 | `manage-recorded.css:29`のdialogは90vh。キーボード・固定ナビとの整合未確認 | dvhを段階適用しsafe-area・内部スクロールで下端操作とフォーカスを表示 |

作品一覧の単列化・詳細単独表示（`manage-library.css:72–84`）、作品操作の44px補正（同`:101–105`）は既存対応済み。再生リンクは`target=_blank`で`style.css:70`の44px補正対象のため、`.rec-play`の40px指定だけで不足とは断定しない。読込順・詳細度込みで確認する。

### 要件・UI案

- 390×844 CSS pxを基準に、360pxと横向きも回帰確認。管理6タブ・作品詳細・閲覧6画面を対象にする。
- 下部ナビは3列×2段、ラベルを省略せず選択・フォーカスを表示。dialogはナビより上に表示し背景操作を防ぐ。
- フィルタは幅に応じ縦積み、長い作品名・局・保存先・エラーを折返す。視聴を含む操作群は本文から分ける。
- ページ全体の横スクロールは禁止。`overflow-x:hidden`で隠さず列・min-width・折返しを直す。既存閲覧ナビの局所横スクロールは許容し、フォーカス項目を見える位置へ移動できること。
- 主要ボタン・リンク・summary・入力・チェックラベルは44×44px以上。無効理由も読め、200%文字拡大でも内容が欠落しないこと。

### テスト方針・完了条件

`tests/browser/README.md`の外部連携を起動しないfixtureを拡張。`tests/browser/browser.cjs`にはWebKit/Chromiumと横溢れ検査があるが、現行巡回にPhase Jライブラリがないため追加する。今回これらの検査実行・ブラウザ確認は行っていない。

- 390×844、WebKit/Chromium、ライト/ダークで管理6タブ・作品詳細・閲覧6画面を巡回。
- 通常、空、長いタイトル・字幕、失敗、削除済み、リンクなし、視聴保存失敗、大量行をfixture表示。
- 画面・dialogで`documentElement.scrollWidth <= innerWidth + 1`。主要操作のbounding boxは44×44px以上。checkboxはlabel領域を測定。
- 最下部操作・フォーカスがナビに隠れず、詳細往復で検索・スクロールを維持。キーボード表示中のdialogはiOS実機で確認し、未確認なら制限を残す。
- 録画・削除・通知は偽APIのみ。実コマンドを使わず既存確認dialog・遅延応答ガードの回帰を維持。

寸法・可視性・横幅条件を満たし、既存JS表示回帰が通ることを完了条件とする。

### 工数感・リスク

CSS／小規模マークアップ1〜1.5人日、fixture・ブラウザ確認0.5〜1人日、計1.5〜2.5人日。視聴UI本体は項目2へ計上。CSS詳細度、ナビ高さ、iOS viewport・キーボード、長文が主リスク。全体overflowの抑制では解決しない。

## 4. 実装順序・総合完了条件

1. Phase Kマージ後の通知経路とDB版、EPGStationバージョン・ドロップ検査設定を読み取りで確認。未確認事項は対応範囲に明記する。
2. 観測状態と視聴状態の追加移行を設計し、架空DBで移行・既存台帳不変を検証。
3. アラートと視聴API/UIを別変更で実装し、390px仕上げを統合。
4. モック・fixture回帰、秘密情報・外部書込要求0件を確認してレビュー。本番配備はKenの別承認を要する。

合計目安7〜10.5人日。独立作業は並列化できるが、通知・移行・CSS統合レビューを省略しない。これは将来実装の見積りであり今回の調査工数ではない。

本調査PRの完了条件は、3項目すべての目的・要件・工数・リスク・完了条件、既存との差分、未検証事項が記載され、差分が`docs/phase-l-spec.md`だけであること。実装テスト通過や本番確認を文書作成の完了条件には含めない。
