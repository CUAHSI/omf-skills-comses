#!/usr/bin/env python3
"""Maintained HydroShare ModelProgram/ModelInstance collector (CAM-1490, CAM-1493).

Collects resource-level and aggregation-level metadata anonymously and
read-only through the public hsclient interface, and writes one source
snapshot JSON. No model content is downloaded. Nested aggregations (for
example inside a FileSet) are included once each. Creator and contributor
contact details (email, phone, address) are not stored. See
skills/fair/assets/hydroshare-assessment-process.md for the workflow this
command supports, and skills/fair/scripts/hydroshare_map.py for the paired
offline mapper.

Usage:
    python3 hydroshare_collect.py <resource-url-or-id> --out snapshot.json

Exit status: 0 complete and in scope; 1 bad input or hsclient unavailable
(no snapshot written); 2 collection incomplete (snapshot written with the
recorded errors); 3 complete but no ModelProgram or ModelInstance aggregation.
"""

from __future__ import annotations

import argparse
import importlib.metadata
import json
import re
import sys
from datetime import datetime, timezone
from typing import Any

# Aggregation types that qualify a resource for software CodeMeta mapping.
IN_SCOPE_TYPES = {"ModelProgram", "ModelInstance"}

RESOURCE_ID_RE = re.compile(r"[0-9a-f]{32}")


class CollectionError(Exception):
    """Raised when collection cannot proceed at all (for example, hsclient missing)."""


def extract_resource_id(resource_url_or_id: str) -> str:
    candidate = resource_url_or_id.strip().rstrip("/")
    last_segment = candidate.split("/")[-1]
    match = RESOURCE_ID_RE.search(last_segment) or RESOURCE_ID_RE.search(candidate)
    if not match:
        raise ValueError(f"Could not find a 32-character resource id in {resource_url_or_id!r}")
    return match.group(0)


def _aggregation_type_name(agg_metadata: Any) -> str:
    type_value = agg_metadata.type
    return getattr(type_value, "value", None) or str(type_value)


PERSONAL_CONTACT_FIELDS = ("email", "phone", "address")


def _metadata_to_dict(metadata: Any) -> dict:
    """Return JSON-compatible metadata; an unserializable value is a collection error."""
    # hsmodels metadata objects are pydantic v2 models whose default dump keeps
    # AnyUrl/date objects, so request JSON mode. Test fakes may expose only dict().
    if hasattr(metadata, "model_dump"):
        data = metadata.model_dump(mode="json", by_alias=False)
    elif hasattr(metadata, "dict"):
        data = metadata.dict(by_alias=False)
    else:
        data = dict(metadata)
    return json.loads(json.dumps(data))


def _without_contact_details(metadata: dict) -> dict:
    for role in ("creators", "contributors"):
        for person in metadata.get(role) or []:
            if isinstance(person, dict):
                for field in PERSONAL_CONTACT_FIELDS:
                    person.pop(field, None)
    return metadata


def _walk_aggregations(container: Any, scope: str, parent_url: str | None, seen: set, errors: list) -> list:
    """Return (aggregation, metadata dict, type name, parent url) for each aggregation, nested ones included once."""
    try:
        children = list(container.aggregations())
    except Exception as exc:  # noqa: BLE001 - collection boundary, report and continue
        errors.append({"scope": scope, "message": str(exc)})
        return []

    found = []
    for agg in children:
        try:
            type_name = _aggregation_type_name(agg.metadata)
            metadata = _metadata_to_dict(agg.metadata)
        except Exception as exc:  # noqa: BLE001
            errors.append({"scope": f"{scope}.metadata", "message": str(exc)})
            continue
        url = metadata.get("url")
        if url and url in seen:
            continue
        if url:
            seen.add(url)
        found.append((agg, metadata, type_name, parent_url))
        if hasattr(agg, "aggregations"):
            found.extend(_walk_aggregations(agg, f"aggregations[{url}]", url, seen, errors))
    return found


