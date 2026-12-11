# OCI A1 Flex 空き監視

`VM.Standard.A1.Flex`（既定 2 OCPU / 12 GB）の空きを、OCI の Compute Capacity
Report API（CreateComputeCapacityReport）で全 Availability Domain 分確認する。

- 容量レポートは「その瞬間」の状態。AVAILABLE でも直後の作成が失敗することがある。
- 通知だけの形では、通知を受けて手で作る間に空きが消えることがある。
  確実に取りたい場合は `--launch` で空いた瞬間に作成する形が向く。
- Always Free の A1 はホームリージョンでのみ無料。監視対象もホームリージョン。

## 使い方

```bash
pip install oci
python3 watch_a1.py --once            # 1回だけ確認（作成しない）
python3 watch_a1.py                   # 既定10分、60秒間隔で確認（作成しない）
python3 watch_a1.py --launch --ssh-public-key-file ~/.ssh/id_ed25519.pub
python3 watch_a1.py --self-test       # SDKなしで判定ロジックだけ確認
```

終了コード: 0=空きあり（--launch時は作成済み/既存あり）、2=認証などの致命的エラー、
3=空きなし。

通知は環境変数 `NOTIFY_WEBHOOK_URL`（Slack/Discord形式のWebhook）に送る。
未設定なら標準出力のJSONログだけ。

## OCI側の準備（未検証。🍣のテナンシではまだ試していない）

1. OCIコンソール > プロファイル > マイ・プロファイル > APIキー > APIキーの追加。
   キー・ペアを生成し、秘密鍵をダウンロード。設定ファイルのプレビューを
   `~/.oci/config` に保存し、秘密鍵のパスを合わせる。
2. 監視専用ユーザーとグループを作り、最小権限のポリシーを付けるのが望ましい。
   例（通知のみ）:
   - `Allow group a1-watchers to read instance-family in tenancy`
   - `Allow group a1-watchers to manage compute-capacity-reports in tenancy`
   - `Allow group a1-watchers to read virtual-network-family in tenancy`
   `--launch` を使う場合は instance-family の manage が追加で必要。
   403 が出たら不足している権限をポリシーで足す。
3. `--launch` ではサブネットとイメージを自動選択する（公開サブネット優先、
   既定OSは Canonical Ubuntu の最新ARMイメージ）。固定したい場合は
   `--subnet-id` / `--image-id` で指定する。サブネットが無い場合は
   `--setup-network` で最小構成の公開VCN（10.0.0.0/16、IGW、リージョナル
   サブネット 10.0.0.0/24）を作成する。既定のセキュリティ・リストは
   SSH（TCP 22）の受信を許可する。

## 自動作成の既定値（🍣が2026-12-12に選択）

- 形: VM.Standard.A1.Flex、2 OCPU / 12 GB（帯域 2 Gbps）
- 名前: a1-flex-2-12（同名が既にあれば作らない）
- OS: Canonical Ubuntu 最新ARMイメージ、公開IPあり、ブートボリューム既定（50 GB）
- Fault Domain は指定しない。全ADを順に確認し、空いたADで作成する
- 作成できたら監視は止まる。GitHub Actions ではワークフロー自体も無効化する
- SSH公開鍵は🍣が手元で生成し、公開鍵だけを渡す。秘密鍵はチャットに送らない

## どこで回すか

- GitHub Actions: 非公開リポジトリを作り、`watch_a1.py` を置いて
  `github-actions-watch.yml` を `.github/workflows/` に置く。
  Settings > Secrets and variables > Actions で、Secrets に `OCI_CONFIG`
  （config全文）と `OCI_PRIVATE_KEY`（秘密鍵）を入れ、Variables に
  `OCI_SSH_PUBLIC_KEY`（SSH公開鍵）を入れる。10分ごとに起動し、約8分間
  チェックする。作成に成功したらワークフローは自動で無効化される。
  スケジュール実行はリポジトリが60日間無活動だと止まる点だけ注意。
- OCI の AMDマイクロ（VM.Standard.E2.1.Micro）: 空きがあれば先に1台作り、
  その中で監視を回す形。インスタンス・プリンシパル認証を使えば
  APIキーを置かずに済む。設定は少し増える。
- 自宅PC / 既存サーバー: cron で `watch_a1.py` を回す。
- Muse の定期チェック: OCI の認証は署名方式のため、Muse の標準の
  安全な接続（APIキー/OAuth）ではそのまま扱えない。Muse側で回す場合は
  コンソール経由の確認になるため、間隔と確実さで上記2案に劣る。
