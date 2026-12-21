# Hydrobot architecture

How hydrobot's batch-processing architecture is meant to work, and why. Written
to be read cold. Where something is inferred rather than confirmed, it says so.

## 1. Principles

These explain most individual decisions below.

1. **Say what you need, not what you have.** Code depends on the narrowest
   interface it actually uses. The orchestrator's resolve step needs two
   provider methods, so it declares those two (`ResolveProvider`), not the whole
   `DataProvider`. Test fakes then stay tiny, and nothing depends on methods it
   never calls. The interface is defined next to its consumer.
2. **Providers report facts; callers decide what is an error.** "Never archived"
   is `None`; "no data in this range" is an empty frame. Whether that is a
   problem is the orchestrator's or processor's call.
3. **Refuse rather than guess, when a wrong guess is expensive.** Examples: no
   `from_date` for an empty archive is an error (the lookup may be misconfigured,
   and reprocessing a whole history costs far more than adding one config line);
   unsafe characters in a site name raise instead of being "cleaned";
   duplicate matching series raise instead of picking one.
4. **Hydrobot writes a file once, then it belongs to the analyst.** Setup never
   overwrites an existing config, and nothing edits it afterwards.
5. **Pure logic is separate from IO.** Expansion, resume-point, and path building
   are pure functions: dicts and tables in, dicts and tables out. Everything that
   needs a server or a disk is at the edge.
6. **Tests are documentation people can read.** Fakes with the same methods as
   the real thing; real XML fixtures run through the real parser; heavy inline
   comments explaining *why*; no cleverness that needs language trivia to follow.
   (Humans collaborate on this, not just bots.)
7. **Our dependencies are ours.** whurl and Annalist are owned by the same team.
   A bug found in them is a work item, not a constraint to design around
   (section 9).
8. **A full breaking change beats parity.** The old Processor is being replaced,
   not wrapped. Old scripts are supported only as long as strictly needed.

## 2. The three layers

| Layer | Owns | Must not |
|---|---|---|
| **Provider** | Everything source-specific: how a source names things, which files hold what, how to read data, site info, and where processing last got to. Returns hydrobot-shaped results. | Read or write YAML, know about batches, expand sites |
| **Processor** | Processing ONE run (one site, measurement, and layer), given a complete run config and a provider | Read or write config files, expand anything |
| **Orchestrator** | Batches: reads the batch config, builds the provider once, resolves entries into run configs, saves them, hands each to a processor | Know source-specific details |

Origins (live server, archive, SQL) are private to a provider. One provider call
may combine several, e.g. `get_standard` may merge a whurl call with a SQL lookup.
A provider owns its HTTP clients for its whole life: build it once, reuse it for
every read, close it once (`with HorizonsProvider(config) as provider:`). Never
wrap a single read in `with client:`: leaving that block closes the client for
good and the next read fails. (This broke the first live run.)
Providers do **not** subclass the `DataProvider` protocol (a subclass would
inherit its `...` bodies, so a forgotten method silently returns `None`).
A test checks that every protocol method exists on the class instead.

External collaborators, each to sit behind a protocol when needed:
the **Data Processing Log** (SQL status flags INITIALISED, PROCESSED/ERROR,
COMMITTED, ARCHIVED/ERROR; not yet designed), **Shadoof** (loads the XML hydrobot
writes into HTS; separate tool), **Annalist** (audit log of method calls).

## 3. Workflow and where code fits (Gen 500 scope)

Per batch (one batch number is one data source covering many sites; confirmed by the
Gen 500 scope): setup, process, review, edit, commit, manual checks, archive, check
archive. Setup, process, review and edit repeat until the analyst is happy.

- **Setup** resolves each batch entry into run configs and writes one file per
  run. This is where `resolve()` lives, so `to_date` ("now") freezes at setup.
- **Process** runs each run from its saved config. First run and reprocess are
  the same path.
- A failure in one site must not stop the batch: the orchestrator catches errors
  per run and records them (the SQL log has one row per site and data source).
- Hydrobot writes `data.xml`; Shadoof loads it into the site's `data.hts` (confirmed).
  Provider "export" is therefore just serialising XML (whurl `to_xml()`), not writing
  to the source, and no write capability is needed.
- **Batch number comes from the SQL log, never from folders.** Setup takes the
  highest batch number the log holds and adds one. The old way (counting folder
  numbers) let one batch end up with different numbers. The number must let an analyst
  look up a batch in SQL and find everything that applies to the whole batch,
  including its wheels (below).
- **Commit** (batch commit script): Shadoof copies each `data.xml` into its site 
  `data.hts`, then each site `data.hts` into the batch `.hts`, with the batch `.dsn`
  as the instruction set that keeps the audit trail pointing at the site files. The
  log row becomes COMMITTED. Viewing the batch `.hts` in Hilltop is the last human check;
  the analyst then copies data to the archive by hand.
- **Check archive** (batch check script) copies nothing. It checks that all the data,
  check data and comments for the period reached the archive, then marks the log
  ARCHIVED.
- **Reproducibility.** `<batch>_dist` holds the batch's lockfile and its own wheels
  (hydrobot, whurl, shadoof), because PyPI can't be trusted to keep them. A batch's log
  row says where its batch folder is, so these can be found from SQL. The full policy
  is in section 11.

Not yet built: the batch loop and error policy, the generated per-site `script.py` and
batch scripts (setup `.bat`, run, commit, check archive), the `ProcessingLog` protocol,
reading the batch config file, batch number allocation, wheel collection, and the
`report.html` rewrite (below). Batch-level keys the batch config must supply:
`measurement_folder` and `data_source_code`. `batch` is no longer one of them: setup
allocates it.

### Command line (planned, none built)

