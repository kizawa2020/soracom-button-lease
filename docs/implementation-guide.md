# Button Lease 実装手順書

AWSアカウントへの変更操作を、SORACOM LTE-M Buttonの1クリックで承認し、長押しで緊急停止する仕組み(Button Lease)の構築手順をまとめる。仕組みの設計は `design.md` を参照する。

作業は次の順に行う。各手順の担当は、AWSやSORACOMの認証情報を持つ人間である。エージェント(Kiro Crew)は、手順6以降の利用だけを行う。

| 手順 | 内容 | 担当 |
|---|---|---|
| 0 | 前提の確認 | 人間 |
| 1 | ローカルテスト | 人間 |
| 2 | 外部IDの生成 | 人間 |
| 3 | AWSへのデプロイ | 人間 |
| 4 | SORACOM側の設定 | 人間 |
| 5 | ボタンの有効化(スタックの更新) | 人間 |
| 6 | エージェントの認証情報の切り替え | 人間 |
| 7 | 動作確認 | 人間 |
| 8 | 運用への移行 | 人間 |

以降のコマンドは、次の変数を設定した状態で実行する。

```
BL=<このリポジトリの絶対パス>
export AWS_REGION=ap-northeast-1
```

## 0. 前提の確認

| 項目 | 内容 |
|---|---|
| AWS CLI | v2 |
| botocore | エージェント用クライアントが使う(手順6-3で専用のvenvに入れる) |
| SORACOM CLI | `soracom configure` で認証済みのプロファイル(日本カバレッジのAPIキー) |
| jq / python3 | どちらも導入済みであること(python3 は 3.9 以上) |
| AWSの権限 | IAMロール・IAMユーザー・Lambda・API Gateway・DynamoDBを作成できる管理者の認証情報 |
| S3バケット | CloudFormationのパッケージ置き場(同じリージョン) |
| 通知先 | Kiro CrewのSlack連携(管理者宛DM)。承認依頼は、エージェントがKiro Crewのスキル `button-lease` の手順で送る。SlackのIncoming Webhookは任意(設定すると、Lambdaが直接も投稿する) |
| ボタン | LTE-M Button for Enterprise / Plus を1台。IMSIは手順4で確認する |

確認コマンド:

```
aws --version
soracom --version
jq --version
python3 --version
aws sts get-caller-identity --profile <管理者プロファイル>
```

旧AWSボタン(LTE-M Button powered by AWS)は、Enterprise形式への移行が済んでいないとFunkにデータが届かない可能性がある。使うボタンは、Enterprise / Plusを推奨する。

## 1. ローカルテスト

AWSやSORACOMには接続しない。

```
cd $BL
python3 -m unittest discover -s tests -v
bash tests/test_setup_soracom.sh
```

期待結果: Pythonのテストが `OK`、SORACOMスクリプトのテストが `ALL PASSED`。

## 2. 外部IDの生成

SORACOM FunkがIAMロールを引き受ける時の外部ID(ロールの信頼条件)を作る。値は画面に表示されない。

```
$BL/soracom/setup_soracom.sh external-id
```

保存先は `~/.kiro-lease/funk_external_id`(権限 600)。同じコマンドを再実行しても、作成済みの値は変わらない。

## 3. AWSへのデプロイ

### 3-0. スクリプトで行う(推奨)

`deploy/deploy.sh` が、S3バケットの作成(無ければ。公開ブロックつき)、パッケージ作成、デプロイ、出力値の表示までを行う。パラメーターは毎回すべて指定する。

```
LEASE_AWS_PROFILE=<管理者プロファイル> $BL/deploy/deploy.sh
```

承認依頼は、Kiro Crewの管理者宛Slack通知で届く(手順6-4)。Lambdaから直接Slackにも投稿したい場合だけ、Incoming Webhookを設定する。SlackのIncoming Webhook URLは、`~/.kiro-lease/slack_webhook_url` に1行で保存しておくと、スクリプトが読んで渡す(値は表示しない)。URLは秘密情報として扱い、チャットやリポジトリに貼らない。

```
(umask 077; printf '%s\n' '<Webhook URL>' > ~/.kiro-lease/slack_webhook_url)
```

