"""Re-score audited full cohorts. Never use paper claims as simulated data."""

import math
from pathlib import Path

from .auditor import independently_weighted_scores
from .common import load, save, sha256
from .screen import full_audit_path, population


def checked_points(ledger):
    rows = {p["id"]: p for p in ledger["points"]}
    if (
        len(rows) != 145
        or len(ledger["points"]) != 145
        or set(rows) != set(ledger["population"])
        or len(ledger["launches"]) != 145
        or set(rows) != set(ledger["launches"])
        or ledger["agent_auto_accept"] is not False
        or not ledger["difftest"]
    ):
        raise ValueError("Incomplete or duplicate cohort")
    for p in rows.values():
        if (
            p["status"] != "success"
            or p["difftest_failures"] != 0
            or p["returncode"] != 0
            or not (p["instructions"] > 0 and p["cycles"] > 0 and p["checkpoint_sha256"])
        ):
            raise ValueError("Invalid measurement: " + p["id"])
    return rows


def evidence(folder, variable, off, data, counter):
    candidate = folder / variable
    ledger = load(candidate / "eval_ledger.json")
    audit = load(full_audit_path(candidate))
    if not (
        audit["passed"]
        and audit["checks"]
        and not audit["errors"]
        and audit["full_signoff"]
        and all(audit["checks"].values())
        and audit["baseline_run_id"] == off["run_id"]
        and audit["candidate_run_id"] == ledger["run_id"]
        and ledger["identity"] == off["identity"]
        and ledger["variant"] == variable
        and ledger["paper_id"] == off["paper_id"] == audit["paper_id"]
        and all(ledger[k] == off[k] for k in ("warmup_instructions", "roi_instructions", "seed"))
    ):
        raise ValueError("Unpaired or unaudited cohort")
    a, b = checked_points(off), checked_points(ledger)
    if any(a[n]["checkpoint_sha256"] != b[n]["checkpoint_sha256"] for n in a):
        raise ValueError("Checkpoint mismatch")
    cpis = [{n: p["cycles"] / p["instructions"] for n, p in rows.items()} for rows in (a, b)]
    scores = independently_weighted_scores(data, cpis)
    for k, value in scores.items():
        if value is None or not math.isclose(value, ledger["summary"][k], abs_tol=1e-10):
            raise ValueError("Score disagrees with ledger")
    from .diagnostics import score

    ratios = {k: 1 / v - 1 for k, v in score(data, off, ledger)[2].items()}
    worst = min(ratios, key=ratios.get)
    best = max(ratios, key=ratios.get)
    active = []
    key = counter.encode()
    for row in b.values():
        if sha256(row["stats"]) != row["stats_sha256"]:
            raise ValueError("Stats hash mismatch: " + row["id"])
        block = Path(row["stats"]).read_bytes().rsplit(b"Begin Simulation Statistics", 1)[-1]
        if b"End Simulation Statistics" not in block:
            raise ValueError("Incomplete ROI statistics")
        lines = [s for s in block.splitlines() if s.startswith(key) and s.split()[0] == key]
        if len(lines) == 1:
            value = float(lines[0].split()[1])
            if math.isfinite(value) and value >= 0:
                active.append(value)
    gain = scores["delta_spec06"]
    bits = [
        load(loc / "impl_manifest.json")["hardware_bits"].get("logical_predictor_table_bits")
        for loc in (folder / off["variant"], candidate)
    ]
    spec = load(folder / "paper_spec.json")["hardware_bits"]
    return dict(
        variant=variable,
        baseline=off["variant"],
        experiment=str(folder),
        source_base=off["identity"]["source_base_git_sha"],
        binary=off["identity"]["binary_sha256"],
        profile=off["identity"]["profile_sha256"],
        points=len(a),
        scores=scores,
        benchmarks=ratios,
        worst=worst,
        best=best,
        positive_benchmarks=sum(v > 0 for v in ratios.values()),
        table_bits=bits[1],
        delta_table_bits=None if None in bits else bits[1] - bits[0],
        modeled_core_bits=spec.get("port_modeled_core_state_bits") if "discard" not in variable else None,
        counter=counter,
        observed_points=len(active),
        active_points=sum(v > 0 for v in active),
        events_per_ki=(
            1000 * sum(active) / sum(x["instructions"] for x in b.values()) if len(active) == 145 else None
        ),
        max_frequency_loss=gain / (1 + gain) if gain > 0 else None,
        area_um2=None,
        power_mw=None,
        critical_path_ps=None,
        ci="待 CI",
        agent_auto_accept=False,
    )


