# Button Lease

AIエージェント(Kiro Crew)によるAWSアカウントへの変更操作を、SORACOM LTE-M Buttonで承認する仕組み。

- エージェントは、常に読み取り専用のIAMユーザーで動く。
- 変更が必要なときは、変更しようとしている内容を付けて書き込みロールの貸出を依頼する。承認依頼は、Kiro Crewから管理者のSlack DMに届く。
- 管理者が内容を確認してボタンを**1クリック**すると、書き込みロールが15〜30分だけ貸し出される。
- ボタンを**長押し**すると緊急停止になる。新規の貸出を凍結し、貸出済みの認証情報をすぐに使えなくする。

![アーキテクチャ図](docs/architecture.png)

## ボタンの操作

| 操作 | 動作 |
|---|---|
| 1クリック | 承認待ちの依頼を承認する(依頼から10分以内) |
| 長押し | 緊急停止(貸出の凍結、承認待ちの取消、発行済みセッションの失効) |

## ドキュメント

| ドキュメント | 内容 |
|---|---|
| [docs/implementation-guide.md](docs/implementation-guide.md) | 実装手順書(前提、デプロイ、SORACOM設定、エージェントの切り替え、Kiro Crewのスキル、動作確認、運用、撤去、トラブルシューティング) |
| [docs/design.md](docs/design.md) | 設計書(構成、ボタン、ロール、承認依頼の内容、緊急停止、SORACOM側の構成) |
| `docs/architecture.png` | アーキテクチャ図(白背景)。`architecture_transparent.png` は背景透過版、`architecture.svg` は元データ |
| [CHANGELOG.md](CHANGELOG.md) | 変更履歴 |

## 構成物

| パス | 内容 |
|---|---|
| `template.yaml` | AWS SAM / CloudFormation(DynamoDB、IAMロール、API Gateway、Lambda 5本、エージェント用IAMユーザー) |
| `src/` | Lambdaのコード(`logic.py` が中核、`store.py` がDynamoDBアクセス、`handlers.py` がハンドラ) |
| `client/lease.py` | エージェント用クライアント(依頼、承認待ち、認証情報の取得、`credential_process`) |
| `deploy/deploy.sh` | AWS側のパッケージ作成とデプロイ |
| `soracom/setup_soracom.sh` | SORACOM側の設定(SORACOM CLI。SIMグループ、バイナリパーサー、Funk、認証情報ストア) |
| `admin/lease_admin.sh` | 管理者用(緊急停止の状態確認、手動停止、解除) |
| `kiro-crew/skills/button-lease/SKILL.md` | Kiro Crewのスキルのひな形(エージェントの手順) |
| `docs/build_architecture.py` | アーキテクチャ図の生成スクリプト |
| `tests/` | Lambdaのロジック、テンプレートの整合性、SORACOM設定スクリプトのテスト |

## 必要なもの

- AWSアカウント(IAMロール、Lambda、API Gateway、DynamoDBを作成できる権限)
- SORACOM LTE-M Button for Enterprise / Plus と、SORACOMのアカウント(日本カバレッジ)
- AWS CLI v2、SORACOM CLI、jq、Python 3.9以上
- Kiro Crew(Slack連携を設定済み)

手順は [実装手順書](docs/implementation-guide.md) を参照。

## ローカルテスト

AWSやSORACOMには接続しない。

```
python3 -m unittest discover -s tests -v
bash tests/test_setup_soracom.sh
```

## エージェントの使い方

```
PY=~/.kiro-lease/venv/bin/python               # botocore を入れたvenv(手順書の6-3)
$PY client/lease.py request deploy --reason "stack foo を更新" \
    --change-set-arn <変更セットのARN> --duration 900   # または --changes "..." / --changes-file f
# 応答の notification を、Kiro Crew から管理者のSlack DMへ送る(スキルの手順)
$PY client/lease.py wait <id>             # 人間がボタンを1クリックして承認
$PY client/lease.py fetch <id> deploy     # 認証情報はファイルに保存(画面には出ない)
aws cloudformation deploy ... --profile kiro-lease-deploy
```

依頼には、変更しようとしている内容を必ず付ける。承認依頼には、変更セットの実際の差分(`--change-set-arn`)と、エージェントの申告(`--changes`)が分けて表示される。

範囲を絞る場合は `--policy policy.json`(IAMポリシー形式)を付ける。`iam` ロールも1クリックで承認されるため、IAMを触る依頼では範囲を絞る。

## 注意

- 検証用に作ったもので、本番環境での利用を保証するものではない。利用は自己責任で。
- 承認するのは貸出(ロールの時間限定の利用)で、申告した操作だけに限定はしない。範囲はセッションポリシーで絞る。
- 承認依頼の本文はエージェントを経由して届く。CloudWatch Logsの同じ本文と照合できる。エージェントを経由しない経路が必要なら、SlackのIncoming Webhookを併用する(`NotifyWebhookUrl`)。
- 旧AWSボタン(LTE-M Button powered by AWS)は、Enterprise形式への移行が済んでいないと、Funkへデータが届かない可能性がある。
- 対象はAWS APIの操作だけで、サーバーへのSSHやコンソール操作は対象外。

## ライセンス

MIT License([LICENSE](LICENSE))
