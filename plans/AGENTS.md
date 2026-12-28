# `plans/` の入口

このリポジトリが変更の中心になるプランを置く。ルールの正本はアンブレラ（fdshg693/AI）の [plans/AGENTS.md](../../plans/AGENTS.md)。プランを書く前・読み込んで進める前に必ず読み、場面に応じてそこから `guides/` とサンプルへ進む。ルールはここに書き足さない。

正本を読むときの読み替え:

- **プランの置き場所**: 正本の `plans/{plan-name}/` は、このフォルダの `{plan-name}/` を指す。
- **lint**: このリポジトリのルートで `uv run ../plans/lint_plans.py plans` を実行する。
- **リンク**: プランから正本へは、実際の相対パス（`{plan-name}/` の中からは `../../../plans/guides/...`）で書く。`_umbrella/plans/` は正本を読むためのローカルのリンクで、コミットされないので、リンク先に書かない。

単体で clone したときは正本が無い。[AI リポジトリの plans/](https://github.com/fdshg693/AI/tree/main/plans) を読む。
