"""Provision, inspect and tear down Day 3's S3 customer memory.

The memory is ordinary S3 for the text, an S3 Vectors index for search and a
SageMaker endpoint for embeddings. Only resources this module created are
recorded in the state file, and only those are ever deleted.
"""

import json
import time
from pathlib import Path
from typing import Any

from botocore.exceptions import ClientError

from agent.memory import SETTINGS, CustomerMemory, MemoryConfig

INDEX = "undercover-customer-memory"
MODEL = "undercover-memory-model"
CONFIG = "undercover-memory-serverless-config"
ENDPOINT = "undercover-memory-endpoint"
MODEL_ID = "sentence-transformers/all-MiniLM-L6-v2"
DIMENSION = 384
STATE_FILE = Path(__file__).with_name(".week3day3_memory.json")


def _code(error: ClientError) -> str:
    return error.response.get("Error", {}).get("Code", "")


def _exists(call: Any, **request: Any) -> bool:  # noqa: ANN401
    """True when the describe/head call succeeds, False when it is not found."""
    try:
        call(**request)
    except ClientError as error:
        if _code(error) in {
            "404",
            "NoSuchBucket",
            "NotFoundException",
            "NotFound",
            "ValidationException",
            "ResourceNotFound",
        }:
            return False
        raise
    return True


def load_state(path: Path = STATE_FILE) -> dict[str, Any]:
    """What an earlier run created and which .env values it replaced."""
    return json.loads(path.read_text()) if path.exists() else {"created": [], "env": {}}


def save_state(state: dict[str, Any], path: Path = STATE_FILE) -> None:
    path.write_text(json.dumps(state, indent=2))


def names(account: str, region: str) -> tuple[str, str]:
    """Default object and vector bucket names, unique to the account and region."""
    return f"undercover-memory-{account}-{region}", f"undercover-vectors-{account}-{region}"


def provision_storage(
    clients: dict[str, Any], config: MemoryConfig, region: str, state: dict[str, Any]
) -> None:
    """Create the two buckets and the index when they don't exist, recording what is ours."""
    s3, vectors = clients["s3"], clients["s3vectors"]
    created: list[str] = state["created"]
    if not _exists(s3.head_bucket, Bucket=config.object_bucket):
        request: dict[str, Any] = {"Bucket": config.object_bucket}
        if region != "us-east-1":
            request["CreateBucketConfiguration"] = {"LocationConstraint": region}
        s3.create_bucket(**request)
        s3.put_public_access_block(
            Bucket=config.object_bucket,
            PublicAccessBlockConfiguration={
                "BlockPublicAcls": True,
                "IgnorePublicAcls": True,
                "BlockPublicPolicy": True,
                "RestrictPublicBuckets": True,
            },
        )
        created.append("bucket")
        save_state(state)
    if not _exists(vectors.get_vector_bucket, vectorBucketName=config.vector_bucket):
        vectors.create_vector_bucket(vectorBucketName=config.vector_bucket)
        created.append("vector_bucket")
        save_state(state)
    if not _exists(
        vectors.get_index, vectorBucketName=config.vector_bucket, indexName=config.index
    ):
        vectors.create_index(
            vectorBucketName=config.vector_bucket,
            indexName=config.index,
            dataType="float32",
            dimension=config.dimension,
            distanceMetric="cosine",
        )
        created.append("index")
        save_state(state)
    index = vectors.get_index(
        vectorBucketName=config.vector_bucket, indexName=config.index
    )["index"]
    if index["dimension"] != config.dimension or index["distanceMetric"] != "cosine":
        raise RuntimeError("The existing index is not a 384-dimension cosine index.")


def provision_endpoint(
    sagemaker: Any,  # noqa: ANN401
    state: dict[str, Any],
    role_arn: str = "",
    image_uri: str = "",
    revision: str = "",
    wait: bool = True,
) -> str:
    """Reuse the named endpoint or create a serverless one the lab owns."""
    if _exists(sagemaker.describe_endpoint, EndpointName=ENDPOINT):
        return "existing"
    if not (role_arn and image_uri and revision):
        raise RuntimeError(
            "Set the approved SageMaker role, region-specific TEI CPU image and "
            "pinned model revision before creating the endpoint."
        )
    created: list[str] = state["created"]
    sagemaker.create_model(
        ModelName=MODEL,
        ExecutionRoleArn=role_arn,
        PrimaryContainer={
            "Image": image_uri,
            "Environment": {"HF_MODEL_ID": MODEL_ID, "REVISION": revision},
        },
    )
    created.append("model")
    save_state(state)
    sagemaker.create_endpoint_config(
        EndpointConfigName=CONFIG,
        ProductionVariants=[
            {
                "VariantName": "default",
                "ModelName": MODEL,
                "ServerlessConfig": {"MemorySizeInMB": 3072, "MaxConcurrency": 2},
            }
        ],
    )
    created.append("endpoint_config")
    save_state(state)
    sagemaker.create_endpoint(EndpointName=ENDPOINT, EndpointConfigName=CONFIG)
    created.append("endpoint")
    save_state(state)
    if wait:
        sagemaker.get_waiter("endpoint_in_service").wait(
            EndpointName=ENDPOINT, WaiterConfig={"Delay": 30, "MaxAttempts": 60}
        )
    return "created"


