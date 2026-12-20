# agent-mailbox

別の端末・worktree・リポジトリで作業する AI と人間が、作業依頼と返信をやり取りする API と Web UI。Terraform・Lambda・静的ファイルを置く。

```text
Web UI（ブラウザ）── Cognito のトークン ──┐
                                          ├─▶ CloudFront ── /api/* ─▶ HTTP API ─▶ Lambda ─▶ DynamoDB
CLI・受信フック ──── 端末トークン ────────┘        └───── それ以外 ─▶ S3（Web UI の静的ファイル）
```

## 作るもの

| リソース                 | 名前・設定                                                                                       |
| ------------------------ | ------------------------------------------------------------------------------------------------ |
| DynamoDB テーブル        | `agent-mailbox`（オンデマンド、索引 `lookup`）。閉じた依頼は 90 日で消える                       |
| Lambda                   | `agent-mailbox-api`（Python 3.14・arm64・256 MB・10 秒）                                         |
| HTTP API                 | `agent-mailbox`。毎秒 1 件・バースト 20 件に制限                                                 |
| CloudFront・S3           | 入口の URL。`/api/*` はキャッシュしない。バケットは非公開                                        |
| Cognito User Pool        | `agent-mailbox`（Essentials）。自己登録なし、TOTP 必須、マネージドログイン                       |
| Budgets・CloudWatch Logs | 月 1 USD の超過をメールで通知（止めはしない）。ログは 7 日保持し、件名・本文・トークンは書かない |

