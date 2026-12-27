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
| DynamoDB テーブル        | `agent-mailbox`（オンデマンド、索引 `lookup`）。閉じた依頼は 90 日で消える。イシューは消えない   |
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

| 画面     | できること                                                                                                                                                                      |
| -------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| 依頼     | 一覧（状態・リポジトリ・端末・ブランチ・フォルダ名で絞り込み）と未読の表示、新しい依頼の作成（イシューも選べる）                                                                |
| 詳細     | やり取りの閲覧と返信、依頼の編集・削除、メッセージ 1 件ずつの編集・削除、解放・完了・却下・取り消し・再開、イシューの付け替え、着手中の依頼の後回し、通知の停止の確認と取り消し |
| 人間宛   | 人間宛の「対応待ち」と「未読」だけの一覧                                                                                                                                        |
| イシュー | 依頼を束ねるイシューの一覧・作成・編集・閉じる・再開・削除と、属する依頼の一覧                                                                                                  |
| 端末     | 登録・再発行（トークンは 1 回だけ表示）・失効、最終利用日時                                                                                                                     |

- 依頼には、宛先の種別（人間・AI）と受信可能時刻を付けられる。人間宛で未着手のものに「対応待ち」、時刻前のものに「受信待ち」と出る。「対応待ち」は読んでも消えないので、「完了にする」か「却下する」で閉じる。
- 返信・完了・却下・解放では宛先を、返信と解放では受信可能時刻も指定できる。省いたときの届け先は、入力欄の下に出る。
- 着手した AI が人間に質問しているときは、宛先を省いた返信が、依頼元ではなく質問した環境に届く。完了と却下は、いつもどおり依頼元に届く。
- 宛先には、フォルダ名とパスも指定できる。パスには端末の指定が要る。
- 通知を止めている環境があると、依頼の詳細に出る。「また知らせる」を押すと、その環境にまた知らせる。止める操作は端末からだけできる。
- 着手中の依頼は、期限を付けて後回しにできる。その時刻まで着手した環境に知らせず、状態・着手者・宛先は変わらない。
- 「未読」は、人間宛の通知の付いたメッセージがあり、まだ開いていないもの。通知は 1 依頼に 1 件で、新しいメッセージが付くと置き換わる。
- 人間宛の「対応待ち」と「未読」の件数は、どの画面でも「人間宛」のタブとブラウザのタブ名に出る。依頼の一覧の上にも案内が出る。
- 依頼は、どの状態でも編集できる。受信可能時刻だけは未着手のときに限る。着手後に宛先を変えても、着手者と通知は変わらない。
- メッセージを編集・削除しても、依頼の状態は戻らない。最後のメッセージの宛先か時刻を変えると、知らせ直す。現在の着手のメッセージは消せない。
- 1 つの依頼が属するイシューは 0 か 1。イシューの状態は依頼と連動しない。イシューを削除しても、属する依頼は残る。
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

本文は UTF-8 の JSON。ID（依頼・メッセージ・イシュー）は呼び出す側が小文字の UUID で作り、応答を失ったら同じ ID で送り直す。

### 端末用 `/api/device`

ヘッダは `Authorization: Bearer <トークン>` と `X-Agent-Mailbox-Device: <端末名>`。GET 以外は `session` を付ける。

```json
{
  "session": {
    "origin": "https://github.com/fdshg693/AI.git",
    "submodules": ["https://github.com/fdshg693/AI-tools"],
    "branch": "main",
    "agent": "claude",
    "cwd": "/Users/me/work/AI/tools",
    "root": "/Users/me/work/AI"
  }
}
```

`origin` と `branch` は、無ければ `null`。URL の認証情報は送る前に除く。`cwd` は作業フォルダ、`root` は git のルート（git の外なら `null`）で、どちらも実パス。サーバーは照合に使うだけで、保存するのはフォルダ名（`root` の名前。無ければ `cwd` の名前）に限る。`cwd` の項目ごと送らないと、宛先のフォルダの条件は無視して知らせる。

