@./README.md

## 状態遷移

正本は `lambda/states.py` の `ACTIONS` と `check`。変えるときは `tests/test_mailbox.py` の `ALLOWED` も直す。

| 操作      | 元の状態           | 次の状態                                       | できる人                                                      |
| --------- | ------------------ | ---------------------------------------------- | ------------------------------------------------------------- |
| `claim`   | `open`             | `claimed`                                      | 宛先の端末（端末の指定が無ければどれでも）。UI はできない     |
| `release` | `claimed`          | `open`                                         | 着手した端末・UI                                              |
| `done`    | `claimed`          | `done`                                         | 着手した端末・UI                                              |
| `decline` | `open`・`claimed`  | `declined`                                     | `open` は宛先の端末、`claimed` は着手した端末。どちらも UI 可 |
| `cancel`  | `open`・`claimed`  | `cancelled`                                    | 送信元の端末・UI                                              |
| `reopen`  | `done`・`declined` | `claimed`（着手者は同じ）。着手者なしは `open` | 送信元の端末・UI                                              |

- 権限は**端末**だけで見る。リポジトリやブランチまで見ると、サブモジュールのフォルダへ移っただけで拒否される。
- 書き込みはすべて `store.commit` を通す。`revision` を条件にした依頼全体の差し替えで、競合したら読み直して判断し直す。依頼の項目だけを直接更新する処理を足さない。
- メッセージの ID はクライアントが作る。同じ ID の再送は成功として扱うので、状態の検査より先に既存のメッセージを調べる。
- `expires_at` の付け外しはトランザクションの外の後処理（`store.sync_expiry`）。何度実行しても同じ結果になるように保つ。

## 認証

- `/api/device/*` は Lambda（`lambda/devices.py`）、`/api/ui/*` は HTTP API の JWT オーソライザーが認証する。Lambda も、オーソライザーの結果が無い UI の呼び出しを拒否する。
- 経路は `lambda/handler.py` の `ROUTES` に足す。全経路が未認証で 401 になることをテストが確かめる。Terraform に経路を足さない。
- 形の崩れたトークンは、DynamoDB を読む前に断る。認証の失敗はログに書かない。

## 壊してはいけないこと

- **CloudFront の URL は変えられない。** 全端末の設定とログインの戻り先に入っている。ディストリビューション・User Pool・テーブルは `prevent_destroy`。
- CloudFront に `custom_error_response` を足さない。全パスに効き、API のエラーも書き換える。
- 件名・本文・トークン・メールアドレスをログに出さない。想定外の例外は、型と場所だけを書く。
- 索引 `lookup` に載る項目は `terraform/main.tf` の `non_key_attributes`（1 索引 20 個まで）。一覧か受信箱で新しい項目を使うなら、ここにも足す。
- 発行済みの URL を、コード・文書・コミットメッセージに書かない。`just info` で見る。