def summarize(config, out):
    results, failures = [], []
    for item in config:
        folder = Path(item["experiment"]).resolve()
        for v in item["variants"]:
            try:
                summary = folder / "experiment_summary.json"
                cfg = load(summary if summary.exists() else folder / "experiment.json")
                off = load(folder / cfg.get("baseline_variant", "off") / "eval_ledger.json")
                row = evidence(folder, v, off, population(off), item["counter"])
                results.append(dict(row, mechanism=item["mechanism"]))
            except (OSError, ValueError, KeyError, TypeError, ZeroDivisionError) as exc:
                failures.append(dict(variant=v, reason=str(exc)))
    save(out, dict(results=results, failures=failures, agent_auto_accept=False))
    if failures:
        raise ValueError(str(failures))
    return dict(cohorts=len(results), output=str(out))


def pct(x):
    return "未知" if x is None else f"{x:+.4%}"


def cell(s):
    return str(s).replace("|", "／").replace("\n", " ")


def report(args):
    catalog, scores = load(args.catalog), load(args.scores)
    papers = catalog["papers"]
    reviews = getattr(args, "reviews", {})
    rows = sorted(scores["results"], key=lambda r: -r["scores"]["delta_spec06"])
    measured = {r["mechanism"] for r in rows}
    out = [
        "# 香山 GEM5 论文探索",
        "",
        f"收录 {len(papers)} 项，已有 {len(measured)} 个方向、{len(rows)} 个方案的 145 点记录。"
        "所有结果均为本地探索，正式验收待 CI。",
        "",
    ]
    if catalog["errors"] or scores["failures"]:
        out.extend(["**数据不完整**。以下项目未纳入结论。", str(catalog["errors"] + scores["failures"]), ""])
    groups = {}
    for r in rows:
        groups.setdefault((r["source_base"], r["profile"]), []).append(r)
    for (base, profile), group in groups.items():
        out += [
            "## 已有实验复算",
            "",
            f"源码基线 `{base}`，profile SHA-256 为 `{profile}`。"
            "按原权重聚合运行时间，再对 29 个程序求几何平均。每项只与同二进制 OFF 比较。"
            "复用原审计回执，重算 145 点得分并校验候选统计文件哈希。",
            "",
            "| 方向与方案 | SPEC06 | INT | FP | 最佳程序 | 最大回退 | 正收益程序 |",
            "|---|---:|---:|---:|---|---|---:|",
        ]
        for r in group:
            s, b = r["scores"], r["benchmarks"]
            best, worst = r["best"], r["worst"]
            out.append(
                f"| {r['mechanism']} · {r['variant']} | {pct(s['delta_spec06'])} | {pct(s['delta_specint'])} | {pct(s['delta_specfp'])} | {best} {pct(b[best])} | {worst} {pct(b[worst])} | {r['positive_benchmarks']}/29 |"
            )
        out += [
            "",
            "### 成本与取舍",
            "",
            "| 方案 | 预测表增量或标注范围 | 活跃点 | 每千指令事件 | 可容忍降频 | 建议 |",
            "|---|---:|---:|---:|---:|---|",
        ]
        for r in group:
            bits = r["delta_table_bits"]
            area = (
                f"{bits:+,} bit"
                if bits is not None
                else (f"核心状态 {r['modeled_core_bits']:,} bit" if r["modeled_core_bits"] else "未知")
            )
            power = r["events_per_ki"]
            activity = f"{power:.3f}" if power is not None else "未知"
            gain = r["scores"]["delta_spec06"]
            if not r["active_points"] or power is None:
                decision = "先查机制生效"
            elif gain <= 0:
                decision = "停止整版，复查回退"
            elif bits is None:
                decision = "补成本核算"
            elif any(
                o["binary"] == r["binary"]
                and o["baseline"] == r["baseline"]
                and o["active_points"]
                and o["events_per_ki"] is not None
                and o["delta_table_bits"] is not None
                and o["delta_table_bits"] <= bits
                and o["scores"]["delta_spec06"] > gain
                for o in group
            ):
                decision = "同构建有更小且更快的方案"
            else:
                decision = "保留，做延迟敏感性测试"
            margin = f"{r['max_frequency_loss']:.4%}" if gain > 0 else "无余量"
            out.append(
                f"| {r['variant']} | {area} | {r['active_points']}/145 | {activity} | {margin} | {decision} |"
            )
        out += [
            "",
            "每千指令事件按各点 ROI 总数除以总退休指令计算，用于估计活动量。"
            "不同事件不可直接比功耗。固定 IPC 时，降频盈亏平衡点为 g/(1+g)，g 是得分增幅。"
            "未做 RTL 综合、STA 或功耗分析，物理面积、延迟和功耗均未知。",
            "",
        ]
    if args.screen:
        screen = load(args.screen)
        plan = screen["plan"]
        out += [
            "## 新增配对消融",
            "",
            f"直接对照为 `{plan['control']}`，只改 `{plan['parameter']}`。"
            f"活动计数为 `{plan['counter']}`。选择的代表点只用于诊断，不外推套件成绩。",
            "",
            "| 切片 | 参数 | 相对 OFF | 相对直接对照 | 活动计数 | 退休指令 | 周期 | Difftest 错误 |",
            "|---|---:|---:|---:|---:|---:|---:|---:|",
        ]
        for p in screen["results"]:
            out.append(
                f"| {p['point']} | {p['value']} | {pct(p['vs_off'])} | {pct(p['vs_control'])} | {p['activity']:,.0f} | {p['insts']:,} | {p['cycles']:,} | {p['difftest_failures']} |"
            )
        for value in plan["values"]:
            selected = [r for r in screen["results"] if r["value"] == value]
            count = sum(p["vs_control"] > 0 for p in selected)
            slow = min(selected, key=lambda p: p["vs_control"])
            out += [
                "",
                f"参数 {value} 在 {len(selected)} 个切片中有 {count} 个快于直接对照，最弱点为 {slow['point']}（{pct(slow['vs_control'])}）。",
            ]
        if plan.get("cost_note"):
            out += ["", plan["cost_note"]]
        if plan["counter"] == "system.cpu.ssbench_mdp.predictions":
            columns = ("activeEvictions", "violations", "falseWaits", "replayWaits")
            out += [
                "",
                "### 直接对照 → 缩表后的 ROI 计数",
                "",
                "| 切片 | 表项 | 活跃项被驱逐 | RAW 训练事件 | 误等待 | 进入地址回放的加载 |",
                "|---|---:|---:|---:|---:|---:|",
            ]
            for row in screen["results"]:
                counter = row.get("paired_counters", {})
                pairs = [
                    " → ".join(f"{v:,.0f}" for v in counter[k]) if k in counter else "未知" for k in columns
                ]
                out.append(f"| {row['point']} | {row['value']} | " + " | ".join(pairs) + " |")
            out += ["", "RAW 训练事件与地址回放是不同统计。等待可以重叠，单凭这些变化无法确定净节省的周期。"]
        out.append("")
    out += [
        "## 原调研的实施难度与下一步",
        "",
        "难度是根据改动范围、反馈时序和验证风险给出的工程预估。论文原始收益不参与 GEM5 排名。",
        "",
        "| 机制 | 优先级 | 难度 | 状态 | 最小对照实验 | PPA 与验证风险 |",
        "|---|---|---|---|---|---|",
    ]
    for p in papers:
        if p["priority"] != "P3":
            state = reviews.get(p["id"], {}).get("status")
            status = (
                "已有测量"
                if p["name"] in measured
                else {
                    "queued": "已建项，未测",
                    "analyzed": "已预审，未测",
                    "blocked": "预审受阻",
                    "failed": "预审失败",
                    "unconfirmed": "待回执",
                }.get(state, "未测")
            )
            out.append(
                f"| [{cell(p['name'])}]({p['urls'][0]}) | {p['priority']} | {p['difficulty']} | {status} | {cell(p['test'])} | {cell(p['risk'])} |"
            )
    signals = getattr(args, "signals", {})
    if signals:
        out += [
            "",
            "## 现有基线的触发条件",
            "",
            "只看原始 OFF 的 145 个 ROI，按每千条退休指令事件数选择观测点。计数器为零可能源于未接线，不能证明没有优化空间。最高点用于选压力测试，不能换算为性能收益。",
            "",
            "| 方向 | 观测事件 | 有记录 | 非零 | 最高点 | 该点事件 / 千指令 |",
            "|---|---|---:|---:|---|---:|",
        ]
        for name, events in signals["signals"].items():
            for event in events:
                point = event["highest"][0] if event["highest"] else None
                rate = format(point["per_ki"], ".4f") if point else "—"
                out.append(
                    f"| {name} | `{event['event']}` | {event['observed']} | {event['active']} | {point['point'] if point else '—'} | {rate} |"
                )
        if signals.get("settings"):
            out += ["", "### 实际配置值与点数", ""]
            for key, counts in signals["settings"].items():
                out.append(f"- `{key}` " + "，".join(f"`{k}` 共 {n} 点" for k, n in counts.items()))
            if signals["settings"].get("system.cpu.dcache.prefetcher.enable_berti") == {"false": 145}:
                out += [
                    "",
                    "当前基线关闭了 Berti。先比较原配置、关闭 SStride、关闭 SStride 后启用原生 Berti，再和 BertiGO 比较。把切换预取器的影响与论文机制增量分开。",
                ]
    for paper in papers:
        record = reviews.get(paper["id"], {})
        if "result" not in record:
            continue
        r = record["result"]
        out += [
            "",
            f"### {paper['name']} · {record['host']} Codex 预审",
            "",
            r["finding"],
            "",
            "**实现难度**  " + r["difficulty"],
            "",
            "**成本判断**  " + r["ppa"],
            "",
            "**下一步**  " + r["next_step"],
            "",
            "证据与限制",
            "",
        ]
        out.extend("- " + line for line in r["evidence"] + r["limitations"])
    out += ["", "## Crossref 新线索", "", "仅做标题与会议筛选，待核对全文及适配性。", ""]
    for p in papers:
        if p["priority"] == "P3":
            out.append(f"- [{cell(p['title'])}]({p['urls'][0]})")
    out += ["", "## 证据位置", ""]
    for r in rows:
        out.append(f"- `{r['experiment']}/{r['variant']}` · `{r['counter']}`")
    if args.screen:
        out.append(f"- `{args.screen.resolve()}`")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text("\n".join(out) + "\n", encoding="utf-8")
    return dict(output=str(args.out), agent_auto_accept=False)


