# Architecture Rules

`ARCHITECTURE.md` is the authoritative description of the system that currently
exists. This file defines how that architecture may evolve.

## 1. Preserve the implemented boundaries

The repository contains a CLI, data acquisition and preprocessing, processed
data loading, feature generation, and ranking-model evaluation. Its current
source boundary is:

```text
configs/                        # Existing three TOMLs and Hydra experiment YAML
src/
├─ main.py                      # CLI assembly, registration, and startup
├─ cli/                         # options/json_io and per-functional-area CLIs
├─ configuration/               # Physical TOML loading, shared paths, and DataPaths
├─ data/                        # Shared data foundation
│  ├─ loader/                   # Physical JSON, Parquet, and SQLite reads
│  ├─ preprocessor/             # Pure conversion from SQLite values to Arrow
│  ├─ saver/                    # Physical JSON and Parquet writes
│  └─ storage/                  # Snapshot creation, layout, CURRENT, and atomic publication
├─ jra_van_retriever/            # Acquisition, locking, ledger, and recovery
├─ make_features/               # Feature contracts, generation, audit, and tables
├─ make_datamart/                # Pure joins, reference and stage-model datamart assembly, validation, and persistence contracts
├─ models/                      # dataset, ranking, training, backends, evaluation, artifacts, market, and betting
├─ domain/                      # Shared RaceKey
└─ tests/
   ├─ unit/                     # Isolated tests for pure logic and mocked external boundaries
   ├─ integration/              # Tests using real files, databases, processes, and connections between functional areas
   └─ test_project_environment.py # Existing environment contract check
```

`ARCHITECTURE.md` and Accepted ADRs describe implemented contracts. The project
remains uninstalled as a Python distribution. Do not recover or infer additional
contracts from an earlier prototype, ignored file, or stale document.

New product behavior must trace to an explicit requirement. A durable design
decision must also trace to an Accepted ADR when the decision warrants one.

## 2. Design only what the requirement needs

Before adding a module or boundary:

1. state the observable behavior being implemented;
2. identify the smallest responsibility needed for it;
3. inspect current code, tests, dependencies, and Accepted ADRs;
4. choose the simplest placement that keeps dependencies clear; and
5. avoid abstractions intended only for hypothetical future requirements.

Do not introduce generic framework layers, plugin systems, repositories,
service containers, or adapter hierarchies without a current requirement.

## 3. Module responsibilities and dependencies

Introduce product code under `src/` only when an explicit requirement or ADR
establishes its module and packaging boundary. Each module should own one
coherent responsibility and have a name that describes that responsibility.

- Keep imports acyclic and free of runtime work.
- ADR-057 lists the allowed import directions between top-level packages, and
  `src/tests/integration/test_import_directions.py` enforces them, including imports inside
  functions and `TYPE_CHECKING` blocks. To add a direction or a top-level package, amend
  ADR-057, the `ARCHITECTURE.md` table, and the test in the same PR.
- Higher-level orchestration may depend on lower-level calculations; lower-level
  code must not import an entry point merely to share behavior.
- Pass important dependencies explicitly instead of constructing hidden global
  clients deep in the package.
- Common TOML reading and relative/user path resolution belong to `configuration/`.
  Feature configuration uses this foundation; the foundation never imports features.
- Hydra experiment composition belongs to `configuration/experiments.py`; explicit
  experiment orchestration and local MLflow tracking/registry belong to
  `models/experiments/` under ADR-027. Keep existing native model serialization and
  training rules independent of Hydra, MLflow, raw acquisition and CLI.
- ADR-029's closed calculated numeric resolver and semantic contract belong to
  `make_features/calculation_contract.py` (ADR-058);
  pure projection and separate result-label joining belong to models/serialization/projection.py.
  The experiment layer validates label availability before holdout and prediction boundaries.
  configuration/model_projection.py composes mandatory Hydra settings without business imports.