The user-facing surface is ONE command, `hb`, with subcommands. Discoverable
(`hb --help`), one install, shared options and logging.
- **Three layers, logic in only the bottom one.** A tested library function (`open_run`,
  `setup_entry`, ...); a thin command that parses arguments, calls it, prints, and sets
  the exit code; and a generated script only for what analysts edit (the per-site
  `script.py` with its template and comparison series). Logic in `scripts/` is the
  failure mode this avoids.
- **Analyst commands:** `hb setup`, `hb run`, `hb commit`, `hb check-archive`. Wheel
  archiving is something setup does, not something an analyst meets.
- **Admin and diagnostic commands:** `hb archive-deps <share>` (archive the current
  environment into the shared wheelhouse, with a verify mode that does the restore
  test), and `hb diag ...` (`scripts/try_provider_live.py` is the first candidate).
  One-off analysis scripts stay out of the command set.
- **Single-site is a batch of one:** the same folders, log rows and commands; it differs
  only in how the entry is chosen (a flag, not a batch config). It takes a batch number.
  The overhead (a row and a folder) must stay negligible for the analyst.
- **Version guard first:** `hb run` compares the batch's recorded versions with the
  installed ones and refuses on a mismatch. Later, the generated `.bat` builds the
  batch's environment (see the reproducibility policy) and calls `hb run` inside it.
- **Build order:** each command arrives with its library function. First `hb diag
  provider` and `hb run` (`open_run` exists), to get feedback on a small surface.

## 4. Vocabulary

- **Batch config**: what a person writes. One entry per site, maybe with
  `layers` and no dates. Read-only to hydrobot.
- **Run config**: one per site/measurement/layer, fully filled in. Created by
  `resolve()`; saved at setup; the thing the Processor takes and the unit of
  reproducibility.
- **`layers`** is a list (batch level). **`layer`** is one value (per run); a
  lone `layer` is shorthand for `layers: [x]`; giving both is an error.
  **`{layer}`** is the placeholder in templates. A layer is an opaque label, not
  necessarily a depth in mm: it may be a height or a non-ordinal name. `depth`
  is being purged in favour of `layer`; scripts for depth families say
  `data.layer / 1000.0` explicitly.
- **`layer_label`**: how a layer reads in folder and file names (e.g. `-500mm`),
  produced by the same template mechanism.

## 5. Resolve: expand, then fill

1. **Expand** (`expansion.py`, pure): `layers` plus `layer_expansion_template`
   gives one run config per layer. Templates map keys to format strings filled
   from that run's own fields, e.g. `standard_measurement_name: "pH (-{layer} mm)"`.
   Rule: templates are substitution only. Anything needing conditionals stays
   in code. This replaced the `match data_family` blocks in `data_sources.py`.
2. **Fill** (`resolve.py`, needs a provider; `now` is passed in, never read):
   - `site_code` from `provider.get_site_info(site).code` if missing.
   - `to_date` defaults to now.
   - `from_date` from `provider.last_processed_time(site, measurement)`. The
     archive lookup uses `archive_standard_measurement_name` if the run sets one,
     else the normal name. Values already present are never overwritten, and the
     provider is only asked when something is actually missing.
   - Dates are text `"%Y-%m-%d %H:%M"` (seconds dropped, i.e. restart slightly
     early, never late).
   - Empty archive plus no `from_date` is a deliberate `ValueError` naming the
     archive settings to check. A future opt-in such as `from_date: start` would
     need a new provider question ("where does this source's data begin?").

## 6. Saved run configs and folder layout

```
<root>/<measurement_folder>/<batch>/
  <site>/                                          the site folder
    <batch>_<source>_<site_code>_<purpose>.<ext>
    <layer_label>/                                 layered runs only: a subfolder of the site folder
      <batch>_<source>_<site_code>_<layer_label>_<purpose>.<ext>
  batch configs/                                   batch-level files (not yet built)
    <batch>_<source>_batch_<purpose>.<ext>
  <batch>_dist/                                    wheels for this batch (not yet built)

e.g. Water Temperature/503/Lake Horowhenua at Buoy/-500mm/503_WT_LHB_-500mm_config.yaml
```

Site folder files: `config.yaml`, `script.py`, `data.xml` (hydrobot output),
`raw.zip` (what hydrobot fetched, section 11), `data.hts` (made by Shadoof), `log.log` (Annalist's
log for this run)
`report.html` (what the analyst reviews). `data.accdb` is a legacy audit trail
attached to the `.hts` by the Hilltop site; hydrobot ignores it and never makes it.
Batch files: `batch_config.yaml`, `batch_setup_script.bat`, `batch_run_script.py`,
`batch_commit_script.py`, `batch_check_archive.py`, `batch.dsn`, `batch.hts`. The scope
diagram draws these inside a `batch_configs` folder besides the site folders, and its
text calls them "500 Batch files": **confirm the folder's exact name, and where
`<batch>_dist` sits.**

- `paths.py` (`run_dir`, `run_filename`) is the only code that knows this layout, and
  today it only knows the run-level part. Batch-level paths (`batch_dir`,
  `batch_filename`, the dist folder) are batch work, not yet written.
  Unsafe path characters raise. A layer folder exists only for layered runs.
  (A folder named `-500mm` starts with a hyphen, which some command-line tools
  misread; drop it from the folder name if that bites.)
- `run_configs.py`: `setup_entry` resolves one entry and writes one file per run.
  Never overwrites; all-or-nothing per entry (everything that can fail is
  checked before the first write).
- A file has a `setup:` header (hydrobot and whurl versions; **shadoof's is still to be
  added**, `set_up_at`, source
  batch config, `filled_by_hydrobot`: every key hydrobot supplied rather than the
  user) followed by the run config. The Processor ignores the header. The header
  is never updated, even on reprocess.
- Dates, versions and `layer_label` are always double-quoted; other strings are
  quoted if plain style would be misread. `load_run_config` drops the header and
  converts a hand-edited, unquoted date back to text.
