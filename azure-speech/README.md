# azure-speech

`azspeech` CLI（[`tools/azspeech/`](../../tools/azspeech/)）が使う Azure AI Speech リソースの Terraform と、作成・キー設定・削除のレシピ。音声合成（TTS）と、将来の音声認識（fast transcription・話者分離）で同じリソース・同じキーを共有する。

## 作るもの

| リソース                                                                  | 既定値                           | 備考                                                                                                        |
| ------------------------------------------------------------------------- | -------------------------------- | ----------------------------------------------------------------------------------------------------------- |
| リソースグループ                                                          | `rg-azspeech`（`southeastasia`） | 専用。公開サイトの `rg-ai-skill-catalog` とは分ける                                                         |
| Speech リソース（`azurerm_cognitive_account`、`kind = "SpeechServices"`） | 名前は `account_name`、`S0`      | `custom_subdomain_name` に同じ名前を付ける（エンドポイントは `https://{name}.cognitiveservices.azure.com`） |

state はローカル（`terraform/terraform.tfstate`、gitignore 済み）。**state には Speech リソースのキーが平文で入る**ので、共有・コミットしない。

## 前提

- `az login` 済みで、対象のサブスクリプションに書き込めること（purge にはサブスクリプション スコープの Contributor などが要る）。
- terraform・uv は `mise.toml` で pin 済み。レシピは `mise exec --` 経由で呼ぶ。
- サブスクリプションで `Microsoft.CognitiveServices` が未登録なら、一度だけ登録する（provider は `resource_provider_registrations = "none"` で自動登録しない）。

  ```sh
  az provider register --namespace Microsoft.CognitiveServices
  ```

## 作成とキーの設定

```sh
cd infra/azure-speech
cp terraform/terraform.tfvars.example terraform/terraform.tfvars  # subscription_id と account_name を埋める
just tf-init
just tf-plan
just tf-apply        # 課金が始まる（S0 は従量課金）
just set-cli-key     # キー・リージョン・エンドポイントを ~/.config/azspeech/config.toml に書く
```

`just set-cli-key` は `terraform output` でリソース名を読み、`az cognitiveservices account keys list` の結果を画面に出さずに設定ファイルへ書く（ファイルの権限は 600）。設定ファイルのほかの行は残し、トップレベルの `key`・`region`・`endpoint` だけを置き換える。キーをローテーションしたら `just set-cli-key --key-name key2` で切り替える。設定ファイルの場所は `--config` で変えられ、`XDG_CONFIG_HOME` があればその下を使う。

**キーを画面に出すコマンド（`az cognitiveservices account keys list` など）は直接実行しない。** エージェントが実行すると会話ログにキーが残る。

## 端末側の設定

**`azspeech` を使う端末だけに要る。** 無ければ `azspeech` がエラーで知らせる。`~/.config/azspeech/config.toml` に `key`・`region` を入れる。

- 基盤を作った端末: 上の `just set-cli-key`。
- ほかの端末: `set-cli-key` は Terraform の状態を読むので使えない。設定済みの端末の `config.toml` から自分で写し、権限を 600 にする。状態ファイルにはキーが平文で入るので、コピーしない。

## 価格レベルとリージョン

- **価格レベルの既定は `S0`**。`F0`（無料）は fast / batch transcription が使えず、HD 音声が使えるかも公式に明記が無い。TTS を試すだけなら `sku_name = "F0"` にでき、Neural の声が月 50 万文字まで無料で、超えると課金されずに 429 で止まる（F0 が 1 サブスクリプションにつき 1 つまでかは、公式の一次情報で確認できていない）。
- **リージョンの既定は `southeastasia`**。日本語の HD 音声（`ja-JP-Nanami:DragonHDLatestNeural` など）は `japaneast`・`japanwest` に無い。`southeastasia` は Neural・HD・fast transcription がそろう。リージョンを変えると作り直しになる。
- **課金文字数**: SSML の `<speak>`・`<voice>` 以外のマークアップと、空白・句読点も数える。**漢字は 1 字を 2 文字として数える**。HD 音声は Neural より単価が高い。

## 削除

```sh
just tf-destroy
```

provider の `purge_soft_delete_on_destroy = true`（`terraform/provider.tf` で明示）により、destroy で soft delete のまま残さず purge まで行う。purge されないと 48 時間は同じ名前で作り直せない。purge が権限不足などで失敗したら、手で消す。

```sh
az cognitiveservices account list-deleted --output table
az cognitiveservices account purge --location southeastasia --resource-group rg-azspeech --name <account_name>
```

## 未検証

実際に通したのは macOS での `tf-init`〜`tf-apply` と `set-cli-key` まで（2026-11-23）。

- `tf-destroy` は一度も実行していない。provider による purge が効くか、権限不足のときにどう失敗するかは未確認。
- Windows（PowerShell）でのレシピと `set_cli_key.py` は試していない。

## ファイル

- [terraform/](terraform/) — `provider.tf`（azurerm ~> 5.14、az CLI 認証）・`variables.tf`・`main.tf`・`outputs.tf`（キーは出力しない）・`terraform.tfvars.example`
- [justfile](justfile) — `tf-init`・`tf-validate`・`tf-plan`・`tf-apply`・`tf-destroy`・`info`・`set-cli-key`
- [scripts/set_cli_key.py](scripts/set_cli_key.py) — `set-cli-key` の本体（標準ライブラリだけ）
