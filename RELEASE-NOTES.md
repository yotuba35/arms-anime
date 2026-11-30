# ARMs v0.2.2-alpha

**Anime Recording & Media System の初回プレリリースです。** 録り逃しと重複録画を減らしたくて、趣味で作り始めました。同じような録画環境をお持ちなら、ぜひ試してみてください。バグ報告、機能提案、Pull Requestも歓迎します。MITライセンスのAlpha版です。

## このバージョンで使える機能

- EPGStation・Mirakurunの番組表と録画履歴の照合、話数の判定、重複候補とチューナー競合の検出
- しょぼいカレンダーとの補助照合。利用できない場合はEPG単独で照合
- ライト・ダークに対応した読み取り専用Web UIと、外部サービスを必要としない架空データデモ
- `arms` CLI、Docker ComposeによるDry Run、旧ARMのSQLiteバックアップからの移行
- 明示承認した放送枠のTrialと録画結果の観測。予約書き込みはEPGStation 2.10.0が対象。標準ComposeはDry Runで起動し、Autoは無効
- 任意のNFSストレージ読み取りと、対応するQNAPワーカーのキュー参照

## 今後やってみたいこと（未実装）

- Jellyfin連携
- 作品マスタと総話数管理
- ポスター付き作品ライブラリ

導入手順はリポジトリのREADMEを参照してください。最初は架空デモまたはDry Runでお試しください。

## English

**This is the first alpha prerelease of Anime Recording & Media System.** I started this hobby project to miss fewer shows and avoid duplicate recordings. If you have a similar setup, give it a try! Bug reports, ideas, and pull requests are welcome. Released under the MIT license.

Available now: EPGStation and Mirakurun integration, optional Syoboi Calendar matching, episode and duplicate checks, a read-only web UI, an offline fictional demo, Docker Compose with Dry Run by default, legacy SQLite import, explicitly approved Trial scheduling on EPGStation 2.10.0, and optional NFS and compatible QNAP queue observation.

Ideas for the future: Jellyfin integration, a series catalog with episode totals, and poster artwork in the library.