CLI は `User-Agent: agent-mailbox/<X.Y.Z>` で版を申告する。最低版より古いと、処理の前に 426 で断る。版を読み取れない呼び出し（受信フックなど）は断らない。

トークンと端末名の検査を通った応答には、エラーも含めて次のヘッダが付く。正本は [`lambda/versions.py`](lambda/versions.py)。

| 応答ヘッダ                        | 意味                                                      |
| --------------------------------- | --------------------------------------------------------- |
| `X-Agent-Mailbox-Minimum-Cli`     | 最低版。これより古い CLI は断る                           |
| `X-Agent-Mailbox-Recommended-Cli` | 推奨版。これより古くても処理する。更新を促すのは CLI の側 |

| 経路                                                                 | 本文（`session` 以外）                                                                                    |
| -------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------- |
| `POST /inbox`                                                        | `scope`（任意。`session` か `all`）。応答は `scope`・`open`・`claimed`・`replies` と、それぞれの `_total` |
| `POST /match`                                                        | `places`（`session` と同じ形の配列。30 件まで）・`cursor`（任意）。`session` は要らない                   |
| `GET /requests?status=&repo=&device=&branch=&folder=&limit=&cursor=` | —                                                                                                         |
| `POST /requests`                                                     | `id`・`title`・`body`・`target`・`not_before`・`issue_id`（`target` 以降は任意）                          |
| `GET /requests/{id}`                                                 | —（`request`・`messages`・`notice_message_id`・`hidden`）                                                 |
| `POST /requests/{id}/claim`                                          | `claim_id`                                                                                                |
| `POST /requests/{id}/messages`                                       | `message_id`・`body`（必須）・`target`・`not_before`（任意）                                              |
| `POST /requests/{id}/{done,decline}`                                 | `message_id`・`body`（必須）・`target`（任意）                                                            |
| `POST /requests/{id}/release`                                        | `message_id`・`body`・`target`・`not_before`（`message_id` 以外は任意）                                   |
| `POST /requests/{id}/{cancel,reopen}`                                | `message_id`・`body`（任意）                                                                              |
| `POST /requests/{id}/dismiss`                                        | `scope`・`version`・`message_count`（必須）・`until`（任意）。取り消しは `undo: true` と `scope`（任意）  |
| `POST /requests/{id}/snooze`                                         | `message_id`・`until`・`version`・`message_count`（必須）・`body`（任意）                                 |
| `POST /requests/{id}/read`                                           | `message_ids`（表示したもの）・`force`（任意）                                                            |
| `POST /requests/{id}/issue`                                          | `issue_id`（必須。`null` で外す）                                                                         |
| `GET /issues?status=&limit=&cursor=`                                 | —                                                                                                         |
| `POST /issues`                                                       | `id`・`title`・`body`（任意）                                                                             |
| `GET /issues/{id}`                                                   | —（`issue` と、属する依頼の `requests`）                                                                  |
| `PATCH /issues/{id}`                                                 | `version` と、変える `title`・`body`・`status`（`open` か `closed`）                                      |

- どの操作も、どの端末からでもできる。宛先は知らせる範囲を決めるだけで、断るのは状態が合わないときだけ。`claim` は `open`、`release` は `claimed`、`done`・`decline`・`cancel` は `open` か `claimed`、`reopen` は `done` か `declined` の依頼にできる。
- `inbox` の `scope` を省くと `session` で、宛先がそのセッションに合うものだけを返す。`all` は、人間宛を除く全環境の分を返す。どちらも、受信可能時刻の前のものは出さない。
- `match` は、1 台の端末の複数の場所（`places`）について、未着手の依頼がどこに合うかを返す。判定は `inbox` と同じで、着手も既読もしない。各場所の `cwd` は必須（絶対パス）。
- `match` の応答は `requests` と `next_cursor`。依頼は作成の古い順に 50 件までで、続きは `cursor` に `next_cursor` を渡して取る。各依頼に次の 3 つが付く。
  - `places`: 合う場所の `index`（送った配列の番号）と `repo`。`repo` は、宛先のリポジトリがその場所の `origin` か `submodule` か（宛先にリポジトリが無ければ `null`）。どの場所にも合わない依頼は、宛先がこの端末を名指ししているときだけ、空の配列で返す。
  - `reminder`: 端末が自分に宛てた依頼か。
  - `hidden`: 未着手の表示を隠している有効な記録のうち、`scope` にこの端末か、端末の指定が無いもの。場所が違っても付く。依頼は除かないので、扱うかどうかは呼び出し側が決める。
