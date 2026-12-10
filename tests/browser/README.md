# 作品画面のブラウザー回帰試験

架空データを使い、PC、iPhone相当のWebKit、Android相当のChromiumで確認します。録画処理と外部連携を起動しません。

1. ARMsの開発環境で、作業ディレクトリから `python tests/browser/fixture.py` を実行します。
2. Node.jsのPlaywrightパッケージと Chromium・WebKit を用意します。
3. 別の端末で `ARMS_BROWSER_SCREENSHOTS=/tmp node tests/browser/browser.cjs` を実行します。
4. `PLAYWRIGHT_MODULE` で別途用意したPlaywrightモジュールを指定できます。

保存失敗はブラウザー側で1回だけ再現します。認証とCSRFを通過する保存、一括選択、別名検索、絞り込み、ページ送り、失敗からの再試行、スクロール維持を確認します。
