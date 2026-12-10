![ARMs — Anime Recording & Media System](branding/banner.svg)

[English](README.en.md) · [ブランド仕様](BRAND.md) · [公開チェックリスト](OSS-RELEASE-CHECKLIST.md)

**好きなアニメが、気づけば揃っている。**

**v0.2.3 の管理機能は、別の検証環境から試せます。** まずは架空データのデモやDry Runでお試しください。

## ARMsについて

ARMs（アームズ）は、アニメの録り逃しや重複録画を減らしたいという思いから生まれた個人開発のプロジェクトです。

自分が欲しい機能を、自分のペースで開発しています。同じような録画環境を利用している方のお役に立てれば嬉しいです！

バグ報告、機能提案、Pull Requestも歓迎します。

Anime Recording & Media Systemは、EPGStationとMirakurunを使うセルフホスト型のアニメ録画管理ツールです。番組表を録画履歴と照合し、未収録話、代替放送枠、重複の判定根拠を表示します。

## 実装済み

- EPG取得、エピソード照合、チャンネルごとの受信・契約情報、重複とチューナー競合の判定
- しょぼいカレンダーによる補助照合と、API障害時のEPG単独判定
- 読み取り専用の録画ダッシュボードと、管理者認証付きの5画面。ライト・ダーク表示に対応。
- Dry Run、明示承認した放送枠を対象とするTrial、録画結果の観測。予約書き込みはEPGStation 2.10.0に限定し、標準ComposeはDry Run、Auto無効で起動します。
- 任意のNFSストレージ読み取りと、互換QNAPキューの状態参照

## デモ

```sh
docker build -t arms:0.3.2 .
docker run --rm -p 127.0.0.1:8212:8080 arms:0.3.2 demo --host 0.0.0.0
```