def check_embedding(memory: CustomerMemory) -> int:
    """Embed a sentence and return its length, failing on a token-level or wrong-sized result."""
    return len(memory.embed("A water-damage claim on a laptop."))


def point_agent_at_memory(
    config: MemoryConfig, env_file: Path, state: dict[str, Any], set_key: Any  # noqa: ANN401
) -> None:
    """Write the five memory settings to .env, remembering what they replaced."""
    from dotenv import dotenv_values  # noqa: PLC0415

    old = dotenv_values(env_file)
    values = (
        config.object_bucket,
        config.vector_bucket,
        config.index,
        config.endpoint,
        str(config.dimension),
    )
    for name, value in zip(SETTINGS, values, strict=True):
        state["env"].setdefault(name, old.get(name))
        set_key(env_file, name, value, quote_mode="never")
    save_state(state)


def restore_env(env_file: Path, state: dict[str, Any], set_key: Any, unset_key: Any) -> None:  # noqa: ANN401
    """Put back the values .env had before the lab, or remove the ones it added."""
    for name, old in state["env"].items():
        if old is None:
            unset_key(env_file, name)
        else:
            set_key(env_file, name, old, quote_mode="never")
    state["env"] = {}
    save_state(state)


def show_saved(
    s3: Any,
    config: MemoryConfig,
    customer_id: str,
    claim_id: str,
    *,
    memory: CustomerMemory | None = None,
) -> dict[str, Any]:  # noqa: ANN401
    """Read the current verified memory, or a legacy object without an authority."""
    if memory is not None:
        return memory.read_current(customer_id, claim_id)
    key = f"customers/{customer_id}/claim/{claim_id}.json"
    body = s3.get_object(Bucket=config.object_bucket, Key=key)["Body"].read()
    return json.loads(body)


def _empty_bucket(s3: Any, bucket: str) -> None:  # noqa: ANN401
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket):
        for item in page.get("Contents", []):
            s3.delete_object(Bucket=bucket, Key=item["Key"])


def _empty_index(vectors: Any, config: MemoryConfig) -> None:  # noqa: ANN401
    for page in vectors.get_paginator("list_vectors").paginate(
        vectorBucketName=config.vector_bucket, indexName=config.index
    ):
        keys = [vector["key"] for vector in page.get("vectors", [])]
        if keys:
            vectors.delete_vectors(
                vectorBucketName=config.vector_bucket, indexName=config.index, keys=keys
            )


def teardown(
    clients: dict[str, Any], config: MemoryConfig, state: dict[str, Any], wait: bool = True
) -> list[str]:
    """Delete only what the lab created, endpoint first because it bills by the hour."""
    created: list[str] = state["created"]
    sagemaker, s3, vectors = clients["sagemaker"], clients["s3"], clients["s3vectors"]
    deleted: list[str] = []
    if "endpoint" in created:
        sagemaker.delete_endpoint(EndpointName=ENDPOINT)
        while wait and _exists(sagemaker.describe_endpoint, EndpointName=ENDPOINT):
            time.sleep(10)
        deleted.append("endpoint")
    if "endpoint_config" in created:
        sagemaker.delete_endpoint_config(EndpointConfigName=CONFIG)
        deleted.append("endpoint_config")
    if "model" in created:
        sagemaker.delete_model(ModelName=MODEL)
        deleted.append("model")
    if "index" in created:
        _empty_index(vectors, config)
        vectors.delete_index(vectorBucketName=config.vector_bucket, indexName=config.index)
        deleted.append("index")
    if "vector_bucket" in created:
        vectors.delete_vector_bucket(vectorBucketName=config.vector_bucket)
        deleted.append("vector_bucket")
    if "bucket" in created:
        _empty_bucket(s3, config.object_bucket)
        s3.delete_bucket(Bucket=config.object_bucket)
        deleted.append("bucket")
    state["created"] = [item for item in created if item not in deleted]
    save_state(state)
    return deleted
