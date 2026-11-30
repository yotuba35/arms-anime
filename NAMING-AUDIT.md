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

## 初回公開前の再調査

調査日 2026-12-01。日本、米国、カナダ、EU、英国、豪州を主な対象とし、香港の公報も参照した。大文字小文字や全角半角の差、称呼「アームズ」と、ダウンロード可能なソフトウェアを含む第9類を重点とした。正式名称とリポジトリ名は同名製品の確認にも使った。

| 地域 | 確認結果 |
| --- | --- |
| 日本 | 任天堂の出願2017-68103、登録6010011の索引資料で、称呼「アームズ」と第9類のゲーム用プログラムを確認。J-PlatPatの詳細画面は再試行でもメンテナンス表示だったため、指定商品全体と現時点の権利状態は公式記録で未確認。[J-PlatPat](https://www.j-platpat.inpit.go.jp/t0100) · [登録番号の索引](https://ipforce.jp/shohyo/touroku?idSyouHyou=727493) |
| 米国 | 任天堂の `ARMS`、出願87299725、登録5292973をUSPTO公式台帳で確認。コンピューターゲームを対象とする第9類で、有効な登録と表示され、2023-12-31に維持関連の宣誓書受理が記録されている。[USPTO公式台帳](https://tmsearch.uspto.gov/search/search-results/87299725) · [カナダ公報](https://www.ic.gc.ca/opic-cipo/tmj/fra/03Oct2018_en.pdf?edition=10-03&year=2018) |
| カナダ | 任天堂の図形商標 `ARMS`、出願1846190、登録TMA1020115を公式台帳で確認。ゲームを対象とする第9類で、台帳表示は登録済み、期限2034-04-26。[CIPO公式台帳](https://ised-isde.canada.ca/cipo/trademark-search/1846190?lang=eng) |
| EU・英国 | TMviewとEUIPOのeSearch plusを再試行したが、検索結果を取得できなかった。英国の公式検索は本人確認画面までだった。EU・英国での同名・類似商標の登録状況は未確認。任天堂による欧州での製品名の使用を確認した。[EUIPO](https://www.euipo.europa.eu/en/trade-marks/before-applying/availability) · [UK IPO](https://www.gov.uk/search-for-trademark) · [Nintendo UK](https://www.nintendo.com/en-gb/games/oms/ARMS/arms/) |
| 豪州 | 任天堂の図形商標 `ARMS`、登録1844808は公式台帳で登録済み。該当登録はゲーム機や玩具など第28類で、更新期限は2027-05-15。[IP Australia公式台帳](https://search.ipaustralia.gov.au/trademarks/search/view/1844808) |
| 香港 | 任天堂名義の `ARMS` の第9・41類に関する登録受理公報を確認。現時点の登録状態は未確認。[香港知識産権署公報](https://www.ipd.gov.hk/hkipjournal/09022018/0000000811_1_9.pdf) |

GitHubの公開リポジトリ検索では、`arms-anime in:name` と正式名称の引用符付き検索は再調査でも各0件だった。商標検索と登録可否は別であり、ゲーム向けの指定商品と録画管理の用途の違いが混同リスクにどう影響するかは、この調査だけでは確定できない。初回公開前に、未確認の公式記録と第9類・第42類などの類似案件を専門家に確認するか、名称を再検討する判断が残る。


公開名称は **ARMs**、GitHub上の正式名称は **Anime Recording & Media System**、リポジトリは `yotuba35/arms-anime` とする。認証済みアカウントによる同名リポジトリの個別照会はHTTP 404だった。今回の再試行では、既報の同名ゲーム商標に加わる録画管理分野での重大な競合を確認する資料は得られなかった。日本の権利状態、EU・英国の類似案件、法的な混同の判断は引き続き未確認。