環境変数で、`AWS_REGION`(既定 `ap-northeast-1`)、`STACK_NAME`(既定 `button-lease`)、`ARTIFACT_BUCKET`(既定 `button-lease-artifacts-<アカウントID>-<リージョン>`)、`NOTIFY_WEBHOOK_URL`(指定するとファイルより優先)、`NOTIFY_WEBHOOK_FILE`、`BUTTON_IMSI`、`BUTTON_NAME`、`DEBUG_EVENT`(既定 `1`)を指定できる。手順5のスタック更新も、`BUTTON_IMSI=<IMSI>` を付けて同じスクリプトを再実行する。

以降の3-1、3-2は、スクリプトを使わずに手で行う場合の手順である。

### 3-1. パッケージ作成

```
cd $BL
aws cloudformation package --template-file template.yaml \
  --s3-bucket <成果物用バケット> --output-template-file packaged.yaml \
  --profile <管理者プロファイル>
```

### 3-2. デプロイ

この時点では `ButtonImsi` を空にする(空の間は、どのボタン操作も無視される)。動作確認のため `DebugEvent=1` にする。

```
aws cloudformation deploy --template-file packaged.yaml --stack-name button-lease \
  --capabilities CAPABILITY_NAMED_IAM CAPABILITY_AUTO_EXPAND \
  --parameter-overrides \
      NotifyWebhookUrl=<Webhook URL> \
      FunkExternalId=$(cat ~/.kiro-lease/funk_external_id) \
      ButtonImsi= ButtonName=button-lease DebugEvent=1 \
  --profile <管理者プロファイル>
```

パラメーターは、再デプロイのたびにすべて指定する(指定しないパラメーターは、テンプレートの既定値に戻る)。

| パラメーター | 内容 | 既定 |
|---|---|---|
| `NotifyWebhookUrl` | Slack形式の受信Webhook URL | 空 |
| `FunkExternalId` | 手順2の外部ID(16文字以上、必須) | なし |
| `ButtonImsi` | 使うボタンのIMSI(15桁)。空なら全操作を無視 | 空 |
| `ButtonName` | ボタンの名前。承認時のSourceIdentityと通知に使う | `button-lease` |
| `DebugEvent` | `1` でボタンのイベントをログに出す | `0` |
| `AgentReadPolicyArn` | エージェントの常用権限 | `ReadOnlyAccess` |

### 3-3. 出力値の取得

```
aws cloudformation describe-stacks --stack-name button-lease \
  --query 'Stacks[0].Outputs' --profile <管理者プロファイル>
```

| 出力 | 使い道 |
|---|---|
| `ApiUrl` | 手順6のクライアント設定 |
| `ButtonFunctionArn` | 手順4の `--lambda-arn` |
| `FunkRoleArn` | 手順4の `--role-arn` |
| `AdminFunctionName` | 管理者用スクリプトが呼ぶ関数(`kiro-lease-admin`) |

### 3-4. 作成されるもの

| 種別 | 名前 |
|---|---|
| DynamoDB | 依頼・ロック・凍結フラグのテーブル(TTL付き) |
| Lambda | `kiro-lease-request` / `kiro-lease-credentials` / `kiro-lease-button` / `kiro-lease-stop` / `kiro-lease-admin` |
| API Gateway | IAM認証のREST API(ステージ `v1`、スロットリング付き) |
| IAMロール(貸出用) | `kiro-lease-deploy`(PowerUserAccess、最大30分)、`kiro-lease-iam`(IAMFullAccess、最大15分) |
| IAMロール(SORACOM Funk用) | `kiro-button-funk-invoke` |
| IAMユーザー | `kiro-agent`(読み取り専用。アクセスキーは未作成) |

固定名のロール・関数を使うため、同じ名前のリソースが既にあるとデプロイに失敗する。

## 4. SORACOM側の設定

`soracom/setup_soracom.sh` を使う。ボタンは日本カバレッジのため、既定で `--coverage-type jp` を付けて実行する。別のプロファイルを使うときは `SORACOM_PROFILE=<名前>` を付ける。

### 4-1. ボタンの確認

```
$BL/soracom/setup_soracom.sh discover
```

プランが `plan-KM1`(LTE-M)のSIMが、ボタン候補として一覧される(IMSI、名前、プラン、状態、現在のグループ)。使うボタンを1つ選び、IMSIを控える。

### 4-2. 実行内容の確認(変更なし)

```
$BL/soracom/setup_soracom.sh plan \
  --lambda-arn <ButtonFunctionArn> --role-arn <FunkRoleArn> \
  --button <IMSI>=button-lease
```

