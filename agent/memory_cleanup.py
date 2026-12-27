"""Delete only the reset generations recorded by the backend outbox."""

from collections.abc import Callable
from typing import Any

from botocore.exceptions import ClientError

from agent.item_memory import ItemMemory
from agent.memory import CustomerMemory, _identifier

DELETE_BATCH = 1000
VECTOR_BATCH = 500
LIST_PAGE = 500
OBJECT_KEY_PARTS = 2


def _delete_objects(s3: Any, bucket: str, objects: list[dict[str, str]]) -> None:
    for start in range(0, len(objects), DELETE_BATCH):
        response = s3.delete_objects(
            Bucket=bucket,
            Delete={
                "Objects": objects[start : start + DELETE_BATCH],
                "Quiet": True,
            },
        )
        if response.get("Errors"):
            raise RuntimeError("S3 did not delete every requested memory version.")


def _delete_matching_versions(
    s3: Any, bucket: str, prefix: str, matches: Callable[[str], bool]
) -> None:
    request: dict[str, Any] = {"Bucket": bucket, "Prefix": prefix, "MaxKeys": 1000}
    markers: set[tuple[str, str]] = set()
    objects: list[dict[str, str]] = []
    while True:
        page = s3.list_object_versions(**request)
        objects.extend(
            {"Key": entry["Key"], "VersionId": entry["VersionId"]}
            for kind in ("Versions", "DeleteMarkers")
            for entry in page.get(kind, [])
            if matches(str(entry["Key"]))
        )
        if not page.get("IsTruncated"):
            break
        key_marker = page.get("NextKeyMarker")
        version_marker = page.get("NextVersionIdMarker")
        if not key_marker:
            raise RuntimeError("S3 returned an incomplete version page.")
        marker = (str(key_marker), str(version_marker or ""))
        if marker in markers:
            raise RuntimeError("S3 repeated a version page.")
        markers.add(marker)
        request["KeyMarker"] = key_marker
        if version_marker is not None:
            request["VersionIdMarker"] = version_marker
        else:
            request.pop("VersionIdMarker", None)
    _delete_objects(s3, bucket, objects)


def _delete_vectors(
    vectors: Any,
    vector_bucket: str,
    index: str,
    matches: Callable[[dict[str, Any]], bool],
) -> None:
    request: dict[str, Any] = {
        "vectorBucketName": vector_bucket,
        "indexName": index,
        "maxResults": LIST_PAGE,
        "returnMetadata": True,
    }
    keys: list[str] = []
    seen_tokens: set[str] = set()
    while True:
        page = vectors.list_vectors(**request)
        for vector in page.get("vectors", []):
            metadata = vector.get("metadata")
            if isinstance(metadata, dict) and matches(metadata):
                key = vector.get("key")
                if not isinstance(key, str) or not key:
                    raise RuntimeError("S3 Vectors returned a vector without a key.")
                keys.append(key)
        token = page.get("nextToken")
        if not token:
            break
        if token in seen_tokens:
            raise RuntimeError("S3 Vectors repeated a list page.")
        seen_tokens.add(token)
        request["nextToken"] = token

    for start in range(0, len(keys), VECTOR_BATCH):
        vectors.delete_vectors(
            vectorBucketName=vector_bucket,
            indexName=index,
            keys=keys[start : start + VECTOR_BATCH],
        )


def _summary_cleanup(
    memory: CustomerMemory,
    customer_id: str,
    claim_id: str,
    task_ids: list[str],
) -> None:
    customer_id = _identifier(customer_id)
    claim_id = _identifier(claim_id)
    selected = {_identifier(task_id) for task_id in task_ids}
    claim_prefix = f"customers/{customer_id}/claim/{claim_id}/"
    legacy_key = memory._legacy_key(customer_id, claim_id)
    allowed_keys = {f"{claim_prefix}{task_id}.json" for task_id in selected}
    allowed_keys.add(legacy_key)
    _delete_matching_versions(
        memory.s3,
        memory.config.object_bucket,
        claim_prefix,
        allowed_keys.__contains__,
    )
    _delete_matching_versions(
        memory.s3,
        memory.config.object_bucket,
        legacy_key,
        lambda key: key == legacy_key,
    )
    _delete_vectors(
        memory.vectors,
        memory.config.vector_bucket,
        memory.config.index,
        lambda metadata: (
            metadata.get("customer_id") == customer_id
            and metadata.get("claim_id") == claim_id
            and (metadata.get("task_id") in selected or metadata.get("task_id") is None)
        ),
    )


