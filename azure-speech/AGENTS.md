@./README.md

## エージェント向けの規約

- リソースのキーを画面に出すコマンドを実行しない。`az cognitiveservices account keys list`・`az cognitiveservices account show`（`--query` で絞らないもの）・`terraform show`・`terraform state show`・`terraform output -json`（今は出力にキーは無いが、確認なしに `sensitive` 値を足さない）や、`~/.config/azspeech/config.toml`・`terraform/terraform.tfstate` の中身の表示がこれに当たる。キーの設定は `just set-cli-key` だけで行う。
- `just tf-apply`・`just tf-destroy` は課金・リソースの作成と削除を伴う。実行前にユーザーへ確認する。
