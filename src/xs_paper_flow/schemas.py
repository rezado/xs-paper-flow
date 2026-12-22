"""Strict dataclass contracts, runtime validation and JSON Schema export."""

from __future__ import annotations

from dataclasses import MISSING, dataclass, field, fields, is_dataclass
import math
from types import UnionType
from typing import Literal, Union, get_args, get_origin, get_type_hints


@dataclass(frozen=True)
class Signal:
    metric: str
    direction: Literal['decrease', 'increase', 'nonzero']
    rationale: str


@dataclass(frozen=True)
class PaperSpec:
    schema_version: Literal[1]
    paper_id: str
    title: str
    venue_year: str
    authors: list[str]
    sources: list[str]
    target_subsystem: str
    observations: list[str]
    hypothesis: str
    expected_signals: list[Signal]
    stress_points: list[str]
    guard_points: list[str]
    hardware_bits: dict[str, int | None]
    claims: dict[str, float | None]
    declared_config_changes: list[str]
    agent_auto_accept: Literal[False]
    input_kind: Literal['paper', 'idea', 'issue', 'pr'] = 'paper'
    source_ref: dict[str, str] = field(default_factory=dict)
    problem_statement: str = ''
    acceptance_criteria: list[str] = field(default_factory=list)
    code_changes: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Identity:
    git_sha: str
    source_base_git_sha: str
    binary: str
    binary_sha256: str
    ref: str
    ref_sha256: str
    config_script: str
    config_script_sha256: str
    profile_sha256: str
    restorer_sha256: str


@dataclass(frozen=True)
class ImplManifest:
    schema_version: Literal[1]
    paper_id: str
    variant: str
    worktree: str
    identity: Identity
    build_receipt: str
    source_patch: str
    source_patch_sha256: str
    parameter_args: list[str]
    declared_config_changes: list[str]
    hardware_bits: dict[str, int | None]
    tests: dict[str, str]
    agent_auto_accept: Literal[False]
    comparison_mode: Literal['same_binary', 'cross_binary'] = 'same_binary'


@dataclass(frozen=True)
class PointResult:
    id: str
    status: Literal['success', 'failed', 'running', 'pending']
    node: str | None
    returncode: int | None
    instructions: int | None
    cycles: int | None
    difftest_failures: int | None
    wall_seconds: float | None
    ini: str | None
    ini_sha256: str | None
    stats: str | None
    stats_sha256: str | None
    log: str | None
    log_sha256: str | None
    checkpoint_sha256: str | None
    counters: dict[str, float | None]


@dataclass(frozen=True)
class EvalLedger:
    schema_version: Literal[1]
    paper_id: str
    run_id: str
    variant: str
    identity: Identity
    seed: int
    warmup_instructions: int
    roi_instructions: int
    difftest: Literal[True]
    mem_dedup: Literal[True]
    tea: Literal[True]
    dip: Literal[True]
    parameter_args: list[str]
    declared_config_changes: list[str]
    population: list[str]
    tiers: dict[str, list[str]]
    points: list[PointResult]
    launches: list[str]
    summary: dict[str, float | None]
    agent_auto_accept: Literal[False]
    comparison_mode: Literal['same_binary', 'cross_binary'] = 'same_binary'


@dataclass(frozen=True)
class Diagnosis:
    schema_version: Literal[1]
    paper_id: str
    baseline_run_id: str
    candidate_run_id: str
    scope: Literal['subset_estimate', 'full145', 'full_population']
    metrics: dict[str, float | None]
    contributions: list[dict[str, str | float | None]]
    prediction_checks: list[dict[str, str | float | bool | None]]
    tool_receipts: list[str]
    observations: list[str]
    hypothesis: str | None
    next_variant: str | None
    agent_auto_accept: Literal[False]


@dataclass(frozen=True)
class AuditVerdict:
    schema_version: Literal[1]
    paper_id: str
    baseline_run_id: str
    candidate_run_id: str
    passed: bool
    full_signoff: bool
    checks: dict[str, bool]
    evidence: list[str]
    errors: list[str]
    agent_auto_accept: Literal[False]
    comparison_mode: Literal['same_binary', 'cross_binary'] = 'same_binary'


@dataclass(frozen=True)
class Artifact:
    path: str
    sha256: str


@dataclass(frozen=True)
class RtlMapping:
    mechanism: str
    gem5_contract: str
    rtl_contract: str
    disposition: Literal['direct', 'drop', 'rewrite']
    evidence: list[Artifact]


@dataclass(frozen=True)
class RtlReview:
    conclusion: str
    evidence: list[Artifact]


@dataclass(frozen=True)
class RtlProfilePoint:
    benchmark: str
    weight: float


@dataclass(frozen=True)
class RtlPlan:
    schema_version: Literal[1]
    paper_id: str
    source_revision: str
    rtl_revision: str
    mappings: list[RtlMapping]
    contracts: dict[str, RtlReview]
    measurement_identity: dict[str, str]
    micro_overrides: dict[str, str]
    fast_points: list[str]
    gain_points: list[str]
    guard_points: list[str]
    micro_gain_points: list[str]
    micro_guard_points: list[str]
    official_scope: str
    official_points: list[str]
    profile: dict[str, RtlProfilePoint]
    min_gain_pct: float
    max_regression_pct: float
    max_state_bits: int
    max_rounds: int
    agent_auto_accept: Literal[False]
    comparison_mode: Literal['same_binary', 'cross_binary'] = 'same_binary'
    input_kind: Literal['paper', 'idea', 'issue', 'pr'] = 'paper'
    source_ref: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class RtlCheck:
    passed: bool
    evidence: list[Artifact]


