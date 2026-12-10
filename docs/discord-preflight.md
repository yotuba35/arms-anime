# Discord実機試験の準備

## 管理者が行う操作

1. DiscordのDeveloper Portalで専用アプリを作成します。現在は新規アプリにBotユーザーが付属するため、Botタブで名前とアイコンを設定します。既存の同盟Botやその資格情報は共用しません。 [Discord公式手順](https://docs.discord.com/developers/quick-start/getting-started)
2. InstallationはGuild Installだけを有効にします。スコープは `bot` と `applications.commands` です。管理者権限、メンバー一覧、メッセージ本文の特権Intentsは不要です。招待先は個人用の試験サーバーに限定します。
3. 個人用サーバーに非公開テキストチャンネルを作ります。Botには試験に使うチャンネルでのみ「チャンネルを見る」「メッセージを送信」「メッセージ履歴を読む」を許可します。履歴読み取りは応答不明時の配信照合に使います。操作者にはアプリコマンドを使う権限を与えます。試験はプレーンテキストを使うため添付権限は不要です。 [Discordの権限一覧](https://docs.discord.com/developers/topics/permissions)
4. Discordの開発者モードで、サーバー・チャンネル・許可する個人アカウントのIDをコピーし、試験用のローカル設定に記載します。ユーザーを複数許可するときはカンマ区切りです。Bot登録、招待、資格情報の保存は管理者が手元で行い、完了だけを共有します。
5. BotタブのTokenは、リポジトリ外の読み取り権限を限定したファイルに保存します。トークンの貼り付けやコマンド引数への入力は不要です。エンジンとBot間の認証用秘密は別ファイルに32文字以上の乱数を保存します。Composeのファイル型シークレットは元ファイルの権限が有効なため、コンテナの実行UID 10001が読み取れることを確認します。トークンはBot側にのみ渡します。
6. Gatewayを使うため、Interactions Endpoint URLは空欄です。Botは外向きHTTPSとGatewayに接続します。外部公開ポートやトンネルは不要です。 [Discord Gateway](https://docs.discord.com/developers/events/gateway)

## 設定の対応表

| 用途 | 設定 |
|---|---|
| 許可サーバーとユーザー | `ARMS_DISCORD_GUILD`、`ARMS_DISCORD_USERS` |
| 通常操作 | `ARMS_DISCORD_OPERATIONS_CHANNEL` |
| 新作と方針ボタン | `ARMS_DISCORD_PREMIERE_CHANNEL` |
| 録画・変換結果と日報 | `ARMS_DISCORD_REPORT_CHANNEL` |
| 異常と容量警告 | `ARMS_DISCORD_WARNING_CHANNEL` |
| 試験 | `ARMS_DISCORD_TEST_CHANNEL` |
| 資格情報ファイル | `ARMS_DISCORD_BOT_TOKEN_PATH`、`ARMS_DISCORD_API_SECRET_PATH` |

新作・日報・警告は通常操作のIDに集約できます。試験時は通常操作と試験に同じ専用チャンネルを指定し、`ARMS_DISCORD_TEST_ONLY=1` と `ARMS_DISCORD_ALLOW_TEST=1` を指定します。これによりGatewayからの試験通知と診断用データは試験チャンネルだけに送ります。

## 承認後に起動する隔離環境

- Composeは専用プロジェクト名（例 `arms-discord-preflight`）と空の専用ボリュームを使います。試験DBを架空データで初期化し、本番DBのコピーや運用監視ファイルをDiscord付き環境に接続しません。今回の移行リハーサル用DBも別に保管します。
- UIを起動する場合は本番と異なるループバックポート（例 `ARMS_UI_PORT=18212`）を選びます。録画基盤の接続先は同プロジェクト内のGET専用のEPG・Mirakurunスタブに絞ります。動作の前提として `ARMS_ADMIN_ALLOW_BOOKING=0`、`ARMS_ENABLE_AUTO=0`、予約停止マーカーを確認します。
- 上記の接続と設定を隔離したうえで `docker compose -p arms-discord-preflight -f compose.manage.yaml -f compose.manage.discord.yaml --profile discord up -d` を実行します。模擬状態と架空データで、通知のテストだけは定期日報を有効にせず `/test daily:true` で確認できます。

## 実機試験と合格条件

| 試験 | 合格条件 |
|---|---|
| 新作と方針ボタン | 架空の新作を1件通知。全選択肢の挙動、Web反映、古いボタンと二重操作の拒否を確認。「あとで」は確認一覧に残る。 |
| /today・/season・/schedule | 今日の結果、今期の対象・除外・未回答・外部のみ、今後の予定を架空データと照合。ページ送り後も順序を維持。 |
| /status・/storage・/queue | 自動録画、監視、NAS空き、変換待ちを確認。容量の注意・警告・危険を模擬値で各1回。 |
| /new・/favorite・/help・/pause・/resume | 確認待ちとお気に入りを表示。一時停止の確認画面と、管理者停止・Auto無効時の再開拒否を確認。 |
| 障害・復旧 | 模擬NFS障害、ワーカー停止、監視期限切れを順次注入。正常への復帰時に1件通知。待機中は正常。 |
| 日報と宛先 | /test daily:true で架空の日報を試験先に1回。定期設定はオフ。構成を分けた際は通知の種別と宛先を照合。 |
| 権限外 | 別チャンネル、別ユーザー、DMから操作できない。 |
| 再起動・障害回復 | Botを再起動し設定・送信済み識別子を保持。試験用Botのネットワークだけを一時遮断し、未送信の再試行、応答が不明な通知の履歴照合、二重配信なしを確認。 |
| 外部監視 | 隔離エンジンとBotの両方を停止した場合も、外側の試験プローブに障害と復旧が出る。QNAPの模擬入力は別経路で読み取れる。 |

本番NAS、録画サービス、試験の終了タイマーは操作対象外です。試験ログには時刻、イベントの種類、模擬障害、判定だけを残します。本番のBot起動、実配信、定期日報は個別の承認後に行います。