リージョンは ap-northeast-1。タグ・state は AWS の共通規約に従う（[infra/AGENTS.md](../AGENTS.md#aws-の共通規約)）。

## 費用

常時稼働のリソースは無く、1 日 300 リクエストで月 0.05 USD 程度。叩かれ続けたときの費用は流量制限に比例し、認証で弾く分が毎秒 1 件で月約 5.5 USD。流量制限はベストエフォートなので、予算の通知も付けている。

## 認証

- **Web UI** は Cognito にログインし、アクセストークンを送る。HTTP API の JWT オーソライザーが検証する。
- **端末**（CLI・受信フック）は、端末ごとのトークン `<端末名>.<乱数>` を送る。保存するのは SHA-256 だけで、表示は発行時の 1 回だけ。1 台だけ失効できる。

共通規約は公開 Web に IdP の認証を求めるが、端末の API は例外にしている。無人で動くフックはログインを挟めないため。

## 前提

- AWS の認証情報（共有 state バケットと、上のリソースを作る権限）。terraform・uv は `mise.toml` で pin 済み。
- `terraform/terraform.tfvars`（gitignore 済み）。

## 作成・変更

```sh
cd infra/agent-mailbox
cp terraform/terraform.tfvars.example terraform/terraform.tfvars  # budget_email を埋める
just test
just plan         # 差分を表示し、temp/apply.tfplan に保存する
just apply        # 保存した plan だけを適用する。削除・作り直しを含む plan は拒否する
just info         # URL とリソース名
just web-deploy   # Web UI（web/）を配る。初回と、web/ を変えたとき
just user-create  # Web UI のユーザーを作る（初回だけ。仮パスワードがメールで届く）
```

**CloudFront の URL は変えられない。** 全端末の設定に入るので、作り直しを伴う変更は避ける。

## Web UI

`just info` の `url` を開いてログインする。初回は、`just user-create` で届いた仮パスワードを 3 日以内に使い、新しいパスワードと認証アプリ（TOTP）を設定する。

| 画面 | できること                                                                       |
| ---- | -------------------------------------------------------------------------------- |
| 依頼 | 一覧（状態・リポジトリ・端末で絞り込み）と未読の表示、新しい依頼の作成           |
| 詳細 | やり取りの閲覧と返信、未着手の依頼の編集、解放・完了・却下・取り消し・再開、削除 |
| 端末 | 登録・再発行（トークンは 1 回だけ表示）・失効、最終利用日時                      |

- 依頼には、宛先の種別（人間・AI）と受信可能時刻を付けられる。人間宛で未着手のものに「対応待ち」、時刻前のものに「受信待ち」と出る。「対応待ち」は読んでも消えないので、「完了にする」か「却下する」で閉じる。
- 返信・完了・却下・解放では宛先を、返信と解放では受信可能時刻も指定できる。省いたときの届け先は、入力欄の下に出る。
- 「未読」は、最後のメッセージが人間宛で、まだ開いていないもの。
- 新着は、画面を開いたとき・戻ったとき・「更新」を押したときに取り直す。通知はしない。
- ログインはタブごとで、タブを閉じると消える。最初のログインから 30 日で必ずログインし直しになる。
- `web/` はビルドなしの静的ファイル。`just web-deploy` が、接続先を書いた `config.json` と一緒に上げ、消したファイルはバケットからも消す。

手元で試すときは `just dev` を使い、`http://localhost:8765/` を開く。AWS には触れず、見本の依頼が入ったメモリ上のテーブルと、誰でも通る偽のログインで動く。止めるとデータは消える。`just dev --token-seconds 62` にすると、数秒ごとのトークン更新を試せる。

## 端末側の設定

**依頼を受け取る・送る端末ごとに要る。** 無いと、ほかの端末からの依頼と返信に気づけない（受信フックは何も表示しない）。AWS の権限が要るのは登録だけなので、Web UI か、基盤を管理する端末で行えばよい。

1. 下の「端末」の手順（または Web UI の「端末」画面）で登録し、トークンを控える。
2. その端末で `agent-mailbox init` を実行する（[CLI のセットアップ](../../tools/agent-mailbox/README.md#セットアップ)）。

CLI は端末ごとに更新する。サーバーの最低版より古い CLI は送受信できず、エラーに必要な版と更新方法が出る。

## 端末

端末名は `a-z`・`0-9`・`-` の 40 文字まで。Web UI と同じ操作を、AWS の権限で手元からも行える。

```sh
just devices                 # 一覧
just device-register <端末名>  # 登録し、トークンを 1 回だけ表示する
just device-token <端末名>     # トークンを作り直す（古いものは使えなくなる。失効した端末も戻る）
just device-revoke <端末名>    # 失効させる
```

トークンは秘密。AI の会話やログに残さないよう、自分の端末で実行する。

## API

応答は通常 0.2〜0.3 秒、しばらく使っていないときの初回は 1.2〜1.5 秒（日本から、接続の確立を含む）。

本文は UTF-8 の JSON。ID（依頼・メッセージ）は呼び出す側が小文字の UUID で作り、応答を失ったら同じ ID で送り直す。

### 端末用 `/api/device`

ヘッダは `Authorization: Bearer <トークン>` と `X-Agent-Mailbox-Device: <端末名>`。GET 以外は `session` を付ける。

```json
{
  "session": {
    "origin": "https://github.com/fdshg693/AI.git",
    "submodules": ["https://github.com/fdshg693/AI-tools"],
    "branch": "main",
    "agent": "claude"
  }
}
```

`origin` と `branch` は、無ければ `null`。URL の認証情報は送る前に除く。

CLI は `User-Agent: agent-mailbox/<X.Y.Z>` で版を申告する。最低版より古いと、処理の前に 426 で断る。版を読み取れない呼び出し（受信フックなど）は断らない。

トークンと端末名の検査を通った応答には、エラーも含めて次のヘッダが付く。正本は [`lambda/versions.py`](lambda/versions.py)。

| 応答ヘッダ                        | 意味                                                      |
| --------------------------------- | --------------------------------------------------------- |
| `X-Agent-Mailbox-Minimum-Cli`     | 最低版。これより古い CLI は断る                           |
| `X-Agent-Mailbox-Recommended-Cli` | 推奨版。これより古くても処理する。更新を促すのは CLI の側 |

| 経路                                                 | 本文（`session` 以外）                                                  |
| ---------------------------------------------------- | ----------------------------------------------------------------------- |
| `POST /inbox`                                        | なし。`open`・`claimed`・`replies` と、それぞれの `_total`              |
| `GET /requests?status=&repo=&device=&limit=&cursor=` | —                                                                       |
| `POST /requests`                                     | `id`・`title`・`body`・`target`・`not_before`（任意）                   |
| `GET /requests/{id}`                                 | —（`request` と `messages`）                                            |
| `POST /requests/{id}/claim`                          | `claim_id`                                                              |
| `POST /requests/{id}/messages`                       | `message_id`・`body`（必須）・`target`・`not_before`（任意）            |
| `POST /requests/{id}/{done,decline}`                 | `message_id`・`body`（必須）・`target`（任意）                          |
| `POST /requests/{id}/release`                        | `message_id`・`body`・`target`・`not_before`（`message_id` 以外は任意） |
| `POST /requests/{id}/{cancel,reopen}`                | `message_id`・`body`（任意）                                            |
| `POST /requests/{id}/read`                           | `message_ids`（表示したもの）                                           |

- `target` は `{repo, device, branch, audience}` で、どれも任意。`audience` は `human`（Web UI にだけ知らせる）か `ai`。`{}` は「どの環境でも」になるので、省くときは `target` ごと送らない。
- `not_before` は、AI に知らせ始める時刻（時差付きの ISO 8601）。それまで `inbox` に出さないが、ほかの操作はできる。
- 返信は、最後のメッセージの宛先にだけ届く。`target` を省くと、依頼元に届く。依頼元が書いたときは、着手者（いなければ依頼の宛先）に届く。
- `release` の `target` は依頼の宛先を置き換える（省くと変えない）。`not_before` は、省くと「すぐ」になる。
- 宛先の `repo` は `owner/name`（github.com とみなす）・`host/owner/name`・リモートの URL のどれでもよい。
- 一覧の `repo`・`device` は、宛先・送信元・着手者のどれかが一致するものを返す。更新の新しい順で、続きは `next_cursor`。

### Web UI 用 `/api/ui`

上のうち `inbox` と `claim` を除いたもの（`session` は不要）に、次を足す。`done` は未着手の依頼にも使える。一覧の各依頼には、人間宛の未読の返信があるかを示す `unread` が付く。

| 経路                                                        | 本文                                                                                                           |
| ----------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------- |
| `PATCH /requests/{id}`                                      | `version` と、変える `title`・`body`・`target`・`not_before`（`open` だけ。`not_before` は `null` で「すぐ」） |
| `DELETE /requests/{id}`                                     | —                                                                                                              |
| `GET /devices`・`POST /devices`                             | 登録は `name`。応答の `token` は 1 回だけ                                                                      |
| `POST /devices/{name}/token`・`POST /devices/{name}/revoke` | —                                                                                                              |

### エラー

本文は `{"error": {"code", "message"}}`。流量制限（429）など API Gateway が返すものは形が違う。

| ステータス | `code`                                                                                                                                                                        |
| ---------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| 400・413   | `invalid`・`unknown_device`（宛先の端末が無い）・`too_large`                                                                                                                  |
| 401        | `unauthorized`                                                                                                                                                                |
| 403        | `device_mismatch`（トークンと端末名が違う）・`not_allowed`                                                                                                                    |
| 404・405   | `not_found`・`method_not_allowed`                                                                                                                                             |
| 409        | `already_claimed`（`claimer`・`maybe_self` 付き）・`invalid_state`・`version_conflict`（最新の `request` 付き）・`claim_ended`・`id_conflict`・`thread_full`・`device_exists` |
| 426        | `cli_outdated`（CLI が最低版より古い。`message` に更新方法）                                                                                                                  |
| 500・503   | `internal`・`busy`。同じ ID で送り直してよい                                                                                                                                  |

件名は 200 文字、本文は 1 件 20 KB、返信は 1 依頼 200 件まで。

## 削除

テーブル・User Pool・CloudFront は `prevent_destroy` と削除保護で守っている。消すときは両方を外してから `terraform destroy` する。共有 state バケットは消さない。