- Audit trail (what Annalist records versus this header): **deferred.** The
  header is self-contained, so nothing here blocks that decision.

## 7. Provider contracts

Each method's docstring in `protocol.py` is the contract. In short:

| Read | Found | Nothing / absent | Raises |
|---|---|---|---|
| `get_standard` | data + metadata (`item_name`, `item_format`, `divisor`, `units`, `number_format`) | empty frame, metadata only `origin` | wrong name (data returned but not this measurement); duplicates |
| `get_quality` | one column of integer codes | empty (normal: nothing processed yet) | duplicates |
| `get_check` | one column per item, typed; `metadata["items"]` in column order | empty | duplicates |
| `last_processed_time` | datetime to resume from | `None` (never archived) | archive not configured |
| `get_site_info` | `SiteInfo(code, metadata)` | n/a | not exactly one site; code field missing or blank |

- Data arrives already scaled by Hilltop divisors and typed by whurl. Callers
  must not divide or re-format. (The legacy Processor does, which is two bugs:
  values divided twice, and check items paired with columns by position, which
  mis-formats columns when `ItemInfo` is listed out of order, as real responses
  are.) Check has no fallback to a second name: the run config names it exactly.
- **The provider is the boundary for errors, too.** Callers only ever see
  `DataProviderError`, never whurl's exception types. Hilltop reports
  "nothing" as an ERROR document, in three different ways, copied from live
  responses (9 November 2026): `No data from X to Y` (a quiet range),
  `No Data Source for M at this site.` (wrong measurement), and
  `No data for site S` (wrong site). Only the first is an empty result.
  `classify_not_found` tells them apart, and the other two raise a
  `DataProviderError` that names the measurement or site, quotes the server and
  carries the request URL. Every other whurl error is also wrapped in a
  `DataProviderError` (original message kept, original exception chained).
  Unknown wording is NOT assumed to be an empty range: treating a real problem as
  "no data" hides it, while the reverse is merely loud. The exception is the
  ARCHIVE lookup (`last_processed_time`), where "not there" means "never
  archived" and all three come back as `None`. An empty range is still reported
  by the caller, with its `request_url`.
- **Origin.** Every data read records `metadata["origin"]` (provider,
  `source_tag` such as `HTP`, `base_url`, `hts`, `request_url`, site,
  measurement, `ts_type`, requested range, `retrieved_at`), even when empty.
  `request_url` is the exact URL from `response.request.gen_url()`: paste it in
  a browser to reproduce a read. Credentials are stripped and secret-looking
  query values (token, key, password, auth, sig) become `REDACTED`; the rest is
  byte for byte. The Processor should take `Source` from `origin["source_tag"]`.
- **Site code** lives in Hilltop's SiteInfo, tag `SecondSynonym` (shown as
  "Second Synonym" in Hilltop's UI). Horizons-specific, so the field is
  configurable (`site_code_field`).
- **Where to put a new question** (tested in order): can it be measurement
  metadata? site metadata? Only then a new protocol method. Name methods by the
  consumer's intent ("where do I resume?"), not by origin or mechanism.
- **`last_processed_time` rule.** Resume from the later of (a) the last standard
  point with a quality value and (b) the last quality-series entry, whatever its
  code (this picks up QC 100 "missing record" checkpoints). Quality 0 is a real
  NEMS code meaning unknown/unprocessed, so NaN and 0 both mean "no quality".
  A GetData with no range returns only the latest point (inferred from real
  responses; confirm), so it fetches the latest quality entry, then standard
  data with quality from that time forward. If quality has not changed for
  months that window is long; add a cap only if it proves slow. This replaces
  `utils.find_last_time`, which ignores quality.

### Optional capabilities, check sources and comparison series

- **One provider per run**, and it must be possible for another council to write a
  drop-in replacement without touching anything else. So the protocol is a published
  contract: every method's docstring states the rules, and `tests/provider_contract.py`
  turns them into tests a provider's author runs against their own provider (subclass
  `CheckSourceContract`, supply a `case` fixture). A provider passing the suite works
  with hydrobot. The suite so far covers the check source capability only. It runs
  against the fake provider and the Horizons provider (`test_horizons_check_sources.py`,
  over a pretend check HTS). Reads that every provider needs (standard, quality, check
  `last_processed_time`, `get_site_info`) still need their contract tests.
- **Required and optional.** `DataProvider` is required (it now also declares
  `close()`, which `open_run` relies on). Anything beyond it is an optional capability,
  a separate protocol detected with `isinstance` (they are `runtime_checkable`). A run
  that needs a capability the provider lacks must fail with a clear error, not read
  nothing.
- **Check sources** (`SupportsCheckSources`). A run may draw check data from several
  sources (field checks, SoE field measurements, hydro inspections, depth profiles),
  each plotted with its own marker. Hydrobot knows only each source's TAG (`HTP`, `SOE`, 
  `INS`, `DNF`), which becomes the `Source` value in the check frame. Where a source
  lives (a second HTS file, a SQL table, a spreadsheet) is the provider's business.
  The protocol is `check_source_tags()` and `get_check_source(site, source, from, to,
  params)`, returning `CheckSourceData` (a float64 `Value` column, optional
  `Comment` and `Recorder Time`, source-specific extras passed through, always an
  origin). This is what replaces `get_measurement_dataframe` (see section 10): SoE is a
  standard series held in the check HTS, which stays a Horizons detail.
- **Declared in config, styled by registry** (not built). The run config lists its
  `check_sources` (tag, label, params such as `measurement`) and its
  `comparison_series` (site, measurement, label, axis). A registry maps each tag to a
  marker, colour and label, with defaults in hydrobot and overrides per run. It replaces
  the hard-coded tag lists (`["HTP", "INS", "SOE", "DPF"]` in `processor.py`,
  `["HTP", "INS", "SOE"]` in `rf_processor.py`, the plotter). The plotter and `report.html`
  loop over what is declared, so a new source needs no plotting change.
