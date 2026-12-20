# Button Lease 設計書

AWSアカウントに対する変更操作を、SORACOM LTE-M Buttonの押下がある間だけ許可する仕組み。エージェント(Kiro Crew)は常に読み取り専用で、書き込みロールは承認後に時間限定で貸し出される。

## 対象範囲

- 対象: AWS APIによる変更操作(IaC、リソース変更、IAM変更を含む)
- 対象外: サーバーへのSSH/sudo操作、人間のコンソール操作

## 構成

```
kiro-agent(読み取りのみ)
  │ SigV4(IAM認証)
  ▼
API Gateway ─ POST /lease ────────────▶ kiro-lease-request ─┐
            ─ GET  /lease/{id} ───────▶ kiro-lease-request   ├─ DynamoDB (依頼・ロック・凍結フラグ)
            ─ POST /lease/{id}/credentials ▶ kiro-lease-credentials ─ AssumeRole ▶ kiro-lease-*
SORACOM Funk ─▶ kiro-lease-button ──────────────────────────┘
                    └─(長押し)▶ kiro-lease-stop ─ PutRolePolicy ▶ kiro-lease-*
管理者 ─▶ kiro-lease-admin(status / stop / unfreeze)
通知: Slack/Teams Webhook
```

## ボタン

使うボタンは1つ。操作は次の2つだけで、それ以外の操作(ダブルクリック等)は無視する。

| 操作 | 動作 |
|---|---|
| 1クリック | 承認待ちの依頼を承認する |
| 長押し | 緊急停止 |

- ボタンはIMSI(スタックのパラメーター `ButtonImsi`)で指定する。別のデバイスの押下は無視する。`ButtonImsi` が空の間は、どのボタン操作も無視する。
- ボタンの名前(`ButtonName`)は、承認時のSourceIdentityと通知に使う。
- Funkが関数のクライアントコンテキストに渡すIMSIでボタンを識別する。クリック種別は `clickTypeName`(SINGLE / DOUBLE / LONG)で判定する。
- 承認は1クリックで確定する。承認しない依頼は、有効期間(10分)で失効する。

## ロール

| ロール | 付与 | 備考 |
|---|---|---|
| kiro-agent(IAMユーザー) | ReadOnlyAccess、貸出APIのInvoke | AssumeRole等を明示Deny |
| kiro-lease-deploy | PowerUserAccess | 最大30分 |
| kiro-lease-iam | IAMFullAccess | 最大15分 |

貸出用ロールの信頼ポリシーは `CredentialsRole`(認証情報発行Lambda)のみ。Lambdaの実行ロールは機能ごとに分け、AssumeRole権限を持つのは発行Lambdaだけ。`kiro-lease-iam` も1クリックで承認されるため、依頼時にセッションポリシーで範囲を絞る運用とする。

## 貸出の流れ

- 承認待ちは同時に1件だけ(DynamoDBのロック項目で排他)。ボタンの押下がどの依頼に対するものか曖昧にならないようにするため。
- 承認待ちの有効期間は10分。承認後に認証情報を取得できる期間は5分。
- 認証情報は取得の瞬間にAssumeRoleして返し、保管しない。取得は1回限りで、依頼したIAM主体だけが取得できる。

## 発行時の制限

- 有効時間: 900秒から、ロールごとの上限まで
- SourceIdentity: ボタンの名前。以降のCloudTrailの全操作に残る
- セッションタグ: LeaseId(依頼IDの先頭8桁)
- セッションポリシー: 依頼時に指定でき、ロール本来の権限をさらに絞る

## 承認画面の内容

承認依頼の本文は、依頼受付Lambdaが組み立て、依頼の応答(`notification`)として返す。エージェント(Kiro Crew)は、この本文を加工せずに、Kiro Crewの管理者宛Slack通知(`send_message`、`session="slack"`)で送る。手順はKiro Crewのスキル `button-lease` に定める。ロール名、時間、依頼元のIAM ARN、セッションポリシーの要約は、サーバー側で確定した値を表示する。

- 本文はエージェントを経由して届くため、エージェントが書き換える余地は残る。CloudWatch Logs(`/aws/lambda/kiro-lease-request`)に同じ本文が残るので、照合できる。
- `NotifyWebhookUrl` を設定すると、Lambdaが同じ本文をSlackのIncoming Webhookへ直接投稿する(エージェントを経由しない経路。任意)。承認結果と緊急停止の通知は、この経路とログにだけ出る。

依頼には、変更しようとしている内容を必ず付ける。次のどちらか、または両方を指定する。

| 指定 | 表示 | 確からしさ |
|---|---|---|
| `change_set_arn`(CloudFormationの変更セット) | 依頼受付Lambdaが `DescribeChangeSet` で読んだ、実際の差分(リソースごとの Add / Modify / Remove、置換の有無、件数)。削除と置換は強調し、件数を見出しに出す | システムが取得した値 |
| `changes`(文章) | エージェントが書いた変更内容(最大20行、1500文字) | エージェントの申告 |

