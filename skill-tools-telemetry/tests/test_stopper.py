import stopper
from botocore.stub import Stubber


def test_sets_reserved_concurrency_to_zero():
    with Stubber(stopper.lambda_client) as stubber:
        stubber.add_response(
            "put_function_concurrency",
            {"ReservedConcurrentExecutions": 0},
            {"FunctionName": "test-ingest", "ReservedConcurrentExecutions": 0},
        )
        stopper.lambda_handler({"Records": []}, None)
        stubber.assert_no_pending_responses()