- **Comparison series** are read definitions only: a nearby rain guage, an upstream
  flow site, logger voltage on a secondary axis (units come from metadata). Anything
  derived (a ratio, a sum) goes in the template for the analyst to edit, or is shown as
  it is. No formula language.
- **Everything source-specific lives with the provider.** SQL scripts, Hilltop quirks
  and credential handling belong in the provider's package, not in hydrobot core.
  `hydrobot/config/horizons_source.py` (SQL and Hilltop code in core) moves under the
  Horizons provider over time. A written guide to writing a provider is still to do; its
  acceptance step is the contract tests.


## 8. Testing approach

- Provider tests use fake clients with the real client's methods (`get_data`,
  `base_url`, `hts_endpoint`, `response.request.gen_url()`), recording calls so
  tests can check what was *asked*, not only what came back. Fakes must also
  mirror the real client's **lifecycle**: once closed they refuse requests
  (`ClosableFake`). A fake that is more forgiving than the real thing hides bugs;
  that is exactly how the close-after-read bug passed every test.
- **Make fakes at least as awkward as the real thing.** Both bugs in the first
  live runs came from fakes being kinder than reality: clients that could be
  used after closing, and an empty range returned as an empty list rather than
  an error document. Whenever a live run disagrees with the fakes, change the
  fakes first, then fix the code (and check the new test fails on the old code).
- The live smoke script is the only check that fakes and reality agree. Run it
  after any change to the provider or whurl, and treat what it prints as the
  source of truth; when fakes and the script disagree, fix the fakes.
- Real XML (site info, check data, trimmed from live responses) is run through
  whurl's real parser, so field names and column behaviour can't drift.
- Paired tests: the real provider is checked against each narrow protocol it
  must satisfy (`ResolveProvider`, and every `DataProvider` method exists), so
  drift is caught from both sides.
- `ty` type-checks both source and tests.
- Prefer several plain tests to one loop over lambdas; prefer assertions that
  read without language trivia.

## 9. Dependencies we own: upstream work items

**Status: all done, none released.** Both are ours. whurl's fixes are on its main branch; Annalist's are on `fix-class-access`, not yet merged.

**Annalist** (`data-annalist`, branch `fix-class-access`, 1a3a029). Fixed:
`@ClassLogger` on a class method, static method, or any method reached through the
class (the owner class was dropped); the `params` field was wrong for every
class-logged method (it recorded `self` as the argument tuple, and flagged positional
arguments as `keyword`); decorated methods did not look like the methods written
(wrong signature, docstring and `ismethod` answers: issue #9); `@function_logger` on a
function with a keyword named `message`, `level` or `func` crashed after the function
ran; and annalizing `__init__` called the class's own `__repr__` before `__init__` had
run. Still open: static type checkers still see the decorator, not the method (needs
a `TYPE_CHECKING` declaration); the package lists `pytest`, `pytest-cov` and `twine`
as RUNTIME dependencies, which looks like a mistake; the 100% coverage gate has never
passed (83% upstream, 91% now). An issue exists for a tool-assisted rewrite.
Things to know: Annalist must be configured before any decorated code runs
(`Annalist().configure(...)`), so Processor tests configure it in a `conftest.py`.
The Processor is `Processor(run_config, provider)`, so the audit row for its
construction records the whole run config in `params`, and `site`, `from_date` and
`to_date` are found from instance attributes.

**whurl** (main, `77ce12a`). Fixed: a blank numeric value is NaN and a blank date is
`NaT` (it used to become `0.0` and 1940-01-01); `Quality` column name; the request
URL is attached to every error raised while reading a response (`error.url`), and a
body that is not XML is a `HilltopParseError`; a base URL with a trailing
slash, or an endpoint with a leading one, no longer gives `//`; the attribute
sanitiser handles several attributes per line and single-line XML (the old pattern
silently corrupted the `Interval` attributes of site info); an error document under
`<Hilltop>` no longer raises `KeyError`; and `HilltopResponseError` no longer says
"Parse error". An `I`-format item with fractional values (rainfall tips of 0.2) is
now kept as a float instead of truncated. **Unconfirmed:** whether a live server
really sends fractions under `I`; only a fixture does.
- Follow-up, not done: the provider's `_request_url_for` can use `error.url` and be
  deleted.
- **Found live, not fixed: whurl cannot read `WQData`.** A `GetData` for an SoE series
  (`DataType` `WQData`, e.g. `Field Baro Pressure (HRC)` in the check HTS) answers
  with one `<E>` per SAMPLE: `<T>`, a `<Value>` element (not `<I1>`), a
  `<QualityCode>` (missing on the newest records) and about 25 `<Parameter Name=..
  Value=../>` elements of sample metadata (sample ID, weather, comments, depth...).
  `ItemInfo` has no `Divisor`. whurl's `construct_dataframe` looks for the column
  `I<ItemNumber>`, which is not there, and raises a bare `KeyError(<item name>)`. The
  same error comes from any response whose entries lack a described item (an empty
  `<Data>` block does it too, reproduced). **Part fixed in whurl 0.2.3:** that failure is now a
  `HilltopParseError` naming the
  item, the column it expected and the columns present, with the URL in the message and
  the raw reponse on `.raw_response`; and `client._parse` turns any model-construction
  failure (`KeyError`, pydantic `ValidationError`) into one too, as its docstring
  promised. Checked end to end with the real parser: it reaches hydrobot as a
  `DataProviderError` (the existing `_fetch` handling) with the `HilltopParseError` as
  its cause, so hydrobot needed no change. **Still wanted:** parse `WQData` itself, into
  a frame with `DateTime`, the item column from `Value`, `Quality` from `QualityCode`,
  with the sample parameters in a separate `.parameters` frame (same index) and a
  derived joined view, so `timeseries` keeps one shape for every data type;
  `to_xml_dict` should raise a clear error for `WQData` (SOE is  read-only for us). Also
  wanted: keep the raw response text on `GetDataResponse` (`raw_xml`), which `raw.zip`
  needs. The old reader (`data_acquisition.get_server_dataframe`)
  did this by hand. The fixture is the pasted live response, with names, IDs and
  GUIDs scrubbed. 
- Still open: profile interpolation (`interpolate_depth_profiles`) may need a whurl read.

**Findings in the OLD code (Python 3.14, pandas 3.0.5, numpy 2.5.3, the lock-file
versions).** *Correction: an earlier version of this section said five old tests fail,
and that two of them (`series_rounder`, `rainfall_six_minute_repacker`) "expect
warnings that no longer appear". That was wrong. Those two tests record warnings with
`warnings.catch_warnings(record=True)`, which an ambient `-W ignore` silences, and the
test runs that reported the failures had been given `-W ignore`. Run normally they
passed. Only three tests really failed.* The real findings, now fixed (the
`pandas3-fixes` patch):
- `utils.datetime_index_to_mowsecs` did `index.astype(np.int64) // 10**9`. pandas 3
  defaults to microsecond resolution (pandas 2: nanosecond), so every value was 1000
  times too small. It only ever worked on a nanosecond index, which is why it hid.
  Its only caller sets `Recorder Time` on check data. Tested at every resolution.
- `np.Inf` (`utils.py`, twice) and `np.NaN` (`rf_processor.py`) were removed in numpy 2.
  `np.Inf` sat in `compare_two_qc_take_min`, which the evaluator uses, so two tests failed.
- 10 uses of `pd.option_context("future.no_silent_downcasting", True)` and 9 of
  `infer_objects(copy=False)`. pandas 3 already behaves that way, so removing both is a
  no-op (checked on the eight shapes the code uses). pandas 4 would turn them into
  errors.
- `tasks.py`: a regex written as `'File\d+...'` (not a raw string), a `SyntaxWarning` in
  Python 3.14 that a later Python makes an error.
- The old `import_standard` cast values to `float32`; the new one keeps `float64`.

Guards so these don't come back: `pyproject.toml` turns every `Pandas4Warning` into a
test failure (for code a test runs), and `tests/test_python_compat.py` compiles every
package file with syntax warnings as errors and scans for numpy 2's removed names (for
code no test runs). The two warning tests now use `pytest.warns`, so they no longer
depend on the ambient warning filter.

