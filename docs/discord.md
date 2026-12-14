# Discordの設定と運用

Discordは任意です。録画エンジンを1つだけ起動し、Botを独立サービスとして同じ管理用ネットワークに接続します。BotはSQLiteや録画ディレクトリをマウントせず、管理APIから状態を取得します。

1. Discord Developer Portalで専用アプリを作成します。自宅運用用のサーバーにBotとアプリコマンドのスコープで招待します。許可チャンネルで閲覧・送信・履歴参照を与えます。管理者権限と特権Intentsは不要です。
2. Bot Tokenと、十分に長い乱数のAPI用シークレットを別々のファイルへ保存します。どちらもリポジトリ外に置き、コンテナの実行UID（イメージ既定は10001）からのみ読み取れることを確認します。資格情報をシェル引数やログに出力しないでください。
3. ローカル設定で `ARMS_DISCORD_BOT_TOKEN_PATH`、`ARMS_DISCORD_API_SECRET_PATH`、`ARMS_DISCORD_GUILD`、`ARMS_DISCORD_OPERATIONS_CHANNEL`、`ARMS_DISCORD_USERS`（許可ユーザーIDをカンマ区切り）を指定します。リバースプロキシでは `/internal/discord/` を外部経路から拒否してください。
4. Composeの対象プロジェクトを確認し、承認後に `docker compose -f compose.manage.yaml -f compose.manage.discord.yaml --profile discord up -d` を使用します。Botは定義済みのコマンドを許可サーバーだけに登録します。既に独自のストレージ・監視オーバーレイを使う場合は同じ呼び出しに含めます。

宛先は、通常操作（`ARMS_DISCORD_OPERATIONS_CHANNEL`）、新作（`ARMS_DISCORD_PREMIERE_CHANNEL`）、録画・変換結果と日報（`ARMS_DISCORD_REPORT_CHANNEL`）、システム・容量警告（`ARMS_DISCORD_WARNING_CHANNEL`）、試験（`ARMS_DISCORD_TEST_CHANNEL`）を指定できます。新作・結果・警告を空欄にすると通常操作へ集約します。同じIDを明示しても構いません。従来の `ARMS_DISCORD_CHANNEL` は通常操作の既定値として使えます。スラッシュコマンドは通常操作、録画方針ボタンは新作のチャンネルで動作します。

隔離試験の準備と合否判定は [Discord実機試験手順](discord-preflight.md) を参照してください。

新作は放送期と初回の根拠で検知します。放送予定や受信が未確認の外部作品も一覧に表示します。新作の「あとで」は確認一覧に残ります。再通知は設定で無効化できます。日報は初期オフです。有効化を承認した運用でのみ、ホストの `ARMS_DISCORD_ALLOW_DAILY=1` と画面で時刻・タイムゾーンを設定します。

## 本番導入の手順

1. エンジンを移行し、Dry Run、予約停止、単一エンジンで正常なことを確認します。リバースプロキシで `/internal/discord/` を拒否し、エンジンへの接続を管理ネットワークに限定します。
2. 試験用とは分けた専用Botと許可先を用意します。オーバーレイの秘密ファイルとIDを非公開の設定ファイルへ指定します。通常運用は `ARMS_DISCORD_TEST_ONLY=0`、`ARMS_DISCORD_ALLOW_TEST=0`、`ARMS_DISCORD_ALLOW_DAILY=0` から始めます。
3. 外部監視との担当を確定したうえで、`ARMS_DISCORD_EXTERNAL_ALERTS` に既に外部から配信される警報だけを登録します。起動承認後に、既存のComposeプロジェクト名と同じファイル一式へ `compose.manage.discord.yaml` を追加してBotを起動します。別プロジェクトの管理エンジンを追加するとSQLiteや予約の担当が分かれるため、同じ管理エンジンに接続します。
4. 管理画面の「設定 → Discordと容量の通知」で種別と時刻を確認します。日報は任意です。有効化承認後にだけ、ホストの許可と管理画面の有効化を両方設定します。