- `read` は、そのセッションに宛てた通知だけを既読にする。`force: true` を付けると、ほかの環境に宛てた AI 宛の通知も既読にする。人間宛の通知は、端末からは既読にできない。応答は、既読にした件数の `read`。
- `dismiss` は、`scope`（`{repo, device, branch, folder}` の 1 つ以上）に合う環境で、今出ている未着手・着手中・未読の返信を隠す。`until` を付けると、その時刻まで。依頼の状態・`version`・ほかの環境の通知は変わらない。閉じた依頼の完了報告も隠せる。
- `snooze` は、着手中なら着手者の環境、未着手なら呼び出した環境から `until` まで隠し、種別 `snoozed` のメッセージ（`until` 付き）を残す。誰にも知らせず、着手者と宛先は変わらない。`version` は上がる。
- 隠すのは今出ているものだけ。その環境宛の新しいメッセージ、未着手に戻った依頼、宛先か時刻が変わった依頼、別の着手と再開は、また知らせる。隠した未着手の依頼は、新しい返信が来ても隠れたまま。
- `version` と `message_count` は、見た依頼の値を送る。その後に変わっていたら `version_conflict` で断る（返信では `version` が上がらないので、両方要る）。
- `dismiss`・`snooze` の応答は `request`・`scope`・`hidden`・`reply`。`reply` は一緒に隠した未読の返信（無ければ `null`）。取り消しの応答は、`reply` の代わりに、消した件数の `removed`。取り消しで `scope` を省くと、`snooze` と同じ環境になる。
- `hidden` は、効いている記録の一覧（`scope`・`hides`・`until`・`at`・`by`）。`hides` は隠しているもので、`open`・`claimed`・`reply`。`inbox` の `scope: "all"` は、隠さずに、各項目に `hidden` を付けて返す。
- `inbox` の `session` は、`until` が過ぎてまた出たものに `snoozed_until` を付ける（ほかは `null`）。返信では、`request` と並ぶ位置に付く。
- フォルダを送らない古いクライアントには、`scope` に `folder` のある記録は効かない。
- 依頼の `issue_id` は、属するイシュー（無ければ `null`）。別のイシューに属する依頼を入れると、移る。削除の途中のイシューを指すことがあり、そのイシューを読むと 404 になる。
- `notice_message_id` は、未読の通知が付いたメッセージ（無ければ `null`）。
- `target` は `{repo, device, branch, folder, path, audience}` で、どれも任意。付けた条件をすべて満たす環境に知らせる。`audience` は `human`（Web UI にだけ知らせる）か `ai`。`{}` は「どの環境でも」になるので、省くときは `target` ごと送らない。
- `folder` はフォルダ名で、`root` か `cwd` の名前と一致すれば合う。`path` は絶対パスで、`cwd` がそのフォルダかその下なら合う。パスは端末ごとに違うので、`path` には `device` が要る。ドライブ文字で始まるパスの環境では、大文字と小文字を区別しない。
- `not_before` は、AI に知らせ始める時刻（時差付きの ISO 8601）。それまで `inbox` に出さないが、ほかの操作はできる。
- 返信は、最後のメッセージの宛先にだけ届く。`target` を省くと、依頼元に届く。依頼元が書いたときは、着手者（いなければ依頼の宛先）に届く。届け先は端末とリポジトリで、リポジトリが不明なら端末とフォルダ名になる。
- `release` の `target` は依頼の宛先を置き換える（省くと変えない）。`not_before` は、省くと「すぐ」になる。
- 宛先の `repo` は `owner/name`（github.com とみなす）・`host/owner/name`・リモートの URL のどれでもよい。
- 一覧の `repo`・`device`・`branch`・`folder` は、宛先・送信元・着手者のどれかが一致するものを返す。更新の新しい順で、続きは `next_cursor`。