**Not found, with the limits of the check.** A syntax-tree scan for copy-on-write
hazards (a name bound to a column or slice, then modified through that name, which
silently stops reaching the parent in pandas 3) found two candidates, both harmless
(`combine_comments`, `quality_encoder`). The scan cannot see aliasing through `self`
attributes or chained calls, and most Processor methods have no tests, so this is
**not** proof. The place to find any that exist is slice 4 (tests against the fake
provider). Also open: `horizons_source.py` casts to `datetime64[ns]` explicitly
(harmless alone, but whurl returns microseconds); and
`prototypes/atmospheric_pressure/hydrobot_run_ap.py` does not parse (line 34 is
`processor =`), an unfinished prototype from an earlier commit.

**Provider layer: verified live** (`scripts/try_provider_live.py`, three runs, dev whurl).
Behaviour and edge cases:
- `get_site_info`: `SecondSynonym` gives the code (e.g. `TCO`); the site metadata
  (69 fields) also carries things like `BARO_CLOSEST`, the associated baro site.
- `last_processed_time`: resumes at the real checkpoint, 2025-10-22 11:00.
- `get_quality` and `get_check` over a window with NO data: empty result plus a
  browser-pasteable `request_url`.
- A misspelled measurement or site name: an earlier version of this note said the
  server answers "No data", exactly as for a quiet period. **That was wrong**, and
  the provider's loose `No data` match encoded it, so a typo was treated as an
  empty range. The server's three answers differ (section 7) and are now told
  apart, each pinned by a test whose fixture is the pasted response.
  `last_processed_time` still returns `None` for all three, which makes `resolve`
  raise its helpful "check archive_standard_measurement_name" error instead of
  processing from the beginning. **Unconfirmed:** the exact wording the ARCHIVE
  uses for a never-archived measurement or a brand-new site.

The runs exposed three bugs in the provider, all fixed: clients closed after
every read; `Quality` arriving as text; empty range arriving as an error document.

Success paths (`--days 400 --show 3`):
- `get_standard`: 38,395 rows, `float64`, plausible values (998-1004 hPa), index
  `datetime64[us]` inside the requested window, no timezone shift; `datetime`
  arguments accepted.
- `get_quality`: 3 rows of `int64` codes (all 0). This reads the LIVE
  `RawLoggerNet.hts`, where raw data is quality 0 (unknown/unprocessed). The
  processed history (e.g. the QC 100 checkpoint at 2025-10-22 11:00) lives in
  the ARCHIVE, which only `last_processed_time` reads. Two different quality
  series; don't confuse them.
- `get_check`: `Check Pressure` `float64`, `Recorder Time` `datetime64[s]`,
  `Comment` pandas `string` (missing = `<NA>`). whurl's mowsecs conversion is
  correct: a 2025-12-15 13:40 check shows a Recorder Time of exactly
  2025-12-15 13:40:00.