@dataclass(frozen=True)
class RtlAlignment:
    id: str
    official_log: Artifact
    local_log: Artifact


@dataclass(frozen=True)
class RtlSample:
    id: str
    baseline_cycles: int
    baseline_instructions: int
    cycles: int
    instructions: int
    returncode: int
    difftest_failures: int
    termination: Literal['GOOD TRAP', 'instruction_limit']
    baseline_log: Artifact
    log: Artifact


@dataclass(frozen=True)
class RtlMeasurement:
    scope: str
    identity: dict[str, str]
    binary_sha256: str
    config_sha256: str
    samples: list[RtlSample]


@dataclass(frozen=True)
class RtlRound:
    schema_version: Literal[1]
    round: int
    variant: str
    control: str
    hypothesis: str
    falsifier: str
    change: str
    source_patch: Artifact
    binary: Artifact
    config: Artifact
    added_state_bits: int | None
    cost_acceptable: bool
    cost_review: RtlReview
    tier0: dict[str, RtlCheck]
    tier1: RtlMeasurement
    alignment: list[RtlAlignment]
    tier2: RtlMeasurement
    diagnosis: RtlReview
    ablation: RtlReview
    next_hypothesis: str
    mechanism_upper_bound_pct: float | None
    upper_bound_evidence: list[Artifact]
    tier3: RtlMeasurement | None
    independent_review: RtlCheck
    agent_auto_accept: Literal[False]


CONTRACTS = {'rtl_plan': RtlPlan, 'rtl_round': RtlRound,
             'paper_spec': PaperSpec, 'impl_manifest': ImplManifest,
             'eval_ledger': EvalLedger, 'diagnosis': Diagnosis, 'audit_verdict': AuditVerdict}


def validate_type(value, kind, location='$'):
    origin, args = get_origin(kind), get_args(kind)
    if origin in (Union, UnionType):
        for option in args:
            try:
                validate_type(value, option, location)
                return
            except ValueError:
                pass
    elif origin is Literal:
        if any(type(value) is type(v) and value == v for v in args):
            return
    elif is_dataclass(kind):
        if isinstance(value, dict):
            hints = get_type_hints(kind)
            required = {f.name for f in fields(kind) if f.default is MISSING and f.default_factory is MISSING}
            if required <= value.keys() <= hints.keys():
                for key, item in value.items():
                    validate_type(item, hints[key], f'{location}.{key}')
                return
    elif origin is list:
        if isinstance(value, list):
            for i, item in enumerate(value):
                validate_type(item, args[0], f'{location}[{i}]')
            return
    elif origin is dict:
        if isinstance(value, dict):
            for key, item in value.items():
                validate_type(key, args[0], location + '.<key>')
                validate_type(item, args[1], location + '.' + str(key))
            return
    elif kind is float:
        if type(value) in (int, float) and math.isfinite(value):
            return
    elif type(value) is kind:
        return
    raise ValueError(f'{location}: expected {kind}, got {value!r}')


def validate(name, value):
    validate_type(value, CONTRACTS[name])
    if name == 'eval_ledger':
        if value['seed'] < 0 or min(value['warmup_instructions'], value['roi_instructions']) <= 0:
            raise ValueError('Invalid measurement seed/window')
        ids = [p['id'] for p in value['points']]
        population = value['population']
        if len(ids) != len(set(ids)) or len(population) != len(set(population)):
            raise ValueError('Duplicate point IDs')
        if not set(ids) <= set(population):
            raise ValueError('Point outside declared population')
        if len(value['launches']) != len(set(value['launches'])):
            raise ValueError('Duplicate GEM5 launch in run')
        if not set(ids) <= set(value['launches']) or not set(value['launches']) <= set(population):
            raise ValueError('Point results and launch IDs must refer to the same known population')
        for point in value['points']:
            if point['status'] == 'success':
                # The native stop and warmup reset occur on retirement-group
                # boundaries. The auditor binds the actual count to both dumps
                # and the fixed 20M/40M CPU parameters.
                if not point['instructions'] or point['instructions'] < 0 or not point['cycles'] or point['cycles'] < 0:
                    raise ValueError('Successful formal point needs positive native ROI')
                if point['returncode'] != 0 or point['difftest_failures'] != 0:
                    raise ValueError('Successful point needs zero returncode and DiffTest failures')
    return value


def json_schema(kind):
    origin, args = get_origin(kind), get_args(kind)
    if origin in (Union, UnionType):
        return {'anyOf': [json_schema(v) for v in args]}
    if origin is Literal:
        return {'enum': list(args), 'type': 'boolean' if type(args[0]) is bool else
                'integer' if type(args[0]) is int else 'string'}
    if is_dataclass(kind):
        hints = get_type_hints(kind)
        return {'type': 'object', 'properties': {k: json_schema(v) for k, v in hints.items()},
                'required': [f.name for f in fields(kind) if f.default is MISSING and f.default_factory is MISSING],
                'additionalProperties': False}
    if origin is list:
        return {'type': 'array', 'items': json_schema(args[0])}
    if origin is dict:
        return {'type': 'object', 'additionalProperties': json_schema(args[1])}
    return {'type': {str: 'string', int: 'integer', float: 'number', bool: 'boolean',
                     type(None): 'null'}[kind]}