`--button` は1つだけ指定できる。形式は `IMSI(15桁)=名前(英数字と-_)`。外部IDは伏せ字で表示される。

### 4-3. 適用

```
$BL/soracom/setup_soracom.sh apply \
  --lambda-arn <ButtonFunctionArn> --role-arn <FunkRoleArn> \
  --button <IMSI>=button-lease
```

行われる内容:

| 内容 | 詳細 |
|---|---|
| 認証情報ストア | AWS IAMロール認証情報 `kiro-lease-funk-invoke` を作成(ロール `kiro-button-funk-invoke` と外部ID)。既にあれば更新 |
| SIMグループ | `button-lease` を作成。同名のグループがあれば再利用 |
| バイナリパーサー | 有効、フォーマット `@button` |
| SORACOM Funk | 有効、送信先 AWS Lambda(`ButtonFunctionArn`)、送信データ形式 JSON、ステータスコードを省略しない、認証情報 `kiro-lease-funk-invoke` |
| Harvest Data | 無効 |
| ボタンSIM | グループ `button-lease` に所属。元のグループを `~/.kiro-lease/soracom_state.json` に記録 |

末尾に、スタックへ設定する値(`ButtonImsi`、`ButtonName`)が出力される。

### 4-4. 確認

```
$BL/soracom/setup_soracom.sh verify
$BL/soracom/setup_soracom.sh members
```

`verify` は、グループ設定、認証情報、ボタンSIMの所属をすべて確認し、不一致があれば異常終了する。`members` は、グループの所属デバイスのうち、利用ボタンがどれかを表示する。

## 5. ボタンの有効化(スタックの更新)

手順4の出力値で、スタックを更新する。

```
aws cloudformation deploy --template-file $BL/packaged.yaml --stack-name button-lease \
  --capabilities CAPABILITY_NAMED_IAM CAPABILITY_AUTO_EXPAND \
  --parameter-overrides \
      NotifyWebhookUrl=<Webhook URL> \
      FunkExternalId=$(cat ~/.kiro-lease/funk_external_id) \
      ButtonImsi=<IMSI> ButtonName=button-lease DebugEvent=1 \
  --profile <管理者プロファイル>
```

## 6. エージェントの認証情報の切り替え

この手順を行うまで、承認は強制されない。エージェントが使えるAWSプロファイルに書き込み権限が残っていると、貸出を経由せずに操作できてしまう。

### 6-1. kiro-agent のアクセスキーを作成する

IAMユーザー `kiro-agent`(読み取り専用)は、手順3のデプロイで作成済みである。ここで作るのはアクセスキーだけで、人間が手で作る。キーをテンプレートに含めると、シークレットがスタックやSecrets Managerに残り、管理者権限を持つ側から読めてしまう。手動なら、シークレットは作成時に一度だけ表示され、AWS上に残らない。

```
aws iam create-access-key --user-name kiro-agent --profile <管理者プロファイル>
```

出力されたキーは、チャットやログに貼らない。エージェントの実行環境に、任意の名前のプロファイルとして設定する(例: `aws configure --profile test01-ro`)。以降、このプロファイル名を `<エージェント用プロファイル>` と書く。

設定後、身元を確認する。`Arn` が `user/kiro-agent` であればよい。

```
aws sts get-caller-identity --profile <エージェント用プロファイル>
```

### 6-2. 書き込み権限のあるキーを外す

エージェントの実行環境から、書き込み権限を持つキーとプロファイルを取り除く。`aws configure list-profiles` で、エージェントから見えるプロファイルを確認する。

### 6-3. クライアントを設定する

クライアントは、プロファイルの認証情報の解決をAWS SDK(botocore)に任せる。専用のvenvを作る。

```
python3 -m venv ~/.kiro-lease/venv
~/.kiro-lease/venv/bin/pip install botocore
```

`~/.kiro-lease/config.json` を作る(`<ApiUrl>` は手順3の出力)。

```
{"api_url": "<ApiUrl>", "agent_profile": "<エージェント用プロファイル>", "region": "ap-northeast-1"}
```

`~/.aws/config` に、貸出プロファイルを追加する。

```
[profile kiro-lease-deploy]
credential_process = <ホームディレクトリ>/.kiro-lease/venv/bin/python <このリポジトリの絶対パス>/client/lease.py cached deploy
region = ap-northeast-1

[profile kiro-lease-iam]
credential_process = <ホームディレクトリ>/.kiro-lease/venv/bin/python <このリポジトリの絶対パス>/client/lease.py cached iam
region = ap-northeast-1
```