def baseline_signals(ledger_path, signals, out, config_keys=()):
    """Find high-exposure points for each hypothesis, independent of candidate data."""
    from .runner import parse_stats
    from .auditor import flatten_ini

    path = Path(ledger_path)
    off = load(path)
    audit = load(path.parent / "audit_verdict.json")
    if not (
        audit["passed"]
        and audit["full_signoff"]
        and audit["candidate_run_id"] == audit["baseline_run_id"] == off["run_id"]
    ):
        raise ValueError("Invalid OFF baseline")
    population(off)
    rows = checked_points(off)
    keys = {key for group in signals.values() for key in group}
    readings = {k: [] for k in keys}
    settings = {key: {} for key in config_keys}
    for point, row in rows.items():
        if settings:
            if sha256(row["ini"]) != row["ini_sha256"]:
                raise ValueError("Invalid OFF INI: " + point)
            ini = flatten_ini(row["ini"])
            for key, counts in settings.items():
                actual = ini.get(key, "missing")
                counts[actual] = counts.get(actual, 0) + 1
        if sha256(row["stats"]) != row["stats_sha256"]:
            raise ValueError("Invalid OFF stats: " + point)
        stats = parse_stats(row["stats"])
        if stats["system.cpu.committedInsts"] != row["instructions"]:
            raise ValueError("ROI mismatch: " + point)
        for key in keys:
            if stats.get(key) is not None:
                readings[key].append(
                    dict(point=point, count=stats[key], per_ki=1000 * stats[key] / row["instructions"])
                )
    data = {}
    for name, group in signals.items():
        data[name] = []
        for key in group:
            known = readings[key]
            active = sorted((v for v in known if v["count"] > 0), key=lambda r: -r["per_ki"])
            data[name].append(dict(event=key, observed=len(known), active=len(active), highest=active[:3]))
    result = dict(
        run_id=off["run_id"],
        base=off["identity"]["git_sha"],
        signals=data,
        settings=settings,
        agent_auto_accept=False,
    )
    save(out, result)
    return result
