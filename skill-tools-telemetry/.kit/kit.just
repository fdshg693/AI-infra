# 配られた検査と準備。直接直さない（.kit/rules.md）。
# このフォルダだけの検査は、justfile の check-local に足す。

kit_check := "uv run --no-project --python 3.13 .kit/check.py"

# 配られた検査をすべて行う。pre-commit と CI もこれを直接呼ぶ
kit-check: kit-rules kit-fmt kit-validate kit-records

# 秘密のファイル、.gitignore、provider の lock、配られたファイルと読み込み
kit-rules:
    {{ kit_check }}

# 追跡しているファイルの整形
kit-fmt:
    {{ kit_check }} fmt

# すべての構成の構文と参照。AWS の認証は要らない。provider の取得にネットワークが要る
kit-validate:
    {{ kit_check }} validate

# plans/ と decisions/ の書式。kit-terraform-aws で入れたときだけ見る
kit-records:
    {{ kit_check }} records

# 規約ごとに、合っているか、違うなら直し方を出す。途中で止まらない
kit-gaps:
    {{ kit_check }} gaps

# provider の lock を macOS（arm64）・Linux・Windows（ともに x64）で使える形で作る
kit-lock:
    {{ kit_check }} lock

# Git のルートの lefthook.yml を pre-commit に登録する
kit-hooks:
    lefthook install

# clone した後と、provider を変えた後の準備
kit-setup: kit-lock kit-hooks