def _read_version(s3: Any, bucket: str, key: str, version_id: str) -> dict[str, Any]:
    result = s3.get_object(Bucket=bucket, Key=key, VersionId=version_id)
    record = result["Body"].read()
    import json  # noqa: PLC0415

    value = json.loads(record)
    if not isinstance(value, dict):
        raise ValueError("A claim-item memory object is invalid.")
    return value


def _item_revision(
    record: dict[str, Any], revisions: dict[str, int | None]
) -> int | None:
    version = record.get("version")
    expected = revisions.get(version) if isinstance(version, str) else None
    revision = record.get("revision")
    if isinstance(revision, int) and not isinstance(revision, bool):
        if expected is not None and revision != expected:
            raise ValueError("An item object does not match its manifest revision.")
        return revision
    return expected


def _list_item_versions(
    s3: Any, bucket: str, prefix: str
) -> dict[str, list[dict[str, Any]]]:
    request: dict[str, Any] = {
        "Bucket": bucket,
        "Prefix": prefix,
        "MaxKeys": 1000,
    }
    versions_by_key: dict[str, list[dict[str, Any]]] = {}
    markers: set[tuple[str, str]] = set()
    while True:
        page = s3.list_object_versions(**request)
        for kind in ("Versions", "DeleteMarkers"):
            for entry in page.get(kind, []):
                versions_by_key.setdefault(str(entry["Key"]), []).append(
                    {"kind": kind, **entry}
                )
        if not page.get("IsTruncated"):
            break
        key_marker = page.get("NextKeyMarker")
        version_marker = page.get("NextVersionIdMarker")
        if not key_marker:
            raise RuntimeError("S3 returned an incomplete item version page.")
        marker = (str(key_marker), str(version_marker or ""))
        if marker in markers:
            raise RuntimeError("S3 repeated an item version page.")
        markers.add(marker)
        request["KeyMarker"] = key_marker
        if version_marker is not None:
            request["VersionIdMarker"] = version_marker
        else:
            request.pop("VersionIdMarker", None)
    return versions_by_key


def _item_manifest_history(
    items: ItemMemory,
    manifest_key: str,
    versions: dict[str, list[dict[str, Any]]],
) -> tuple[dict[str, int | None], list[tuple[dict[str, Any], Any]]]:
    manifest_entries = [
        entry for entry in versions.get(manifest_key, []) if entry["kind"] == "Versions"
    ]
    manifest_records: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for entry in manifest_entries:
        record = _read_version(
            items.s3,
            items.config.memory.object_bucket,
            manifest_key,
            str(entry["VersionId"]),
        )
        manifest_records.append((entry, record))

    manifest_revisions: dict[str, int | None] = {}
    for _, record in manifest_records:
        version = record.get("version")
        revision = record.get("revision")
        if isinstance(version, str):
            manifest_revisions[version] = (
                revision
                if isinstance(revision, int) and not isinstance(revision, bool)
                else None
            )
    manifest_versions = [
        (entry, record.get("revision")) for entry, record in manifest_records
    ]
    return manifest_revisions, manifest_versions


def _manifest_deletions(
    manifest_key: str,
    versions: dict[str, list[dict[str, Any]]],
    manifest_versions: list[tuple[dict[str, Any], Any]],
    reset_revision: int,
) -> list[dict[str, str]]:
    has_newer_manifest = any(
        isinstance(revision, int)
        and not isinstance(revision, bool)
        and revision > reset_revision
        for _, revision in manifest_versions
    )
    if has_newer_manifest:
        if any(
            not isinstance(revision, int) or isinstance(revision, bool)
            for _, revision in manifest_versions
        ) or any(
            entry["kind"] == "DeleteMarkers" for entry in versions.get(manifest_key, [])
        ):
            raise RuntimeError("An item manifest version cannot be safely identified.")
        return [
            {"Key": manifest_key, "VersionId": str(entry["VersionId"])}
            for entry, revision in manifest_versions
            if revision <= reset_revision
        ]
    return [
        {"Key": manifest_key, "VersionId": str(entry["VersionId"])}
        for entry in versions.get(manifest_key, [])
    ]


