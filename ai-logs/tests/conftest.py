import hashlib
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# The Lambda modules read these at import. The credentials are dummies: no test reaches AWS.
os.environ.update(
    AWS_ACCESS_KEY_ID="test",
    AWS_SECRET_ACCESS_KEY="test",
    AWS_DEFAULT_REGION="ap-northeast-1",
    BUCKET_NAME="test-bucket",
    TOKEN_SHA256S=",".join(
        hashlib.sha256(token).hexdigest() for token in (b"old-token", b"new-token")
    ),
    INGEST_FUNCTION_NAME="test-ingest",
)
os.environ.pop("AWS_PROFILE", None)
sys.path.insert(0, str(ROOT / "lambda"))
sys.path.insert(0, str(ROOT / "scripts"))