`cached` は、保存済みの認証情報を返す。期限が切れていると失敗する(自動では再申請しない)。

### 6-4. Kiro Crew のスキルを確認する

エージェントの手順は、Kiro Crewのスキル `button-lease` に定めてある。ひな形はこのリポジトリの `kiro-crew/skills/button-lease/SKILL.md` にある。`<リポジトリ>` を実際のパスに置き換えて、`~/.kiro/crew/skills/button-lease/SKILL.md` に置く。

AWSを変更する作業では、エージェントがこのスキルに沿って、次のように動く。

1. `lease.py request` で依頼する(`--changes` か `--change-set-arn` が必須)。
2. 応答の `notification`(承認依頼の本文。サーバーが組み立てたもの)を、加工せずに、Kiro Crewの管理者宛Slack通知(`send_message`、`session="slack"`)で送る。
3. 承認を待ち、認証情報を受け取り、借りたプロファイルで作業する。
4. 結果をSlackで報告する。

Kiro CrewのSlack連携が設定済みであることが前提。届いた承認依頼は、CloudWatch Logs(`/aws/lambda/kiro-lease-request`)の同じ本文と照合できる。

## 7. 動作確認

ボタンを押す前に、`DebugEvent=1` であることを確認する。ログは CloudWatch Logs の `/aws/lambda/kiro-lease-button` で見る。

### 7-1. ボタンとSORACOMの経路

1. ボタンを1クリックする。LEDが緑に点灯する。赤の場合は「トラブルシューティング」を参照する。
2. `/aws/lambda/kiro-lease-button` に、`button device=<IMSI> click=SINGLE result=ignored: nothing pending` が出る(承認待ちが無いため無視されるのは正常)。
3. `device=` が `<IMSI>` と一致していることを確認する。

### 7-2. 貸出の流れ

エージェントの手順は、次のとおり。

```
cd $BL
PY=~/.kiro-lease/venv/bin/python
$PY client/lease.py request deploy --reason "動作確認" --changes "SSMパラメーターを1つ作成" --duration 900
$PY client/lease.py wait <id>           # 通知が届いたら、ボタンを1クリック
$PY client/lease.py fetch <id> deploy   # 認証情報はファイルに保存される(画面には出ない)
aws s3 ls --profile kiro-lease-deploy
```

`request` には、変更しようとしている内容を必ず付ける。Slackの承認依頼に表示される。

| オプション | 内容 |
|---|---|
| `--changes "..."` / `--changes-file <ファイル>` | 変更内容の文章(最大20行、1500文字)。「エージェントの申告」として表示される |
| `--change-set-arn <ARN>` | CloudFormationの変更セット。依頼受付Lambdaが実際の差分を読み、「CloudFormationから取得」として表示する。削除と置換は強調される |

CloudFormationの変更では、変更セットを作ってから `--change-set-arn` を付けて依頼する。変更セットの作成には書き込み権限が要るため、作成と実行の両方を、貸出を受けてから行う運用でもよい(その場合は `--changes` で内容を申告する)。

範囲を絞る場合は、`request` に `--policy policy.json`(IAMポリシー形式)を付ける。

### 7-3. 確認項目

| # | 操作 | 期待結果 |
|---|---|---|
| 1 | 貸出なしで、`<エージェント用プロファイル>` で書き込み操作(例: `aws s3 mb s3://<任意>`)をする | AccessDenied |
| 2 | 依頼し、ボタンを1クリックし、取得後に `kiro-lease-deploy` で同じ操作をする | 成功 |
| 3 | 貸出の期限後に同じ操作をする | 失敗 |
| 4 | 依頼が無い状態でボタンを1クリックする | 何も起きない |
| 5 | ダブルクリックする | 何も起きない |
| 6 | `button-lease` グループ内の別のSIMで操作する | 無視される |
| 7 | CloudTrailで操作を検索する | `SourceIdentity` にボタンの名前が出る |
| 8 | 貸出を受けて認証情報を保存した状態で、ボタンを長押しする | 通知が届き、同じプロファイルのAWS操作が `AccessDenied`(明示的なDeny)になる |
| 9 | 停止後に `lease.py request` を実行する | HTTP 423 で拒否される |
| 10 | 停止中にボタンを1クリックする | 承認されず、通知が届く |
| 11 | 管理者が解除し(後述)、新しく貸出を受ける | 利用できる(古い認証情報は失効したまま) |

