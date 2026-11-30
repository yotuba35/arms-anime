# Contributing

バグ報告、機能提案、Pull Requestを歓迎します。変更したときは、意図や確認したことを短く添えてもらえると助かります。

Dockerで開発用のイメージを作り、テストを実行できます。

```sh
docker build --target test -t arms-test .
docker run --rm --network none arms-test
```

不具合を報告するときは、バージョンと架空データでの再現手順があると助かります。録画履歴や認証情報の共有は避け、脆弱性の報告には [SECURITY.md](SECURITY.md) を参照してください。