- **Data oddity, not a provider bug:** the 2025-10-22 check record stores
  `Recorder Time` as `560418892`, which converts to 1957. Anything that uses
  Recorder Time must not trust it blindly (e.g. a plausibility check against the
  check's own timestamp).
- Mixed datetime resolutions: indexes are `datetime64[us]`, Recorder Time is
  `[s]`. Pandas copes; watch it when comparing or merging.

## 10. Processor rewrite (in progress)

Decisions: `Processor(run_config, provider)`; `depth` becomes `layer`; no parity with
the old constructor. Plan, in slices:

1. Constructor and `import_standard`, `import_quality`, `import_check` **(all done,
   below)**, all via the provider (the second divisor division and the positional
   `item_info` loop are gone).
2. `rf_processor` and `do_processor`.
3. Delete the `data_sources.py` match blocks and the depth parts of `tasks.py`.
4. Processor tests against a fake provider, replacing the live-server ones
   (`tests/test_processor.py`, `tests/test_web_integration.py`, which no longer import).

Keep the rewrite and any provenance redesign separate: don't change frame columns
during it.

**Slice 1 (done).** The pattern to repeat: the PURE half of an import lives in
`hydrobot/processors/importing.py` (provider answer in; frame and a list of `Note`s
out; no IO), and the Processor does the asking and reports the notes as processing
issues. `frames.py` holds the `EMPTY_*` frames (re-exported from `processor.py`).
- `Processor.__init__(run_config, provider)` reads nothing and opens nothing. Required
  keys: `site`, `standard_measurement_name`, `data_family`, `from_date`, `to_date`.
  Missing ones are all named in one `ValueError`. `from_date` must be before `to_date`.
  The config is deep-copied; unknown keys are ignored.
- `import_standard(site, measurement, from_date, to_date)` READS and RETURNS a frame,
  storing nothing (`do_processor` and `rf_processor` use it to fetch companion
  series). `load_data()` stores the run's own series, plus `standard_item_info`,
  `standard_origin` and an inferred `frequency`. `load_data` does standard only so far.
- An empty RANGE is reported as an error issue with the request URL, not raised. A
  wrong site or measurement name raises `DataProviderError` from the provider and
  stores nothing.
- `import_standard` takes per-call `frequency` and `infer_frequency`. Give neither
  and the run's settings apply; give either and the read's own replace them for that
  read only (`infer_frequency=False` alone means "as the server has it"). The
  callers need this: `do_processor` reads companion series with their own
  frequency, and `use_synthetic_data_from_alternative_site` reads another site
  irregularly.
- `use_synthetic_data_from_alternative_site` arrived from main with the merge and
  still called the old `import_standard` arguments. Updated, with tests. **After any
  merge from main, grep for callers of anything you changed.**
- Choices made, easy to reverse: `float64` (not `float32`); the "frequency given but
  `infer_frequency` on" warning is gone; fewer than 3 points with no frequency is a
  warning, not a crash; `defaults` and `interval_dict` default to `{}` (they were
  `None`); the old `from_config_yaml`-style classmethods are removed.

**Quality and check (done).** Same pattern: the pure half is `quality_frame` and
`check_frame` in `importing.py`; the Processor asks (`_read_quality`, `_read_check`)
and reports the notes as issues.
- `import_quality(site, measurement, from_date, to_date)` and `import_check(...)` READ
  and RETURN, storing nothing, like `import_standard`. The old keyword arguments
  (`*_hts_filename`, `base_url`, `*_data_source_name`, the frame to fill) are gone.
  `import_check` has NO fallback measurement: with none given and none in the run
  config it raises `ValueError`. The check value's item is the name before the `[`.
- `load_data(from_date, to_date, *, quality=False, check=True)` stores them. Quality
  is off by default (the old `fetch_quality` default). Check is read only if the run
  has a `check_measurement_name` (the rule proposed in the layered-check note below,
  now in force, **still unconfirmed**). EVERYTHING is read before anything is
  stored, so a failed read leaves the Processor untouched.
- What `load_data` sets for check: `check_data`, `check_item_info` (the check
  value's own item, found BY NAME, not position 0), `_check_data_format_titles` (all
  item names in column order; the XML export needs them to tell 3 items from 4),
  `check_data_source_info["item_format"]` and `check_origin`. For quality:
  `quality_data` and `quality_origin`. An empty read stores the empty frame and
  leaves the item descriptions alone.
- Empty reads are still reported as errors with the request URL, as before: quality
  `MQD`, check `MCD`. (An empty QUALITY read is normal on a first run, so the
  `MQD` "error" is noisy there. Kept so issue reports read as they always did;
  downgrade to `info` if analysts find it alarming.)
- Check values are `float64`, not `float32`. `Source` is the provider's `source_tag`
  (it was hard-coded `"HTP"`). Missing `Recorder Time` or `Comment` columns, or the
  check item column, raise `ValueError` naming what the data does have.
- Tests: `test_import_quality_and_check.py` (Processor, fake provider),
  `test_importing.py` (pure), and `test_with_horizons_provider.py` checks the fake
  quality and check data equal what the REAL provider returns for the same XML.

**Still broken until later slices** (they read `_base_url`, `_standard_hts_filename`
and `_check_hts_filename`, which the Processor no longer has):
`get_measurement_dataframe`, `interpolate_depth_profiles`,
`set_check_item_info_from_parameters`, and the properties `base_url`,
`standard_hts_filename`, `check_hts_filename`. `rf_processor` and `do_processor`
override or call methods that changed (their `import_quality` / `import_check` calls
use the old arguments). Note that `get_measurement_dataframe` is used by
`horizons_source.soe_check_data` and by the AP, WT and DO template scripts, so those
templates cannot run until it has a provider-based replacement. **`import_check` is not
that replacement.** The old function read a *standard* series (`tstype=StdSeries`)
out of the *check* HTS file (the `hts_type` argument chose the file, not the series
type). It is used only for the SoE (state of the environment) field measurements, e.g.
`Field Baro Pressure (HRC)`, and every caller passes `"check"`. The provider has no way
to read a standard series from the check file: `get_standard` uses the standard client
and `get_check` asks for `CheckSeries`. **Found live: the SoE series are not plain
series.** They are `WQData` (per-sample records with a `QualityCode` and about 25
sample `Parameter`s), which whurl cannot yet read (section 9), and their units read
`mbars` where HTP's read `hPa`. See Open decisions.

**Processor from config (done).** `hydrobot/initialiser.py` is the glue the Processor
must not contain (section 2). Whoever builds a provider closes it.
- **One run:** `with open_run(path) as processor:` reads one YAML file, sets up Annalist
  (`configure_annalist`: `analyst_name` required, `logfile` and `format` optional),
  builds the provider (`providers/factory.py: build_provider`, from `provider` and 
  `provider_params`), yields the Processor, then closes the provider when the block
  ends, however it ends. It also closes it if building the Processor fails. A
  generated per-site `script.py` is mostly this block, which makes it the single-site
  workflow too: edit the config or script, run it again.
- **A batch:** the orchestrator calls `build_provider` once, `build_processor(run_config,
  provider)` for each run, and closes the provider itself. The Processor only holds a
  reference to the provider so it can ask it questions. It never closes it.
- Nothing is looked up or filled in: `from_date` and `to_date` must already be in
  the file (they come from setup's `resolve()`), so a reprocess always uses the
  saved dates.
- `processor_class(family)` picks the class. Rainfall and dissolved oxygen raise
  `NotImplementedError` until slice 2, because their constructors still take the old
  arguments (`_NOT_YET_MIGRATED` in the initialiser: delete a family from it when its
  subclass is moved).
- An unknown `provider` or a missing `provider_params` is a `ValueError` naming the
  known providers. Which class goes with which provider name is source-specific, so it
  lives in the provider layer (`providers/factory.py`), not in the orchestrator.
- Decided: setup copies the `provider` / `provider_params` block into every saved run
  config (it comes from the batch config), so a saved file is all `open_run` needs.
  Setup does not do this yet (no batch config reader), so for now only hand-written
  files like the AP prototype work.

**`report.html`.** The review report (collated data plus charts) needs a more or less
complete rewrite. It is not designed yet and not part of the processor or batch work
above.

**`Recorder Time` (for `import_check`) (done).** It is used: copied into check data and
exported to XML. It is passed through untouched, and `check_frame` reports a warning
(code `RTM`, one per record) when it is more than `RECORDER_TIME_TOLERANCE` (one
day, **a guess: adjust**) from the check's own time (one live record says 1957).
Whurl stays generic.

**Check data for layered runs.** It is interpolated from a depth profile, which
currently sits in Excel until an analyst uploads it to Hilltop. Open: hydrobot
imports the CSV itself, or requires the upload first. Either way it is one more
provider read, so the choice doesn't change the Processor. Proposed rule (**not yet
confirmed**): a run fetches check data only if it has a `check_measurement_name`;
layered families leave it out of their template and add profile-derived check
data explicitly in the script. This mirrors the old `depth is None` test.

## 11. Provenance and future drilldown plots

Frames today: standard (`Raw`, `Value`, `Changes`, `Remove`); check (+
`Recorder Time`, `Comment`, `Source`, `QC`); quality (`Raw`, `Value`, `Code`,
`Details`). Limit: `Changes` holds one code per point and each step overwrites
it, so earlier steps are lost. Direction (not a design): an append-only,
long-format change log (time, step, old, new) plus a steps table (method,
params, when), linkable to Annalist. Origin (section 7) is the first piece.

Questions a drilldown plot must answer: where did this value come from; what
happened to it step by step; why this QC code and from which rule; which check
data supported it; which processing issues overlap it; which run config and
software versions produced it. 

### Reproducibility policy ("good enough")

Aim: for any batch, say exactly what produced its output and, where feasible, rebuild it,
without storing much beyond the data itself. Rerunning the code can reproduce the
processing but cannot rewind the source (analysts edit archived data), so the policy
keeps what was fetched as well as what ran.

- **Record (text only, in the setup header and the SQL row):** the saved run config 
  with its frozen dates (built); hydrobot, whurl and shadoof versions; Python version;
  OS version; Hilltop server version; the lockfile with hashes, covering every package the
  batch's environment used, indirect ones included; and the three own wheels.
- **Shared, once:** one wheelhouse holding every file any lockfile names (each stored
  once, so growth follows dependency changes, not batch count), the installer for each
  python version in use, and the Microsoft C++ runtime installer. Rebuilding is
  `pip install --no-index --find-links <wheelhouse> -r <lockfile>`.
- **Environments are a disposable cache, not a shared venv.** The lockfile is the source
  of truth. A local environment is built on demand, keyed by the lockfile's hash
  (`<local>/hb-envs/<hash>/`), from the wheelhouse with no PyPI, and reused after that;
  old ones are garbage-collected. A venv or interpreter on the share is rejected: venvs
  record absolute paths, importing thousands of small files over SMB is slow, updating
  one under a running analyst collides, an environment changed in place can no longer
  say what ran a batch, and a share outage would stop everyone. A first run of a batch
  on a machine is therefore a restore test of the archive. We install our own
  interpreters (nothing here waits on IT), so each interpreter installer is archived
  with the wheels. Offline use is not a priority (RDP and VPN if it comes to that).
  Build time from the share is unmeasured.
- **Per site run:** `raw.zip`, below.
- **Not kept:** source distributions, container or VM images, a wheelhouse copy per batch.
  Restore one old batch onto a clean machine once, to prove the process works, and again
  only if the packaging changes.
- **Known limits**: wheels fit one Python version and platform; last-digit float
  differences are possible across CPUs; the Hilltop server itself is outside the
  environment.

**`raw.zip`.** What the run fetched, exactly as the provider returned it: standard,
check and quality, check sources and comparison series. It sits in the site folder next
to `data.xml`. One file per read, plus a `manifest.json` holding each read's `Origin`
(source tag, site, measurement, window, retrieved-at, request URL) and a hash of each
file. A zip because a run makes many reads and not all of them are Hilltop; one file per
read stays understandable on its own, and a replay provider can map a read to its file.
For Hilltop reads the file should be the server's own response, so no re-serialising
can change anything (**check that whurl exposes the response text**). For other
sources the provider writes a neutral form (CSV plus JSON metadata). Shadoof never
loads it, so nothing constrains the format. Frames can't stand in for it, because
they are built with the run's frequency settings applied, and the Processor drops each
provider result once the frame exists.
Direction (**not designed yet**): a recording wrapper around the provider keeps every
result, so the Processor stays unaware. Open: where and when it is written; and what a
reprocess does (overwrite it; keep the first one; or serve the reprocess from
`raw.zip` with a file-backed provider, which makes a rerun exactly reproducible and
doubles as the restore test).

## 12. Open decisions

- Audit trail: Annalist versus the `setup:` header.
- Batch number: one sequence per data family (decided), with a GUID primary key, and a 
  unique constraint on (family, batch number). Serup reads the highest number, adds one
  and inserts the INITIALISED rows in one transtaction, and retries if the constraint
  rejects it. How to do it depends on the database engine (**which one?**).
- The log row for a batch must record where its batch folder is, so the wheels can be
  found from SQL. Column to be added to the table.
- Shadoof is not yet a dependency, so setup can't collect its wheel yet.
- `raw.zip`: the recording wrapper, whether whurl exposes the raw response, and the
  reprocess behaviour (section 11).
- **Check sources (decided direction, section 7).** Built: the protocol, the contract
  tests, and Horizons' `HTP` (a `CheckSeries` in the check HTS; confirmed live) and `SOE` (a
  `StdSeries` in the check HTS; **blocked**: the live data is `WQData`, see section 9).
  Both take one param, `measurement`. Still to build: the SQL
  inspections and the depth profile, the Processor reading declared sources into one
  check frame (with `use: qc | display`), the tag registry, and replacing
  `get_measurement_dataframe` with it. `_read_soe` assumes one value
  column, which the live data contradicts; once whurl reads `WQData` it must decide what
  to pass through (`Value`, `Quality`, the sample parameters; `Comments` as `Comment`?).
