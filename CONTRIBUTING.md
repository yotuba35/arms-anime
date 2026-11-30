# Contributing

サポートと対応はベストエフォートです。

不具合報告ではARMs、EPGStation、Mirakurunのバージョンと架空データでの再現手順を記載してください。録画DB、番組履歴、内部URL、認証情報を添付しないでください。脆弱性の報告は [SECURITY.md](SECURITY.md) を参照してください。

```sh
docker build --target test -t arms-test .
docker run --rm --network none arms-test
```

EPGStationとの通信にはモックを使い、Dry Runから予約を書き込まないことをテストしてください。依存関係と外部素材を追加するときはライセンスと用途を記載してください。
