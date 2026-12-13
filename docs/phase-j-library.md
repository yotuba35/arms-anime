# ARMs Phase J: 録画ライブラリ（EPGStation連携）

判定・予約ロジック、DBスキーマは変更していません。EPGStation上の録画の「閲覧（再生リンク）」と「削除」を、ARMsの履歴と結び付けて管理画面から行えるようにしたものです。新しい録画・予約の命令は一切追加していません。

## 画面（管理画面の新タブ「ライブラリ」）

- ARMsが録画した番組の履歴を新しい放送順に一覧表示: 作品名・話数・放送日時・局・状態・容量（TS/MP4）・保存先・EPGStation録画ID。
- 絞り込み: 作品名（部分一致）、状態（録画完了／録画中・変換中／録画失敗／確認待ち／削除済み）。件数と保存中の容量を常時表示。
- 予約だけで録画がない行、拒否・取消された予約は載りません（それらは「録画」タブ）。
- スマホ幅（390px）に対応。リンク・削除ボタンは44px以上のタップ領域。

## 再生リンク

- 公開URLは `ARMS_EPG_PUBLIC_URL`。未設定なら `ARMS_EPG_URL`（設定画面で上書きした値を含む）から導出します。導出した場合は画面に注意を表示します（`http://epgstation:8888` のようなコンテナ内URLはブラウザから開けないため、本番では公開URLを設定してください。例: `https://tv.intra.yotuba-k.net`）。
- 録画詳細（プレーヤー付き）へのリンクは `{公開URL}/#/recorded/detail/{recorded_id}` を新しいタブで開きます。
- `recorded_id` が未確認の行、削除済みの行、URLが未設定の場合はリンクを出さず、理由を表示します。
- 公開URLは http/https のみ受け付け、認証情報・クエリ・フラグメントは取り除きます。

### EPGStation の URL / API 形式の確認根拠（EPGStation v2.10.0）

- 画面URL: `client/src/router.ts` が `new Router({ routes })` を `mode` 指定なしで生成（vue-router 3 の既定は hash モード）。録画詳細のルートは `/recorded/detail/:id`。よって `/#/recorded/detail/{id}`。ARMsの既存 `webdata.epg_link` と同じ形式です。
- 削除API: `src/model/service/api/recorded/{recordedId}.ts` の `del`（`DELETE /api/recorded/{recordedId}`）。成功時は `200 {"code":200}`。実装は先にエンコードの取消を行い、録画情報と映像ファイルを削除します。取得は `GET /api/recorded/{recordedId}`（無ければ 404）。
- 実機（本番・検証環境のEPGStation）へは接続していません。上記はGitHubの公開ソースによる確認です。

## 削除

EPGStationの `DELETE /api/recorded/{id}` 経由です。ARMsがファイルを直接消すことはありません。

- 確認ダイアログ（作品名・話数・放送日時・容量・保存先・録画ID）で「削除する」を押したときだけ実行します。「元に戻せない」「ARMsの履歴には削除済みとして残る」「同じ話は自動では再録画されない」を明記しています。
- 削除済みの行は履歴に残り、状態は「削除済み」（既存の `recording_state=deleted`、操作履歴 `recorded_delete`）。この状態は従来の「意図的削除」と同じ扱いで、予約判定は「収録済み」と同様に扱うため再予約されません。
- ガード（サーバー側で強制。UIの無効化は表示用）:
  1. `ARMS_ADMIN_ALLOW_BOOKING=1` が必要。未設定・`0` の環境ではボタンを無効化して理由を表示し、APIも422で拒否します（EPGStationへは一切接続しません）。
  2. リクエストに `confirm: true`、対象の `token` と `recorded_id` が必要。履歴と一致しなければ拒否。
  3. 録画IDが未確認、録画中・変換中、削除済みの行は不可。
  4. EPGStation 2.10.0 のみ対応。削除前に `GET /api/recorded/{id}` で番組ID・チャンネル・番組名が履歴と一致し、録画中・変換中でないことを確認します。
  5. 同期・予約処理の実行中は 409（スキャンロック）。
- 削除中の画面操作: 実行中は「キャンセル」「削除する」と全行の削除ボタンを無効にし、Escで閉じることも、別の録画の確認画面を開くこともできません（確認画面に表示した録画と送信先が食い違わないため）。確認ボタンは表示中のダイアログの世代番号を持ち、古い画面からの送信は無視します。非同期の応答は、送信した画面（タブ移動で世代が変わる）とダイアログに一致するときだけ画面へ反映します。
- 失敗時は履歴を変えません。`DELETE` が失敗した場合は `GET` で再確認し、EPGStation側に録画が残っていれば「状態は変わっていません」、確認もできなければ「確認できませんでした」と表示します。EPGStation側に録画が無いことを確認できたときだけ削除済みにします（EPGStationに最初から無い場合は `DELETE` を送らずに記録）。

### 「削除されていません」と言い切る条件

サーバーは失敗応答に `outcome` を付けます。
- `unchanged`（422/409）: 要求を送る前に拒否した、または `DELETE` 失敗後の `GET` で録画が残っていると確認できた。画面は「録画は削除されていません」と表示し、再試行できます。
- `unknown`（502）: `DELETE` の応答が失われ、再確認も失敗した／EPGStation では削除できたが ARMs の履歴を更新できなかった。画面は「実際には削除されている可能性があります」と表示し、EPGStationの録画詳細へのリンクで確認を案内します。盲目的な再削除はできず、閉じると一覧を読み直します。応答が失われただけでサーバー側では削除・履歴更新まで終わっている場合があるため、画面は「ARMsの履歴への反映も確認できません。一覧を更新してください」と案内し、履歴が変更されていないとは言いません。DELETE 失敗後に再確認もできなかった場合、サーバーは履歴を変更せず、操作履歴に `status: unknown` を残します。
- 通信断・5xx など `outcome` の無い失敗は画面側で結果不明として扱います（4xx で `outcome` が無いものは、処理前の拒否として未削除扱い）。

## API（管理画面と同じオリジン・要ログイン）

- `GET /admin/recorded` — 一覧、件数、`can_delete`、`public_url`、`link_source`（`public`/`derived`）。
- `POST /admin/recorded/delete` — `{token, recorded_id, confirm: true}`。成功時は最新の一覧を返します。失敗時は `{detail, outcome}`（`unchanged`/`unknown`）。

## 設定

| 設定 | 用途 |
| --- | --- |
| `ARMS_EPG_PUBLIC_URL` | ブラウザから開けるEPGStationのURL（再生リンク用）。未設定なら `ARMS_EPG_URL` から導出 |
| `ARMS_ADMIN_ALLOW_BOOKING` | `1` のときだけ削除を実行可（既定 `0`） |

## 表示のみの変更

- 「確認」タブ（読み取り専用UIの失敗一覧）から削除済みの行を除外。

## テスト

- Python: `tests/test_phase_j_library.py`。
- 画面操作の回帰: `tests/js/recorded_library.test.js`（Node 18+ の `node --test`）。実際の `manage-recorded.js` と `vocab.js` を読み込み、応答を手動で解放できるフェイクAPIで、実行中のキャンセル／別録画の表示、古いダイアログからの確認、タブ移動後の遅延応答、応答喪失などを検証します。`tests/test_phase_j_ui.py` が Node のある環境でこれを呼び出します（Node が無い環境ではスキップ）。