- Physical JSON/Parquet/SQLite I/O belongs to `data/loader/` and `data/saver/`.
  Feature/model contract conversion stays pure in each `serialization/` package.
- Keep pure SQLite-to-Arrow conversion in `data/preprocessor/`; storage layout,
  generation and atomic publication belong to `data/storage/`, with one transaction per snapshot.
- Keep CLI options, validation, output and exits in feature-specific `cli/` modules.
  `main.py` owns all registration and only assembles/registers/starts Typer; lower modules never import CLI or Typer.
- Shared `DataPaths` belongs to `configuration/`, `RaceKey` to `domain/`, and raw
  race-key conversion to `jra_van_retriever/parsing/race_key.py`.
- Datamart `builder.py` implements only pure joins. File-based building/read/write
  of joined feature-table datamarts belongs to `tables/parquet.py`, using common
  physical I/O and feature validation.
- The ADR-034 reference datamart keeps its file contract (yearly Parquet, held
  races, manifest, read-time verification) in `make_datamart/tables/reference.py`,
  which receives its column list explicitly and never imports `models`. The
  ADR-036 label-free prediction format shares that module, with every format
  difference held in one layout record. Pure build
  assembly belongs to `make_datamart/reference_builder.py` (ADR-058); shared
  chronological history views belong to `make_features/generation/chronological.py`;
  staging and rename publication belong to `data/storage/directory_publisher.py`.
  ADR-037 race-day features prepare the target date once
  (`prepare_targets`) and calculate each race later from the
  race-scoped Parquet that race-day-odds publishes after its 0B41/0B42
  prediction fetch; `data/loader/race_version.py` pins that version, and
  the waiting and publishing loop lives in `cli/reference_datamart.py`.
  The fetch itself belongs to `jra_van_retriever/workflows/race_day_odds.py`,
  which receives the publisher as a callable and never imports `data`.
  Calculators read windows, indexes and as-of baselines through
  `CalculationContext` accessors whose defaults keep the per-race reference values;
  shared contexts must return the same sets in the same order.
- ADR-060's stage-model features stay separate from the reference datamart. The fixed rules,
  constants and ordered columns belong to `make_features/asof_history/contract.py`; only
  `asof_history/history.py` turns the result delay into a day, and inside that package only
  `asof_history/source.py` uses pyarrow or decodes raw rows. Base columns never receive an
  odds publication, and training and race day must both use `calculate_base` and `calculate_race`.
  Assembly belongs to `make_datamart/asof_builder.py` and the file contract, with separate
  feature and label readers, to `make_datamart/tables/asof.py`. Raise the rule version for any
  change of a value or meaning. The quote cutoff (ADR-060 Amendment 1) is not a rule: it
  simulates a late odds feed for an evaluation, and no other cutoff than freeze may train a
  model or feed a race day. The order of pairs and trios belongs to
  `make_features/asof_history/combinations.py` alone; the freeze-time quinella of every pair
  comes out of `calculate_race`; final odds and payouts are decoded in
  `make_datamart/combination_results.py` and only ever reach label files (Amendment 2).
- ADR-062's stage probability models keep inputs and results in separate types
  (`models/dataset/stage_arrays.py`); a function that predicts never receives a result. Rows
  stay in `(race_id, horse_number)` order, because LightGBM samples rows by position. The joint
  top-three distribution belongs to `models/probability/ordered_top3.py`, and every bet type's
  probability is a sum over it. One year's fit and prediction belong to
  `models/experiments/stage_models.py`; the yearly loop reuses `plan_yearly_folds` for the label
  boundary. `model predict-stages-yearly` never publishes or prints a result or a loss, early
  stopping included, and `model evaluate-stages` opens the results of `score_years` only.
