# CHANGELOG

## 2026-11-30

- 初版。設計書、SAMテンプレート、Lambda、クライアント、テストを作成。
- SORACOM CLIによるSORACOM側設定スクリプト(`soracom/setup_soracom.sh`)とそのスタブテストを追加。
- テンプレートにFunk用IAMロール(`kiro-button-funk-invoke`)と外部IDパラメーターを追加。
- SIMグループ名を `button-lease` に決定。同名グループの再利用、`members` / `add-device` / `remove-device` を追加。SORACOMの日本カバレッジに空のグループ `button-lease` を作成。
- 緊急停止ボタン(長押しで貸出の凍結、承認待ちの取消、発行済みセッションの失効)を追加。失効専用Lambda(`kiro-lease-stop`)、管理Lambda(`kiro-lease-admin`)、`admin/lease_admin.sh`、`setup_soracom.sh` の `--stop-button` を追加。
- 使うボタンを1つに単純化(1クリック=承認、長押し=緊急停止)。複数人の承認(票数)、却下・保留の操作、停止専用ボタンの指定を廃止し、スタックのパラメーターを `ButtonImsi` / `ButtonName` に統一。`setup_soracom.sh` は `--button` を1つだけ受け付け、`add-device` を廃止。
- 実装手順書(`docs/implementation-guide.md`)を追加。READMEは概要と構成物に整理し、手順は手順書へ集約。
- デプロイスクリプト(`deploy/deploy.sh`)とテンプレートの整合性テストを追加。`CodeUri` を `Globals` から各関数へ移した(`aws cloudformation package` が `Globals` の `CodeUri` を処理しないため)。テスト用アカウントでのAWS側の通し確認を実施。
- Funkのグループ設定でステータスコードを省略しない形に変更し、ボタン用Lambdaが `statusCode` 200 を返すようにした(ボタンのLEDが赤になる不具合の修正)。実機のボタンで、1クリックによる承認と貸出を確認。
- 全Lambdaのメモリを512MBに変更(コールドスタート: 1クリック 約6秒→約1.3秒、長押し 約7.5秒→約2.5秒)。長押しでボタンのLEDが赤になった原因は、応答が遅く、ボタンが待ちきれなかったことと推定。
- 実機のボタンで、1クリックによる承認と、長押しによる緊急停止(LEDは緑、貸出の認証情報は失効)を確認。
- API GatewayのLambda呼び出しを `InvokeRole: NONE` に変更(既定では呼び出し元の権限でLambdaを呼ぶため、`kiro-agent` からの依頼が500になっていた)。`kiro-agent` で明示的に拒否するLambdaを、管理・停止・ボタン受信の関数に限定。クライアントの認証情報の解決方法を変更(SDKを使用、専用venv)。`kiro-agent` での貸出の流れを確認。
- 実装報告(`docs/final-report.md`、Word版 `docs/final-report.docx`)を追加。
- 承認依頼(Slack)に、変更しようとしている内容を表示するようにした。依頼に `changes`(エージェントの申告)または `change_set_arn`(CloudFormationの変更セット。依頼受付Lambdaが `DescribeChangeSet` で実際の差分を読む)を必須化。Slackの制御文字を無効化。Webhook URLを `~/.kiro-lease/slack_webhook_url` から読めるようにした。
- 承認依頼の通知先を、Kiro Crewの管理者宛Slack通知に変更。依頼の応答に、サーバーが組み立てた承認依頼の本文(`notification`)を含め、エージェントがそのまま転送する。手順をKiro Crewのスキル `button-lease` に定めた。Incoming Webhookは任意の直接経路として残した。
- アーキテクチャ図を、Kiro Crew経由のSlack DM通知に合わせて更新(承認依頼の本文の返却、Slack DM、CloudWatch Logsでの照合)。
