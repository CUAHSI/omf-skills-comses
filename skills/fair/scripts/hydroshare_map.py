#!/usr/bin/env python3
"""Offline mapper from a HydroShare source snapshot to CodeMeta (CAM-1490, CAM-1491).

Reads a snapshot produced by hydroshare_collect.py (no network access) and
writes a standalone resource CodeMeta record plus one aggregation CodeMeta
record per ModelProgram aggregation, with a companion provenance report
identifying each mapped value's source scope, source field, and rule.

Aggregation records are enriched through an approved, field-specific parent
(resource) inheritance allowlist (CAM-1491): authors, rights/license, title,
and a provisional description fallback may inherit from the parent resource
when the aggregation value is absent. Every other field (identifier, dates,
version, repository, website, languages, operating systems, keywords) stays
aggregation-only. Inherited values are flagged in the provenance report rather
than presented as direct declarations, differing aggregation and parent values
are reported as conflicts, and generic titles are reported as a quality issue
rather than silently rewritten.

ModelInstance aggregations are inventoried in the snapshot but not yet mapped
to CodeMeta in this slice (see CAM-1492); this mapper reports how many were
found without producing records for them.

Mapping refuses to run against an incomplete collection
(snapshot["collection"]["status"] != "complete") and fails loudly instead of
producing apparently-complete output.

Usage:
    python3 hydroshare_map.py <snapshot.json> --out-dir <dir>
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

CODEMETA_CONTEXT = "https://w3id.org/codemeta/3.0"

# Field-mapping field names are grounded against the installed hsmodels
# schemas (ResourceMetadataIn / ModelProgramMetadataIn): title, abstract,
# subjects, creators, rights, url, identifier, version, release_date,
# website, code_repository, programming_languages, operating_systems.


class MappingError(Exception):
    """Raised when mapping cannot proceed against the given snapshot."""


def _creator_to_codemeta(creator: dict) -> dict:
    name = creator.get("name")
    organization = creator.get("organization")
    person: dict = {"@type": "Person" if name else "Organization", "name": name or organization}
    orcid = (creator.get("identifiers") or {}).get("ORCID")
    if orcid:
        person["@id"] = orcid
    return person


def _text(value: Any) -> str | None:
    """Return stripped text, or None for null, blank, or whitespace-only values."""
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _additional_description(metadata: dict) -> str | None:
    """Return a non-blank additional_metadata "Description" value (key matched case-insensitively)."""
    for key, value in (metadata.get("additional_metadata") or {}).items():
        if str(key).strip().lower() == "description":
            return _text(value)
    return None


def _rights_to_license(rights: Any) -> str | None:
    if not rights:
        return None
    if isinstance(rights, dict):
        return _text(rights.get("url")) or _text(rights.get("statement"))
    return _text(rights)


class _Mapping:
    """Accumulates a CodeMeta record plus its field-level provenance."""

    def __init__(self, scope: str):
        self.scope = scope
        self.codemeta: dict = {"@context": CODEMETA_CONTEXT, "@type": "SoftwareSourceCode"}
        self.provenance: list[dict] = []

    def put(
        self, field: str, source_field: str, value: Any, rule: str = "direct", scope: str | None = None
    ) -> None:
        if value in (None, "", [], {}) or (isinstance(value, str) and not value.strip()):
            return
        self.codemeta[field] = value
        self.provenance.append(
            {"field": field, "scope": scope or self.scope, "source_field": source_field, "rule": rule}
        )

    def inherit(self, field: str, source_field: str, value: Any, rule: str = "inherited-parent") -> None:
        """Record a value taken from the parent resource, with resource-scope provenance."""
        self.put(field, source_field, value, rule=rule, scope="resource")


def map_resource(global_scope: dict) -> tuple[dict, list[dict]]:
    """Map the standalone resource record. Independent of aggregation mapping."""
    metadata = global_scope.get("metadata", {})
    mapping = _Mapping("resource")

    mapping.put("name", "title", metadata.get("title"))
    mapping.put("description", "abstract", metadata.get("abstract"))
    mapping.put("keywords", "subjects", metadata.get("subjects"))
    mapping.put("license", "rights", _rights_to_license(metadata.get("rights")))
    mapping.put("identifier", "identifier", metadata.get("identifier") or metadata.get("url"))
    creators = metadata.get("creators") or []
    if creators:
        mapping.put("author", "creators", [_creator_to_codemeta(c) for c in creators])
    return mapping.codemeta, mapping.provenance


GENERIC_TITLE_VALUES = {"model program", "model instance", "untitled", "untitled resource"}


def _is_generic_title(title: str | None) -> bool:
    if not title:
        return False
    normalized = " ".join(title.replace("-", " ").replace("_", " ").lower().split())
    return normalized in GENERIC_TITLE_VALUES


def map_aggregation(agg: dict, parent_metadata: dict | None = None) -> dict:
    """Map one qualifying aggregation, applying the approved parent-inheritance allowlist.

    Only authors, rights, title, and a provisional description may fall back to
    `parent_metadata` (the resource-level metadata) when the aggregation value
    is absent; every other field is aggregation-only. Returns a record with
    `url`, `codemeta`, `provenance`, `quality_issues`, and `conflicts`.
    """
    metadata = agg.get("metadata", {})
    parent_metadata = parent_metadata or {}
    mapping = _Mapping("aggregation")
    quality_issues: list[dict] = []
    conflicts: list[dict] = []

    def resolve(field: str, source_field: str, direct: Any, parent: Any, inherit_rule: str = "inherited-parent"):
        """Use the direct value, or inherit the parent value; report differing pairs."""
        if direct:
            mapping.put(field, source_field, direct)
            if parent and parent != direct:
                conflicts.append(
                    {"field": field, "aggregation_value": direct, "parent_value": parent, "used": "aggregation"}
                )
        else:
            mapping.inherit(field, source_field, parent, rule=inherit_rule)

    mapping.put("identifier", "url", agg.get("url") or metadata.get("url"))
    mapping.put("datePublished", "release_date", metadata.get("release_date"))
    mapping.put("version", "version", metadata.get("version"))
    mapping.put("codeRepository", "code_repository", metadata.get("code_repository"))
    mapping.put("url", "website", metadata.get("website"))
    mapping.put("programmingLanguage", "programming_languages", metadata.get("programming_languages"))
    mapping.put("operatingSystem", "operating_systems", metadata.get("operating_systems"))

    # Keywords never inherit, but a differing parent list is still reported.
    subjects = metadata.get("subjects") or []
    parent_subjects = parent_metadata.get("subjects") or []
    mapping.put("keywords", "subjects", subjects)
    if subjects and parent_subjects and subjects != parent_subjects:
        conflicts.append(
            {"field": "keywords", "aggregation_value": subjects, "parent_value": parent_subjects, "used": "aggregation"}
        )

    title = _text(metadata.get("title"))
    resolve("name", "title", title, _text(parent_metadata.get("title")))
    if _is_generic_title(title):
        quality_issues.append({"field": "name", "issue": "generic-title", "value": title})

    resolve(
        "author",
        "creators",
        [_creator_to_codemeta(c) for c in metadata.get("creators") or []],
        [_creator_to_codemeta(c) for c in parent_metadata.get("creators") or []],
    )
    resolve(
        "license",
        "rights",
        _rights_to_license(metadata.get("rights")),
        _rights_to_license(parent_metadata.get("rights")),
    )

    # hsmodels ModelProgram/ModelInstance aggregations have no abstract field;
    # the crosswalk's direct source is an additional_metadata "Description" key.
    # "abstract" is still checked first in case a future schema adds one.
    description = _text(metadata.get("abstract"))
    description_source = "abstract"
    if not description:
        description = _additional_description(metadata)
        description_source = "additional_metadata.Description" if description else "abstract"
    resolve(
        "description",
        description_source,
        description,
        _text(parent_metadata.get("abstract")),
        inherit_rule="inherited-parent-provisional",
    )

    return {
        "url": agg.get("url"),
        "codemeta": mapping.codemeta,
        "provenance": mapping.provenance,
        "quality_issues": quality_issues,
        "conflicts": conflicts,
    }


def map_snapshot(snapshot: dict) -> dict:
    """Map a full snapshot. Raises MappingError on an incomplete collection."""
    collection = snapshot.get("collection", {})
    if collection.get("status") != "complete":
        raise MappingError(
            "Refusing to map an incomplete collection. "
            f"Recorded errors: {collection.get('errors')}"
        )

    global_metadata = snapshot.get("global", {}).get("metadata", {})
    resource_codemeta, resource_provenance = map_resource(snapshot.get("global", {}))

    aggregation_records = []
    deferred_modelinstance_count = 0
    for agg in snapshot.get("aggregations", []):
        if agg.get("type") == "ModelInstance":
            deferred_modelinstance_count += 1
            continue
        if agg.get("type") != "ModelProgram":
            continue
        aggregation_records.append(map_aggregation(agg, global_metadata))

    return {
        "resource": {"codemeta": resource_codemeta, "provenance": resource_provenance},
        "aggregations": aggregation_records,
        "notes": {
            "deferred_modelinstance_count": deferred_modelinstance_count,
            "deferred_modelinstance_reason": (
                "ModelInstance mapping is not implemented in this slice (see CAM-1492); "
                "these aggregations were inventoried but did not receive a CodeMeta record."
                if deferred_modelinstance_count
                else None
            ),
            "description_inheritance_policy": (
                "provisional: parent-abstract fallback for aggregation description is an interim "
                "policy pending review of whether a resource abstract accurately describes each "
                "aggregation, especially in multi-model resources (see "
                "assets/hydroshare-assessment-process.md, section 3.3)."
            ),
        },
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Map a HydroShare source snapshot to CodeMeta offline.")
    parser.add_argument("snapshot", help="Path to a snapshot JSON written by hydroshare_collect.py")
    parser.add_argument("--out-dir", required=True, help="Directory to write mapped CodeMeta/provenance output")
    args = parser.parse_args(argv)

    with open(args.snapshot, encoding="utf-8") as fh:
        snapshot = json.load(fh)

    try:
        result = map_snapshot(snapshot)
    except MappingError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    with open(out_dir / "resource-codemeta.json", "w", encoding="utf-8") as fh:
        json.dump(result["resource"]["codemeta"], fh, indent=2, sort_keys=True)
    for i, record in enumerate(result["aggregations"]):
        with open(out_dir / f"aggregation-{i}-codemeta.json", "w", encoding="utf-8") as fh:
            json.dump(record["codemeta"], fh, indent=2, sort_keys=True)
    with open(out_dir / "mapping-report.json", "w", encoding="utf-8") as fh:
        json.dump(result, fh, indent=2, sort_keys=True)

    print(
        f"Mapped {len(result['aggregations'])} aggregation record(s) and 1 resource record to {out_dir}"
    )
    if result["notes"]["deferred_modelinstance_count"]:
        print(f"note: {result['notes']['deferred_modelinstance_reason']}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