- ADR-064's combination odds follow the same split. One year's features, fit and prediction
  belong to `models/experiments/combination_odds.py`, the payout ratio to
  `models/market/payout_ratio.py` and the trio market blend to
  `models/probability/trio_market_blend.py`. The payout ratio of purchase year `Y` equals the
  score of year `Y - 1`: while developing, pass `last_year=2020`, and never print, log or
  review the ratios of a later purchase year before the code is fixed. The pinned readers that
  both stage CLIs use belong to `cli/stage_inputs.py`.
- ADR-068's buying rules live in `models/betting/race_rule.py` and the modules it uses: one
  procedure for ADR-061 and ADR-063, which differ in their values only, and the same functions
  for the yearly check and the race day. What an ADR fixed about a rule is a constant of that
  code, never a setting; the seeds and the criterion of the 2026 check stand in
  `configs/betting_rule/confirm.yaml`, and a test pins them. A ticket's position follows the payout lists (`race_tickets.py`).
  `model fit-betting-rule` never opens the purchase year and never calculates a recovery rate;
  `model evaluate-betting-rule` opens it only after all seeds are proven to belong together, and
  its shipped profile, the 2026 check, runs once. The artifact of one purchase year belongs to
  `models/artifacts/stage_model.py`; its fit (`models/experiments/stage_final_fit.py`) must keep
  calling the functions of the yearly runs, so that both give the same models. The columns
  that an input must not miss come from the trees, not from the data. No file holds a loss.
- Dataset types, schema, validation, availability and construction have distinct owners.
  Model artifacts belong to `artifacts/native_model.py`, native LightGBM to `backends/`.
  The ADR-038 final PL model artifact belongs to `artifacts/pl_model.py`; like
  `native_model.py` it owns its small byte I/O and never imports `data` or the CLI.
  Its final fit lives in `models/experiments/pl_training.py`, and the CLI composes
  reading, training and publication.
- The ADR-043 betting policy and settlement belong to `models/betting/` and stay pure
  (no I/O, CLI or `data` imports). Its metrics belong to `models/evaluation/betting_metrics.py`,
  its input shaping to `models/serialization/betting_inputs.py`, and the backtest assembly
  to `models/experiments/betting_backtest.py`; the CLI composes reading and publication.
- ADR-044's PL-market blend belongs to `models/probability/market_blend.py` and its
  width-banded place correction to `models/market/place_width_correction.py`; both stay pure.
  A test year's fits and method selection use only data from earlier years.
- ADR-045's method names and Decision-4 selection belong to `models/betting/methods.py`
  (standard library only). The race-day estimator artifact belongs to
  `models/artifacts/betting_estimator.py` (like `pl_model.py`, it owns its small byte I/O
  and never imports `data` or the CLI); its fit from a backtest report to
  `models/experiments/betting_estimator.py` and one race's zero-yen proposal to
  `models/experiments/bet_proposal.py`. Both call the backtest's public fit, probability
  and candidate functions in `models/experiments/betting_backtest.py` instead of copying
  them. `model fit-betting-estimator` lives in `cli/betting_backtest.py` and
  `model propose-bets-live` in `cli/pl_prediction.py`, so no CLI imports a sibling.
- ADR-046's purchase ledger format, its parsing, totals and confirmation rule belong to
  `models/betting/purchase_ledger.py` (pure, standard library only). Exclusive creation and
  checked atomic replacement of the ledger file belong to `data/storage/file_replacer.py`.
  Only `model record-purchases` (`cli/purchase_ledger.py`) writes the ledger;
  `model propose-bets-live` only reads it.
- ADR-066's profit notice calculates receipts from the ledger and the stored payouts every
  time and never stores them. Decoding a payout row for the eight ledger bet types belongs to
  `models/serialization/ticket_payouts.py`, one purchase's receipt to
  `models/betting/settlement.py` and the totals to `models/betting/profit.py`, all without I/O.
  Provisional payouts (0B12) belong to `jra_van_retriever/workflows/race_day_payouts.py` and
  never enter the raw database. `cli/profit_report.py` decides when to send, because only `cli`
  may import both acquisition and settlement; it runs after the day's captures, never changes
  the exit code of `race-day run`, and sends totals only, to a webhook of its own.