## 8. 運用への移行

### 8-1. デバッグログを止める

```
aws cloudformation deploy --template-file $BL/packaged.yaml --stack-name button-lease \
  --capabilities CAPABILITY_NAMED_IAM CAPABILITY_AUTO_EXPAND \
  --parameter-overrides \
      NotifyWebhookUrl=<Webhook URL> \
      FunkExternalId=$(cat ~/.kiro-lease/funk_external_id) \
      ButtonImsi=<IMSI> ButtonName=button-lease DebugEvent=0 \
  --profile <管理者プロファイル>
```

### 8-2. 日常の使い方

| 操作 | 内容 |
|---|---|
| 依頼 | エージェントが `lease.py request <role> --reason "..." --changes "..."`(または `--change-set-arn`)を実行し、応答の承認依頼の本文を、Kiro Crewの管理者宛Slack通知で送る。ロール、時間、依頼元、範囲、理由、変更しようとしている内容が出る |
| 承認 | 人間が内容を確認し、ボタンを1クリックする(10分以内。承認後5分以内に取得) |
| 取得 | エージェントが `lease.py fetch <id> <role>` を実行し、貸出プロファイルで作業する |
| 緊急停止 | ボタンを長押しする。貸出の凍結、承認待ちの取消、発行済みセッションの失効が行われる |

`iam` ロールも1クリックで承認されるため、IAMを触る依頼では、`--policy` で範囲を絞る。

### 8-3. 管理者の操作(状態確認・手動停止・解除)

AWS管理者の認証情報で実行する。エージェントには実行権限がない。

```
AWS_PROFILE=<管理者プロファイル> $BL/admin/lease_admin.sh status
AWS_PROFILE=<管理者プロファイル> $BL/admin/lease_admin.sh stop
AWS_PROFILE=<管理者プロファイル> $BL/admin/lease_admin.sh unfreeze
```

停止後は、凍結を解除するまで新規の貸出ができない。

### 8-4. ボタンの交換

1. 新しいボタンで `setup_soracom.sh apply ... --button <新IMSI>=button-lease` を実行する。
2. 手順5と同様に、`ButtonImsi` を新しいIMSIに更新して再デプロイする。
3. 古いボタンを `setup_soracom.sh remove-device --imsi <旧IMSI>` で外す(元のグループに戻る)。

### 8-5. 監査

CloudTrailで、`SourceIdentity`(ボタンの名前)またはセッションタグ `LeaseId`(依頼IDの先頭8桁)を検索する。停止前に実行された処理(作成済みのリソースやアクセスキー等)は取り消されないため、停止後にこの検索で確認する。

## 撤去手順

1. ボタンを元のグループへ戻す: `$BL/soracom/setup_soracom.sh rollback`
2. 次の出力に従い、不要なら SORACOM のグループと認証情報を削除する(`rollback` が削除コマンドを表示する)。
3. 緊急停止を一度でも実行した場合は、貸出ロールに失効用のインラインポリシーが付いている。スタックの削除前に、両方のロールから削除する。

```
aws iam delete-role-policy --role-name kiro-lease-deploy --policy-name AWSRevokeOlderSessions --profile <管理者プロファイル>
aws iam delete-role-policy --role-name kiro-lease-iam --policy-name AWSRevokeOlderSessions --profile <管理者プロファイル>
```

4. `kiro-agent` のアクセスキーを削除する(`aws iam delete-access-key`)。ユーザーにキーが残っていると、スタックを削除できない。
5. スタックを削除する: `aws cloudformation delete-stack --stack-name button-lease --profile <管理者プロファイル>`
6. `~/.aws/config` の貸出プロファイルと、`~/.kiro-lease/` を削除する。

## トラブルシューティング