- 変更セットは、同じアカウントのものだけを受け付ける。読めない場合は依頼を受け付けない。依頼受付Lambdaに付けるのは `cloudformation:DescribeChangeSet` だけで、変更セットの実行権限は持たない。
- 変更セットの差分とエージェントの申告は、見出しを分けて表示する。エージェントが「軽微な変更」と書いても、差分に削除や置換があればそのまま表示される。
- 理由と変更内容は、エージェントの申告であることを明記する。Slackの制御文字(`&`、`<`、`>`)は無効化し、申告にメンションやリンクの表記が含まれても、メンションやリンクにはならない。
- 承認するのは貸出(ロールの時間限定の利用)であり、申告した操作だけに限定はしない。範囲を限定するには、依頼時にセッションポリシーで絞る。

## 緊急停止

ボタンの長押しで、次を順に行う。

1. 貸出の凍結: 凍結フラグを立てる。凍結中は、新規の依頼と認証情報の取得を拒否し(HTTP 423)、承認の操作も無視する。
2. 承認待ちの取消: 承認待ちの依頼があれば `cancelled` にし、ロックを解放する。承認済みで未取得の依頼も、凍結により取得できなくなる。
3. 発行済みセッションの失効: 全貸出ロールに、停止時刻より前に発行されたセッションの全操作を拒否するインラインポリシー(`AWSRevokeOlderSessions`、条件 `aws:TokenIssueTime`)を付ける。停止時点で有効だった認証情報は、すぐに使えなくなる。
4. 結果をSlack/Teamsへ通知する。失効に失敗した場合も凍結と取消は完了させ、失敗を通知する。

- 失効ポリシーは、停止時刻より後に発行されるセッションには効かない。凍結の解除後は、新しい貸出がそのまま使える。
- 失効専用Lambda(`kiro-lease-stop`)だけが、貸出ロールへのインラインポリシー付与権限(`iam:PutRolePolicy`、対象は `kiro-lease-*`)を持つ。ボタン受信Lambdaと管理Lambdaは、この関数を呼ぶだけで、IAMの書き込み権限を持たない。
- 凍結の解除、状態確認、手動停止は管理Lambda(`kiro-lease-admin`)を管理者の認証情報で呼んで行う(`admin/lease_admin.sh`)。エージェント(`kiro-agent`)は、`kiro-lease-*` のLambda呼び出しを明示的に拒否している。
- 停止前に実行済みの処理(作成済みのリソース、作成済みのアクセスキー等)は取り消されない。CloudTrailで `LeaseId` タグまたは `SourceIdentity` を検索して確認する。

## 状態遷移

`pending` → `approved` → `consumed`
`pending` → `expired`(有効期間超過)/ `cancelled`(緊急停止)、`approved` → `expired`(取得期間超過)

## SORACOM側の構成

| 要素 | 設定 |
|---|---|
| SIMグループ | 本機能専用の1グループ(名前 `button-lease`)。このグループに所属するSIMのデバイスだけが本機能を使える |
| バイナリパーサー | 有効、フォーマット `@button`(クリック種別とバッテリー残量をJSON化) |
| SORACOM Funk | 有効、送信先 AWS Lambda(`kiro-lease-button`)、送信データ形式 JSON、ステータスコードを省略しない |
| Harvest Data | 無効 |
| 認証情報ストア | AWS IAMロール認証情報 `kiro-lease-funk-invoke`(ロール `kiro-button-funk-invoke` と外部ID) |

Funkは、Lambdaの戻り値をそのままボタンへ返す。ボタンは応答のステータスコードで成否を判定し、2xxならLEDが緑になる。そのため、`kiro-lease-button` は常に `statusCode` 200 を返し、グループ設定ではステータスコードを省略しない。

バイナリパーサーとFunkの設定はSIMグループ `button-lease` に持たせる。グループに所属しないSIMのボタン操作は、Funkを経由せず `kiro-lease-button` に届かない。所属していても、`ButtonImsi` と一致しないデバイスの押下はLambdaが無視する。`setup_soracom.sh` の `members` で、所属デバイスのうち利用ボタンがどれかを確認でき、`remove-device` で不要なデバイスをグループから外せる。

Funkが呼び出すIAMロール `kiro-button-funk-invoke` は、SORACOM日本カバレッジのAWSアカウントを外部ID付きで信頼し、`kiro-lease-button` への `lambda:InvokeFunction` だけを許可する。設定は `soracom/setup_soracom.sh` が SORACOM CLI で行い、`rollback` でボタンSIMを元のグループへ戻せる。

## 運用

- 緊急用: 人間のMFA付き管理者ロールによる手動作業。使用時は通知を出す運用とする。
- ボタンの交換: 新しいボタンで `setup_soracom.sh apply` を実行し、`ButtonImsi` を更新して再デプロイする。古いボタンは `remove-device` で外す。
- 監査: CloudTrailで`SourceIdentity`または`LeaseId`タグを検索する。
