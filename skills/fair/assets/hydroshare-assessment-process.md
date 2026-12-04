# HydroShare FAIR Assessment Process (Model Programs and Model Instances)

> Process asset for the `fair` skill. Use it when the research object is a HydroShare resource **that contains a ModelProgram or ModelInstance aggregation**. It describes the process only. It is not an assessment result, and nothing here has been run against any particular resource.

| Parameter | Value |
|-----------|-------|
| `RESOURCE_URL` | The HydroShare resource URL (for example `https://www.hydroshare.org/resource/<32-char-id>/`) or the bare 32-character resource id. Required. |
| Output location | `omf-artifacts/fair/` |
| Access mode | Anonymous, read-only, metadata-only |
| `FAIR_SKILL_DIR` | The installed `fair` skill directory. The collector is `$FAIR_SKILL_DIR/scripts/hydroshare_collect.py` and the mapper is `$FAIR_SKILL_DIR/scripts/hydroshare_map.py`. |

## 1. Principles

1. **Scope: model resources only.** The process applies only when the resource holds at least one ModelProgram or ModelInstance aggregation (Step 1). Otherwise stop and report that it does not apply.
2. **Run the maintained commands unchanged.** Collect with the maintained collector and map with the maintained mapper. Do not write, generate, or patch Python (or any other code) to extract HydroShare metadata or convert it to CodeMeta during an assessment, and do not hand-edit the snapshot or the mapper's output. The collector uses only the public [`hsclient`](https://pypi.org/project/hsclient/) interface. Do not scrape landing pages or hand-write REST calls; landing pages render mostly unpopulated UI templates and can show values (for example "no keywords") that the metadata does not support. If a command cannot handle a resource, record the step as blocked, keep the command's output and error as evidence, and report the defect to the skill maintainers.
3. **Collection and mapping are separate operations.** Collection is the only step that uses the network and writes one saved snapshot. Mapping reads only that snapshot. To revise or repeat mapping, rerun the mapper on the same snapshot. Collect again only to refresh the evidence, which produces a new snapshot with a new retrieval time.
4. **Keep two metadata scopes apart.** *Resource* (global) metadata describes the whole resource. *Aggregation* metadata describes one aggregation (a grouping of files with its own metadata). The snapshot stores them in separate sections, and every mapped CodeMeta value records its source scope, source field, and rule (Step 3).
5. **Download the minimum.** A FAIR assessment needs metadata and file listings, and at most a small README. It does not need the data, and model contents are never executed. Log every content download with its reason.
6. **The CodeMeta records are what is analysed.** Derive FAIR findings from the mapped CodeMeta records. Record file-level facts as supplementary observations that are not scored.
7. **Keep observed, inferred and unknown separate.** Tag each claim `Observed`, `Inferred` or `Unknown`. Never fill a missing value. A value inherited from the resource into an aggregation record is `Inferred` until the aggregation declares it.
8. **An incomplete collection is not an assessment.** A collection error is never evidence that metadata is absent. Do not map, score, or report FAIR status from an incomplete collection (Step 1).

