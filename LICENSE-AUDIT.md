# ライセンス監査

初回調査 2026-11-28。公開前の表記確認 2026-12-01。公開候補ソース、同梱データ・素材、標準コンテナで解決したPythonパッケージを確認した。

| 対象 | 結果 |
| --- | --- |
| ARMsのソースとブランド素材 | 旧ARMから引き継いだ実装と追加分を対象に、[MIT](LICENSE)を採用し、パッケージのライセンス情報も一致させた。現行の著作権行は `Copyright (c) 2026 ARMs contributors`。Gitの表示名は権利帰属の根拠にならないため、この表記の採用と旧実装・素材を含むMIT公開権限は、権利を確認できる公開責任者の承認待ち。 |
| 架空デモ・スクリーンショット | ソースから生成した架空番組と新規ブランド素材を使用。UIはシステムフォントを利用し、フォントファイルを収録しない。 |
| EPGStation / Mirakurun | MIT / Apache-2.0。接続するサービスとして扱い、ソースや配布物を同梱しない。 |
| しょぼいカレンダー | APIで取得したデータはローカルキャッシュに限定。公開候補にAPI応答やデータベースを収録しない。公開仕様の1リクエスト/秒の制限に対し、1.2秒以上の間隔を使用する。 |
| FFmpeg / ffprobe | オプションのmediaステージとテストステージでDebianパッケージをローカル導入。標準イメージから除外。mediaイメージを配布する際は、使用するビルドの条件、通知、対応ソースの要件を確認する。 |

標準イメージのインストール済みメタデータとライセンスファイルを確認した。

| ライセンス | Pythonパッケージ |
| --- | --- |
| MIT | FastAPI、AnyIO、h11、Pydantic、pydantic-core、annotated-doc、annotated-types、typing-inspection、pip |
| BSD-3-Clause | Uvicorn、HTTPX、httpcore、Starlette、Click、idna |
| Apache-2.0 | opentelemetry-api |
| PSF系 | defusedxml（旧メタデータと同梱LICENSE）、typing-extensions（PSF-2.0） |
| MPL-2.0 | certifi（証明書バンドルとライセンスを含む） |

テスト専用のpytest、pluggy、iniconfigはMIT、PygmentsはBSD-2-Clause。

Python依存のライセンスファイルはインストール後も保持する。標準イメージに含まれるPython・Debianパッケージの権利は各上流に帰属する。レジストリへイメージを配布する場合は、そのビルドのOS依存を含めた全体のライセンス、通知、ソース提供要件を別途確認する。

- [EPGStationのライセンス情報](https://api.github.com/repos/l3tnun/EPGStation/license) · [Mirakurunのライセンス情報](https://api.github.com/repos/Chinachu/Mirakurun/license)
- [しょぼいカレンダーのAPI制限](https://docs.cal.syoboi.jp/spec/rate_limit/) · [FFmpeg Legal](https://ffmpeg.org/legal.html)