- Preserve acquisition locks and ledger/quarantine/reset/recovery/publication ordering.
  See ADR-025 and `docs/refactoring-pr21.md` for the complete responsibility mapping.
- ADR-059's race-day decisions and retries belong to
  `jra_van_retriever/workflows/race_day_automation.py`, which receives acquisition, the clock
  and notices as callables. `RaceDayRunLock` covers a whole day; every other user of the raw
  database checks it after taking `AcquisitionLock`, and a long read without that lock
  (`historical-odds --plan-only`) checks it first.
- Share option definitions through `cli/options.py`, generic CLI JSON handling through the
  public functions in `cli/json_io.py`, and external notices through `cli/notification.py`,
  which alone reads the webhook address and never shows it. Functional CLI modules must not
  import siblings for private factories or command registration.
- Keep public interfaces as small as the current callers require.

Keep entry points responsible for boundary concerns and delegation rather than
product calculations. Changes to their contract must follow the requirement
and relevant Accepted ADRs.

### Cookiecutter Data Science reference layout

The table and tree below illustrate the template's separation of source code,
data stages, experiments, reference material, and outputs. They do not describe
the current repository or change the source boundary above. Adopt a part of
this layout only when an explicit requirement needs it:

| Content | Placement |
| --- | --- |
| Reusable Python behavior | `src/`; group implemented work by data creation, features, models, and visualization. |
| Automated behavior tests | `src/tests/unit/` and `src/tests/integration/`; classify by actual boundaries under ADR-026. Keep the existing environment smoke test directly under `src/tests/`. |
| Datasets | `data/external/` and `data/raw/` for inputs; `data/interim/` and `data/processed/` for derived outputs. |
| Model and report artifacts | Root `models/` for trained models and predictions; `reports/figures/` for generated analysis. |
| Exploration and reference material | `notebooks/` for exploration; `references/` for data dictionaries and manuals. |
| Project documentation | `docs/` and the repository `README.md`, as appropriate. |

Within the example's `src/`, the `data/`, `features/`, `models/`, and
`visualization/` directories distinguish dataset creation, feature computation,
model code, and plotting. Root `models/` holds generated artifacts;
`src/models/` holds Python code. Keep I/O at explicit boundaries.

If notebooks are introduced for exploration or communication, call reusable
package code from them. Move repeated processing and model logic into importable
modules so experiments and later applications can share the same behavior.
Preserve raw inputs and write derived data to distinct outputs through
reproducible steps. Record the source data, code revision, configuration, and
evaluation metrics when experiments need to be reproduced. Do not copy a
template's full directory tree into this repository before those
responsibilities exist.

The following future layout follows the Cookiecutter Data Science v1 example
while retaining this repository's environment and test files. It is a reference
diagram, not a scaffold to create now or a specification of Python import paths:

```text
.
├── README.md
├── pyproject.toml
├── uv.lock
├── data/
│   ├── external/                 # Inputs from third parties
│   ├── raw/                      # Original, immutable inputs
│   ├── interim/                  # Intermediate transformed data
│   └── processed/                # Final data prepared for modeling
├── docs/                         # Project documentation and decisions
├── models/                       # Trained models, predictions, and summaries
├── notebooks/                    # Exploratory notebooks
├── references/                   # Data dictionaries and manuals
├── reports/                      # Generated analysis
│   └── figures/                  # Generated figures
└── src/
    ├── __init__.py
    ├── data/
    │   └── make_dataset.py       # Dataset creation code
    ├── features/
    │   └── build_features.py     # Feature computation code
    ├── models/
    │   ├── train_model.py        # Training code
    │   └── predict_model.py      # Inference code
    ├── visualization/
    │   └── visualize.py          # Plotting code
    └── tests/
        ├── unit/
        ├── integration/
        └── test_project_environment.py
```

