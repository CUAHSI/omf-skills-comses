#!/usr/bin/env python3
"""Offline mapper from a HydroShare source snapshot to CodeMeta (CAM-1490, CAM-1491, CAM-1492).

Reads a snapshot produced by hydroshare_collect.py (no network access) and
writes a standalone resource CodeMeta record plus one aggregation CodeMeta
record per ModelProgram or ModelInstance aggregation, with a companion
provenance report identifying each mapped value's source scope, source field,
and rule.

Aggregation records are enriched through an approved, field-specific parent
(resource) inheritance allowlist (CAM-1491): authors, rights/license, title,
and a provisional description fallback may inherit from the parent resource
when the aggregation value is absent. Every other field (identifier, dates,
version, repository, website, languages, operating systems, keywords) stays
aggregation-only. Inherited values are flagged in the provenance report rather
than presented as direct declarations, differing aggregation and parent values
are reported as conflicts, and generic titles are reported as a quality issue
rather than silently rewritten.

ModelInstance records use the same aggregation mapping and enrichment path.
An explicit `executed_by` value is mapped to softwareRequirements and checked
against the resource's ModelProgram URLs; it is never inferred from names,
files, or co-location, and an absent value is reported rather than guessed.

Mapping refuses to run against an incomplete collection
(snapshot["collection"]["status"] != "complete") and fails loudly instead of
producing apparently-complete output. It also stops, writing nothing, when a
complete snapshot holds no ModelProgram or ModelInstance aggregation.

Each aggregation record in the report carries a `presence` table: inherited
values count as present but keep origin "inherited" (and policy "provisional"
for description), distinct from origin "direct" aggregation declarations.

Usage:
    python3 hydroshare_map.py <snapshot.json> --out-dir <dir>

Exit status: 0 mapped; 1 incomplete collection or unreadable snapshot;
3 no ModelProgram or ModelInstance aggregation (assessment does not apply).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

CODEMETA_CONTEXT = "https://w3id.org/codemeta/3.0"

QUALIFYING_TYPES = ("ModelProgram", "ModelInstance")

# Field-mapping field names are grounded against the hsmodels schemas
# (ResourceMetadataIn / ModelProgramMetadataIn / ModelInstanceMetadataIn):
# title, abstract, subjects, creators, rights, url, identifier, version,
# release_date, website, code_repository, programming_languages,
# operating_systems, executed_by.

EXECUTION_RATIONALE = (
    "ModelInstance executed_by explicitly names the ModelProgram that runs this instance; "
    "CodeMeta softwareRequirements records software required to use this record. "
    "Mapped only from the explicit field, never from names, files, or co-location."
)


class MappingError(Exception):
    """Raised when mapping cannot proceed against the given snapshot."""


class OutOfScopeError(MappingError):
    """Raised when a complete snapshot holds no ModelProgram or ModelInstance aggregation."""


# CodeMeta properties the aggregation mapping can supply, reported in each record's `presence`.
PRESENCE_FIELDS = (
    "identifier",
    "name",
    "description",
    "author",
    "license",
    "keywords",
    "datePublished",
    "version",
    "codeRepository",
    "url",
    "programmingLanguage",
    "operatingSystem",
)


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
        self,
        field: str,
        source_field: str,
        value: Any,
        rule: str = "direct",
        scope: str | None = None,
        **details: Any,
    ) -> None:
        if value in (None, "", [], {}) or (isinstance(value, str) and not value.strip()):
            return
        self.codemeta[field] = value
        self.provenance.append(
            {"field": field, "scope": scope or self.scope, "source_field": source_field, "rule": rule, **details}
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


def _aggregation_url(agg: dict) -> str | None:
    return agg.get("url") or agg.get("metadata", {}).get("url")


def _comparable_url(url: str) -> tuple[str, str, str, str]:
    """Compare URLs with http/https treated alike and any fragment dropped."""
    parts = urlsplit(url.strip())
    scheme = "http" if parts.scheme.lower() in ("http", "https") else parts.scheme.lower()
    return scheme, parts.netloc.lower(), parts.path, parts.query


def map_aggregation(
    agg: dict, parent_metadata: dict | None = None, program_urls: list[str] | None = None
) -> dict:
    """Map one qualifying aggregation, applying the approved parent-inheritance allowlist.

    Only authors, rights, title, and a provisional description may fall back to
    `parent_metadata` (the resource-level metadata) when the aggregation value
    is absent; every other field is aggregation-only. For a ModelInstance,
    `program_urls` (the resource's ModelProgram aggregation URLs) is used only
    to report whether an explicit `executed_by` resolves within the resource.
    Returns a record with `url`, `type`, `codemeta`, `provenance`,
    `quality_issues`, and `conflicts`.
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

    mapping.put("identifier", "url", _aggregation_url(agg))
    mapping.put("datePublished", "release_date", metadata.get("release_date"))
    mapping.put("version", "version", metadata.get("version"))
    mapping.put("codeRepository", "code_repository", metadata.get("code_repository"))
    mapping.put("url", "website", metadata.get("website"))
    mapping.put("programmingLanguage", "programming_languages", metadata.get("programming_languages"))
    mapping.put("operatingSystem", "operating_systems", metadata.get("operating_systems"))

    # Keywords never inherit, but a differing parent list is still reported.
    # Subject order is not meaningful (hsmodels may return it in any order), so compare as sets.
    subjects = metadata.get("subjects") or []
    parent_subjects = parent_metadata.get("subjects") or []
    mapping.put("keywords", "subjects", subjects)
    if subjects and parent_subjects and set(subjects) != set(parent_subjects):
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

    if agg.get("type") == "ModelInstance":
        executed_by = _text(metadata.get("executed_by"))
        if executed_by:
            resolved = _comparable_url(executed_by) in {_comparable_url(u) for u in program_urls or [] if u}
            mapping.put(
                "softwareRequirements",
                "executed_by",
                [executed_by],
                rule="explicit-relationship",
                rationale=EXECUTION_RATIONALE,
                resolution="same-resource-modelprogram" if resolved else "external-or-unresolved",
            )
        else:
            quality_issues.append({"field": "softwareRequirements", "issue": "missing-execution-relationship"})

    presence_fields = PRESENCE_FIELDS + (("softwareRequirements",) if agg.get("type") == "ModelInstance" else ())
    return {
        "url": agg.get("url"),
        "type": agg.get("type"),
        "codemeta": mapping.codemeta,
        "provenance": mapping.provenance,
        "presence": _presence(mapping.provenance, presence_fields),
        "quality_issues": quality_issues,
        "conflicts": conflicts,
    }


def _presence(provenance: list[dict], fields: tuple[str, ...]) -> dict:
    """Inherited values count as present, but their origin is never reported as a direct declaration."""
    by_field = {p["field"]: p for p in provenance}
    presence = {}
    for field in fields:
        entry = by_field.get(field)
        if entry is None:
            presence[field] = {"present": False, "origin": None}
        elif entry["scope"] == "resource":
            presence[field] = {"present": True, "origin": "inherited"}
            if entry["rule"] == "inherited-parent-provisional":
                presence[field]["policy"] = "provisional"
        else:
            presence[field] = {"present": True, "origin": "direct"}
    return presence


def map_snapshot(snapshot: dict) -> dict:
    """Map a full snapshot. Raises MappingError on an incomplete collection."""
    collection = snapshot.get("collection", {})
    if collection.get("status") != "complete":
        raise MappingError(
            "Refusing to map an incomplete collection. "
            f"Recorded errors: {collection.get('errors')}"
        )

    global_metadata = snapshot.get("global", {}).get("metadata", {})
    qualifying = [a for a in snapshot.get("aggregations", []) if a.get("type") in QUALIFYING_TYPES]
    if not qualifying:
        observed = (snapshot.get("scope_gate") or {}).get("type_counts")
        raise OutOfScopeError(
            "No ModelProgram or ModelInstance aggregation in the snapshot; the HydroShare model "
            f"assessment does not apply. Observed aggregation types: {observed}"
        )

    resource_codemeta, resource_provenance = map_resource(snapshot.get("global", {}))
    program_urls = [_aggregation_url(a) for a in qualifying if a.get("type") == "ModelProgram"]
    aggregation_records = [map_aggregation(agg, global_metadata, program_urls) for agg in qualifying]
    has_instances = any(a.get("type") == "ModelInstance" for a in qualifying)

    return {
        "resource": {"codemeta": resource_codemeta, "provenance": resource_provenance},
        "aggregations": aggregation_records,
        "notes": {
            "modelinstance_codemeta_fit": (
                "loose: a ModelInstance is a configured model run (inputs and optionally outputs), "
                "not software, so its SoftwareSourceCode record fits CodeMeta only loosely. Instance "
                "fields without a CodeMeta target (for example includes_model_output and "
                "program_schema_json_values) remain in the source snapshot."
                if has_instances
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

    try:
        with open(args.snapshot, encoding="utf-8") as fh:
            snapshot = json.load(fh)
        result = map_snapshot(snapshot)
    except OutOfScopeError as exc:
        print(f"stop: {exc}", file=sys.stderr)
        return 3
    except (OSError, ValueError, MappingError) as exc:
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

    counts = {t: sum(r["type"] == t for r in result["aggregations"]) for t in QUALIFYING_TYPES}
    print(
        f"Mapped {len(result['aggregations'])} aggregation record(s) "
        f"({counts['ModelProgram']} ModelProgram, {counts['ModelInstance']} ModelInstance) "
        f"and 1 resource record to {out_dir}"
    )
    inherited = sorted(
        {field for r in result["aggregations"] for field, p in r["presence"].items() if p["origin"] == "inherited"}
    )
    if inherited:
        note = " Description inheritance is provisional." if "description" in inherited else ""
        print(
            f"Inherited from the resource (present, not declared by the aggregation): {', '.join(inherited)}.{note} "
            "See mapping-report.json."
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
