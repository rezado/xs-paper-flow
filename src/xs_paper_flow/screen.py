"""Controlled one-knob experiments on a frozen, previously audited GEM5 build."""

from __future__ import annotations

import re
from pathlib import Path

from . import auditor, runner
from .common import ARCHIVE, INT_BENCHMARKS, check_population, load, save, sha256


def full_audit_path(candidate):
    """Exploration writes the tier audit before finalization writes its verdict."""
    for name in ("audit_verdict.json", "tier3_audit.json"):
        path = candidate / name
        if path.is_file():
            return path
    return candidate / "funnel/tier3_audit.json"


def population(off):
    """Use only OFF and canonical cov0.3 weights, even if a staging dataset expired."""
    profile = load(ARCHIVE / "json/checkpoints_cov0.3.json")
    points = []
    for p in off["points"]:
        wl, pt = p["id"].split("/")
        bm = wl.split("_")[0]
        if p["status"] != "success" or p["difftest_failures"] != 0:
            raise ValueError("Unusable OFF point")
        points.append(
            dict(
                id=p["id"],
                workload=wl,
                benchmark=bm,
                suite="int" if bm in INT_BENCHMARKS else "fp",
                weight=float(profile[wl]["points"][pt]),
                instructions=float(profile[wl]["insts"]),
                baseline_cpi=p["cycles"] / p["instructions"],
                seconds=p["wall_seconds"],
            )
        )
    dataset = dict(points=points)
    check_population(dataset, off["identity"]["profile_sha256"])
    return dataset


