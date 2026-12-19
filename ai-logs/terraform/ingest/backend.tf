# 共有 state バケットを使う S3 backend の部分設定。bucket は scripts/manage.py の init が組み立てて渡す。
terraform {
  required_version = ">= 1.10.0"

  backend "s3" {}
}
