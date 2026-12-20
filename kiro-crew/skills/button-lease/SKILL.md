---
name: button-lease
description: AWSアカウントへの変更操作の前に、Button Lease(SORACOM LTE-M Buttonによる承認)で書き込みロールを借りる手順。AWSの変更(デプロイ、リソースの作成・変更・削除、IAM変更)を行うとき、または「ボタン承認」「Button Lease」「書き込み権限を借りて」で必ず最初に読む。承認依頼はKiro Crewの管理者宛Slack通知で送る。
---

# Button Lease: AWSの変更はボタンの承認を受けてから

エージェントの常用プロファイル(`kiro-agent`)は読み取り専用。AWSを変更するときは、書き込みロールを借りる。借りるには、管理者がSORACOM LTE-M Buttonを1クリックして承認する。

- 実装: このリポジトリ(以下 `<リポジトリ>`)
- 手順書: このリポジトリの `docs/implementation-guide.md`
- クライアント: `~/.kiro-lease/venv/bin/python <リポジトリ>/client/lease.py`(以下 `LEASE`)

## 守ること

- 書き込みは、必ずこの手順で借りたプロファイル(`kiro-lease-deploy` / `kiro-lease-iam`)で行う。別の書き込み権限のあるプロファイルを探したり使ったりしない。
- 承認依頼の本文(`notification`)は、サーバーが組み立てたもの。**加工、要約、追記をせず、そのまま**管理者へ送る。自分の説明を添えたいときは、別のメッセージにする。
- 依頼の `--changes` には、実際に行う操作を具体的に書く(対象のリソース名、操作、変更前後の値)。曖昧な書き方(「軽微な変更」など)をしない。CloudFormationの変更は、可能なら変更セットのARN(`--change-set-arn`)を付ける。
- 権限の範囲は、必要最小限にする。IAMを触る依頼では、`--policy` で範囲を絞る。
- 依頼が `423`(緊急停止中)で拒否されたら、作業を止めて管理者に知らせる。自分で解除しようとしない。
- 取得した認証情報(`~/.kiro-lease/cred-*.json`)の中身を読んだり、表示したりしない。プロファイル経由で使う。

## 手順

### 1. 依頼する

```
LEASE request deploy --reason "<理由>" --changes "<実際に行う操作>" --duration 900
# CloudFormation: --change-set-arn <ARN> を付ける(--changes と併用可)
# 範囲を絞る:     --policy <IAMポリシーのJSONファイル>
# IAMの変更:      ロールは iam(最大900秒)
```

応答は `{"id": ..., "status": "pending", "notification": "<承認依頼の本文>"}`。

### 2. 管理者へSlackで通知する

Kiro Crewの `send_message` で、管理者宛Slack DMへ送る。`text` には `notification` の値を**そのまま**入れる。

```
send_message(session="slack", title="Button Lease 承認依頼", text=<notification の値>)
```

### 3. 承認を待つ

```
LEASE wait <id> --timeout 600
```

- `approved` → 4へ。
- `expired`(10分以内に承認されなかった)/ `cancelled`(緊急停止)→ 作業を止め、結果を管理者に送る。
- 長く待つ場合は、ユーザーとの対話のターンを止めすぎないよう、`wait` を数分ずつ繰り返す。

### 4. 認証情報を受け取る(承認から5分以内、1回限り)

```
LEASE fetch <id> deploy        # iam ロールなら: LEASE fetch <id> iam
```

### 5. 借りたプロファイルで作業する

```
aws <コマンド> --profile kiro-lease-deploy     # または kiro-lease-iam
```

`--profile` が見つからない場合は、手順書の6-3(`~/.aws/config` の `credential_process`)が未設定。作業を止めて管理者に知らせる。

### 6. 結果を管理者へ送る

作業が終わったら、`send_message(session="slack", ...)` で、依頼ID(先頭8桁)、実際に行った操作、結果を送る。期限(最大30分)を過ぎると、借りたプロファイルは使えなくなる。続きが必要なら、1からやり直す。

## 緊急停止について

管理者がボタンを長押しすると、緊急停止になる。借りた認証情報はすぐに使えなくなり(AccessDenied、明示的なDeny)、新しい依頼も拒否される。作業中にAccessDeniedが出たら、緊急停止を疑い、作業を止めて管理者に知らせる。解除は管理者だけが行う。