def screen(plan, out, jobs):
    exp = Path(plan["experiment"]).resolve()
    base = exp / load(exp / "experiment.json")["baseline_variant"]
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", plan["control"]):
        raise ValueError("Invalid control name")
    control = exp / plan["control"]
    old = load(control / "impl_manifest.json")
    proven = load(full_audit_path(control))
    off = load(base / "eval_ledger.json")
    baseline_impl = load(base / "impl_manifest.json")
    parent = load(control / "eval_ledger.json")
    eq = load(base / "functional_equivalence.json")
    if not (
        eq["passed"]
        and eq["candidate_run_id"] == off["run_id"]
        and len(eq["points"]) == 145
        and all(p["passed"] for p in eq["points"])
        and proven["full_signoff"]
        and proven["passed"]
        and proven["candidate_run_id"] == parent["run_id"]
        and proven["baseline_run_id"] == off["run_id"]
        and old["identity"] == off["identity"]
        and auditor.verify_impl(old, parent)
        and auditor.verify_impl(baseline_impl, off)
    ):
        raise ValueError("Require an audited control paired with a frozen OFF")
    for k in ("ref", "binary", "config_script"):
        if sha256(old["identity"][k]) != old["identity"][k + "_sha256"]:
            raise ValueError("Stale build or REF")
    data = population(off)
    names = plan["points"]
    if not names or len(names) != len(set(names)) or not set(names) <= set(off["population"]):
        raise ValueError("Require unique canonical points")
    allowed = old["declared_config_changes"]
    if not set(allowed) <= set(load(exp / "paper_spec.json")["declared_config_changes"]):
        raise ValueError("Control is outside the paper spec")
    knob = plan["parameter"]
    if not re.fullmatch(r"system\.cpu\[0\](?:\.\w+)+", knob) or knob.replace("[0]", "") not in allowed:
        raise ValueError("Only predeclared system.cpu[0] parameters may vary")
    prefix = "--param=" + knob + "="
    if sum(a.startswith(prefix) for a in old["parameter_args"]) != 1:
        raise ValueError("Control needs one explicit knob setting")
    values = plan["values"]
    if not values or any(type(v) is not int or v <= 0 for v in values) or len(set(values)) != len(values):
        raise ValueError("Require unique positive integer settings")
    if any(prefix + str(v) in old["parameter_args"] for v in values):
        raise ValueError("Candidate equals control")
    if not plan.get("counter"):
        raise ValueError("Require an activation counter")
    prior = {p["id"]: p for p in parent["points"] if p["status"] == "success"}
    if not set(names) <= prior.keys():
        raise ValueError("Control lacks matching points")
    refs = {p["id"]: p for p in off["points"]}
    for n in names:
        for r in (prior[n], refs[n]):
            if sha256(r["ini"]) != r["ini_sha256"]:
                raise ValueError("Archived configuration mismatch")
            if (
                sha256(r["stats"]) != r["stats_sha256"]
                or r["checkpoint_sha256"] != refs[n]["checkpoint_sha256"]
            ):
                raise ValueError("Archived point mismatch")
    out.mkdir(parents=True, exist_ok=True)
    frozen = out / "plan.json"
    if frozen.exists() and load(frozen) != plan:
        raise ValueError("Different plan requires a fresh output directory")
    save(frozen, plan)
    results = []
    for value in values:
        variant = "screen_" + old["variant"] + "_" + knob.split(".")[-1] + str(value)
        args = [prefix + str(value) if a.startswith(prefix) else a for a in old["parameter_args"]]
        impl = dict(old, variant=variant, parameter_args=args, hardware_bits={"complete_hardware_bits": None})
        folder = out / variant
        path = folder / "eval_ledger.json"
        ledger = runner.new_ledger(old["paper_id"], variant, old["identity"], data, args, allowed)
        if path.exists():
            stored = load(path)
            if (
                load(folder / "impl_manifest.json") != impl
                or any(stored[k] != ledger[k] for k in ("run_id", "identity", "parameter_args", "variant"))
                or not set(stored["launches"]) <= set(names)
            ):
                raise ValueError("Stale screen ledger")
        else:
            save(folder / "impl_manifest.json", impl)
            save(path, ledger)
        trial = runner.evaluate(path, data, 1, max_jobs=jobs, selected=names)
        verdict = auditor.audit(off, trial, data, names, allowed, baseline_impl, impl)
        save(folder / "audit_verdict.json", verdict)
        if not verdict["passed"]:
            raise ValueError("Failed screen audit: " + str(verdict["errors"][:3]))
        for p in trial["points"]:
            n = p["id"]
            key = knob.replace("[0]", "")
            changes = auditor.ini_diff(prior[n]["ini"], p["ini"], [])
            if set(changes) != {key} or changes[key][1] != str(value):
                raise ValueError("Expected exactly one effective INI change: " + str(changes))
            stats = runner.parse_stats(p["stats"])
            active = stats.get(plan["counter"])
            prior_stats = runner.parse_stats(prior[n]["stats"])
            namespace = plan["counter"].rpartition(".")[0] + "."
            paired = {
                k[len(namespace) :]: [prior_stats[k], stats[k]]
                for k in sorted(stats.keys() & prior_stats.keys())
                if k.startswith(namespace)
                and "::" not in k
                and stats[k] is not None
                and prior_stats[k] is not None
            }

            def gain(r, p=p):
                return (r["cycles"] * p["instructions"]) / (r["instructions"] * p["cycles"]) - 1

            results.append(
                dict(
                    point=n,
                    value=value,
                    cycles=p["cycles"],
                    insts=p["instructions"],
                    activity=active,
                    paired_counters=paired,
                    vs_off=gain(refs[n]),
                    vs_control=gain(prior[n]),
                    difftest_failures=p["difftest_failures"],
                    node=p["node"],
                )
            )
        selected = [r for r in results if r["value"] == value]
        if (
            len(selected) != len(names)
            or any(r["activity"] is None for r in selected)
            or not any(r["activity"] > 0 for r in selected)
        ):
            raise ValueError("Counter missing or mechanism inactive")
    save(
        out / "screen.json",
        dict(
            scope="paired_points",
            results=results,
            plan=plan,
            control_args=old["parameter_args"],
            binary=off["identity"]["binary_sha256"],
            agent_auto_accept=False,
        ),
    )
    return dict(output=str(out / "screen.json"), points=len(results), agent_auto_accept=False)
