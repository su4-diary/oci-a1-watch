# セットアップ手順（GitHub Actions）

所要時間の目安は15分ほど。秘密鍵はチャットに送らず、GitHub の Secrets に
直接入れる。

## 1. OCI の API キーを作る

サインイン画面で「Cloud Account Name」を聞かれたら、OCI登録時に決めたテナンシ名を入れる。メールアドレスではない。分からない場合は、登録時に Oracle から届いたウェルカムメール（件名に Oracle Cloud を含むメール）を検索すると、アカウント名が書かれている。まだ OCI アカウント自体を作っていない場合は、サインイン画面の「Sign Up」から作成する。その際のホームリージョンは後から変更できず、Always Free はホームリージョンでのみ使えるので、日本のリージョン（Tokyo または Osaka）を選ぶ。

1. OCI コンソールにログインし、右上のプロファイル > マイ・プロファイルを開く。
2. 「APIキー」>「APIキーの追加」>「キー・ペアの生成」を選ぶ。
3. 「秘密鍵のダウンロード」で秘密鍵ファイル（.pem）を保存する。再表示できない。
4. 「追加」を押し、表示される設定ファイルのプレビューをコピーする。
   （user / fingerprint / tenancy / region が入った数行）
5. 任意だが推奨: 監視専用のユーザーとグループを作り、ポリシーで
   instance-family の manage、compute-capacity-reports の manage、
   virtual-network-family の manage をそのグループにだけ許可する。

## 2. SSH 鍵を作る

PC のターミナル（Windows は PowerShell）で実行する。

```
ssh-keygen -t ed25519 -f oci_a1_key
```

`oci_a1_key.pub` の中身（公開鍵）を使う。秘密鍵 `oci_a1_key` は手元に保管し、
誰にも送らない。インスタンス作成後のログインは `ssh -i oci_a1_key ubuntu@<IP>`。

## 3. GitHub リポジトリを作る

- 公開（public）リポジトリを推奨する。非公開は無料枠が月2,000分で、
  10分間隔の監視では数日で尽きる。公開なら標準ランナーは無制限。
  Secrets は公開リポジトリでも他人からは読めない。ログに OCID は出さない
  ようにしてある。
- リポジトリ名の例: `oci-a1-watch`
- このフォルダの中身を置く。ワークフローは `.github/workflows/oci-a1-watch.yml`。

## 4. Secrets と Variables を入れる

リポジトリの Settings > Secrets and variables > Actions で追加する。

Secrets:
- `OCI_CONFIG`: 手順1でコピーした設定プレビュー全文
- `OCI_PRIVATE_KEY`: ダウンロードした秘密鍵ファイルの中身全文
- `NOTIFY_WEBHOOK_URL`（任意）: 作成成功の通知先 Slack/Discord Webhook

Variables:
- `OCI_SSH_PUBLIC_KEY`: `oci_a1_key.pub` の中身

## 5. 動作確認

1. Actions タブ >「OCI A1 capacity watch」>「Run workflow」で手動実行する。
2. ログに `capacity` の行が出て、空きが無ければ緑（成功）で終わる。
   `fatal` で赤くなったら、Secrets の貼り付けミスかポリシー不足を疑う。
3. 以後は10分ごとに自動実行される。空きが出たらその場でインスタンスを作成し、
   ワークフローは自動で無効化される。作成されたら OCI コンソールで
   インスタンス `a1-flex-2-12` の公開 IP を確認する。

## 注意

- GitHub のスケジュール実行は混雑時に遅れたり飛んだりすることがある。
  1回の実行が約8分間チェックし続けるので、多少の遅れは吸収できる。
- 公開リポジトリでは60日間活動が無いとスケジュールが自動で止まる。
  長引いたら Actions タブから有効化し直す。
- 無料枠の guard: 既存の A1 と合わせて 2 OCPU / 12 GB を超える場合は
  作成せずに止まる。