- `Origin` is Hilltop-shaped (`base_url`, `hts`, `ts_type`, `request_url`). Non-Hilltop
  sources fill the meaningless ones with empty strings for now. Decide wether to
  generalise it (e.g. one `location` field) before anohter provider is written.
- Contract tests for the required reads (standard, quality, check, `last_processed_time`,
  `get_site_info`). The Horizons harness for them can reuse the one in
  `test_horizons_check_sources.py`.
- Comparison series: config shape and axis handling, when the report is rewritten.
- Unit spellings differ between sources (`hPa`, `mbars`: the same thing). Anything that
  groups series by units (secondary axes) needs a normalising table, in the provider or
  the tag registry.
- SoE `QualityCode`: 600 on archived records, absent on the newest. Decide how a missing
  code should be treated before an SoE source can be `use: qc`.
- Live-check findings so far: Hilltop does not check text after the closing `]` of
  `Item [Data Source]` (a typo there is accepted); the real `Comment` is a nullable
  string with `<NA>` for blanks, which will meet `""` from other sources.
- The scope's Next Steps item 3 says "generation" where the folders now say "batch":
  presumably left over from earlier wording.
- Layered check data: CSV import versus a manual upload first.
- `ProcessingLog` protocol and a layer column in the SQL log (Nic owns the table). It
  needs many more fields than first thought.