| 通知 | 初期値とタイミング |
|---|---|
| 新作 | 有効。初回放送前の再通知は個別に変更できます。 |
| 録画・変換成功 | 即時通知は無効。日報を有効化した場合はレポートに集約します。 |
| 録画・変換失敗 | 有効。録画の破損と変換の取消も対象です。 |
| 容量 | 有効。注意・警告・危険の状態変化を通知します。 |
| 録画ストレージ使用率 | 有効。EPGStationの録画先の使用率が警告80%／危険90%以上で通知します。[詳細](phase-k-capacity.md) |
| 障害／復旧 | どちらも有効。それぞれ無効化できます。 |
| 日報 | 無効。初期時刻は20:00、タイムゾーンは `Asia/Tokyo`。前日と当日の日報時刻の間に録画が終了した番組を集計します。 |
| 朝の録画予定 | 無効。初期時刻は07:00。日報と同じホスト許可（`ARMS_DISCORD_ALLOW_DAILY=1`）が必要です。[詳細](discord-phase-c2.md) |
| 録画枠の競合確認 | 無効。自動判定で代替枠に回る・録画できない作品が出たときに、A優先／B優先／両方代替枠での回答を求めます。[詳細](discord-phase-c2.md) |

録画結果はエンジンが同期で観測した後に配信します。Botは通知キューを20秒間隔で確認します。障害や容量の警報は節目の状態変化に通知し、同じ継続障害の再通知には猶予があります。

外部監視は `GET /health/recorder` を確認できます。200は同期が新しい状態、503は未同期・期限超過・読み取り異常、通信失敗は応答不能です。QNAP監視は独立経路を維持します。既存の監視が配信を担当するキーは `ARMS_DISCORD_EXTERNAL_ALERTS`（`epg`、`tuner`、`worker`、`storage`、`reservation` をカンマ区切り）に登録します。同じワーカー異常が予約保留として現れた場合も、元の監視経路で一度通知します。エンジンが停止しても別プロセスから通知でき、ホスト停止も検知するには別ホストから確認します。

SIGTERMでBotを停止すると、進行中の操作と配信確認に最大5秒の完了時間を取り、Gatewayを閉じます。結果が確定しない配信はエンジンの通知台帳に残り、再起動後に配信先の履歴と照合します。通知履歴を含む正本DBは、Bot更新・切り戻しでも保全してください。

APIの認可はBot用秘密と許可されたサーバー、チャンネル、ユーザーを照合します。送信の結果が不明な場合は履歴から配信を突合し、判別できなければ確認待ちにします。権限不足時はBotの許可とシークレットの読取権限を確認します。

- [Discordアプリコマンド](https://docs.discord.com/developers/interactions/application-commands)
- [DiscordのメッセージAPI](https://docs.discord.com/developers/resources/message)

## English

The optional bot connects over the Discord Gateway. It uses the recorder's authenticated internal API and never mounts the database. Create a dedicated Discord app, install it in the intended server, grant channel viewing, sending and message history access, and use a channel and user allowlist. Keep the bot token and internal API secret in separate readable secret files outside the project. The UID in the image is 10001. Configure the five environment settings listed above and add the optional Compose overlay. Block `/internal/discord/` at the external reverse proxy.

Recording and transcoding success notifications are off by default. The optional daily report aggregates completions between consecutive report cutoffs. Its default schedule is 20:00 in Asia/Tokyo and it requires host permission and explicit enablement in Settings. Failure, storage, incident, and recovery alerts can be enabled separately.

When deploying to an existing managed stack, reuse its Compose project and engine. Start with bookings stopped, daily reporting disabled, and the test switches off. Keep the bot and the engine on an internal management network and block external access to the internal API. On SIGTERM the bot drains active work and closes the Gateway. The engine reconciles ambiguous deliveries from its durable outbox after restart. Keep the independent health checks for the engine and QNAP. Declare alerts already delivered by external monitoring in `ARMS_DISCORD_EXTERNAL_ALERTS` to prevent duplicate notices.