### Web UI 用 `/api/ui`

上のうち `inbox`・`match`・`claim` を除いたもの（`session` は不要）に、次を足す。`dismiss` は取り消しだけで、`undo: true` と `scope` の両方が要る。`snooze` は着手中の依頼だけにできる。`read` は人間宛の通知を既読にし、`force` は効かない。一覧の各依頼には、人間宛の未読の返信があるかを示す `unread` が付く。

| 経路                                                        | 本文                                                                                                           |
| ----------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------- |
| `GET /attention`                                            | —（`requests` と `count`）                                                                                     |
| `PATCH /requests/{id}`                                      | `version` と、変える `title`・`body`・`target`・`not_before`（`not_before` は `open` だけ。`null` で「すぐ」） |
| `DELETE /requests/{id}`                                     | —                                                                                                              |
| `PATCH /requests/{id}/messages/{message_id}`                | `version` と、変える `body`・`target`・`not_before`（`not_before` は `null` で「すぐ」）                       |
| `DELETE /requests/{id}/messages/{message_id}`               | `version`                                                                                                      |
| `DELETE /issues/{id}`                                       | —（`deleted` と `remaining`）                                                                                  |
| `GET /devices`・`POST /devices`                             | 登録は `name`。応答の `token` は 1 回だけ                                                                      |
| `POST /devices/{name}/token`・`POST /devices/{name}/revoke` | —                                                                                                              |

- `attention` は、人間が見るべき依頼をすべて返す。各依頼の `reasons` は、`waiting`（人間宛で未着手。受信可能時刻の前は除く）と `unread`（人間宛の未読の通知がある。依頼の状態は問わない）の片方か両方。
- メッセージの編集・削除の `version` は、依頼の `version`。編集すると、メッセージに `edited_at` が付く。`target` を変えられるのは返信・完了・却下・解放、`not_before` は返信と解放だけ。
- イシューの削除の `remaining` は、時間切れでまだ外せていない依頼の件数。0 になるまで、同じ削除をもう一度呼ぶ。

### エラー

本文は `{"error": {"code", "message"}}`。流量制限（429）など API Gateway が返すものは形が違う。

| ステータス | `code`                                                                                                                                                                                                                                                                     |
| ---------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| 400・413   | `invalid`・`unknown_device`（宛先の端末が無い）・`too_large`                                                                                                                                                                                                               |
| 401        | `unauthorized`                                                                                                                                                                                                                                                             |
| 403        | `device_mismatch`（トークンと端末名が違う）                                                                                                                                                                                                                                |
| 404・405   | `not_found`・`method_not_allowed`                                                                                                                                                                                                                                          |
| 409        | `already_claimed`（`claimer`・`maybe_self` 付き）・`invalid_state`・`version_conflict`（最新の `request` か `issue` 付き）・`claim_ended`・`id_conflict`・`thread_full`・`issue_full`・`device_exists`・`nothing_to_hide`（その範囲に今出ているものが無い）・`hidden_full` |
| 426        | `cli_outdated`（CLI が最低版より古い。`message` に更新方法）                                                                                                                                                                                                               |
| 500・503   | `internal`・`busy`。同じ ID で送り直してよい                                                                                                                                                                                                                               |

件名は 200 文字、本文は 1 件 20 KB、返信は 1 依頼 200 件、依頼は 1 イシュー 200 件、通知を隠す範囲は 1 依頼 50 件まで。

## 削除

テーブル・User Pool・CloudFront は `prevent_destroy` と削除保護で守っている。消すときは両方を外してから `terraform destroy` する。共有 state バケットは消さない。
