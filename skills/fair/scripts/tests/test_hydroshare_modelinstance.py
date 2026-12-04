"""Offline tests for ModelInstance aggregation CodeMeta records (CAM-1492).

Runs the public mapper command against saved snapshots and inspects its
written CodeMeta files and mapping report. Field names in the fixtures follow
hsmodels ModelInstanceMetadata (executed_by, includes_model_output,
program_schema_json, program_schema_json_values).
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

MAPPER = Path(__file__).resolve().parents[1] / "hydroshare_map.py"

RESOURCE = "https://www.hydroshare.org/resource/0123456789abcdef0123456789abcdef"
PROGRAM_URL = f"{RESOURCE}/data/contents/summa/"
EXTERNAL_PROGRAM_URL = "https://www.hydroshare.org/resource/fedcba9876543210fedcba9876543210/data/contents/model/"

PARENT_METADATA = {
    "title": "SUMMA model and test case",
    "abstract": "A SUMMA model program and a configured run.",
    "identifier": "https://doi.org/10.4211/hs.0123456789abcdef0123456789abcdef",
    "creators": [{"name": "Parent Author"}],
    "rights": {"statement": "CC BY", "url": "http://creativecommons.org/licenses/by/4.0/"},
    "subjects": ["hydrology"],
}


def program(url: str = PROGRAM_URL, files: list[str] | None = None) -> dict:
    return {
        "url": url,
        "type": "ModelProgram",
        "files": files or ["summa.exe"],
        "metadata": {"url": url, "title": "SUMMA", "version": "3.0.0", "subjects": []},
    }


def instance(index: int = 0, files: list[str] | None = None, **metadata_overrides) -> dict:
    url = f"{RESOURCE}/data/contents/run{index}/"
    metadata = {
        "url": url,
        "title": f"SUMMA run {index}",
        "subjects": ["calibration"],
        "rights": None,
        "additional_metadata": {},
        "includes_model_output": False,
        "executed_by": None,
        "program_schema_json": None,
        "program_schema_json_values": None,
        **metadata_overrides,
    }
    return {"url": url, "type": "ModelInstance", "files": files or ["config.txt"], "metadata": metadata}


def snapshot_with(aggregations: list[dict], status: str = "complete") -> dict:
    return {
        "global": {"metadata": PARENT_METADATA},
        "aggregations": aggregations,
        "other_aggregations": [],
        "collection": {"status": status, "errors": [] if status == "complete" else [{"scope": "x", "message": "403"}]},
    }


def run_mapper(snapshot: dict) -> tuple[subprocess.CompletedProcess, dict | None, list[dict]]:
    """Run the mapper command; return the process, its report, and the written aggregation CodeMeta files."""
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
        files = [
            json.loads(p.read_text(encoding="utf-8"))
            for p in sorted(out_dir.glob("aggregation-*-codemeta.json"), key=lambda p: int(p.stem.split("-")[1]))
        ]
    return proc, report, files


def map_ok(aggregations: list[dict]) -> tuple[dict, list[dict]]:
    proc, report, files = run_mapper(snapshot_with(aggregations))
    if proc.returncode != 0:
        raise AssertionError(f"mapper exited {proc.returncode}: {proc.stderr}")
    return report, files


def provenance_for(record: dict, field: str) -> dict | None:
    return next((p for p in record["provenance"] if p["field"] == field), None)


class RecordCountTests(unittest.TestCase):
    def test_modelinstance_only_resource_produces_one_record_per_instance(self):
        report, files = map_ok([instance(0), instance(1)])

        self.assertEqual(len(report["aggregations"]), 2)
        self.assertEqual(len(files), 2)
        self.assertEqual([r["type"] for r in report["aggregations"]], ["ModelInstance", "ModelInstance"])
        self.assertIn("codemeta", report["resource"])

    def test_mixed_resource_counts_qualifying_aggregations_not_files_or_other_types(self):
        generic = {"url": f"{RESOURCE}/data/contents/data/", "type": "Generic", "metadata": {"title": "d"}, "files": []}
        aggregations = [
            program(files=["summa.exe", "README.md", "libsumma.so"]),
            instance(0, files=["a.nc", "b.nc", "c.txt", "d.txt"], executed_by=PROGRAM_URL),
            generic,
            instance(1),
        ]
        report, files = map_ok(aggregations)

        self.assertEqual(len(report["aggregations"]), 3)
        self.assertEqual(len(files), 3)
        self.assertEqual(
            [(r["type"], r["url"]) for r in report["aggregations"]],
            [("ModelProgram", PROGRAM_URL), ("ModelInstance", instance(0)["url"]), ("ModelInstance", instance(1)["url"])],
        )

    def test_each_record_uses_its_own_aggregation_url_as_identifier(self):
        report, files = map_ok([program(), instance(0), instance(1)])

        identifiers = [f["identifier"] for f in files]
        self.assertEqual(identifiers, [PROGRAM_URL, instance(0)["url"], instance(1)["url"]])
        self.assertNotIn(PARENT_METADATA["identifier"], identifiers)
        self.assertEqual([r["codemeta"] for r in report["aggregations"]], files)


class SharedAggregationPathTests(unittest.TestCase):
    def test_explicit_instance_metadata_is_mapped_directly(self):
        explicit = instance(
            0,
            title="Calibrated SUMMA run",
            subjects=["calibration", "snow"],
            rights={"statement": "CC BY-SA", "url": "http://creativecommons.org/licenses/by-sa/4.0/"},
            additional_metadata={"Description": "Calibration run for the Reynolds Creek site."},
        )
        record = map_ok([explicit])[0]["aggregations"][0]

        codemeta = record["codemeta"]
        self.assertEqual(codemeta["name"], "Calibrated SUMMA run")
        self.assertEqual(codemeta["keywords"], ["calibration", "snow"])
        self.assertEqual(codemeta["license"], "http://creativecommons.org/licenses/by-sa/4.0/")
        self.assertEqual(codemeta["description"], "Calibration run for the Reynolds Creek site.")
        for field in ("name", "keywords", "license", "description", "identifier"):
            prov = provenance_for(record, field)
            self.assertEqual((prov["scope"], prov["rule"]), ("aggregation", "direct"), field)

    def test_absent_instance_values_use_the_shared_parent_allowlist(self):
        record = map_ok([instance(0, title=None, subjects=[])])[0]["aggregations"][0]

        codemeta = record["codemeta"]
        self.assertEqual(codemeta["name"], PARENT_METADATA["title"])
        self.assertEqual([a["name"] for a in codemeta["author"]], ["Parent Author"])
        self.assertEqual(codemeta["license"], "http://creativecommons.org/licenses/by/4.0/")
        self.assertNotIn("keywords", codemeta)
        self.assertEqual(provenance_for(record, "name")["rule"], "inherited-parent")
        self.assertEqual(provenance_for(record, "description")["rule"], "inherited-parent-provisional")

    def test_generic_instance_title_is_reported_as_quality_issue(self):
        record = map_ok([instance(0, title="model-instance")])[0]["aggregations"][0]

        self.assertIn({"field": "name", "issue": "generic-title", "value": "model-instance"}, record["quality_issues"])


class ExecutionRelationshipTests(unittest.TestCase):
    def test_explicit_executed_by_maps_to_software_requirements_with_provenance(self):
        report, _ = map_ok([program(), instance(0, executed_by=PROGRAM_URL)])
        record = report["aggregations"][1]

        self.assertEqual(record["codemeta"]["softwareRequirements"], [PROGRAM_URL])
        prov = provenance_for(record, "softwareRequirements")
        self.assertEqual(prov["scope"], "aggregation")
        self.assertEqual(prov["source_field"], "executed_by")
        self.assertEqual(prov["rule"], "explicit-relationship")
        self.assertEqual(prov["resolution"], "same-resource-modelprogram")
        self.assertTrue(prov["rationale"])

    def test_scheme_and_fragment_differences_still_resolve_in_resource(self):
        executed_by = PROGRAM_URL.replace("https://", "http://") + "#program"
        report, _ = map_ok([program(), instance(0, executed_by=executed_by)])
        record = report["aggregations"][1]

        self.assertEqual(record["codemeta"]["softwareRequirements"], [executed_by])
        self.assertEqual(provenance_for(record, "softwareRequirements")["resolution"], "same-resource-modelprogram")

    def test_executed_by_outside_the_resource_is_kept_and_marked_unresolved(self):
        record = map_ok([instance(0, executed_by=EXTERNAL_PROGRAM_URL)])[0]["aggregations"][0]

        self.assertEqual(record["codemeta"]["softwareRequirements"], [EXTERNAL_PROGRAM_URL])
        self.assertEqual(provenance_for(record, "softwareRequirements")["resolution"], "external-or-unresolved")

    def test_absent_executed_by_is_not_guessed_from_names_files_or_co_location(self):
        # One co-located ModelProgram, a matching name, and a shared file name:
        # none of these is an explicit relationship.
        same_name = instance(0, title="SUMMA", files=["summa.exe"], executed_by=None)
        report, files = map_ok([program(), same_name])
        record = report["aggregations"][1]

        self.assertNotIn("softwareRequirements", record["codemeta"])
        self.assertNotIn("softwareRequirements", files[1])
        self.assertIsNone(provenance_for(record, "softwareRequirements"))
        self.assertIn(
            {"field": "softwareRequirements", "issue": "missing-execution-relationship"}, record["quality_issues"]
        )

    def test_blank_executed_by_counts_as_absent(self):
        record = map_ok([instance(0, executed_by="  ")])[0]["aggregations"][0]

        self.assertNotIn("softwareRequirements", record["codemeta"])

    def test_modelprogram_records_get_no_execution_relationship_or_issue(self):
        record = map_ok([program()])[0]["aggregations"][0]

        self.assertNotIn("softwareRequirements", record["codemeta"])
        self.assertNotIn("missing-execution-relationship", [q["issue"] for q in record["quality_issues"]])


class ReportAndGateTests(unittest.TestCase):
    def test_report_discloses_loose_codemeta_fit_for_instances(self):
        report, _ = map_ok([instance(0)])

        self.assertIn("ModelInstance", report["notes"]["modelinstance_codemeta_fit"])
        self.assertNotIn("deferred_modelinstance_count", report["notes"])

    def test_unmapped_instance_fields_do_not_become_codemeta_properties(self):
        record = map_ok(
            [instance(0, includes_model_output=True, program_schema_json_values="https://hs/values.json")]
        )[0]["aggregations"][0]

        mapped_sources = {p["source_field"] for p in record["provenance"]}
        self.assertFalse(mapped_sources & {"includes_model_output", "program_schema_json", "program_schema_json_values"})

    def test_incomplete_collection_with_instances_is_rejected(self):
        proc, report, files = run_mapper(snapshot_with([instance(0, executed_by=PROGRAM_URL)], status="failed"))

        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("incomplete", proc.stderr)
        self.assertIsNone(report)
        self.assertEqual(files, [])


if __name__ == "__main__":
    unittest.main()