`FAIRRS-Evaluation` is an external repository (<https://github.com/CUAHSI/FAIRRS-Evaluation>). Step 5 needs a local checkout of it for the FAIR-metric crosswalk and the evaluator. If it is not available, collection and mapping can still run, but record Steps 5a and 5b as blocked and report the assessment as incomplete. Do not reconstruct the crosswalk or the evaluator from memory.

```mermaid
flowchart TD
  A[0. Environment] --> B[1-2. Collect snapshot with the maintained collector]
  B -->|exit 3: no ModelProgram or ModelInstance| X[Stop: not applicable]
  B -->|exit 2: collection incomplete| Y[Stop: report incomplete collection]
  B -->|exit 0: complete, in scope| D[3. Map snapshot with the maintained mapper]
  D --> E[4. Validate CodeMeta]
  E --> F[5. FAIR analysis per CodeMeta record]
  F --> G[6. Produce FAIR artifacts]
  G --> H[7. Coherence check and handoffs]
  B -.-> S[Supplementary file evidence]
  S -.-> G
```

## 2. Steps

### Step 0: Environment

- Create a virtual environment inside the workspace (`python3 -m venv`) and install `hsclient` from PyPI. The collector records the installed `hsclient` and `hsmodels` versions in the snapshot. The mapper needs only the Python standard library.
- Network hosts needed, each of which needs user approval: `pypi.org` and `files.pythonhosted.org` (install) and `www.hydroshare.org` (collection).
- Collection is anonymous (`HydroShare()` with no credentials) and calls no write or download method. A private or discoverable-only resource fails to open; the collector records that as a collection failure. Do not ask for credentials unless the user offers them.
- If `hsclient` cannot be installed or HydroShare cannot be reached, record the environment as blocked and stop. Do not substitute another collection method or report results that were not collected.

### Steps 1–2: Collect the snapshot and apply the scope gate

Run the collector with the resource URL or id:

```bash
python3 "$FAIR_SKILL_DIR/scripts/hydroshare_collect.py" "$RESOURCE_URL" --out omf-artifacts/fair/raw/hydroshare-snapshot.json
```

The collector opens the resource, reads the resource metadata, system metadata and file listing, and walks every aggregation, including aggregations nested inside others (for example a FileSet), recording each once. For each ModelProgram and ModelInstance aggregation it keeps the complete aggregation metadata and file listing. Other aggregation types are inventoried by `type`, `url` and `title` only. It does not store creator or contributor email addresses, phone numbers, or postal addresses. The snapshot looks like this:

```json
{
  "resource_id": "...",
  "retrieved_at": "...",
  "versions": {"hsclient": "...", "hsmodels": "..."},
  "scope_gate": {"aggregation_count": 0, "type_counts": {}, "in_scope": true},
  "global": {"metadata": {}, "system_metadata": {}, "files": []},
  "aggregations": [
    {"url": "...", "type": "ModelProgram", "parent": null, "metadata": {}, "files": []}
  ],
  "other_aggregations": [{"url": "...", "type": "...", "title": "..."}],
  "collection": {"status": "complete", "errors": []}
}
```

Act on the exit status:

| Exit | Meaning | Action |
|---|---|---|
| `0` | Collection complete; at least one ModelProgram or ModelInstance aggregation. | Continue to Step 3. |
| `3` | Collection complete; no ModelProgram or ModelInstance aggregation. | **Stop.** Report the observed aggregation types and counts from `scope_gate.type_counts`, state that this process does not apply, and write no artifacts from it. If a FAIR Management Plan is being produced for other reasons, add the resource to the Research Object Inventory with the note "no ModelProgram or ModelInstance aggregation; HydroShare model process not applied", and continue under the skill's general workflow. |
| `2` | Collection incomplete. The snapshot is written with `collection.status` `failed` and each failed scope and error message under `collection.errors`. | **Stop.** Do not map, score, or report FAIR status. Report the failed scopes and errors, keep the partial snapshot as evidence, and record each affected object's status as `Unknown (collection incomplete)`. When `scope_gate.in_scope` is `null`, scope itself is `Unknown`. Access denial (for example `401`), request failures, and metadata that `hsmodels` cannot parse are collection failures, never missing metadata. |
| `1` | Invalid resource identifier, or `hsclient` not installed. No snapshot. | Fix the input or the environment (Step 0), or record the step as blocked. |

Blank, null, and empty optional fields are not collection errors. They stay in the snapshot as collected and are assessed as missing evidence in Step 5, without invented values.

Legacy HydroShare "Model Program Resource" or "Model Instance Resource" types are not aggregations and do not satisfy the gate.

Do not call `hsclient` download methods (`res.download()`, `folder_download`, `file_download`, `aggregation_download`, `agg.as_data_object()`) or any write or structural method (`save`, `delete`, `file_upload`, `file_aggregate`, `aggregation_remove`, `aggregation_move`, `aggregation_delete`, `set_sharing_status`, and similar). One small README download is allowed only when a stated question needs it. Record that download (file, size, reason) in the assessment report and provenance manifest, not in the snapshot.

Aggregation `additional_metadata` is free text and is stored as collected. Do not repeat personal data from it in any artifact.

### Step 3: Map the snapshot to CodeMeta

Run the mapper on the saved snapshot. It uses no network access:

```bash
python3 "$FAIR_SKILL_DIR/scripts/hydroshare_map.py" omf-artifacts/fair/raw/hydroshare-snapshot.json --out-dir omf-artifacts/fair/codemeta
```

It writes:

- `resource-codemeta.json`: the standalone resource record, mapped from resource metadata only;
- `aggregation-<n>-codemeta.json`: one record per ModelProgram or ModelInstance aggregation, in snapshot order. Several physical files in one aggregation still give one record, and other aggregation types give none;
- `mapping-report.json`: for every record, the CodeMeta values, their `provenance`, and, for aggregations, `presence`, `quality_issues` and `conflicts`. Name each aggregation record in the inventory by its `url` as given in the report.

Exit `1` means the snapshot is incomplete or unreadable, and the mapper writes nothing. Return to Step 1 and do not work around it. Exit `3` means the snapshot holds no ModelProgram or ModelInstance aggregation: apply the Step 1 stop. Report the records separately and do not merge them.

A ModelProgram is software, so its record is a CodeMeta `SoftwareSourceCode`. A ModelInstance is a configured model run (inputs, and optionally outputs). The mapper also writes it as `SoftwareSourceCode`, which fits only loosely. The report says so in `notes.modelinstance_codemeta_fit`, and the assessment must say so too.

**3.1 Resource record.** The standalone resource record is independent of the aggregation rules below:

| HydroShare (resource) | CodeMeta |
|---|---|
| `title` | `name` |
| `abstract` | `description` |
| `creators` (in order) | `author` |
| `subjects` | `keywords` |
| `rights` (`url`, else `statement`) | `license` |
| `identifier` (else `url`) | `identifier` |

Every other resource field stays unmapped in the snapshot (issue D).

**3.2 Aggregation mapping.** `FAIRRS-Evaluation` has no crosswalk for aggregation metadata. The mapper's aggregation mapping is therefore a **proposal** derived from the `hsmodels` aggregation field definitions and CodeMeta 3.0 terms. Label the aggregation records `extended`, and report the mapping upstream as a suggested crosswalk.

| Aggregation field | CodeMeta | Note |
|---|---|---|
| `url` | `identifier` | The aggregation's own HydroShare URL. It is not a DOI. The resource DOI belongs to the whole resource. |
| `title` | `name` | 3.3 |
| `additional_metadata` key `Description` | `description` | 3.3. `hsmodels` aggregations have no abstract. |
| `rights` (`url`, else `statement`) | `license` | 3.3 |
| `subjects` | `keywords` | Aggregation only (3.3). |
| `release_date` | `datePublished` | CodeMeta has no release-date term. Report the choice. |
| `version` | `version` | |
| `code_repository` | `codeRepository` | The real source repository (issue F). |
| `website` | `url` | A site maintained by the model developers. |
| `programming_languages` | `programmingLanguage` | |
| `operating_systems` | `operatingSystem` | |
| `executed_by` (ModelInstance) | `softwareRequirements` | The URL of the ModelProgram that runs this instance, mapped only when the field is present and never inferred from similar names, shared files, or co-location. The provenance entry gives a `rationale` and a `resolution`: `same-resource-modelprogram` when it matches a ModelProgram `url` in the same resource (scheme `http`/`https` and any fragment ignored), otherwise `external-or-unresolved`. A missing value is listed under `quality_issues`. |

Kept in the snapshot without a CodeMeta target, as supplementary evidence: `type`, `language` (the metadata language, not a programming language), `spatial_coverage`, `period_coverage`, ModelProgram `file_types` and `program_schema_json`, and ModelInstance `includes_model_output`, `program_schema_json` and `program_schema_json_values`.

**3.3 Inheritance, presence, and conflicts.** Aggregation metadata has **no creators, abstract, or created and modified dates**. Parent inheritance is a fixed allowlist, not a general merge. The mapper applies it as follows:

1. It uses the aggregation's own value when it has a non-empty one. Null, empty, and whitespace-only values count as absent.
2. Otherwise it inherits from the resource only for these properties:
   - `author` from the resource creators, in their listed order. The resource's authors may not be the model's developers.
   - `license` from the resource rights.
   - `name` from the resource title. An explicit aggregation title is kept even if it is generic, such as `model-program`, and listed as a `generic-title` quality issue instead of being renamed.
   - `description` from the resource abstract. **This fallback is provisional and requires future discussion.** A resource abstract may not describe each aggregation accurately, especially when the resource holds several models. Every finding that relies on an inherited description must say that the policy is provisional and under review.
3. It inherits nothing else. `keywords` come only from the aggregation subjects, even when that list is empty. The resource DOI or identifier is never the aggregation `identifier`. `version`, `codeRepository`, `url`, `programmingLanguage`, `operatingSystem` and `datePublished` come only from the aggregation. Resource ownership does not make anyone a `maintainer`, and resource created, modified and publication dates are not software dates. These properties stay absent (`Unknown`) when the aggregation does not supply them.
4. Where both scopes give different values for `name`, `author`, `license`, `description` or `keywords`, the aggregation record uses the aggregation value and `conflicts` lists the difference with the value used. Keyword lists are compared without regard to order and are never merged.

How to read the report:

| Report entry | Meaning | Field-origin label |
|---|---|---|
| `provenance` scope `aggregation`, rule `direct` | Declared by the aggregation | `Aggregation` (`Observed`) |
| `provenance` scope `resource`, rule `inherited-parent` | Inherited from the resource | `Global-inherited` (`Inferred`) |
| `provenance` rule `inherited-parent-provisional` | Description inherited under the provisional policy | `Global-inherited` (`Inferred`, provisional) |
| `provenance` rule `explicit-relationship` | ModelInstance `softwareRequirements` from `executed_by` | `Aggregation` (`Observed`) |
| No `provenance` entry | Not supplied | `Unknown` |

Each aggregation record's `presence` table gives, per CodeMeta property, `present` and an `origin` of `direct`, `inherited`, or `null`. An inherited description also carries `policy: provisional`.

**3.4 Issues to raise rather than resolve silently.**

- **A. The upstream crosswalk maps `availability` → `license`, which is a category error.** `availability` is a status such as `published`, not a licence. The mapper uses `rights` instead. Report the difference to the crosswalk maintainers.
- **B. The crosswalk named "model instance" holds only global fields.** It has no aggregation-level fields, and nothing for ModelProgram or ModelInstance specifics. 3.2 is the proposal that fills that gap.
- **C. Do not carry over `hydroshare2codemeta.py` behaviour.** In particular, its `review` ("Reviewed and accepted for publication in HydroShare"), added to every published resource, has no supporting evidence and would make the R3 check pass wrongly. The maintained mapper does not add it.
- **D. Useful resource fields have no mapping.** These are `contributors`, `awards` (funding), `relations`, `citation`, and dates. They remain in the snapshot. Report them as supplementary evidence. Do not add them to the CodeMeta records by hand.
- **E. Aggregation-level fields lack identity and credit.** There is no creator, date, or persistent identifier at aggregation scope. Report this as a limit of the source metadata, not as a defect of the resource.
- **F. `codeRepository` has two meanings.** The upstream global crosswalk puts the HydroShare landing page there. A ModelProgram's `code_repository` is the actual source repository, and the mapper uses only that, leaving `codeRepository` absent when the aggregation has none.
- **G. Upstream precedent is partial.** `schemas/hydroshare/utils/query_hydroshare_repository.py` in `FAIRRS-Evaluation` keeps only the first ModelProgram, reads a private attribute, and signs in interactively. The maintained collector does none of these. Do not copy those behaviours.

### Step 4: Validate

Validate every record with `codemeticulous`, the validator the evaluator uses. If a record fails validation, report the error and do not score it.

### Step 5: FAIR analysis on the CodeMeta records

Analyse each record separately. A ModelProgram, a ModelInstance and the resource that contains them are different research objects.

**5a. Property coverage (primary).** Use `crosswalks/codemeta_fairmetrics.md`. For each FAIR metric (FM-F1A to FM-R1.3), record which CodeMeta properties are present or absent in each record. An inherited value counts as present. Give each property its origin from `presence` (`Aggregation`, `Global-inherited`, or `Unknown`) and keep that origin visible in every finding. A metric met only through an inherited value is met `Inferred`, not by direct aggregation declaration. Output: a metric-by-property table per record with an origin column.

**5b. `fair4rs_comses` evaluator.** Run it as `python main.py --file <codemeta.json> --output <dir>` from `evaluators/fair4rs_comses`. It needs `codemeticulous`, `pydantic`, `requests` and `pandas`. Include these caveats in the report:

- The indicators are written for **software**, so they fit ModelProgram records best. For ModelInstance and resource records, I1, R2 and R3 mostly do not apply. Report them as *not applicable / not evidenced*, not as failures.
- Defects observed in the evaluator source, to work around without editing it (log each workaround):
  - `evalR1_1` indexes `license["name"]` and fails when `license` is absent.
  - `evalR2` returns a bare value, not a `(result, log)` tuple.
  - `evalR1_2` is fixed to `False` and has weight 0.
- `evalA1_1` and `evalA1_2` resolve URLs over the network, so results can differ between runs. Record the run date.
- Report weighted scores with the evaluator's weights. Do not present them as a verdict.
- The evaluator cannot see field origin. Where a passing indicator rests on an inherited value, say so beside the score.

**5c. Per-object status.** Add one Research Object Inventory entry for each of: the resource (as the container), every ModelProgram aggregation, and every ModelInstance aggregation. Give each its own Findable, Accessible, Interoperable and Reusable status, based on its own CodeMeta record and file listing. A status that rests on an inherited value is `Inferred`; name the inherited property. A status that rests on an inherited description also states that the description policy is provisional. An aggregation has no DOI of its own, so its Findable status depends on the resource DOI plus its aggregation URL. Do not report that as the aggregation having a persistent identifier. Other aggregation types appear only in the notes as context.

**5d. Supplementary observations (not scored).** CodeMeta cannot express some problems. Record them beside the scores, each tagged by confidence:

- The mapper's `quality_issues` (generic titles, missing `executed_by`) and `conflicts`.
- Aggregation metadata that is empty where the type expects a value (for example a ModelProgram with no `version`, `code_repository` or `rights`).
- A ModelInstance whose `softwareRequirements` resolution is `external-or-unresolved`, and ModelInstances with `includes_model_output` true but no listed output files.
- Presence of `program_schema_json` and `program_schema_json_values` in the snapshot. Leave their reachability `Unknown`. Testing it would need a request outside the collector.
- Spatial and temporal coverage at each scope (no CodeMeta target).
- Files whose name does not match what the README or metadata describes. Sizes are not available through `hsclient`. If size matters, name the source and mark the finding `Unconfirmed`.
- File names with spaces or other non-portable characters, and documentation in non-machine-readable formats.

For each finding, name the scope the owners would edit to fix it: the resource metadata, or the metadata of a named aggregation.

**5e. Actionable recommendations.** Derive one recommendation for each absent CodeMeta property found in 5a, each negative or not-evidenced indicator from 5b, and each 5d supplementary observation that names a concrete gap. Where a property is present only by inheritance and the aggregation has a field for it (`title`, `rights`, or an `additional_metadata` `Description`), recommend declaring it directly on the aggregation. Every recommendation states:

- the FAIR sub-criterion it addresses (the 5a metric, or the 5b indicator);
- the CodeMeta property involved;
- the scope to edit: the resource (whole-resource metadata) or a named aggregation (by title and `url`);
- the concrete HydroShare field to add or correct to close the gap.

Drop a recommendation only when the gap is already reported as a known limit of the source metadata (issue E) or as not applicable for the record's type (5b). Group recommendations by scope in `stewardship-checklist.md` (Step 6) so resource owners and aggregation owners each see only what they can act on.

### Step 6: Produce artifacts

Write under `omf-artifacts/fair/`:

| Artifact | Required | Notes |
|---|---|---|
| `fair-management-plan.md` | Yes | Use `assets/FAIR-MP-TEMPLATE.md`. The Research Object Inventory is canonical and carries the per-object status. |
| `fair-assessment-report.md` | Yes | Per-object detail, field-origin tables, the provisional description policy wherever it applies, evaluator logs, caveats and the issues A to G. |
| `raw/hydroshare-snapshot.json` | Yes | Collector output, unedited. |
| `codemeta/resource-codemeta.json`, `codemeta/aggregation-<n>-codemeta.json`, `codemeta/mapping-report.json` | Yes | Mapper output, unedited. |
| `provenance-manifest.json` | Yes | From `assets/provenance-manifest-template.json`, checked against the schema. |
| `license-inventory.md` | Yes | One row per object. The resource licence and each aggregation licence are listed separately, with inherited licences marked and differences flagged. Upstream source terms stay `Unknown` unless stated in the metadata. |
| `stewardship-checklist.md` | Yes | The actionable recommendations from 5e, grouped by scope (resource vs. a named aggregation). Each entry cites its FAIR sub-criterion, CodeMeta property, and the HydroShare field to change. |
| `dmp.md` or `smp.md` | Only if a funder requires it | Derive from the FAIR Management Plan. |

When collection stopped at exit `2`, write only the snapshot, a `fair-assessment-report.md` that states the collection is incomplete and lists the recorded errors, and the matching provenance entries. Do not write CodeMeta records, scores, or FAIR status.

Provenance manifest:

- Entities: the snapshot, every mapper output file, and each artifact.
- Activities: collect (the collector run, including its scope gate), map (the mapper run), validate, evaluate and report. Record each command line, its exit status, and the skill's Git revision or content digest of the scripts.
- Record the versions of `hsclient` and `hsmodels` (from the snapshot), `codemeticulous`, the evaluator, and the crosswalk commit. State that the aggregation mapping is the proposal in 3.2 and that description inheritance is provisional.
- Set `raw_prompt_recorded` to `false`. Add a privacy note that creator contact details were excluded.

### Step 7: Coherence check and handoffs

- Every CodeMeta record and the snapshot are the unedited outputs of the maintained commands, and the manifest records the commands that produced them.
- Names, identifiers, licences and dates agree across all artifacts, or each difference is listed as a conflict.
- Every ModelInstance-to-ModelProgram link in the records matches the inventory.
- Other artifacts refer to the inventory and do not redefine objects.
- Every recommendation in `stewardship-checklist.md` traces back to a finding in 5a, 5b or 5d; no recommendation introduces a gap that wasn't scored or observed.
- Every claim carries an `Observed`, `Inferred` or `Unknown` tag. Every inherited value is `Inferred` and named as inherited, and every reliance on an inherited description is marked provisional.
- Nothing implies verification that did not happen. For example, do not state that a DOI resolves unless it was resolved during the run, and do not describe an incomplete collection as an assessment.
- Model structure, parameterization and calibration go to `omfa`. Narrative documentation of the model goes to `document`. Neither is judged here.

## 3. Scope limits

- This is an external review of a deposit and does not assume the authors took part.
- Nothing is changed in the HydroShare resource, the crosswalk, the converter or the evaluator. Report suggested changes only.
- Scientific correctness of the model or data is not assessed.
- Resources without a ModelProgram or ModelInstance aggregation are out of scope for this process.
- Behaviours of `hsclient`, `hsmodels` and the evaluator were read from source or observed for specific versions. Remote metadata changes over time, so each assessment reports the versions and retrieval time recorded in its own snapshot.
- The aggregation mapping in 3.2 is a proposal and has not been reviewed by the HydroShare, CodeMeta or FAIRRS-Evaluation maintainers. The description-inheritance fallback in 3.3 is provisional.
