CREATE TABLE commits (
  commit_sha TEXT PRIMARY KEY,
  short_sha TEXT NOT NULL,
  commit_time TEXT NOT NULL,
  commit_epoch INTEGER NOT NULL,
  subject TEXT NOT NULL,
  parents_json TEXT NOT NULL,
  repo_key TEXT NOT NULL DEFAULT 'xiangshan-rtl'
);

CREATE TABLE slice_sets (
  slice_set_id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  version TEXT NOT NULL,
  source_uri TEXT NOT NULL,
  created_at TEXT NOT NULL
);

CREATE TABLE slices (
  slice_id TEXT PRIMARY KEY,
  benchmark TEXT NOT NULL,
  workload TEXT NOT NULL,
  slice_name TEXT NOT NULL,
  checkpoint INTEGER NOT NULL,
  checkpoint_identity TEXT,
  restore_mode TEXT NOT NULL,
  warmup_definition TEXT NOT NULL,
  roi_definition TEXT NOT NULL
);

CREATE TABLE slice_set_members (
  slice_set_id TEXT NOT NULL REFERENCES slice_sets(slice_set_id),
  slice_id TEXT NOT NULL REFERENCES slices(slice_id),
  weight REAL NOT NULL,
  weight_kind TEXT NOT NULL,
  ordinal INTEGER NOT NULL,
  PRIMARY KEY (slice_set_id, slice_id)
);

CREATE TABLE runs (
  run_id TEXT PRIMARY KEY,
  commit_sha TEXT NOT NULL REFERENCES commits(commit_sha),
  branch_label TEXT,
  config TEXT NOT NULL,
  started_at TEXT,
  completed_at TEXT,
  score_generated_at TEXT,
  snapshot_at TEXT NOT NULL,
  imported_at TEXT NOT NULL,
  source_uri TEXT NOT NULL,
  status TEXT NOT NULL,
  parser_version TEXT NOT NULL,
  score_formula_version TEXT NOT NULL,
  comparison_key TEXT NOT NULL,
  slice_set_id TEXT NOT NULL REFERENCES slice_sets(slice_set_id),
  snapshot_identity TEXT NOT NULL,
  experiment_json TEXT NOT NULL,
  platform TEXT NOT NULL DEFAULT 'xiangshan-rtl'
);

CREATE TABLE slice_results (
  run_id TEXT NOT NULL REFERENCES runs(run_id),
  slice_id TEXT NOT NULL REFERENCES slices(slice_id),
  status TEXT NOT NULL,
  seed INTEGER,
  window_id TEXT,
  instructions INTEGER,
  cycles INTEGER,
  ipc_reported REAL,
  ipc_computed REAL,
  cpi REAL,
  source_out_uri TEXT NOT NULL,
  source_err_uri TEXT NOT NULL,
  error_code TEXT,
  PRIMARY KEY (run_id, slice_id)
);

CREATE TABLE metric_definitions (
  metric_id TEXT NOT NULL,
  semantic_version TEXT NOT NULL,
  display_name TEXT NOT NULL,
  category TEXT NOT NULL,
  kind TEXT NOT NULL,
  unit TEXT NOT NULL,
  direction TEXT NOT NULL,
  source_match_json TEXT NOT NULL,
  aggregation_rule TEXT NOT NULL,
  PRIMARY KEY (metric_id, semantic_version)
);

CREATE TABLE counter_values (
  run_id TEXT NOT NULL REFERENCES runs(run_id),
  slice_id TEXT NOT NULL REFERENCES slices(slice_id),
  metric_id TEXT NOT NULL,
  semantic_version TEXT NOT NULL,
  raw_value REAL,
  numerator REAL,
  denominator REAL,
  value REAL,
  availability TEXT NOT NULL,
  window_id TEXT NOT NULL,
  dump_time INTEGER,
  source_uri TEXT NOT NULL,
  PRIMARY KEY (run_id, slice_id, metric_id, semantic_version),
  FOREIGN KEY (metric_id, semantic_version)
    REFERENCES metric_definitions(metric_id, semantic_version)
);

CREATE TABLE raw_counter_definitions (
  metric_id TEXT PRIMARY KEY,
  semantic_version TEXT NOT NULL,
  ordinal INTEGER NOT NULL,
  source_path TEXT NOT NULL,
  source_name TEXT NOT NULL,
  aggregation_rule TEXT NOT NULL,
  expected_matches INTEGER NOT NULL
);

CREATE TABLE raw_counter_dumps (
  run_id TEXT NOT NULL REFERENCES runs(run_id),
  slice_id TEXT NOT NULL REFERENCES slices(slice_id),
  window_id TEXT NOT NULL,
  dump_time INTEGER,
  availability TEXT NOT NULL,
  available_count INTEGER NOT NULL,
  metric_count INTEGER NOT NULL,
  compression TEXT NOT NULL,
  values_zlib BLOB NOT NULL,
  source_uri TEXT NOT NULL,
  PRIMARY KEY (run_id, slice_id)
);