Name notebooks by order, author, and purpose when they are introduced, for
example, `1.0-ab-initial-data-exploration.ipynb`. The existing
`pyproject.toml` and `uv.lock` define this repository's environment; the
template's `requirements.txt`, `setup.py`, `tox.ini`, and `Makefile` are not
required to use its directory organization.

## 4. I/O and side-effect boundaries

Filesystem, database, network, subprocess, clock, environment, and randomness
access must be explicit and concentrated near an appropriate boundary.
Calculation code should be testable without real external services whenever
practical.

- Do not perform I/O at import time.
- Validate external input before using it.
- Keep input and generated-output ownership distinguishable.
- Use temporary locations for tests.
- Do not mutate source or user-owned data unless the contract explicitly allows
  it.
- Make retry, timeout, idempotency, and partial-failure behavior explicit when an
  external system is introduced.

## 5. Contracts and compatibility

Public APIs, persisted data, generated artifacts, configuration, and external
messages are contracts once consumers depend on them.

When changing a contract:

1. identify affected producers and consumers;
2. define validation and failure behavior;
3. preserve backward compatibility unless a breaking change is explicitly
   authorized;
4. update tests and documentation together; and
5. use an ADR when the format or compatibility policy has long-term impact.

Do not silently accept incompatible or partially understood data.

## 6. Determinism and reproducibility

Prefer deterministic behavior. If time, randomness, concurrency, or environment
state affects results, expose the dependency so tests can control it. Persist
enough metadata to reproduce a result when reproducibility is part of the
requirement.

Do not invent a seed, metadata, or artifact contract before the product requires
one; when introduced, document and test it as a public contract.

## 7. Configuration and dependencies

Configuration may own explicit reviewed registries, as `configs/features.toml`
does under ADR-020, as well as behavior that varies by environment or user choice. Validate required values at the system boundary and keep ownership and
precedence explicit. Never use configuration as a substitute for a clear product
decision.

Before adding a dependency:

1. confirm that the standard library and current dependencies are insufficient;
2. assess maintenance, license, security, and runtime impact;
3. update `pyproject.toml` and `uv.lock` together; and
4. run the full repository validation suite.

An external platform, database, network service, or framework that shapes the
system normally requires an ADR.

## 8. Security and trust boundaries

- Never commit credentials or secrets.
- Treat external input and artifacts as untrusted until validated.
- Use parameterized interfaces instead of constructing commands or queries from
  untrusted text.
- Do not disable transport or certificate verification to make an integration
  work.
- Do not deserialize executable or unsafe formats from an untrusted source.
- Grant filesystem, network, and service permissions only at the narrowest
  boundary required by the feature.

Security-sensitive trust decisions require explicit review and normally an ADR.

## 9. Architecture decisions

Review `ARCHITECTURE.md` and `docs/decisions/` before making a durable change.
Create an ADR before broadly relying on a decision that establishes or changes:

- a public entry point or interface;
- top-level module responsibilities or dependency direction;
- a persisted format or compatibility policy;
- configuration ownership or precedence;
- an external system or long-running process;
- a security or trust boundary; or
- a foundational runtime dependency.

Never silently contradict an Accepted ADR. Replace one with a new ADR that marks
the previous decision as Superseded, then update `ARCHITECTURE.md` to describe
the implemented result.

## 10. Review checklist

- Does every new behavior trace to the requirement?
- Is each responsibility in the smallest coherent module?
- Are dependencies explicit, acyclic, and free of import-time work?
- Are I/O and external systems isolated at testable boundaries?
- Are public and persisted contracts validated and documented?
- Are security, compatibility, and failure behavior explicit?
- Is a long-lived decision recorded in an ADR where needed?
- Does `ARCHITECTURE.md` describe only what is actually implemented?
