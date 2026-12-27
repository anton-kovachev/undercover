"""Separate, customer-scoped storage for claimed items."""

import json
import math
import os
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from botocore.exceptions import ClientError
from pydantic import BaseModel, ConfigDict, Field

from agent.api import BackendApi
from agent.aws import aws_region
from agent.memory import (
    NOT_FOUND,
    CustomerMemory,
    MemoryConfig,
    MemoryConfigError,
    _digest,
    _identifier,
    config_from_env,
)

ITEM_INDEX = "UNDERCOVER_ITEM_MEMORY_INDEX"
SEARCH_LIMIT = 20
SEARCH_TOP_K = 100
SEARCH_MAX_PAGES = 3


@dataclass(frozen=True)
class ItemMemoryConfig:
    """The existing memory resources and a distinct item index."""

    memory: MemoryConfig
    index: str

    def __post_init__(self) -> None:
        if not self.index or self.index == self.memory.index:
            raise MemoryConfigError("Item memory needs a separate vector index.")


def item_config_from_env() -> ItemMemoryConfig | None:
    """Read item settings without changing summary-only configuration."""
    index = os.getenv(ITEM_INDEX, "")
    if not index:
        return None
    memory = config_from_env()
    if memory is None:
        raise MemoryConfigError("Item memory requires all summary memory settings.")
    return ItemMemoryConfig(memory, index)


class ClaimedItem(BaseModel):
    """The item fields available on a claim."""

    model_config = ConfigDict(extra="forbid")

    description: str = Field(min_length=1)
    category: str = Field(min_length=1)
    amount: float = Field(ge=0, allow_inf_nan=False)


class ItemMatch(ClaimedItem):
    """A verified earlier claim item."""

    claim_id: str
    position: int


class ItemSearchResult(BaseModel):
    """Bounded approximate matches; even an untruncated search may miss items."""

    matches: list[ItemMatch]
    approximate: bool = True
    truncated: bool


@dataclass(frozen=True)
class ItemSearchOptions:
    """Optional category, claimed-amount and result bounds."""

    category: str = ""
    minimum: float | None = None
    maximum: float | None = None
    limit: int = 5

    def __post_init__(self) -> None:
        if (
            (
                self.minimum is not None
                and (not math.isfinite(self.minimum) or self.minimum < 0)
            )
            or (
                self.maximum is not None
                and (not math.isfinite(self.maximum) or self.maximum < 0)
            )
            or (
                self.minimum is not None
                and self.maximum is not None
                and self.maximum < self.minimum
            )
            or not 1 <= self.limit <= SEARCH_LIMIT
        ):
            raise ValueError("A valid amount range and result limit are required.")

    def filters(self, customer_id: str) -> list[dict[str, Any]]:
        """Build the metadata constraints for the vector query."""
        filters: list[dict[str, Any]] = [{"customer_id": customer_id}]
        amount: dict[str, float] = {}
        if self.minimum is not None:
            amount["$gte"] = self.minimum
        if self.maximum is not None:
            amount["$lte"] = self.maximum
        if amount:
            filters.append({"amount": amount})
        if self.category:
            filters.append({"category": self.category})
        return filters

    def accepts(self, match: ItemMatch) -> bool:
        """Check returned results against the requested constraints."""
        return not (
            (self.category and match.category != self.category)
            or (self.minimum is not None and match.amount < self.minimum)
            or (self.maximum is not None and match.amount > self.maximum)
        )