def _item_object_deletions(
    items: ItemMemory,
    versions: dict[str, list[dict[str, Any]]],
    manifest_key: str,
    manifest_revisions: dict[str, int | None],
    reset_revision: int,
) -> list[dict[str, str]]:
    deletions: list[dict[str, str]] = []
    for key, entries in versions.items():
        if key == manifest_key:
            continue
        revision_values: list[int | None] = []
        for entry in entries:
            if entry["kind"] == "DeleteMarkers":
                revision_values.append(None)
                continue
            record = _read_version(
                items.s3,
                items.config.memory.object_bucket,
                key,
                str(entry["VersionId"]),
            )
            revision_values.append(_item_revision(record, manifest_revisions))
        newer = any(
            revision is not None and revision > reset_revision
            for revision in revision_values
        )
        if newer:
            if any(revision is None for revision in revision_values) or any(
                entry["kind"] == "DeleteMarkers" for entry in entries
            ):
                raise RuntimeError(
                    "An item snapshot version cannot be safely identified."
                )
            for entry, revision in zip(entries, revision_values, strict=True):
                if revision is not None and revision <= reset_revision:
                    deletions.append({"Key": key, "VersionId": str(entry["VersionId"])})
        else:
            deletions.extend(
                {"Key": key, "VersionId": str(entry["VersionId"])} for entry in entries
            )
    return deletions


def _item_cleanup(
    items: ItemMemory, customer_id: str, claim_id: str, reset_revision: int
) -> None:
    customer_id = _identifier(customer_id)
    claim_id = _identifier(claim_id)
    prefix = f"{items.prefix(customer_id, claim_id)}/"
    manifest_key = f"{prefix}manifest.json"
    versions = _list_item_versions(items.s3, items.config.memory.object_bucket, prefix)
    manifest_revisions, manifest_versions = _item_manifest_history(
        items, manifest_key, versions
    )
    deletions = _manifest_deletions(
        manifest_key, versions, manifest_versions, reset_revision
    )
    deletions.extend(
        _item_object_deletions(
            items, versions, manifest_key, manifest_revisions, reset_revision
        )
    )
    _delete_objects(items.s3, items.config.memory.object_bucket, deletions)
    _delete_vectors(
        items.vectors,
        items.config.memory.vector_bucket,
        items.config.index,
        lambda metadata: _matches_item_vector(
            metadata,
            customer_id,
            claim_id,
            reset_revision,
            manifest_revisions,
        ),
    )


def _matches_item_vector(
    metadata: dict[str, Any],
    customer_id: str,
    claim_id: str,
    reset_revision: int,
    manifest_revisions: dict[str, int | None],
) -> bool:
    if (
        metadata.get("customer_id") != customer_id
        or metadata.get("claim_id") != claim_id
    ):
        return False
    revision = metadata.get("revision")
    if isinstance(revision, int) and not isinstance(revision, bool):
        return revision <= reset_revision
    object_key = metadata.get("object_key")
    if not isinstance(object_key, str):
        raise ValueError("An item vector has no object key for cleanup.")
    prefix = f"customers/{customer_id}/items/{claim_id}/"
    if not object_key.startswith(prefix):
        raise ValueError("An item vector points outside its claim.")
    parts = object_key.removeprefix(prefix).split("/", maxsplit=1)
    if len(parts) != OBJECT_KEY_PARTS or not parts[1].endswith(".json"):
        raise ValueError("An item vector has an invalid object key.")
    version = parts[0]
    revision = manifest_revisions.get(version)
    if revision is None:
        raise ValueError("An item vector generation cannot be safely identified.")
    return revision <= reset_revision


def cleanup_task(
    memory: CustomerMemory,
    items: ItemMemory | None,
    task: dict[str, Any],
) -> None:
    """Remove only artifacts that belong to one reset generation."""
    customer_id = str(task["customer_id"])
    claim_id = str(task["claim_id"])
    task_ids = task.get("summary_task_ids")
    if not isinstance(task_ids, list) or not all(
        isinstance(task_id, str) for task_id in task_ids
    ):
        raise RuntimeError("Summary generation metadata is unavailable.")
    _summary_cleanup(
        memory,
        customer_id,
        claim_id,
        task_ids,
    )
    revision = task.get("item_revision")
    if revision is not None:
        if items is None:
            raise RuntimeError("Item-memory cleanup requires its configured index.")
        _item_cleanup(items, customer_id, claim_id, int(revision))


def safe_cleanup_error(error: Exception) -> str:
    """Return a short cleanup failure label without response or customer data."""
    if isinstance(error, ClientError):
        code = error.response.get("Error", {}).get("Code")
        if isinstance(code, str) and code.replace("_", "").isalnum():
            return f"ClientError: {code}"
    return type(error).__name__
