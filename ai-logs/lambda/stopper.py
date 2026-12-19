"""Stop the ingest function when its budget is exceeded.

Invoked by SNS. The topic only accepts AWS Budgets, whose message is free text, so
any message stops the function: missing a real notification would cost more than a
needless stop. ``just ingest-plan`` + ``just ingest-apply`` sets the concurrency back.
"""

from __future__ import annotations

import logging
import os

import boto3

logger = logging.getLogger()
lambda_client = boto3.client("lambda")


def lambda_handler(event: dict, context: object) -> None:
    lambda_client.put_function_concurrency(
        FunctionName=os.environ["INGEST_FUNCTION_NAME"], ReservedConcurrentExecutions=0
    )
    logger.warning("ingest function stopped by a budget notification")
