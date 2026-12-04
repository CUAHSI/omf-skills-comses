"""Offline tests for parent-metadata enrichment in hydroshare_map (CAM-1491).

Exercises the public mapper command against saved snapshots and inspects its
written outputs. Uses separate resource and aggregation fixtures to establish
field origin, per the spec's testing decision that combined metadata alone is
not evidence of which scope originally supplied a field.
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

MAPPER = Path(__file__).resolve().parents[1] / "hydroshare_map.py"


def run_mapper(snapshot: dict) -> tuple[subprocess.CompletedProcess, dict | None]:
    """Run the mapper command on a snapshot; return the process and its mapping report."""
    with tempfile.TemporaryDirectory() as tmp:
        snapshot_path = Path(tmp) / "snapshot.json"
        snapshot_path.write_text(json.dumps(snapshot), encoding="utf-8")
        out_dir = Path(tmp) / "out"
        proc = subprocess.run(
            [sys.executable, str(MAPPER), str(snapshot_path), "--out-dir", str(out_dir)],
            capture_output=True,
            text=True,
        )
        report_path = out_dir / "mapping-report.json"
        report = json.loads(report_path.read_text(encoding="utf-8")) if report_path.exists() else None
    return proc, report


def snapshot_with(aggregations: list[dict], parent_metadata: dict) -> dict:
    return {
        "global": {"metadata": parent_metadata},
        "aggregations": aggregations,
        "collection": {"status": "complete", "errors": []},
    }


def provenance_for(record: dict, field: str) -> dict:
    return next(p for p in record["provenance"] if p["field"] == field)


# User-supplied SUMMA example (resource 5d5da76611d64b7a8105fadbc5ac7828), split
# into scopes. The combined example does not establish which scope declared
# rights and creators, so this fixture places them on the parent to exercise
# inheritance; the expected CodeMeta values come from the ticket.
SUMMA_PARENT = {
    "title": "SUMMA model program",
    "abstract": "Structure for Unifying Multiple Modeling Alternatives.",
    "identifier": "https://doi.org/10.4211/hs.5d5da76611d64b7a8105fadbc5ac7828",
    "subjects": ["hydrology", "land surface model"],
    "rights": {
        "statement": "This resource is shared under the Creative Commons Attribution CC BY.",
        "url": "http://creativecommons.org/licenses/by/4.0/",
    },
    "creators": [{"name": "Martyn Clark"}, {"name": "Bart Nijssen"}],
}

SUMMA_AGGREGATION = {
    "url": "https://www.hydroshare.org/resource/5d5da76611d64b7a8105fadbc5ac7828/data/contents/summa/",
    "type": "ModelProgram",
    "files": ["summa.exe", "README.md"],
    "metadata": {
        "title": "model-program",
        "version": "2.0.0",
        "release_date": "2017-05-30",
        "code_repository": "https://github.com/NCAR/summa",
        "website": "http://www.ral.ucar.edu/projects/summa",
        "rights": None,
        "creators": [],
        "subjects": [],
        "programming_languages": [],
        "operating_systems": [],
    },
}


class SummaExampleTests(unittest.TestCase):
    def setUp(self):
        self.record = map_one(SUMMA_AGGREGATION, SUMMA_PARENT)["aggregations"][0]

    def test_direct_aggregation_fields(self):
        codemeta = self.record["codemeta"]
        self.assertEqual(codemeta["name"], "model-program")
        self.assertEqual(codemeta["version"], "2.0.0")
        self.assertEqual(codemeta["datePublished"], "2017-05-30")
        self.assertEqual(codemeta["codeRepository"], "https://github.com/NCAR/summa")
        self.assertEqual(codemeta["url"], "http://www.ral.ucar.edu/projects/summa")
        self.assertEqual(codemeta["identifier"], SUMMA_AGGREGATION["url"])
        self.assertNotIn("programmingLanguage", codemeta)
        self.assertNotIn("operatingSystem", codemeta)
        self.assertNotIn("keywords", codemeta)

    def test_generic_title_is_kept_and_reported_as_quality_issue(self):
        self.assertEqual(provenance_for(self.record, "name")["rule"], "direct")
        self.assertIn(
            {"field": "name", "issue": "generic-title", "value": "model-program"}, self.record["quality_issues"]
        )

    def test_rights_and_ordered_creators_inherited_from_parent_with_resource_origin(self):
        codemeta = self.record["codemeta"]
        self.assertEqual(codemeta["license"], "http://creativecommons.org/licenses/by/4.0/")
        self.assertEqual([a["name"] for a in codemeta["author"]], ["Martyn Clark", "Bart Nijssen"])
        for field in ("license", "author"):
            prov = provenance_for(self.record, field)
            self.assertEqual(prov["rule"], "inherited-parent")
            self.assertEqual(prov["scope"], "resource")


class BlankAggregationValueTests(unittest.TestCase):
    def test_blank_rights_and_title_count_as_absent_and_use_parent_fallback(self):
        agg = {
            **SUMMA_AGGREGATION,
            "metadata": {
                **SUMMA_AGGREGATION["metadata"],
                "title": "   ",
                "rights": {"statement": None, "url": ""},
            },
        }
        record = map_one(agg, SUMMA_PARENT)["aggregations"][0]

        self.assertEqual(record["codemeta"]["name"], "SUMMA model program")
        self.assertEqual(record["codemeta"]["license"], "http://creativecommons.org/licenses/by/4.0/")
        self.assertEqual(provenance_for(record, "name")["rule"], "inherited-parent")
        self.assertEqual(provenance_for(record, "license")["rule"], "inherited-parent")

    def test_whitespace_only_aggregation_only_fields_are_not_emitted(self):
        aggregation = bare_aggregation(version="  ", release_date=" ", code_repository="\t", website=" ")
        codemeta = map_one(aggregation, PARENT_METADATA)["aggregations"][0]["codemeta"]

        for field in ("version", "datePublished", "codeRepository", "url"):
            self.assertNotIn(field, codemeta, field)


PARENT_METADATA = {
    "title": "Parent resource title",
    "abstract": "Parent resource abstract describing the whole resource.",
    "creators": [{"name": "Parent Author One"}, {"name": "Parent Author Two"}],
    "rights": {"statement": "Parent rights statement", "url": "http://creativecommons.org/licenses/by/4.0/"},
    "identifier": "https://doi.org/10.1000/parent-doi",
    "subjects": ["parent-topic"],
    "owners": [{"name": "Parent Owner"}],
    "created": "2010-01-01T00:00:00Z",
    "modified": "2020-06-01T00:00:00Z",
    "published": "2011-02-03T00:00:00Z",
}

DIRECT_AGGREGATION_METADATA = {
    "title": "Direct aggregation title",
    "abstract": "Direct aggregation description",
    "creators": [{"name": "Direct Author B"}, {"name": "Direct Author A"}],
    "rights": {"statement": "Aggregation rights", "url": "http://creativecommons.org/licenses/by-sa/4.0/"},
    "subjects": ["aggregation-topic"],
}


def bare_aggregation(**overrides):
    metadata = {
        "title": None,
        "subjects": [],
        "rights": None,
        "creators": [],
        "release_date": None,
        "version": None,
        "code_repository": None,
        "website": None,
        "programming_languages": [],
        "operating_systems": [],
        **overrides,
    }
    return {"url": "https://hs/agg/0", "type": "ModelProgram", "metadata": metadata, "files": []}


def map_one(aggregation: dict, parent_metadata: dict) -> dict:
    """Map one aggregation through the command and return its report; fail on a non-zero exit."""
    proc, report = run_mapper(snapshot_with([aggregation], parent_metadata))
    if proc.returncode != 0:
        raise AssertionError(f"mapper exited {proc.returncode}: {proc.stderr}")
    return report


class ApprovedFallbackTests(unittest.TestCase):
    def setUp(self):
        self.report = map_one(bare_aggregation(), PARENT_METADATA)
        self.record = self.report["aggregations"][0]

    def test_every_approved_field_inherits_from_parent_with_resource_origin(self):
        codemeta = self.record["codemeta"]
        self.assertEqual(codemeta["name"], "Parent resource title")
        self.assertEqual([a["name"] for a in codemeta["author"]], ["Parent Author One", "Parent Author Two"])
        self.assertEqual(codemeta["license"], "http://creativecommons.org/licenses/by/4.0/")
        self.assertEqual(codemeta["description"], PARENT_METADATA["abstract"])
        expected_rules = {
            "name": "inherited-parent",
            "author": "inherited-parent",
            "license": "inherited-parent",
            "description": "inherited-parent-provisional",
        }
        for field, rule in expected_rules.items():
            prov = provenance_for(self.record, field)
            self.assertEqual((prov["scope"], prov["rule"]), ("resource", rule), field)
        self.assertEqual(self.record["quality_issues"], [])

    def test_provisional_description_policy_and_future_review_are_disclosed(self):
        policy = self.report["notes"]["description_inheritance_policy"]
        self.assertIn("provisional", policy)
        self.assertIn("accurately describes each aggregation", policy)


class DirectValuePrecedenceTests(unittest.TestCase):
    def test_additional_metadata_description_takes_precedence_over_parent_abstract(self):
        aggregation = bare_aggregation(additional_metadata={"Description": "Model program for SUMMA runs."})
        record = map_one(aggregation, PARENT_METADATA)["aggregations"][0]

        self.assertEqual(record["codemeta"]["description"], "Model program for SUMMA runs.")
        prov = provenance_for(record, "description")
        self.assertEqual(
            (prov["scope"], prov["source_field"], prov["rule"]),
            ("aggregation", "additional_metadata.Description", "direct"),
        )
    def test_direct_aggregation_values_win_conflicts_and_keep_creator_order(self):
        record = map_one(bare_aggregation(**DIRECT_AGGREGATION_METADATA), PARENT_METADATA)["aggregations"][0]

        codemeta = record["codemeta"]
        self.assertEqual(codemeta["name"], "Direct aggregation title")
        self.assertEqual([a["name"] for a in codemeta["author"]], ["Direct Author B", "Direct Author A"])
        self.assertEqual(codemeta["license"], "http://creativecommons.org/licenses/by-sa/4.0/")
        self.assertEqual(codemeta["description"], "Direct aggregation description")
        self.assertEqual(codemeta["keywords"], ["aggregation-topic"])
        for field in ("name", "author", "license", "description", "keywords"):
            prov = provenance_for(record, field)
            self.assertEqual((prov["scope"], prov["rule"]), ("aggregation", "direct"), field)

    def test_differing_aggregation_and_parent_values_are_reported_as_conflicts(self):
        record = map_one(bare_aggregation(**DIRECT_AGGREGATION_METADATA), PARENT_METADATA)["aggregations"][0]

        conflicts = {c["field"]: c for c in record["conflicts"]}
        self.assertEqual(set(conflicts), {"name", "author", "license", "description", "keywords"})
        self.assertEqual(
            conflicts["license"],
            {
                "field": "license",
                "aggregation_value": "http://creativecommons.org/licenses/by-sa/4.0/",
                "parent_value": "http://creativecommons.org/licenses/by/4.0/",
                "used": "aggregation",
            },
        )

    def test_matching_aggregation_and_parent_values_are_not_conflicts(self):
        aggregation = bare_aggregation(title=PARENT_METADATA["title"], rights=PARENT_METADATA["rights"])
        record = map_one(aggregation, PARENT_METADATA)["aggregations"][0]

        self.assertEqual(record["conflicts"], [])

    def test_keywords_differing_only_in_order_are_not_conflicts(self):
        # Observed live on 2026-12-04: hsmodels returned the same subjects in a different order per scope.
        parent = {**PARENT_METADATA, "subjects": ["modeling", "framework", "hydrologic"]}
        aggregation = bare_aggregation(subjects=["framework", "hydrologic", "modeling"])
        record = map_one(aggregation, parent)["aggregations"][0]

        self.assertNotIn("keywords", [c["field"] for c in record["conflicts"]])
        self.assertEqual(record["codemeta"]["keywords"], ["framework", "hydrologic", "modeling"])


class UnapprovedFallbackTests(unittest.TestCase):
    def test_parent_values_outside_the_allowlist_are_not_inherited(self):
        report = map_one(bare_aggregation(), PARENT_METADATA)
        codemeta = report["aggregations"][0]["codemeta"]

        self.assertNotIn("keywords", codemeta)
        self.assertEqual(codemeta["identifier"], "https://hs/agg/0")
        for field in (
            "datePublished",
            "dateCreated",
            "dateModified",
            "maintainer",
            "version",
            "codeRepository",
            "url",
            "programmingLanguage",
            "operatingSystem",
        ):
            self.assertNotIn(field, codemeta, field)

    def test_parent_doi_does_not_become_missing_aggregation_identifier(self):
        aggregation = {**bare_aggregation(), "url": None}
        codemeta = map_one(aggregation, PARENT_METADATA)["aggregations"][0]["codemeta"]

        self.assertNotIn("identifier", codemeta)

    def test_without_parent_values_approved_fields_stay_absent(self):
        record = map_one(bare_aggregation(), {})["aggregations"][0]

        for field in ("name", "author", "license", "description"):
            self.assertNotIn(field, record["codemeta"], field)


if __name__ == "__main__":
    unittest.main()

