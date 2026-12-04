"""End-to-end tests of the maintained HydroShare assessment commands (CAM-1493).

Runs the public collector and mapper commands in sequence, as an assessment
does. hsclient is replaced at its import boundary by a small fake package
built from fixtures, so no network access is needed. The fake reproduces live
hsclient shapes observed on 2026-12-04 (hsclient 1.1.9, hsmodels 1.1.2):
pydantic metadata whose default dump keeps non-JSON URL objects, an enum
`type` with a `.value`, nested aggregations inside a FileSet, and creator
email addresses. It has no download or write methods, so calling one fails.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
COLLECTOR = SCRIPTS / "hydroshare_collect.py"
MAPPER = SCRIPTS / "hydroshare_map.py"

FAKE_HSCLIENT = textwrap.dedent(
    '''
    import json
    import os

    __version__ = "0.0.0-fake"


    class _Url:
        """Stands in for pydantic AnyUrl: printable, but not JSON serializable."""

        def __init__(self, text):
            self._text = text

        def __str__(self):
            return self._text


    class _Type:
        def __init__(self, value):
            self.value = value


    class _Metadata:
        def __init__(self, data):
            self._data = data
            self.type = _Type(data["type"]) if "type" in data else None
            self.url = _Url(data["url"]) if data.get("url") else None
            self.title = data.get("title")

        def model_dump(self, mode="python", by_alias=False):
            data = json.loads(json.dumps(self._data))
            if mode != "json":
                data = {k: _Url(v) if k == "url" and v else v for k, v in data.items()}
            return data


    class _Aggregation:
        def __init__(self, spec):
            self._spec = spec

        @property
        def metadata(self):
            if "metadata_error" in self._spec:
                raise RuntimeError(self._spec["metadata_error"])
            return _Metadata(self._spec["metadata"])

        def files(self):
            return list(self._spec.get("files", []))

        def aggregations(self):
            if "aggregations_error" in self._spec:
                raise RuntimeError(self._spec["aggregations_error"])
            return [_Aggregation(child) for child in self._spec.get("aggregations", [])]


    class _Resource(_Aggregation):
        def system_metadata(self):
            return self._spec.get("system_metadata", {})


    class HydroShare:
        def __init__(self, *args, **kwargs):
            if args or kwargs:
                raise AssertionError("collection must be anonymous")

        def resource(self, resource_id):
            with open(os.environ["FAKE_HSCLIENT_FIXTURE"], encoding="utf-8") as fh:
                spec = json.load(fh)[resource_id]
            if "open_error" in spec:
                raise RuntimeError(spec["open_error"])
            return _Resource(spec)
    '''
)

MIXED_ID = "5d5da76611d64b7a8105fadbc5ac7828"
RESOURCE_URL = f"http://www.hydroshare.org/resource/{MIXED_ID}"
DOI = f"https://doi.org/10.4211/hs.{MIXED_ID}"
PROGRAM_URL = f"{RESOURCE_URL}/data/contents/model-program/model-program_resmap.xml#aggregation"
NESTED_PROGRAM_URL = f"{RESOURCE_URL}/data/contents/tools/second/second_resmap.xml#aggregation"
INSTANCE_URL = f"{RESOURCE_URL}/data/contents/run/run_resmap.xml#aggregation"

PARENT_METADATA = {
    "url": RESOURCE_URL,
    "identifier": DOI,
    "title": "SUMMA 2.0.0",
    "abstract": "Parent abstract describing the whole resource.",
    "subjects": ["parent-topic"],
    "created": "2017-06-01T00:00:00Z",
    "rights": {"statement": "CC BY", "url": "http://creativecommons.org/licenses/by/4.0/"},
    "creators": [
        {"name": "Martyn Clark", "email": "martyn@example.org", "creator_order": 1, "identifiers": {}},
        {"name": "Bart Nijssen", "email": "bart@example.org", "creator_order": 2, "identifiers": {}},
    ],
    "contributors": [],
}

PROGRAM = {
    "metadata": {
        "type": "ModelProgram",
        "url": PROGRAM_URL,
        "title": "model-program",
        "version": "2.0.0",
        "release_date": "2017-05-30",
        "code_repository": "https://github.com/NCAR/summa",
        "website": "http://www.ral.ucar.edu/projects/summa",
        "rights": {"statement": "CC BY", "url": "http://creativecommons.org/licenses/by/4.0/"},
        "subjects": ["hydrologic", "modeling", "framework"],
        "programming_languages": [],
        "operating_systems": [],
        "additional_metadata": {},
    },
    "files": ["model-program/summa-2.0.0.zip", "model-program/README.md", "model-program/summa.exe"],
}

NESTED_PROGRAM = {
    "metadata": {
        "type": "ModelProgram",
        "url": NESTED_PROGRAM_URL,
        "title": "Second model",
        "rights": None,
        "subjects": [],
        "additional_metadata": {"Description": "Direct aggregation description."},
    },
    "files": ["tools/second/second.py"],
}

INSTANCE = {
    "metadata": {
        "type": "ModelInstance",
        "url": INSTANCE_URL,
        "title": None,
        "rights": None,
        "subjects": [],
        "executed_by": PROGRAM_URL.replace("http://", "https://"),
        "includes_model_output": False,
        "additional_metadata": {},
    },
    "files": ["run/config.txt"],
}


def generic(name: str, type_name: str = "Generic", **extra) -> dict:
    return {
        "metadata": {"type": type_name, "url": f"{RESOURCE_URL}/data/contents/{name}#aggregation", "title": name},
        "files": [f"{name}/data.csv"],
        **extra,
    }


def resource(aggregations: list[dict], metadata: dict | None = None, **extra) -> dict:
    return {
        "metadata": metadata or PARENT_METADATA,
        "system_metadata": {"resource_id": MIXED_ID, "doi": DOI},
        "files": [],
        "aggregations": aggregations,
        **extra,
    }


def mixed_resource() -> dict:
    # The nested ModelProgram is also listed at top level to check it is collected once.
    fileset = generic("tools", type_name="FileSet", aggregations=[NESTED_PROGRAM])
    return resource([PROGRAM, generic("forcing"), fileset, NESTED_PROGRAM, INSTANCE])


class Workflow:
    """Runs the collector and mapper commands against one fixture resource."""

    def __init__(self, tmp: Path, spec: dict, resource_id: str = MIXED_ID):
        fake = tmp / "fake" / "hsclient"
        fake.mkdir(parents=True)
        (fake / "__init__.py").write_text(FAKE_HSCLIENT, encoding="utf-8")
        fixture = tmp / "fixture.json"
        fixture.write_text(json.dumps({resource_id: spec}), encoding="utf-8")
        self.env = {
            **os.environ,
            "PYTHONPATH": str(tmp / "fake"),
            "PYTHONDONTWRITEBYTECODE": "1",
            "FAKE_HSCLIENT_FIXTURE": str(fixture),
        }
        self.snapshot_path = tmp / "raw" / "hydroshare-snapshot.json"
        self.snapshot_path.parent.mkdir()
        self.out_dir = tmp / "codemeta"
        self.resource_id = resource_id

    def run(self, script: Path, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, str(script), *args], capture_output=True, text=True, env=self.env)

    def collect(self) -> tuple[subprocess.CompletedProcess, dict | None, str]:
        url = f"https://www.hydroshare.org/resource/{self.resource_id}/"
        proc = self.run(COLLECTOR, url, "--out", str(self.snapshot_path))
        text = self.snapshot_path.read_text(encoding="utf-8") if self.snapshot_path.exists() else ""
        return proc, json.loads(text) if text else None, text

    def map(self) -> tuple[subprocess.CompletedProcess, dict | None, list[str]]:
        proc = self.run(MAPPER, str(self.snapshot_path), "--out-dir", str(self.out_dir))
        report_path = self.out_dir / "mapping-report.json"
        report = json.loads(report_path.read_text(encoding="utf-8")) if report_path.exists() else None
        written = sorted(p.name for p in self.out_dir.iterdir()) if self.out_dir.exists() else []
        return proc, report, written

    def codemeta(self, name: str) -> dict:
        return json.loads((self.out_dir / name).read_text(encoding="utf-8"))


def by_field(record: dict, field: str) -> dict | None:
    return next((p for p in record["provenance"] if p["field"] == field), None)


class MixedResourceWorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.workflow = Workflow(Path(cls._tmp.name), mixed_resource())
        cls.collect_proc, cls.snapshot, cls.snapshot_text = cls.workflow.collect()
        cls.map_proc, cls.report, cls.written = cls.workflow.map()
        cls.records = {r["url"]: r for r in cls.report["aggregations"]} if cls.report else {}

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def test_collection_completes_with_scoped_snapshot_sections(self):
        self.assertEqual(self.collect_proc.returncode, 0, self.collect_proc.stderr)
        self.assertEqual(self.snapshot["collection"], {"status": "complete", "errors": []})
        self.assertEqual(self.snapshot["resource_id"], MIXED_ID)
        self.assertEqual(self.snapshot["versions"]["hsclient"], "0.0.0-fake")
        self.assertIn("hsmodels", self.snapshot["versions"])
        self.assertTrue(self.snapshot["retrieved_at"])
        self.assertEqual(self.snapshot["global"]["metadata"]["title"], PARENT_METADATA["title"])
        self.assertEqual(self.snapshot["global"]["system_metadata"]["doi"], DOI)

    def test_snapshot_inventories_each_aggregation_once_including_nested(self):
        self.assertEqual(
            self.snapshot["scope_gate"],
            {
                "aggregation_count": 5,
                "type_counts": {"ModelProgram": 2, "Generic": 1, "FileSet": 1, "ModelInstance": 1},
                "in_scope": True,
            },
        )
        collected = [(a["type"], a["url"], a["parent"]) for a in self.snapshot["aggregations"]]
        self.assertEqual(
            collected,
            [
                ("ModelProgram", PROGRAM_URL, None),
                ("ModelProgram", NESTED_PROGRAM_URL, generic("tools")["metadata"]["url"]),
                ("ModelInstance", INSTANCE_URL, None),
            ],
        )
        self.assertEqual(sorted(o["type"] for o in self.snapshot["other_aggregations"]), ["FileSet", "Generic"])
        self.assertEqual(len(self.snapshot["aggregations"][0]["files"]), 3)
        self.assertEqual(self.snapshot["aggregations"][2]["metadata"]["executed_by"], INSTANCE["metadata"]["executed_by"])

    def test_snapshot_excludes_creator_email_addresses(self):
        self.assertNotIn("@example.org", self.snapshot_text)
        self.assertEqual(
            [c["name"] for c in self.snapshot["global"]["metadata"]["creators"]], ["Martyn Clark", "Bart Nijssen"]
        )

    def test_mapping_writes_one_resource_record_and_one_record_per_model_aggregation(self):
        self.assertEqual(self.map_proc.returncode, 0, self.map_proc.stderr)
        self.assertEqual(
            self.written,
            [
                "aggregation-0-codemeta.json",
                "aggregation-1-codemeta.json",
                "aggregation-2-codemeta.json",
                "mapping-report.json",
                "resource-codemeta.json",
            ],
        )
        self.assertEqual(
            [(r["type"], r["url"]) for r in self.report["aggregations"]],
            [("ModelProgram", PROGRAM_URL), ("ModelProgram", NESTED_PROGRAM_URL), ("ModelInstance", INSTANCE_URL)],
        )
        identifiers = [self.workflow.codemeta(f"aggregation-{i}-codemeta.json")["identifier"] for i in range(3)]
        self.assertEqual(identifiers, [PROGRAM_URL, NESTED_PROGRAM_URL, INSTANCE_URL])

    def test_standalone_resource_record_keeps_resource_scope(self):
        resource_codemeta = self.workflow.codemeta("resource-codemeta.json")

        self.assertEqual(resource_codemeta["identifier"], DOI)
        self.assertEqual(resource_codemeta["keywords"], ["parent-topic"])
        self.assertTrue(all(p["scope"] == "resource" for p in self.report["resource"]["provenance"]))

    def test_direct_aggregation_values_are_kept_and_disclosed_as_direct(self):
        record = self.records[PROGRAM_URL]
        codemeta = record["codemeta"]

        self.assertEqual(codemeta["name"], "model-program")
        self.assertEqual(codemeta["version"], "2.0.0")
        self.assertEqual(codemeta["datePublished"], "2017-05-30")
        self.assertEqual(codemeta["codeRepository"], "https://github.com/NCAR/summa")
        self.assertEqual(codemeta["keywords"], ["hydrologic", "modeling", "framework"])
        self.assertIn({"field": "name", "issue": "generic-title", "value": "model-program"}, record["quality_issues"])
        for field in ("name", "version", "license", "keywords"):
            self.assertEqual(record["presence"][field], {"present": True, "origin": "direct"}, field)
        self.assertEqual(record["presence"]["programmingLanguage"], {"present": False, "origin": None})

    def test_allowed_inheritance_counts_as_present_but_is_disclosed_as_inherited(self):
        program = self.records[PROGRAM_URL]
        nested = self.records[NESTED_PROGRAM_URL]
        instance = self.records[INSTANCE_URL]

        self.assertEqual([a["name"] for a in program["codemeta"]["author"]], ["Martyn Clark", "Bart Nijssen"])
        self.assertEqual(program["presence"]["author"], {"present": True, "origin": "inherited"})
        self.assertEqual(by_field(program, "author")["scope"], "resource")
        self.assertEqual(nested["presence"]["license"], {"present": True, "origin": "inherited"})
        self.assertEqual(instance["codemeta"]["name"], PARENT_METADATA["title"])
        self.assertEqual(instance["presence"]["name"], {"present": True, "origin": "inherited"})

    def test_description_inheritance_is_flagged_provisional(self):
        program = self.records[PROGRAM_URL]

        self.assertEqual(program["codemeta"]["description"], PARENT_METADATA["abstract"])
        self.assertEqual(
            program["presence"]["description"], {"present": True, "origin": "inherited", "policy": "provisional"}
        )
        self.assertEqual(by_field(program, "description")["rule"], "inherited-parent-provisional")
        self.assertEqual(self.records[NESTED_PROGRAM_URL]["presence"]["description"], {"present": True, "origin": "direct"})
        self.assertTrue(self.report["notes"]["description_inheritance_policy"].startswith("provisional"))
        self.assertIn("provisional", self.map_proc.stdout)

    def test_prohibited_inheritance_does_not_occur(self):
        nested = self.records[NESTED_PROGRAM_URL]

        for field in ("keywords", "datePublished", "version", "codeRepository", "url"):
            self.assertNotIn(field, nested["codemeta"], field)
            self.assertEqual(nested["presence"][field], {"present": False, "origin": None}, field)
        for record in self.records.values():
            self.assertNotEqual(record["codemeta"]["identifier"], DOI)
            self.assertNotIn("maintainer", record["codemeta"])
            self.assertNotIn("dateCreated", record["codemeta"])

    def test_explicit_execution_relationship_resolves_within_the_resource(self):
        instance = self.records[INSTANCE_URL]

        self.assertEqual(instance["codemeta"]["softwareRequirements"], [INSTANCE["metadata"]["executed_by"]])
        self.assertEqual(by_field(instance, "softwareRequirements")["resolution"], "same-resource-modelprogram")
        self.assertEqual(instance["presence"]["softwareRequirements"], {"present": True, "origin": "direct"})


class IncompleteCollectionTests(unittest.TestCase):
    def run_workflow(self, spec: dict):
        with tempfile.TemporaryDirectory() as tmp:
            workflow = Workflow(Path(tmp), spec)
            collected = workflow.collect()
            mapped = workflow.map()
        return collected, mapped

    def assert_rejected(self, collected, mapped):
        (collect_proc, snapshot, _), (map_proc, report, written) = collected, mapped
        self.assertEqual(collect_proc.returncode, 2, collect_proc.stderr)
        self.assertIn("incomplete", collect_proc.stderr)
        self.assertEqual(snapshot["collection"]["status"], "failed")
        self.assertNotEqual(map_proc.returncode, 0)
        self.assertIn("incomplete", map_proc.stderr)
        self.assertIsNone(report)
        self.assertEqual(written, [])
        return snapshot

    def test_unreadable_aggregation_keeps_partial_evidence_and_blocks_mapping(self):
        broken = {"metadata_error": "1 validation error for ModelProgramMetadata"}
        snapshot = self.assert_rejected(*self.run_workflow(resource([PROGRAM, broken])))

        self.assertEqual([a["url"] for a in snapshot["aggregations"]], [PROGRAM_URL])
        self.assertEqual(snapshot["collection"]["errors"][0]["scope"], "aggregations.metadata")
        self.assertIn("validation error", snapshot["collection"]["errors"][0]["message"])

    def test_access_denial_is_a_failure_not_missing_metadata(self):
        snapshot = self.assert_rejected(*self.run_workflow({"open_error": "401 Unauthorized"}))

        self.assertEqual(snapshot["collection"]["errors"], [{"scope": "resource.open", "message": "401 Unauthorized"}])
        self.assertIsNone(snapshot["scope_gate"]["in_scope"])

    def test_failed_aggregation_listing_leaves_scope_undecided(self):
        snapshot = self.assert_rejected(*self.run_workflow(resource([], aggregations_error="502 Bad Gateway")))

        self.assertIsNone(snapshot["scope_gate"]["in_scope"])


class BlankAndOutOfScopeTests(unittest.TestCase):
    def test_blank_optional_fields_are_assessable_without_invented_values(self):
        blank_parent = {**PARENT_METADATA, "abstract": "", "subjects": []}
        blank_program = {
            "metadata": {
                "type": "ModelProgram",
                "url": PROGRAM_URL,
                "title": " ",
                "version": "",
                "release_date": None,
                "code_repository": None,
                "rights": None,
                "subjects": [],
                "programming_languages": [],
            },
            "files": [],
        }
        with tempfile.TemporaryDirectory() as tmp:
            workflow = Workflow(Path(tmp), resource([blank_program], metadata=blank_parent))
            collect_proc, snapshot, _ = workflow.collect()
            map_proc, report, _ = workflow.map()

        self.assertEqual(collect_proc.returncode, 0, collect_proc.stderr)
        self.assertEqual(snapshot["collection"]["status"], "complete")
        self.assertEqual(map_proc.returncode, 0, map_proc.stderr)
        record = report["aggregations"][0]
        for field in ("description", "version", "datePublished", "codeRepository", "keywords", "programmingLanguage"):
            self.assertNotIn(field, record["codemeta"], field)
            self.assertEqual(record["presence"][field], {"present": False, "origin": None}, field)
        self.assertEqual(record["presence"]["name"], {"present": True, "origin": "inherited"})

    def test_resource_without_model_aggregations_stops_without_codemeta(self):
        spec = resource([generic("shapes", type_name="GeoFeature"), generic("files", type_name="FileSet")])
        with tempfile.TemporaryDirectory() as tmp:
            workflow = Workflow(Path(tmp), spec)
            collect_proc, snapshot, _ = workflow.collect()
            map_proc, report, written = workflow.map()

        self.assertEqual(collect_proc.returncode, 3)
        self.assertEqual(snapshot["collection"]["status"], "complete")
        self.assertEqual(snapshot["scope_gate"]["type_counts"], {"GeoFeature": 1, "FileSet": 1})
        self.assertFalse(snapshot["scope_gate"]["in_scope"])
        self.assertEqual(map_proc.returncode, 3)
        self.assertIn("does not apply", map_proc.stderr)
        self.assertIsNone(report)
        self.assertEqual(written, [])


if __name__ == "__main__":
    unittest.main()