CREATE TABLE aggregate_results (
  run_id TEXT NOT NULL REFERENCES runs(run_id),
  level TEXT NOT NULL,
  object_id TEXT NOT NULL,
  metric_id TEXT NOT NULL,
  formula_version TEXT NOT NULL,
  value REAL,
  numerator REAL,
  denominator REAL,
  coverage_weight REAL,
  valid_member_count INTEGER,
  total_member_count INTEGER,
  status TEXT NOT NULL,
  source_uri TEXT NOT NULL,
  PRIMARY KEY (run_id, level, object_id, metric_id, formula_version)
);

CREATE TABLE artifacts (
  run_id TEXT NOT NULL REFERENCES runs(run_id),
  slice_id TEXT,
  kind TEXT NOT NULL,
  uri TEXT NOT NULL,
  content_hash TEXT,
  PRIMARY KEY (run_id, kind, uri)
);

CREATE TABLE import_batches (
  batch_id TEXT PRIMARY KEY,
  started_at TEXT NOT NULL,
  finished_at TEXT,
  parser_version TEXT,
  source_root TEXT,
  status TEXT NOT NULL,
  stats_json TEXT NOT NULL,
  errors_json TEXT NOT NULL
);

CREATE TABLE analysis_runs (
  analysis_id TEXT PRIMARY KEY,
  run_a TEXT NOT NULL REFERENCES runs(run_id),
  run_b TEXT NOT NULL REFERENCES runs(run_id),
  kind TEXT NOT NULL,
  status TEXT NOT NULL,
  input_json TEXT NOT NULL,
  result_uri TEXT NOT NULL,
  analyzer_sha256 TEXT NOT NULL,
  created_at TEXT NOT NULL
);

CREATE TABLE features (
  feature_key TEXT PRIMARY KEY,
  display_name TEXT NOT NULL,
  primary_subsystem TEXT NOT NULL,
  summary TEXT NOT NULL,
  created_at TEXT NOT NULL
);

CREATE TABLE code_changes (
  change_id TEXT PRIMARY KEY,
  repo_key TEXT NOT NULL,
  scope_kind TEXT NOT NULL,
  base_commit_sha TEXT,
  target_commit_sha TEXT,
  dirty_patch_sha256 TEXT,
  commit_count INTEGER NOT NULL DEFAULT 1,
  commits_json TEXT NOT NULL,
  submodule_changes_json TEXT NOT NULL,
  files_changed_json TEXT NOT NULL,
  feature_key TEXT REFERENCES features(feature_key),
  change_kind TEXT NOT NULL,
  primary_subsystem TEXT NOT NULL,
  subsystems_json TEXT NOT NULL,
  edit_family TEXT NOT NULL,
  affects_cycle_behavior INTEGER,
  title TEXT NOT NULL,
  before_behavior TEXT NOT NULL,
  after_behavior TEXT NOT NULL,
  trigger_condition TEXT NOT NULL,
  touched_symbols_json TEXT NOT NULL,
  param_deltas_json TEXT NOT NULL,
  expected_counter_signals_json TEXT NOT NULL,
  risk_notes TEXT NOT NULL,
  diff_sha256 TEXT NOT NULL,
  analyzer_kind TEXT NOT NULL,
  analyzer_model TEXT,
  prompt_version TEXT NOT NULL,
  raw_analysis_json TEXT NOT NULL,
  created_at TEXT NOT NULL
, diff_truncated INTEGER);

CREATE TABLE run_transitions (
  transition_id TEXT PRIMARY KEY,
  platform TEXT NOT NULL,
  comparison_key TEXT NOT NULL,
  base_run_id TEXT NOT NULL REFERENCES runs(run_id),
  target_run_id TEXT NOT NULL REFERENCES runs(run_id),
  change_id TEXT REFERENCES code_changes(change_id),
  is_single_commit INTEGER NOT NULL,
  comparability_status TEXT NOT NULL,
  suite_metric_id TEXT,
  suite_rel_gain REAL,
  outcome_class TEXT NOT NULL,
  s3_consistent INTEGER,
  top_pos_workloads_json TEXT NOT NULL,
  top_neg_workloads_json TEXT NOT NULL,
  key_counter_deltas_json TEXT NOT NULL,
  created_at TEXT NOT NULL
);

CREATE TABLE code_effects (
  change_id TEXT NOT NULL REFERENCES code_changes(change_id),
  ordinal INTEGER NOT NULL,
  file TEXT NOT NULL,
  symbol TEXT NOT NULL,
  subsystem TEXT NOT NULL,
  mechanism TEXT NOT NULL,
  before_rule TEXT NOT NULL,
  after_rule TEXT NOT NULL,
  condition TEXT NOT NULL,
  evidence_lines_json TEXT NOT NULL,
  expected_signals_json TEXT NOT NULL,
  PRIMARY KEY (change_id, ordinal)
);