| 症状 | 確認すること |
|---|---|
| ボタンのLEDが赤 | `verify` を実行する。バイナリパーサー(`@button`)の保存漏れ、SIMのグループ所属、Funk設定(関数のARN、認証情報)を確認する。Lambdaのログに処理結果が出ているのに赤い場合は、Funkの「ステータスコードを省略」がオンになっていないか(オンだとボタンが成功と判定できない)、Lambdaの戻り値に `statusCode` 200 があるかを確認する |
| ボタンを押してからLEDが点灯するまで時間がかかる、または長押しでLEDが赤になる | Lambdaのコールドスタートが長いと、ボタンが応答を待ちきれず赤になる。Lambdaのメモリは512MBにしてあり、しばらく押さなかった後の最初の1回は、1クリックで約1〜2秒、長押し(停止用Lambdaの起動を含む)で約2.5秒。128MBでは、それぞれ約6秒、約7.5秒かかり、長押しのLEDが赤になった |
| LEDは緑だが、Lambdaのログに何も出ない | Funkの送信先が `ButtonFunctionArn` か、ロール `kiro-button-funk-invoke` の信頼ポリシー(外部ID)と、認証情報ストアの外部IDが一致しているかを確認する。Harvest Dataがオンだと、Funk設定の誤りがあってもLEDが緑になる |
| ログで `device=None` | `DebugEvent=1` にして、ログの `event=` を確認する。IMSIの渡され方が想定と違う場合は、`src/handlers.py` の `extract_device_id` を合わせる |
| ログで `ignored: unknown device` | `ButtonImsi` が空か、押したボタンのIMSIと違う |
| 依頼が `409 another request is pending` | 承認待ちは同時に1件。10分で失効するのを待つ。急ぐ場合は、長押しで緊急停止し、管理者が解除する |
| 承認したのに取得できない | `409` は未承認または取得済み、`410` は承認後5分を過ぎた、`423` は凍結中。承認から5分以内に取得する |
| API が `403` | `config.json` の `agent_profile`、`api_url`、`region` を確認する。`aws sts get-caller-identity --profile <エージェント用プロファイル>` で `user/kiro-agent` になるかを確認する |
| API が `500 Internal server error`(Lambdaのログが出ない) | API Gatewayが呼び出し元の権限でLambdaを呼んでいる。テンプレートの `LeaseApi` の `Auth` に `InvokeRole: NONE` があるかを確認する |
| `botocore が必要です` と出る | 手順6-3のvenvを作り、`~/.kiro-lease/venv/bin/python` でクライアントを実行する |
| `cached` が失敗(`no lease` / `lease expired`) | 貸出を受けていないか期限切れ。`request`、`wait`、`fetch` をやり直す |
| 緊急停止の通知に「失効に失敗」 | `kiro-lease-stop` のログを確認し、`lease_admin.sh stop` で再実行する。凍結は完了しているため、新規の貸出はできない |
| 解除後に古い認証情報が `AccessDenied` | 正常。失効は、停止時刻より前に発行されたセッションに残る |
| 通知が届かない | `NotifyWebhookUrl` の設定と、各Lambdaのログ(`notify failed`)を確認する。WebhookはSlack形式(`{"text": ...}`) |
| 依頼が `400 changes or change_set_arn required` | `--changes`、`--changes-file`、`--change-set-arn` のどれかを付ける |
| 依頼が `400 change set could not be read` | 変更セットのARN、リージョン、アカウントを確認する。存在しない変更セットは `AccessDenied` として返ることがある |
| デプロイが失敗する | 固定名のリソース(`kiro-lease-*`、`kiro-button-funk-invoke`、`kiro-agent`)の重複、S3バケットのリージョン、`--capabilities`、`FunkExternalId` が16文字以上かを確認する |

## 動作確認の状況

| 範囲 | 状況 |
|---|---|
| Lambdaのロジック(承認、緊急停止、凍結、認証情報の発行、SigV4署名)、テンプレートの整合性 | ローカルのテストで確認済み |
| SORACOM設定スクリプト | スタブのCLIでの通しテストと、実環境(`apply`、`verify`、`members`)で確認済み |
| AWS側(DynamoDB、IAM、API Gateway、Lambda) | テスト用アカウントで確認済み。依頼、承認(ボタンの1クリックをLambdaの直接呼び出しで模擬)、取得、貸出ロールでの操作、`iam` 操作の拒否、長押しによる失効、凍結中の拒否、解除後の再貸出、取得の1回限りを確認した |
| 実機のボタンの押下(LED、Funk経由のLambda呼び出し) | 1クリックによる承認と、承認された貸出での操作、長押しによる緊急停止と失効を確認済み(LEDはどちらも緑。Lambdaのメモリ512MB) |

緊急停止後は、`sts:GetCallerIdentity` だけは、失効した認証情報でも成功する(IAMのポリシーでは拒否できないAPIのため)。書き込みや読み取りの操作は、明示的なDenyで拒否される。