[http://127.0.0.1:8212](http://127.0.0.1:8212) を開きます。デモは架空データだけを一時DBに保存し、外部サービスに接続しません。

![架空データを使ったARMsのデスクトップ画面](branding/demo-light.png)

[スマートフォン・ダーク表示](branding/demo-dark.png)

## 接続して導入する

```sh
cp .env.example .env
# .env の ARMS_EPG_URL と ARMS_MIRAKURUN_URL を設定
docker compose up --build -d
docker compose logs scanner
docker compose exec scanner arms report
```

接続先にはコンテナから到達できるAPIのベースURLを設定します。別のComposeプロジェクトのサービス名を使う場合は、スキャナーとUIを対象の共有ネットワークに参加させてください。Dockerから到達できるホスト公開APIには `host.docker.internal` も使用できます。UIは上記のループバックURLで開きます。同期が完了するとスキャナーがSQLiteの複製をアトミックに公開し、UIが読み取り専用で参照します。録画履歴を表示するため、信頼できる端末で利用してください。

| 設定 | 用途 |
| --- | --- |
| `ARMS_EPG_URL`, `ARMS_MIRAKURUN_URL` | APIのベースURL |
| `ARMS_SCAN_INTERVAL` | 同期間隔。既定900秒、最小60秒 |
| `ARMS_CALENDAR_ENABLED` | `0` でしょぼいカレンダーを無効化 |
| `ARMS_UI_PORT` | ローカルUIのポート。既定8212 |
| `ARMS_DATA` | CLIのデータディレクトリ。ホストでの既定は `data` |
| `ARMS_STATION_IDS` | 局名照合を補うJSON辞書。EPGStationチャンネルID → しょぼいカレンダーChID |
| `ARMS_RECORDING_ROOT` | EPGStationの保存先名。CLIの既定は `recorded` |

ストレージ連携には、実際のNFSマウントを `ARMS_STORAGE_PATH`、エクスポート名を `ARMS_NAS_EXPORT` に設定し、`docker compose -f compose.yaml -f compose.storage.yaml up --build -d` を実行します。容量下限は `ARMS_MIN_FREE_GIB` で調整できます。互換QNAPキューは `ARMS_QNAP_ENABLED=1` で参照します。変換を利用する際は `ARMS_ENCODE_PROFILE` にEPGStation側の定義名を設定します。元TSは保持します。

## 旧ARMから移行する

Linuxで `python3 -m venv .venv && .venv/bin/pip install .` を実行します。PyPIの別製品 `arms` とCLI名が同じため、専用の仮想環境を使用してください。旧ARMの **SQLiteバックアップ** を用意し、別のデータディレクトリへ取り込みます。

```sh
export ARMS_DATA="$PWD/data"
.venv/bin/arms migrate-legacy /path/to/arm-backup.sqlite
.venv/bin/arms report
```

履歴、チャンネル設定、予約台帳を保持します。旧Trialの承認は解除し、予約停止マーカーを作ります。既存のコピー先への上書きは拒否します。ローカルの接続設定は旧 `ARM_…` に対応する `ARMS_…` へ移してください。CLIは旧変数も認識し、新変数を優先します。旧環境のエンコード名と局ID補助辞書を引き継ぐ場合は明示的に設定します。

Composeへの移行では、初回起動前に `docker compose build scanner` を実行し、コンテナの実行ユーザーが読めるバックアップを用意します。

```sh
docker compose run --rm --no-deps \
  -v "$PWD/backups/arm-backup.sqlite:/tmp/legacy.sqlite:ro" \
  scanner migrate-legacy /tmp/legacy.sqlite
```

## Webから録画を管理する

管理画面は管理者認証付きの録画エンジンで利用できます。既定のComposeは引き続き読み取り専用です。管理版を別のプロジェクトとして起動するには、EPGの接続先を設定し、公開しないローカル設定に16文字以上の `ARMS_ADMIN_PASSWORD` を追加します。

```sh
docker compose -f compose.manage.yaml up --build -d
```

[管理画面](http://127.0.0.1:8212/manage)で、放送波・チャンネル、作品・話数の対象設定、識別修正、候補と結果の確認、手動同期を操作できます。エンジンの既定はDry Runです。手動予約は `ARMS_ADMIN_ALLOW_BOOKING=1`、Autoはさらに `ARMS_ENABLE_AUTO=1` をホスト側で設定したときに利用できます。両方の録画エンジンが同時に予約する構成は避けてください。[管理版と移行の手順](MIGRATION.md)

録画結果には収集状態と変換状態を別々に表示します。正常なTSまたは変換済みファイルを確認した話は収録済みとして扱います。変換失敗・取消だけで再録画は発生しません。録画品質に問題がある場合だけ再収集を指定できます。

## 日常の録画管理とDiscord

ホーム・作品・録画・確認・設定から、録画予定のプレビュー、収録状況、作品とシリーズの方針を管理できます。作品で明示的に選んだ方針が優先されます。おまかせはシリーズやジャンル・対象年齢の設定に従います。受信・契約・容量・チューナー・重複排除の条件はすべての候補に適用されます。

Discordは任意です。新作、録画・変換結果、容量、障害・復旧は管理画面で通知種別ごとに設定できます。既定では録画・変換成功の即時通知はオフで、日報を有効にした場合は成功結果を日報に集約します。失敗・容量警告・障害・復旧は状態検知後の次回通知処理で通知します。日報は初期オフで、時刻とタイムゾーンを変更できます。詳細は [Discordの設定と運用](docs/discord.md) を参照してください。旧版DBの更新と差し戻しは [v0.3.0移行ガイド](docs/v0.3.0-migration.md) に記載しています。

## 今後やってみたいこと

未実装の構想です。内容や優先順位は変わることがあります。

- Jellyfin連携
- 作品マスタの総話数管理と外部の作品情報
- ポスター付き作品ライブラリ

[貢献ガイド](CONTRIBUTING.md) · [セキュリティ窓口](SECURITY.md) · [変更履歴](CHANGELOG.md) · [v0.3.0リリースノート案](docs/v0.3.0-release-notes.md) · [初回リリースノート](RELEASE-NOTES.md) · [MITライセンス](LICENSE)

### Autoの予約上限とワーカー監視

管理画面の「設定」で予約対象期間、JST日別の件数・録画時間・推定TS容量、待機と変換の合計件数、NASの最低空き容量を変更できます。初期値は24時間、2件、60分、20 GB、キュー2件、空き500 GBまたは総容量15%の大きい方です。日別の予算はARMsの予約台帳を使い、手動承認とAutoで共有します。日付は録画開始時のJSTです。受付結果が不明な依頼も予算に含まれます。既存予約は自動で取り消しません。

Autoにワーカー監視を渡す場合、`compose.manage.monitor.yaml` を管理用Composeに追加し、`ARMS_WORKER_MONITOR_DIR` を監視結果だけを置くディレクトリに設定します。ディレクトリを読み取り専用でマウントするため、`status.json` のアトミックな更新を取り込めます。コンテナの実行ユーザーに読み取りを許可してください。このディレクトリに認証情報は置きません。監視を用意できない状態では、Autoの新規予約は保留されます。

監視結果の契約は、タイムゾーン付きISO 8601の `checked_at`、`worker`（正常時 `running`）、`nfs`・`vaapi_device`・`ok` の真偽値、`errors` の配列、`queue.pending`・`queue.working` の件数、`free_bytes` です。1分ごとの更新を想定し、3分を超えた結果は使用しません。NASの容量判定はエンジンのNFSマウントで予約の直前にも行います。
