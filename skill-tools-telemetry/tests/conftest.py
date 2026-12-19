import os
import sys
from pathlib import Path

# Both modules read these at import. The credentials are dummies: no test reaches AWS.
os.environ.update(
    AWS_ACCESS_KEY_ID="test",
    AWS_SECRET_ACCESS_KEY="test",
    AWS_DEFAULT_REGION="ap-northeast-1",
    TABLE_NAME="test-table",
    INGEST_KEY="test-ingest-key",
    DAILY_WRITE_UNITS="10",
    EVENT_TTL_DAYS="400",
    INGEST_FUNCTION_NAME="test-ingest",
)
os.environ.pop("AWS_PROFILE", None)
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lambda"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