def _encoded(value: object) -> bytes:
    return json.dumps(
        value, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def _before_write(callback: Callable[[], None] | None) -> None:
    if callback is not None:
        callback()


class ItemMemory:
    """Write immutable item snapshots and publish them with an S3 condition."""

    def __init__(
        self,
        config: ItemMemoryConfig,
        s3: Any,
        vectors: Any,
        runtime: Any,
        api: BackendApi | None = None,
    ) -> None:
        self.config = config
        self.s3 = s3
        self.vectors = vectors
        self.api = api
        self.embedding = CustomerMemory(config.memory, s3, vectors, runtime)

    @staticmethod
    def prefix(customer_id: str, claim_id: str) -> str:
        """Return the dedicated prefix for one customer's claim items."""
        return f"customers/{_identifier(customer_id)}/items/{_identifier(claim_id)}"

    def _manifest(self, key: str) -> tuple[dict[str, Any] | None, str | None]:
        try:
            result = self.s3.get_object(
                Bucket=self.config.memory.object_bucket, Key=key
            )
        except ClientError as error:
            if error.response["Error"]["Code"] in NOT_FOUND:
                return None, None
            raise
        value = json.loads(result["Body"].read())
        if not isinstance(value, dict):
            raise ValueError("Invalid item memory manifest.")
        return value, str(result["ETag"])

    def _remove_retired(
        self,
        prefix: str,
        manifest: dict[str, Any],
        before_write: Callable[[], None] | None = None,
    ) -> None:
        retired = manifest.get("retired")
        if retired is None:
            return
        if not isinstance(retired, dict):
            raise ValueError("Invalid retired item snapshot.")
        version, count = retired.get("version"), retired.get("count")
        if (
            not isinstance(version, str)
            or not version.isalnum()
            or isinstance(count, bool)
            or not isinstance(count, int)
            or count < 0
        ):
            raise ValueError("Invalid retired item snapshot.")
        keys = [f"{prefix}/{version}/{position}.json" for position in range(count)]
        for start in range(0, len(keys), 500):
            _before_write(before_write)
            self.vectors.delete_vectors(
                vectorBucketName=self.config.memory.vector_bucket,
                indexName=self.config.index,
                keys=[_digest(key) for key in keys[start : start + 500]],
            )
        for key in keys:
            _before_write(before_write)
            self.s3.delete_object(Bucket=self.config.memory.object_bucket, Key=key)

    @staticmethod
    def _item_match(metadata: dict[str, Any], record: object) -> ItemMatch:
        if not isinstance(record, dict) or any(
            record.get(field) != metadata.get(field)
            for field in (
                "customer_id",
                "claim_id",
                "position",
                "version",
                "category",
                "amount",
            )
        ):
            raise ValueError("Item object does not match vector metadata.")
        if metadata.get("record_hash") != _digest(_encoded(record).decode("utf-8")):
            raise ValueError("Item object does not match its indexed version.")
        return ItemMatch.model_validate(
            {field: record.get(field) for field in ItemMatch.model_fields}
        )

    def verified(  # noqa: C901, PLR0912
        self, metadata: dict[str, Any], customer_id: str, exclude_claim: str
    ) -> ItemMatch | None:
        """Verify the customer, current snapshot and authoritative item object."""
        if metadata.get("customer_id") != customer_id:
            raise ValueError("Item vector belongs to another customer.")
        claim_id, version, position = (
            metadata.get("claim_id"),
            metadata.get("version"),
            metadata.get("position"),
        )
        if (
            not isinstance(claim_id, str)
            or not isinstance(version, str)
            or not version.isalnum()
            or isinstance(position, bool)
            or not isinstance(position, int)
            or position < 0
        ):
            raise ValueError("Invalid item vector metadata.")
        if claim_id == exclude_claim:
            return None
        prefix = self.prefix(customer_id, claim_id)
        key = f"{prefix}/{version}/{position}.json"
        if metadata.get("object_key") != key:
            raise ValueError("Invalid item object key.")
        manifest, _ = self._manifest(f"{prefix}/manifest.json")
        if manifest is None or manifest.get("version") != version:
            return None
        if self.api is None:
            raise RuntimeError(
                "Item search requires the backend publication authority."
            )
        current = self.api.current_item_memory_task(claim_id)
        if current is None or current.get("revision") != manifest.get("revision"):
            return None
        if current.get("customer_id") != customer_id:
            raise ValueError("Item task does not match its customer.")
        expected_hash = _digest(_encoded(current["items"]).decode("utf-8"))
        if manifest.get("content_hash") != expected_hash:
            return None
        if (
            manifest.get("customer_id") != customer_id
            or manifest.get("claim_id") != claim_id
            or not isinstance(manifest.get("count"), int)
            or manifest["count"] != len(current["items"])
            or position >= manifest["count"]
        ):
            raise ValueError("Invalid item memory manifest.")
        try:
            response = self.s3.get_object(
                Bucket=self.config.memory.object_bucket, Key=key
            )
        except ClientError as error:
            if error.response["Error"]["Code"] in NOT_FOUND:
                return None
            raise
        match = self._item_match(metadata, json.loads(response["Body"].read()))
        expected = ClaimedItem.model_validate(current["items"][position])
        if (
            match.model_dump(include=set(ClaimedItem.model_fields))
            != expected.model_dump()
        ):
            raise ValueError("Item object does not match the published snapshot.")
        return match

    def search(
        self,
        customer_id: str,
        query: str,
        exclude_claim: str,
        options: ItemSearchOptions | None = None,
    ) -> ItemSearchResult:
        """Find bounded, verified item matches for one customer."""
        if self.api is None:
            raise RuntimeError(
                "Item search requires the backend publication authority."
            )
        _identifier(customer_id)
        _identifier(exclude_claim)
        if not query.strip():
            raise ValueError("A search query is required.")
        options = options or ItemSearchOptions()
        request: dict[str, Any] = {
            "vectorBucketName": self.config.memory.vector_bucket,
            "indexName": self.config.index,
            "topK": SEARCH_TOP_K,
            "queryVector": {"float32": self.embedding.embed(query)},
            "filter": {"$and": options.filters(customer_id)},
            "returnMetadata": True,
        }
        return self._search_results(request, customer_id, exclude_claim, options)

    def _search_results(
        self,
        request: dict[str, Any],
        customer_id: str,
        exclude_claim: str,
        options: ItemSearchOptions,
    ) -> ItemSearchResult:
        matches: list[ItemMatch] = []
        seen: set[tuple[str, int]] = set()
        truncated = False
        for _ in range(SEARCH_MAX_PAGES):
            response = self.vectors.query_vectors(**request)
            vectors = response.get("vectors", [])
            for vector in vectors:
                match = self.verified(
                    vector.get("metadata", {}), customer_id, exclude_claim
                )
                if match is None:
                    continue
                if not options.accepts(match):
                    raise ValueError("Item vector does not match the query filters.")
                identity = (match.claim_id, match.position)
                if identity not in seen:
                    seen.add(identity)
                    matches.append(match)
                    if len(matches) > options.limit:
                        return ItemSearchResult(
                            matches=matches[: options.limit], truncated=True
                        )
            token = response.get("nextToken")
            if not token:
                truncated = len(vectors) >= SEARCH_TOP_K
                break
            request["nextToken"] = token
        else:
            truncated = True
        return ItemSearchResult(matches=matches, truncated=truncated)

    @staticmethod
    def _existing_snapshot(
        previous: dict[str, Any], revision: int | None, content_hash: str
    ) -> bool:
        current_revision = previous.get("revision")
        if revision is not None and isinstance(current_revision, int):
            if current_revision > revision:
                return True
            if (
                current_revision == revision
                and previous.get("content_hash") != content_hash
            ):
                raise ValueError("An item snapshot revision cannot be changed.")
        return previous.get("content_hash") == content_hash

    def save(
        self,
        customer_id: str,
        claim_id: str,
        items: list[ClaimedItem],
        *,
        revision: int | None = None,
        before_write: Callable[[], None] | None = None,
    ) -> None:
        """Save every occurrence and publish the snapshot only after indexing."""
        prefix = self.prefix(customer_id, claim_id)
        data = [item.model_dump(mode="json") for item in items]
        if any(not math.isfinite(item.amount) for item in items):
            raise ValueError("Claimed amounts must be finite.")
        content_hash = _digest(_encoded(data).decode("utf-8"))
        manifest_key = f"{prefix}/manifest.json"
        previous, etag = self._manifest(manifest_key)
        if previous is not None:
            if (
                previous.get("customer_id") != customer_id
                or previous.get("claim_id") != claim_id
            ):
                raise ValueError("Item memory manifest does not match the claim.")
            self._remove_retired(prefix, previous, before_write)
            if self._existing_snapshot(previous, revision, content_hash):
                current_revision = previous.get("revision")
                if (
                    revision is not None
                    and revision != current_revision
                    and not (
                        isinstance(current_revision, int)
                        and current_revision > revision
                    )
                ):
                    previous["revision"] = revision
                    _before_write(before_write)
                    self.s3.put_object(
                        Bucket=self.config.memory.object_bucket,
                        Key=manifest_key,
                        Body=_encoded(previous),
                        ContentType="application/json",
                        IfMatch=etag,
                    )
                return

        version = uuid.uuid4().hex

        for position, item in enumerate(items):
            key = f"{prefix}/{version}/{position}.json"
            record = {
                "customer_id": customer_id,
                "claim_id": claim_id,
                "position": position,
                "version": version,
                **item.model_dump(mode="json"),
            }
            if revision is not None:
                record["revision"] = revision
            text = (
                f"Description: {item.description}; category: {item.category}; "
                f"claimed amount: {item.amount}"
            )
            _before_write(before_write)
            self.s3.put_object(
                Bucket=self.config.memory.object_bucket,
                Key=key,
                Body=_encoded(record),
                ContentType="application/json",
                IfNoneMatch="*",
            )
            embedding = self.embedding.embed(text)
            _before_write(before_write)
            self.vectors.put_vectors(
                vectorBucketName=self.config.memory.vector_bucket,
                indexName=self.config.index,
                vectors=[
                    {
                        "key": _digest(key),
                        "data": {"float32": embedding},
                        "metadata": {
                            "customer_id": customer_id,
                            "claim_id": claim_id,
                            "category": item.category,
                            "amount": item.amount,
                            "position": position,
                            "object_key": key,
                            "version": version,
                            "record_hash": _digest(_encoded(record).decode("utf-8")),
                            **({"revision": revision} if revision is not None else {}),
                        },
                    }
                ],
            )
        condition = {"IfMatch": etag} if etag else {"IfNoneMatch": "*"}
        manifest: dict[str, Any] = {
            "customer_id": customer_id,
            "claim_id": claim_id,
            "version": version,
            "content_hash": content_hash,
            "count": len(items),
        }
        if revision is not None:
            manifest["revision"] = revision
        _before_write(before_write)
        if previous is not None:
            manifest["retired"] = {
                "version": previous["version"],
                "count": previous["count"],
            }
        self.s3.put_object(
            Bucket=self.config.memory.object_bucket,
            Key=manifest_key,
            Body=_encoded(manifest),
            ContentType="application/json",
            **condition,
        )
        self._remove_retired(prefix, manifest, before_write)


def item_memory_from_env(api: BackendApi | None = None) -> ItemMemory | None:
    """Build the separately configured item store, or leave it disabled."""
    config = item_config_from_env()
    if config is None:
        return None
    import boto3  # noqa: PLC0415

    session = boto3.Session(region_name=aws_region())
    return ItemMemory(
        config,
        session.client("s3"),
        session.client("s3vectors"),
        session.client("sagemaker-runtime"),
        api,
    )
