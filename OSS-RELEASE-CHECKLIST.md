# OSS公開チェックリスト

## 公開候補

- [x] ARMsの製品名、ロゴ、faviconとPNGアイコン、READMEバナーを追加
- [x] Dry Run・読み取り専用UI・任意のQNAP連携、旧ARMからのデータ移行、架空デモを検証
- [x] 日英READMEとリリースノートでAlpha、ベストエフォート、実装済み機能、ロードマップを明示
- [x] MITを採用し、本文とパッケージのライセンス情報を照合
- [x] 公開ファイルとGit履歴を再検査し、authorとcommitterの公開用メール表記を確認
- [x] GitHub ActionsとDependabotのバージョン更新設定を準備
- [x] 日本および主要候補地域の名称・商標調査を記録

[リリースノート](RELEASE-NOTES.md) · [検証結果](RELEASE-VALIDATION.md) · [セキュリティ監査](SECURITY-AUDIT.md) · [ライセンス監査](LICENSE-AUDIT.md) · [名称監査](NAMING-AUDIT.md)

## 公開前に確定

- [ ] 未確認の商標記録と同名の登録を踏まえ、名称の使用方針を確定
- [ ] 著作権者表記と、旧ARM由来の実装・素材を含むMIT公開権限を確認
- [ ] GitHubの所有者を確定し、公開用アカウントで認証して、Public作成・push・Releaseの最終承認を取得

## 承認後のGitHub公開

- [ ] `arms-anime` をPublicで作成し、監査済みの `main` をpush
- [ ] 同じコミットのGitHub Actions結果が成功であることを確認
- [ ] Secret scanning、Dependabot alertsとsecurity updatesを有効化し、Dependabot設定を確認。非公開の脆弱性報告を有効化
- [ ] 説明とTopicsを設定。説明案は「ARMs — Anime Recording & Media System for EPGStation and Mirakurun」。Topics案は `anime`、`epgstation`、`mirakurun`、`dvr`、`self-hosted`、`docker`、`python`
- [ ] 検証済みコミットに `v0.2.2-alpha` タグを作成し、[リリースノート](RELEASE-NOTES.md)でGitHub Pre-releaseとして公開
- [ ] ログアウト相当のアクセスでPublicのリポジトリとPre-releaseを確認し、URLとCI・セキュリティ設定の結果を報告

[GitHubのセキュリティ設定](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/enabling-features-for-your-repository/managing-security-and-analysis-settings-for-your-repository) · [Dependabotのバージョン更新](https://docs.github.com/en/code-security/how-tos/secure-your-supply-chain/secure-your-dependencies/configure-version-updates)
