# 名称・商標の予備調査

調査日 2026-11-28。公開用の表記は ARMs / Anime Recording & Media System / arms-anime を候補として維持する。

| 対象 | 確認結果 |
| --- | --- |
| GitHub | Repository Search APIで `arms-anime in:name` と正式名称の引用符付き検索は各0件。検索可能な公開リポジトリを対象とする。 |
| PyPI | `arms-anime` のJSON APIはHTTP 404。別製品の `arms` は存在し、wheelのエントリーポイントも `arms`。CLIとPythonのモジュール名が競合するため、専用venvかDockerを使用する。 |
| Docker Hub | `library/arms` のAPIはHTTP 404。名前空間付きの同名イメージは複数存在。ローカルのイメージ名は `arms`。将来配布する場合は公開者の名前空間を使用する。 |
| Nintendo ARMS | 大文字・小文字を無視すると同じ名称。ゲームと録画管理は用途が異なるが、ソフトウェアやエンターテインメントの検索で混同される可能性がある。 |
| Arm Limited | 技術・ソフトウェア分野でArm標章を使用。短縮表記やCPUアーキテクチャを想起させる説明での混同に注意する。 |
| Automatic Ripping Machine | 同じメディア管理分野でARMの略称を使用するOSS。製品説明の冒頭では正式名称と `arms-anime` を併記すると識別しやすい。 |
| ARMS 公共安全ソフトウェア | 商用ソフトウェアで同じ綴りを使用。分野は異なるが、短い単独名称には検索上の競合がある。 |

公開前に、対象地域の商標データベースで `ARMs`、`ARM`、`アームズ` と正式名称を照合し、関連商品・役務の有効な登録や審査中の出願を確認する。参照先の特定までが今回の範囲で、地域横断の商標クリアランスは未完了。

- [PyPI上の別製品 arms](https://pypi.org/project/arms/)
- [GitHub Repository Search API](https://docs.github.com/en/rest/search/search#search-repositories)
- [Nintendoの製品ページ](https://www.nintendo.com/store/products/arms-switch/) · [Armの商標ガイドライン](https://www.arm.com/company/policies/trademarks/guidelines-trademarks)
- [Automatic Ripping Machine](https://github.com/automatic-ripping-machine/automatic-ripping-machine) · [ARMS公共安全ソフトウェア](https://arms.com/blog/category/product-updates/arms/)
- [J-PlatPat 商標検索](https://www.j-platpat.inpit.go.jp/t0100) · [WIPO Global Brand Database](https://www.wipo.int/en/web/global-brand-database/index) · [USPTOのクリアランス検索ガイド](https://www.uspto.gov/trademarks/search/comprehensive-clearance-search-similar-trademarks)
