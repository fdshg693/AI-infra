terraform {
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
    archive = {
      source  = "hashicorp/archive"
      version = "~> 2.7"
    }
    random = {
      source  = "hashicorp/random"
      version = "~> 3.7"
    }
  }
}

provider "aws" {
  region = "ap-northeast-1"

  # provider を足すときも同じタグを付ける。Repo / RepoPath は変えない（費用の集計の行が分かれる）。
  default_tags {
    tags = {
      ManagedBy = "Terraform"
      Project   = "agent-mailbox"
      Repo      = "AI-infra"
      RepoPath  = "AI-infra/agent-mailbox"
    }
  }
}