- Batch loop: per-entry failure policy; generated scripts.
- A lone quality-series `0` entry returns that time instead of `None`:
  probably fine (it marks where unprocessed data begins); pin with a test
  whichever way is wanted.
- Where `scripts/` live and how they're documented (below).
- An empty standard RANGE is reported and the run continues. Should it stop the run?
  (Typos no longer look like this: they raise. What is left is a genuinely empty
  window.)
- Slice 2 needs an ARCHIVE standard read. `rf_processor` reads "historic" data
  from the archive hts and base URL; the provider has only `last_processed_time`
  for the archive.
- The old code's pandas 3 / numpy 2 problems (section 9) need fixing before the
  Processor's QC and export slices can be trusted.
- Linting: the repo's pre-commit pins ruff 0.4.3, black 24.4.2 and bandit; `processor.py`
  itself was not black-formatted before slice 1. Format it in its own commit.

## Working notes for whoever continues

- Never run the tests with `-W ignore` to quieten output: it silences the warnings that
  some tests record, and produces failures that are not real (it did exactly that here).
- Sandbox: the old caveats are out of date. Python 3.14 installs with
  `uv python install 3.14`, the lock-file versions install, and the dev whurl and
  Annalist install from their git branches, so real tests run (create the venv outside
  the repo). Use `--no-cov` (the 100% gate fails) and wrap anything that might touch a
  network in `timeout`; the old `test_web_integration.py` hangs. Only the author can
  run what needs the real server.
- Lint with the repo's pinned tools (`ruff==0.4.3`, `black==24.4.2`, `bandit==1.7.8`),
  not newer ones: the project enforces docstrings (pydocstyle) on tests too.
- A claim about what the server does must come from a pasted response, and get a
  test whose fixture IS that pasted text. The wrong "typo looks like no data" note
  survived for a long time because nothing in the code or tests contradicted it.
- Test practice that has paid off: fakes built from real parsed XML (not hand-made
  frames); a check that the fake equals the real provider's output
  (`tests/test_processors/test_with_the_real_provider.py`); and deliberately breaking
  the code to confirm the tests notice.
- Before building on a scratch checkout, check it is what you think it is. One of
  mine held unexplained, uncommitted changes that would otherwise have gone into a
  patch.
- Before this branch ships (agreed): the cleanup is the PENULTIMATE commit: extract
  anything worth keeping from `scripts/` and `prototypes/` (into library functions,
  tests, or `hb diag` commands) and delete both. The last piece of work is the devops
  simplification, with blocking tests in GitHub Actions.