def build_snapshot(
    resource: Any,
    *,
    hsclient_version: str = "unknown",
    hsmodels_version: str = "unknown",
) -> dict:
    """Collect one source snapshot from an already-opened resource handle.

    `resource` is any object exposing the public hsclient Resource interface
    (`.metadata`, `.system_metadata()`, `.files()`, `.aggregations()`), each
    aggregation exposing the same `.metadata`/`.files()` shape. Tests inject
    fakes at this boundary instead of a live hsclient connection.
    """
    errors: list[dict] = []

    global_metadata: dict = {}
    global_system_metadata: dict = {}
    global_files: list = []
    try:
        global_metadata = _without_contact_details(_metadata_to_dict(resource.metadata))
    except Exception as exc:  # noqa: BLE001 - collection boundary, report and continue
        errors.append({"scope": "global.metadata", "message": str(exc)})
    try:
        global_system_metadata = json.loads(json.dumps(resource.system_metadata()))
    except Exception as exc:  # noqa: BLE001
        errors.append({"scope": "global.system_metadata", "message": str(exc)})
    try:
        global_files = [str(f) for f in resource.files()]
    except Exception as exc:  # noqa: BLE001
        errors.append({"scope": "global.files", "message": str(exc)})

    aggregations: list = []
    other_aggregations: list = []
    type_counts: dict = {}
    found = _walk_aggregations(resource, "aggregations", None, set(), errors)

    for agg, agg_metadata, type_name, parent_url in found:
        type_counts[type_name] = type_counts.get(type_name, 0) + 1

        if type_name not in IN_SCOPE_TYPES:
            other_aggregations.append(
                {"url": agg_metadata.get("url"), "type": type_name, "title": agg_metadata.get("title")}
            )
            continue

        try:
            agg_files = [str(f) for f in agg.files()]
        except Exception as exc:  # noqa: BLE001
            errors.append({"scope": f"aggregation[{type_name}].files", "message": str(exc)})
            continue

        aggregations.append(
            {
                "url": agg_metadata.get("url"),
                "type": type_name,
                "parent": parent_url,
                "metadata": agg_metadata,
                "files": agg_files,
            }
        )

    in_scope: bool | None = any(t in IN_SCOPE_TYPES for t in type_counts)
    if not in_scope and any(e["scope"].startswith("aggregation") for e in errors):
        # An unreadable aggregation listing cannot establish that no model aggregation exists.
        in_scope = None

    return {
        "retrieved_at": datetime.now(timezone.utc).isoformat(),
        "versions": {"hsclient": hsclient_version, "hsmodels": hsmodels_version},
        "scope_gate": {
            "aggregation_count": len(found),
            "type_counts": type_counts,
            "in_scope": in_scope,
        },
        "global": {
            "metadata": global_metadata,
            "system_metadata": global_system_metadata,
            "files": global_files,
        },
        "aggregations": aggregations,
        "other_aggregations": other_aggregations,
        # Blank/absent optional fields above are missing evidence, not errors.
        # Only request/access/parsing failures populate "errors".
        "collection": {
            "status": "failed" if errors else "complete",
            "errors": errors,
        },
    }


class _UnopenedResource:
    """Stands in for a resource that could not be opened, so every scope records the failure."""

    def __init__(self, error: Exception):
        self._error = error

    def _fail(self, *args, **kwargs):
        raise self._error

    metadata = property(_fail)
    system_metadata = files = aggregations = _fail


def _hsclient_class():
    try:
        from hsclient import HydroShare  # type: ignore
    except ImportError as exc:  # pragma: no cover - exercised only without hsclient installed
        raise CollectionError(
            "hsclient is not installed. Install it (`pip install hsclient`) to collect from "
            "a live HydroShare resource; offline mapping does not need it."
        ) from exc
    return HydroShare


def _installed_version(module_name: str) -> str:
    """Report the version of the module actually imported, falling back to package metadata."""
    try:
        module = __import__(module_name)
    except ImportError:
        return "unknown"
    version = getattr(module, "__version__", None)
    if version:
        return str(version)
    try:
        return importlib.metadata.version(module_name)
    except importlib.metadata.PackageNotFoundError:
        return "unknown"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Collect a HydroShare resource snapshot anonymously and read-only."
    )
    parser.add_argument("resource", help="HydroShare resource URL or 32-character resource id")
    parser.add_argument("--out", required=True, help="Path to write the snapshot JSON")
    args = parser.parse_args(argv)

    try:
        resource_id = extract_resource_id(args.resource)
        HydroShare = _hsclient_class()
    except (ValueError, CollectionError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    versions = {
        "hsclient_version": _installed_version("hsclient"),
        "hsmodels_version": _installed_version("hsmodels"),
    }
    try:
        resource = HydroShare().resource(resource_id)
    except Exception as exc:  # noqa: BLE001 - access denial or request failure is recorded, not raised
        snapshot = build_snapshot(_UnopenedResource(exc), **versions)
        snapshot["collection"]["errors"] = [{"scope": "resource.open", "message": str(exc)}]
    else:
        snapshot = build_snapshot(resource, **versions)
    snapshot["resource_id"] = resource_id

    text = json.dumps(snapshot, indent=2, sort_keys=True)
    with open(args.out, "w", encoding="utf-8") as fh:
        fh.write(text)

    if snapshot["collection"]["status"] != "complete":
        print(f"error: collection incomplete; recorded errors are in {args.out}. Do not map or assess it.", file=sys.stderr)
        return 2

    if not snapshot["scope_gate"]["in_scope"]:
        print(
            "No ModelProgram or ModelInstance aggregation found. "
            f"Observed types: {snapshot['scope_gate']['type_counts']}",
            file=sys.stderr,
        )
        return 3

    print(f"Collected snapshot written to {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
