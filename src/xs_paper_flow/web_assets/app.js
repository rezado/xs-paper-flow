/* Offline rendering and the feature_db.similar scoring contract. No dependencies. */
(function (root) {
  'use strict';
  const CLEAN = ['clean_single', 'clean_small'];
  const COLORS = {green: '#087c6d', red: '#c64f46', blue: '#3a7ff6', muted: '#aab6c8'};
  const escape = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
  const number = (value, digits = 2) => value == null ? '未测' : Number(value).toLocaleString('zh-CN', {minimumFractionDigits: 0, maximumFractionDigits: digits});
  const pct = (value, digits = 2) => {
    if (value == null) return '未测';
    const rounded = Number(value.toFixed(digits)) || 0;
    return `${rounded > 0 ? '+' : ''}${number(rounded, digits)}%`;
  };
  const tone = v => v == null || v === 0 ? 'muted' : v > 0 ? 'good' : 'bad';
  const deltaColor = v => v > 0 ? COLORS.green : v < 0 ? COLORS.red : COLORS.muted;
  const count = words => words.reduce((out, w) => { out[w] = (out[w] || 0) + 1; return out; }, {});
  const sorted = values => [...values].sort();
  const intersect = (left, right) => [...left].filter(v => right.has(v));
  const sum = values => values.reduce((a, b) => a + b, 0);
  const canonical = (data, name) => {
    name = String(name).replace(/^\d+\./, '');
    return data.benchmarks.find(b => b.toLowerCase() === name.toLowerCase()) || name;
  };
  const tokens = text => {
    const singular = {caches: 'cache', queues: 'queue', entries: 'entry', loads: 'load', stores: 'store', banks: 'bank', counters: 'counter', policies: 'policy'};
    return (text.replace(/([a-z0-9])([A-Z])/g, '$1 $2').toLowerCase().match(/[a-z]+[a-z0-9]*|[0-9]+|[\u4e00-\u9fff]+/g) || []).map(w => singular[w] || w);
  };
  const primary = feature => feature.results.find(r => r.transition_id === feature.primary_id) || null;
  const normalizePath = p => p.replace(/\\/g, '/').replace(/^\.\//, '');
  const parent = p => p.includes('/') ? p.slice(0, p.lastIndexOf('/')) : '.';

  function performanceInput(data, input) {
    let entries;
    if (typeof input === 'object' && input !== null) entries = Object.entries(input);
    else if (String(input).trim().startsWith('{')) entries = Object.entries(JSON.parse(input));
    else entries = String(input).split(',').map(item => {
      const parts = item.trim().split(':');
      if (parts.length !== 2) throw new Error('格式应为 mcf:-13.9,milc:+23.2,gobmk:-9.2，或 JSON 对象');
      return parts;
    });
    const vector = {};
    for (const [name, raw] of entries) {
      const b = canonical(data, name.trim());
      const text = String(raw).trim().replace(/%$/, '');
      const value = Number(text);
      if (!data.benchmarks.includes(b) || !text || !Number.isFinite(value)) throw new Error('程序名必须属于 SPEC2006，涨跌幅必须为有限数值');
      vector[b] = value;
    }
    if (Object.keys(vector).length < 3) throw new Error('性能指纹至少需要 3 个有效程序');
    if (!Object.values(vector).some(v => v !== 0)) throw new Error('全零指纹无法计算方向相似度');
    return vector;
  }

  function cosine(left, right, weights) {
    const overlap = Object.keys(left).filter(b => b in right).sort();
    if (overlap.length < 3) return null;
    const dot = sum(overlap.map(b => weights[b] * left[b] * right[b]));
    const norm = Math.sqrt(sum(overlap.map(b => weights[b] * left[b] ** 2)) * sum(overlap.map(b => weights[b] * right[b] ** 2)));
    if (norm === 0) return null;
    return {cosine: Math.max(-1, Math.min(1, dot / norm)), overlap: overlap.length,
      common_positive: overlap.filter(b => left[b] > 0 && right[b] > 0),
      common_negative: overlap.filter(b => left[b] < 0 && right[b] < 0),
      opposite: overlap.filter(b => left[b] * right[b] < 0),
      program_deltas: overlap.map(b => ({benchmark: b, query_pct: left[b], history_pct: right[b]}))};
  }

  function similar(data, options = {}) {
    const {query = '', files = [], perf_delta = null, top = 8, include_mixed = false, clean_only = false} = options;
    const paths = sorted(new Set(files.map(normalizePath)));
    const vector = perf_delta ? performanceInput(data, perf_delta) : null;
    if (!query && !paths.length && !vector) throw new Error('请输入关键词、源码路径或性能指纹');
    const index = data.retrieval;
    const terms = new Set(tokens(query)), expanded = {}, modules = new Set();
    for (const [module, text] of index.concepts) {
      const words = new Set(text.split(' '));
      if (intersect(terms, words).length || [...words].some(w => /[\u4e00-\u9fff]/.test(w) && query.includes(w))) {
        for (const w of words) if (!terms.has(w)) expanded[w] = .12;
        modules.add(module);
      }
    }
    for (const text of ['pfq queue 队列', 'prefetch prefetcher pf 预取', 'depth capacity size num entry 深度 容量']) {
      const words = new Set(text.split(' '));
      if (intersect(terms, words).length) for (const w of words) if (!terms.has(w)) expanded[w] = Math.max(expanded[w] || 0, .65);
    }
    for (const w of terms) expanded[w] = 1;
    const idf = w => index.idf[w] ?? index.default_idf;
    const pidf = p => index.file_idf[p] ?? index.default_idf;
    const scored = [];
    for (const feature of data.features) {
      if (feature.granularity === 'revert_or_infra') continue;
      const docs = index.documents[feature.feature_id];
      const document = {...docs.document}, title = {...docs.title}, description = {...docs.description};
      for (const w of terms) if (/[\u4e00-\u9fff]/.test(w)) {
        title[w] = feature.title.split(w).length - 1;
        description[w] = feature.description.split(w).length - 1;
        document[w] = title[w] + description[w];
      }
      const reasons = {}, scores = [];
      if (query) {
        const hits = Object.keys(expanded).filter(w => w in document).sort();
        const direct = sorted(intersect(terms, new Set(Object.keys(document))));
        const titleScore = sum(hits.map(w => expanded[w] * idf(w) * Math.min(title[w] || 0, 2) * 3));
        const textScore = sum(hits.map(w => expanded[w] * idf(w) * (.2 * Math.min(document[w] || 0, 3) + .3 * Math.min(description[w] || 0, 2))));
        const coverage = [...terms].filter(w => w in title).length;
        scores.push((titleScore + textScore + 4 * coverage ** 2 / Math.max(1, terms.size)) / 20);
        Object.assign(reasons, {words: direct, expanded_words: hits.filter(w => !terms.has(w)), subsystems: sorted(intersect(modules, new Set(feature.subsystems)))});
      }
      if (paths.length) {
        const exact = paths.filter(p => feature.paths.includes(p)), directories = [], ancestors = [];
        let score = sum(exact.map(p => pidf(p) ** 2));
        for (const path of paths) {
          if (exact.includes(path)) continue;
          const par = parent(path), nearby = feature.paths.filter(p => parent(p) === par);
          if (nearby.length) { directories.push(...nearby.slice(0, 3)); score += .15 * pidf(path); }
          else if (par.split('/').length > 3) {
            const matches = feature.paths.filter(p => p.startsWith(parent(par) + '/'));
            if (matches.length) { ancestors.push(...matches.slice(0, 3)); score += .03 * pidf(path); }
          }
        }
        score /= 1 + .08 * Math.max(0, feature.paths.length - exact.length);
        const effect = Math.abs(primary(feature)?.delta_spec06_pct || 0);
        score *= 1 + Math.min(effect, 2);
        Object.assign(reasons, {exact_files: exact, same_directory_files: sorted(new Set(directories)), ancestor_directory_files: sorted(new Set(ancestors)),
          file_idf: Object.fromEntries(exact.map(p => [p, Number(pidf(p).toFixed(3))])), measured_effect_priority_pct: effect});
        scores.push(score);
      }
      if (vector) {
        const comparisons = feature.results.filter(r => include_mixed || CLEAN.includes(r.granularity)).map(r => [r, cosine(vector, r.benchmark_deltas, index.performance_weights)]).filter(([, match]) => match);
        if (!comparisons.length) continue;
        const [r, match] = comparisons.find(([r]) => ['kmhv3', 'DefaultConfig'].includes(r.config)) || comparisons[0];
        reasons.performance = {...match, config: r.config, transition_id: r.transition_id};
        scores.push(Math.max(0, match.cosine) * 3);
      }
      if (!scores.length || scores.some(v => v <= 0)) continue;
      const factor = {clean_single: 1, clean_small: .8, mixed_interval: .12}[feature.granularity];
      scored.push({...feature, score: Number((sum(scores) * factor).toFixed(6)), match_reasons: reasons, supplemental: !CLEAN.includes(feature.granularity)});
    }
    const order = (a, b) => b.score - a.score || (a.feature_id < b.feature_id ? -1 : a.feature_id > b.feature_id ? 1 : 0);
    const clean = scored.filter(v => CLEAN.includes(v.granularity)).sort(order);
    const mixed = scored.filter(v => v.granularity === 'mixed_interval').sort(order);
    let selected = include_mixed ? scored.sort(order).slice(0, top) : clean.slice(0, top);
    const supplement = !include_mixed && !clean_only ? mixed.slice(0, Math.max(0, top - selected.length)) : [];
    selected = selected.concat(supplement);
    return {features: selected, clean_matches: clean.length, supplemented: supplement.length, performance_vector: vector, performance_weights: vector ? index.performance_weights : {}};
  }

  let data, state, byId, lastFocus;
  const $ = selector => document.querySelector(selector);
  const put = (id, html) => { $(id).innerHTML = html; };
  const selectedResult = feature => state.config ? feature.results.find(r => r.config === state.config) || null : primary(feature);

  function filteredFeatures({ignoreScope = false} = {}) {
    return data.features.filter(v => {
      const r = selectedResult(v), delta = r?.delta_spec06_pct;
      if (!ignoreScope && state.scope === 'clean' && !CLEAN.includes(v.granularity)) return false;
      if (state.platform && v.platform !== state.platform) return false;
      if (state.config && !r) return false;
      if (state.module && !v.subsystems.includes(state.module)) return false;
      if (state.direction === 'positive' && !(delta > 0)) return false;
      if (state.direction === 'negative' && !(delta < 0)) return false;
      if (state.direction === 'significant' && !(delta != null && Math.abs(delta) >= .3)) return false;
      if (state.evidence === 'full' && !(r && !r.subset_only && r.delta_spec06_pct != null && Object.keys(r.benchmark_deltas).length === 29 && r.comparability_status !== 'dataset_change')) return false;
      if (state.evidence === 'subset' && !r?.subset_only) return false;
      return true;
    });
  }

  function tag(text, style = '') { return `<span class="tag ${style}">${escape(text)}</span>`; }
  function granularityLabel(v, row) {
    if (v.source === 'experiment' && (row || primary(v))?.scope_kind === 'measured_profile') return '配置实验';
    return data.granularity_labels[(row || v).granularity];
  }
  function tags(v, r = selectedResult(v)) {
    return `<div class="tags">${tag(v.platform, 'platform')}${tag(granularityLabel(v), CLEAN.includes(v.granularity) ? 'clean' : '')}${v.subsystems.map(s => tag(data.modules[s])).join('')}${r ? tag(r.config) + tag(r.subset_only ? '子集证据' : r.delta_spec06_pct == null ? '未测全量指标' : (r.scope_kind === 'measured_profile' ? '完整 0.3cov' : '全量 SPEC'), r.subset_only ? 'subset' : '') : tag('未关联实测')}</div>`;
  }
  const featureButton = (v, label) => `<button class="link-btn" data-feature="${v.feature_id}">${escape(label || `${v.platform} ${v.description_zh}`)}</button>`;
  const prLabel = v => v.pr_numbers.length ? v.pr_numbers.map(n => '#' + n).join(' / ') : (v.target_commit || '本地补丁').slice(0, 9);
  const featureTip = (v, r = selectedResult(v)) => {
    const vector = r?.benchmark_deltas || {}, names = Object.keys(vector);
    const top = [...names].sort((a, b) => vector[b] - vector[a]);
    return `${v.date} · ${v.platform} ${prLabel(v)}\n${v.description_zh}\n${v.title}\n${v.subsystems.map(s => data.modules[s]).join(' / ')}\n${r?.config || '未测'} · SPEC06 ${pct(r?.delta_spec06_pct)} / INT ${pct(r?.delta_specint_pct)} / FP ${pct(r?.delta_specfp_pct)}\n${r ? (data.status_labels[r.comparability_status] || r.comparability_status) : ''}\nTop 提升：${top.filter(b => vector[b] > 0).slice(0, 3).map(b => `${b} ${pct(vector[b])}`).join('、') || '无'}\nTop 退化：${top.reverse().filter(b => vector[b] < 0).slice(0, 3).map(b => `${b} ${pct(vector[b])}`).join('、') || '无'}`;
  };
  const pointAttrs = (v, r) => `data-feature="${v.feature_id}" data-tip="${escape(featureTip(v, r))}" tabindex="0" role="button" aria-label="${escape(v.description_zh)}"`;
  const empty = text => `<div class="empty">${escape(text || '当前口径下没有可展示的实测证据')}</div>`;
  const svg = (body, width = 1000, height = 330, label = '') => `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${width} ${height}" role="img" aria-label="${escape(label)}">${body}</svg>`;

  function yAxis(min, max, {left = 68, right = 970, top = 30, bottom = 260, unit = '%'} = {}) {
    if (max === min) max = min + 1;
    const y = value => bottom - (value - min) / (max - min) * (bottom - top);
    let html = '';
    for (let i = 0; i <= 4; i++) {
      const v = min + (max - min) * i / 4, py = y(v);
      html += `<path class="grid" d="M${left} ${py}H${right}"/><text x="${left - 8}" y="${py + 4}" text-anchor="end">${number(v, 1)}${unit}</text>`;
    }
    if (min <= 0 && max >= 0) html += `<path class="zero" d="M${left} ${y(0)}H${right}"/><text x="${right}" y="${y(0) - 6}" text-anchor="end">0 基准</text>`;
    return {y, html};
  }

  function renderOverview(features) {
    const measured = features.filter(v => selectedResult(v)?.delta_spec06_pct != null);
    const ordered = [...measured].sort((a, b) => selectedResult(b).delta_spec06_pct - selectedResult(a).delta_spec06_pct);
    const positives = measured.filter(v => selectedResult(v).delta_spec06_pct > 0).length;
    const negatives = measured.filter(v => selectedResult(v).delta_spec06_pct < 0).length;
    const best = ordered.find(v => selectedResult(v).delta_spec06_pct > 0), worst = [...ordered].reverse().find(v => selectedResult(v).delta_spec06_pct < 0);
    const dates = features.map(v => v.date).filter(Boolean).sort();
    const kpi = (label, value, note, style = '') => `<div class="kpi"><div class="kpi-label">${label}</div><div class="kpi-value ${style}">${value}</div><div class="kpi-note" title="${escape(note)}">${escape(note)}</div></div>`;
    put('#kpis', [kpi('当前命中 Feature', features.length, `总收录 ${data.counts.features} / 干净 ${data.counts.clean}`),
      kpi('筛选时间跨度', dates.length ? `${dates[0]}<br>— ${dates.at(-1)}` : '无记录', '按提交日期', 'compact'),
      kpi('正向 / 负向占比', `<span class="good">${measured.length ? number(positives / measured.length * 100, 1) : '—'}%</span> / <span class="bad">${measured.length ? number(negatives / measured.length * 100, 1) : '—'}%</span>`, `分母 ${measured.length} 条已测；持平 ${measured.length - positives - negatives} 条`, 'compact'),
      kpi('最大单次收益', best ? featureButton(best, pct(selectedResult(best).delta_spec06_pct)) : '无正向', best ? `${best.platform} ${prLabel(best)}` : '当前口径', 'good'),
      kpi('最大单次退化', worst ? featureButton(worst, pct(selectedResult(worst).delta_spec06_pct)) : '无负向', worst ? `${worst.platform} ${prLabel(worst)}` : '当前口径', 'bad'),
      kpi('覆盖历史运行点', number(data.counts.runs, 0), '完整快照覆盖'), kpi('覆盖程序轨迹点', number(data.counts.points, 0), '含程序、子程序与套件轨迹')].join(''));
    put('#filter-status', `命中 ${features.length} 条 · 已测 ${measured.length} 条 · ${state.scope === 'clean' ? '干净单/小提交' : '全部档案'}`);
    if (measured.length) {
      const times = measured.map(v => Date.parse(v.date)), tmin = Math.min(...times), tmax = Math.max(...times);
      const x = t => 72 + (t - tmin) / Math.max(86400000, tmax - tmin) * 878;
      const deltas = measured.map(v => selectedResult(v).delta_spec06_pct);
      const lo = Math.min(0, ...deltas), hi = Math.max(0, ...deltas), pad = Math.max(.15, (hi - lo) * .12);
      const {y, html} = yAxis(lo - pad, hi + pad);
      let body = html;
      for (let i = 0; i < 6; i++) {
        const t = tmin + (tmax - tmin) * i / 5;
        body += `<text x="${x(t)}" y="287" text-anchor="middle">${new Date(t).toISOString().slice(0, 10)}</text>`;
      }
      for (const v of measured) {
        const r = selectedResult(v), delta = r.delta_spec06_pct, px = x(Date.parse(v.date)), py = y(delta), color = deltaColor(delta);
        body += `<path d="M${px} ${y(0)}V${py}" stroke="${color}" opacity=".35"/>`;
        body += v.platform === 'GEM5' ? `<circle cx="${px}" cy="${py}" r="4.5" fill="${color}" ${pointAttrs(v, r)}/>` : `<path d="M${px} ${py - 6}l6 6-6 6-6-6Z" fill="${color}" ${pointAttrs(v, r)}/>`;
      }
      body += '<text x="72" y="18" class="axis-label">ΔSPEC06（%）</text><text x="950" y="312" text-anchor="end">提交日期</text>';
      put('#timeline', svg(body, 1000, 330, 'Feature 日期与 SPEC06 收益'));
    } else put('#timeline', empty());
    const moduleRows = Object.keys(data.modules).map(s => {
      const members = features.filter(v => v.subsystems.includes(s));
      return {s, n: members.length, pos: members.filter(v => selectedResult(v)?.delta_spec06_pct > 0).length, neg: members.filter(v => selectedResult(v)?.delta_spec06_pct < 0).length};
    }).filter(r => r.n).sort((a, b) => b.n - a.n);
    const max = Math.max(1, ...moduleRows.map(r => r.n));
    put('#module-bars', moduleRows.map(r => `<button class="bar-row" data-module="${r.s}" data-tip="${escape(`${data.modules[r.s]}：${r.n} 条；正向 ${r.pos} / 负向 ${r.neg} / 持平或未知 ${r.n - r.pos - r.neg}`)}"><span>${escape(data.modules[r.s])}</span><span class="bar-track"><i class="bar-positive" style="width:${r.pos / max * 100}%"></i><i class="bar-negative" style="width:${r.neg / max * 100}%"></i><i class="bar-other" style="width:${(r.n - r.pos - r.neg) / max * 100}%"></i></span><strong>${r.n}</strong></button>`).join('') || empty());
    const wins = ordered.filter(v => selectedResult(v).delta_spec06_pct > 0).slice(0, 5), losses = [...ordered].reverse().filter(v => selectedResult(v).delta_spec06_pct < 0).slice(0, 5);
    const extreme = Math.max(.1, ...[...wins, ...losses].map(v => Math.abs(selectedResult(v).delta_spec06_pct)));
    const rank = v => {
      const d = selectedResult(v).delta_spec06_pct, width = Math.abs(d) / extreme * 49;
      return `<button class="bar-row" ${pointAttrs(v, selectedResult(v))}><span class="bar-label">${escape(v.description_zh)}</span><span class="bar-track zero-track"><i style="left:${d >= 0 ? 50 : 50 - width}%;width:${width}%;background:${d >= 0 ? COLORS.green : COLORS.red}"></i></span><strong class="${tone(d)}">${pct(d)}</strong></button>`;
    };
    put('#leaderboard', '<h3 class="good">正向提升</h3>' + (wins.map(rank).join('') || empty('无正向记录')) + '<h3 class="bad" style="margin-top:14px">负向退化</h3>' + (losses.map(rank).join('') || empty('无负向记录')));
  }

  function highlight(text, terms = []) {
    if (!terms.length) return escape(text);
    const pattern = terms.filter(Boolean).map(w => w.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).sort((a, b) => b.length - a.length).join('|');
    if (!pattern) return escape(text);
    return text.split(new RegExp(`(${pattern})`, 'gi')).map((part, i) => i % 2 ? `<mark>${escape(part)}</mark>` : escape(part)).join('');
  }

  function fingerprintChart(match) {
    const rows = match.program_deltas, max = Math.max(1, ...rows.flatMap(r => [Math.abs(r.query_pct), Math.abs(r.history_pct)]));
    const width = Math.max(460, rows.length * 60 + 90), left = 55, right = width - 15, bottom = 155;
    const {y, html} = yAxis(-max * 1.15, max * 1.15, {left, right, top: 35, bottom});
    let body = html + '<text x="55" y="16">实色：查询 / 浅色：历史 PR</text>';
    rows.forEach((r, i) => {
      const x = left + (i + .5) * (right - left) / rows.length;
      [[r.query_pct, -12, 1], [r.history_pct, 2, .45]].forEach(([d, offset, opacity]) => {
        body += `<rect x="${x + offset}" y="${Math.min(y(d), y(0))}" width="10" height="${Math.abs(y(d) - y(0))}" fill="${deltaColor(d)}" opacity="${opacity}" data-tip="${escape(`${r.benchmark}：查询 ${pct(r.query_pct)} / 历史 ${pct(r.history_pct)}`)}"/>`;
      });
      body += `<text x="${x}" y="178" text-anchor="middle">${escape(r.benchmark)}</text>`;
    });
    return svg(body, width, 195, '查询指纹与历史 PR 的涨跌对比');
  }

  function renderSearch() {
    const input = $('#search-input').value.trim();
    if (!input) { put('#search-results', empty('输入你的改动想法，或点击上方的一键示例')); return; }
    const start = performance.now();
    try {
      const options = {top: data.features.length, include_mixed: !$('#search-clean').checked, clean_only: $('#search-clean').checked};
      if (state.mode === 'query') options.query = input;
      if (state.mode === 'files') options.files = input.split(/[\n,]+/).map(p => p.trim()).filter(Boolean);
      if (state.mode === 'perf') options.perf_delta = input;
      const result = similar(data, options), allowed = new Set(filteredFeatures({ignoreScope: true}).map(v => v.feature_id));
      const matches = result.features.filter(v => allowed.has(v.feature_id));
      $('#search-note').textContent = `${matches.length} 条相关 Feature · ${number(performance.now() - start, 1)} 毫秒 · IDF / 粒度权重与命令行一致`;
      put('#search-results', matches.slice(0, 24).map((v, i) => {
        const r = selectedResult(v), reasons = v.match_reasons, match = reasons.performance;
        const words = reasons.words || [], paths = reasons.exact_files || [];
        const explanation = [words.length ? `命中词：${words.map(escape).join('、')}` : '',
          reasons.subsystems?.length ? `关联模块：${reasons.subsystems.map(s => `<mark>${escape(data.modules[s])}</mark>`).join('、')}` : '',
          paths.length ? `重合源码：${paths.map(p => `<mark>${escape(p)}</mark>（IDF ${number(reasons.file_idf[p])}）`).join('<br>')}` : '',
          reasons.same_directory_files?.length ? `同目录：${reasons.same_directory_files.map(escape).join('、')}` : '',
          reasons.ancestor_directory_files?.length ? `相邻目录：${reasons.ancestor_directory_files.map(escape).join('、')}` : '',
          match ? `余弦相似度 ${number(match.cosine * 100, 1)}% · ${match.overlap} 个共同程序 · ${escape(match.config)}<br>共同受益：${match.common_positive.map(escape).join('、') || '无'}<br>共同退化：${match.common_negative.map(escape).join('、') || '无'}` : ''].filter(Boolean).join('<br>');
        return `<article class="search-card"><div class="card-head"><span class="muted">${String(i + 1).padStart(2, '0')} / ${escape(v.date)}</span><span class="score">相关分 ${number(v.score, 3)}</span></div><h3>${highlight(v.description_zh, words)}</h3><p class="original-title">${highlight(v.title, words)}</p>${tags(v, r)}<div class="metric-line"><span class="${tone(r?.delta_spec06_pct)}">SPEC06 ${pct(r?.delta_spec06_pct)}</span><span>INT ${pct(r?.delta_specint_pct)}</span><span>FP ${pct(r?.delta_specfp_pct)}</span></div><div class="hit-reasons">${explanation}</div>${match ? `<div class="fingerprint">${fingerprintChart(match)}</div><p class="footnote">按共同程序比较形状；子集与全量的收益幅度须分别核对。</p>` : ''}<div class="card-footer">${featureButton(v, '查看完整 29-BM 下钻 →')}<span>${escape(prLabel(v))}</span></div></article>`;
      }).join('') || empty('没有匹配结果；可放宽模块或证据筛选'));
    } catch (error) {
      $('#search-note').textContent = error.message;
      put('#search-results', empty(error.message));
    }
  }

  function catalogFeatures(features) {
    const q = $('#catalog-query').value.toLowerCase().trim();
    return features.filter(v => !q || [v.title, v.description_zh, v.description, ...v.paths, ...v.subsystems.map(s => data.modules[s])].join(' ').toLowerCase().includes(q));
  }
  function renderCatalog(features) {
    const values = catalogFeatures(features);
    const value = v => state.sort === 'date' ? v.date : state.sort === 'files' ? v.paths.length : selectedResult(v)?.[state.sort];
    values.sort((a, b) => {
      const av = value(a), bv = value(b);
      if (av == null) return bv == null ? 0 : 1;
      if (bv == null) return -1;
      return (typeof av === 'string' ? av.localeCompare(bv) : av - bv) * state.sortDir;
    });
    $('#catalog-count').textContent = `${values.length} 条 Feature`;
    put('#catalog-rows', values.map(v => {
      const r = selectedResult(v);
      return `<tr data-feature="${v.feature_id}" tabindex="0" role="button" aria-label="${escape(v.description_zh)}"><td>${escape(v.date)}</td><td class="title-cell"><strong>${escape(v.description_zh)}</strong><p>${escape(v.title === v.description_zh ? v.description : v.title)}</p>${tags(v, r)}</td>${['delta_spec06_pct', 'delta_specint_pct', 'delta_specfp_pct'].map(k => `<td class="numeric ${tone(r?.[k])}">${pct(r?.[k])}</td>`).join('')}<td class="numeric">${v.paths.length}</td><td>${v.pr_links.map((url, i) => `<a href="${url}" target="_blank" rel="noopener noreferrer">#${v.pr_numbers[i]} ↗</a>`).join(' ') || '—'}</td></tr>`;
    }).join('') || '<tr><td colspan="7" class="empty">没有匹配档案</td></tr>');
  }

  function benchmarkChart(result, order) {
    const vector = result?.benchmark_deltas || {};
    const names = [...data.benchmarks].sort((a, b) => order === 'name' ? a.localeCompare(b) : Number(vector[a] == null) - Number(vector[b] == null) || Math.abs(vector[b] || 0) - Math.abs(vector[a] || 0));
    const max = Math.max(.1, ...Object.values(vector).map(Math.abs));
    const {y, html} = yAxis(-max * 1.12, max * 1.12, {left: 65, right: 1020, top: 32, bottom: 295});
    let body = html + '<text x="65" y="17" class="axis-label">程序分数变化（%） · 绿柱提升 / 红柱退化 / ○ 未测</text>';
    names.forEach((b, i) => {
      const x = 72 + i * 32.4, d = vector[b];
      const tip = `${b}：${pct(d)}\n${result?.config || '未测'} · ${result?.subset_only ? '共同实测子集' : '程序分数'}\n${result ? (data.status_labels[result.comparability_status] || result.comparability_status) : ''}`;
      if (d == null) body += `<circle cx="${x + 10}" cy="${y(0)}" r="3" fill="none" stroke="#aab6c8" data-tip="${escape(tip)}"/>`;
      else body += `<rect x="${x}" y="${Math.min(y(d), y(0))}" width="20" height="${Math.max(.5, Math.abs(y(d) - y(0)))}" fill="${deltaColor(d)}" data-tip="${escape(tip)}" tabindex="0"><title>${escape(tip)}</title></rect>`;
      body += `<text transform="translate(${x + 10},318) rotate(-48)" text-anchor="end">${escape(b)}</text>`;
    });
    return svg(body, 1050, 398, '29 程序正负收益，零线居中');
  }

  function relatedFeatures(feature) {
    const r = primary(feature), weights = data.retrieval.performance_weights;
    return data.features.filter(v => v.feature_id !== feature.feature_id && CLEAN.includes(v.granularity)).map(v => {
      const files = intersect(new Set(feature.core_paths), new Set(v.core_paths));
      const modules = feature.subsystems.filter(s => v.subsystems.includes(s));
      const match = r && primary(v) ? cosine(r.benchmark_deltas, primary(v).benchmark_deltas, weights) : null;
      return {v, files, modules, match, score: sum(files.map(p => data.retrieval.file_idf[p] || 1)) + modules.length * .3 + Math.max(0, match?.cosine || 0) * 2};
    }).filter(v => v.score > 0).sort((a, b) => b.score - a.score).slice(0, 5);
  }

  const roleNames = {historical_sensitive: '历史高敏', headroom_opportunity: '空间机会', regression_sentinel: '回归哨兵', exploration: '探索'};
  const dimensionNames = {benchmark_scores: '程序得分', ideal_headroom: '理想空间', module_churn: '相关模块变更', tea_bottleneck_breakdown: 'TEA 瓶颈分解', microarch_counters: '微架构计数器'};
  function contextBadges(a) {
    return `<div class="tags context-badges">${tag('机制状态 / ' + a.mechanism_status)}${tag('历史表现 / ' + a.performance_status)}${tag('当前可迁移性 / ' + a.transfer_status, a.transfer_status === 'FRESH' ? 'clean' : 'subset')}</div>`;
  }
  function experimentHtml(experiment) {
    return `<div class="retest-workloads">${experiment.workloads.map(w => `<span class="retest-item"><b>${escape(w.workload)}</b>${tag(roleNames[w.role])}<small>空间 ${pct(w.current_headroom_pct)} · 变化 ${pct(w.headroom_change_pct)}</small></span>`).join('')}</div><p class="footnote">${escape(experiment.zero_result_guard)}</p>${experiment.missing_roles.length ? `<p class="muted">证据不足的角色：${experiment.missing_roles.map(r => roleNames[r]).join('、')}</p>` : ''}`;
  }
  function revivalSelection() {
    return (data.context?.revival.candidates || []).filter(v =>
      (!$('#revival-module').value || v.feature_concept.subsystems.includes($('#revival-module').value)) &&
      (!$('#revival-tier').value || v.revival_tier === $('#revival-tier').value) &&
      ($('#revival-saturated').checked || v.revival_tier !== 'SATURATED_WARNING'));
  }
  function renderRevival() {
    const context = data.context?.revival;
    if (!context) { put('#revival-baseline', '当前快照无语境评估。'); return; }
    const target = context.current_context, rows = revivalSelection();
    const dimensions = [...new Set(rows.flatMap(r => r.available_dimensions))];
    const missing = ['tea_bottleneck_breakdown', 'microarch_counters'].filter(k => !dimensions.includes(k));
    put('#revival-baseline', `<h3>${escape(target.platform)} / ${escape(target.config)} · ${escape(target.date)}</h3><p class="muted">${escape(target.run_id)} · ${escape(target.dataset)}</p><p>覆盖维度：${dimensions.map(k => dimensionNames[k]).join('、') || '未知'} · 缺失：${missing.map(k => dimensionNames[k]).join('、') || '无'}</p><p>Headroom 覆盖 ${number(target.headroom_coverage * 100, 0)}% · 快照 ${escape(target.headroom_snapshot?.date || '未知')} · 相差 ${target.headroom_snapshot?.date_difference_days ?? '未知'} 天</p>`);
    $('#revival-count').textContent = `${rows.length} 个候选`;
    put('#revival-candidates', rows.map(v => `<article class="panel revival-card"><div class="panel-body"><div class="panel-head"><h3>${featureButton(byId[v.feature_id], v.feature_concept.display_name_zh)}</h3>${tag(v.revival_tier, v.revival_tier === 'HIGH' ? 'clean' : '')}</div>${contextBadges(v)}<p>语境偏移 <b>${number(v.context_drift == null ? null : v.context_drift * 100, 0)}%</b> · 证据覆盖率 <b>${number(v.context_coverage * 100, 0)}%</b> · 复活分 ${number(v.revival_score, 3)}</p><p>${v.trigger_reasons.map(escape).join('；')}</p><p class="muted">敏感程序空间变化：${Object.entries(v.headroom_changes).map(([b, d]) => `${escape(b)} ${pct(d)}`).join('、') || '无可比证据'}</p><p class="pruning-guard">${escape(v.pruning_guard_reason)}</p><h4>动态首轮复测组合</h4>${experimentHtml(v.recommended_experiment)}</div></article>`).join('') || empty());
  }
  function contextDetail(v) {
    const cid = v.context_assessment?.concept_id, detail = data.context?.assessments[cid];
    if (!detail) return '';
    const a = v.context_assessment;
    return `<article class="panel drawer-section baseline-evolution"><div class="panel-head"><h3>跨 Baseline 演进与迁移评估</h3></div><div class="panel-body"><h4>${escape(detail.feature_concept.display_name_zh)}</h4>${contextBadges(a)}<p>目标 ${escape(detail.current_context.date)} / ${escape(detail.current_context.config)} · 偏移 ${number(a.context_drift == null ? null : a.context_drift * 100, 0)}% · 覆盖 ${number(a.context_coverage * 100, 0)}%</p><p class="pruning-guard">allow_prune = ${a.allow_prune} · ${escape(a.pruning_guard_reason)}</p><h4>同概念实现（${detail.implementations.length}）</h4>${detail.implementations.map(i => `<p>${featureButton(byId[i.feature_id], `${i.platform} · ${i.title}`)}</p>`).join('')}<details><summary>全部历史观测与逐观测迁移评估（${detail.historical_observations.length}）</summary>${detail.historical_observations.map(o => { const assessment = detail.observation_assessments.find(row => row.transition_id === o.transition_id); return `<div class="observation-row"><p>${escape(o.baseline_context.date)} · ${escape(o.baseline_context.config)} · ${escape(o.transition_id)}</p>${contextBadges(assessment)}<p>激活 ${escape(o.activation_status)} / 局部 ${escape(o.local_effect_status)} · 证据质量 ${number(o.evidence_quality * 100, 0)}%</p></div>`; }).join('')}</details><h4>动态首轮复测组合</h4>${experimentHtml(v.recommended_experiment)}<details><summary>结构化计数器模板与晋级条件</summary><pre>${escape(JSON.stringify({expected_counter_checks: detail.recommended_experiment.expected_counter_checks, promotion_criteria: detail.recommended_experiment.promotion_criteria}, null, 2))}</pre></details></div></article>`;
  }

  function openFeature(id) {
    const v = byId[id];
    if (!v) return;
    if ($('#detail-drawer').hidden) lastFocus = document.activeElement;
    state.detail = id;
    state.detailResult = (state.config ? v.results.find(r => r.config === state.config) : null)?.transition_id || v.primary_id || v.results[0]?.transition_id;
    const r = v.results.find(r => r.transition_id === state.detailResult);
    const configs = v.results.map(row => `<tr><td>${escape(row.config + (row.variant ? ` / ${row.variant}` : ''))}</td>${['delta_spec06_pct', 'delta_specint_pct', 'delta_specfp_pct'].map(k => `<td class="numeric ${tone(row[k])}">${pct(row[k])}</td>`).join('')}<td>${escape(granularityLabel(v, row))}<br>${row.subset_only ? '共同实测子集' : '全量口径'} · ${escape(data.status_labels[row.comparability_status] || row.comparability_status)}<br><small>${escape(row.dataset || '')} · 基线 ${escape((row.base_commit || '').slice(0, 9))}</small></td></tr>`).join('');
    const core = v.core_paths, others = v.paths.filter(p => !core.includes(p));
    const fileList = files => files.map(p => `<button data-file="${escape(p)}" title="按此文件反查历史 Feature">${escape(p)} ↗</button>`).join('') || '<p class="muted">无此类文件</p>';
    const neighbors = relatedFeatures(v);
    put('#drawer-content', `<div class="drawer-heading"><h2 id="drawer-title">${escape(v.description_zh)}</h2>${v.title === v.description_zh ? '' : `<p class="original-title">${escape(v.title)}</p>`}${tags(v, r)}<p class="muted">${escape(v.date)} · 提交数 ${r?.commit_count ?? '未知'} · ${escape(granularityLabel(v))}</p><div class="links">${v.pr_links.map((url, i) => `<a href="${url}" target="_blank" rel="noopener noreferrer">GitHub PR #${v.pr_numbers[i]} ↗</a>`).join('')}${v.commit_link ? `<a href="${v.commit_link}" target="_blank" rel="noopener noreferrer">Commit ${escape(v.target_commit.slice(0, 12))} ↗</a>` : ''}</div><p class="description">${escape(v.description || '档案未附额外改动说明；请结合标题、源码文件与各配置证据核查机制。')}</p></div>${contextDetail(v)}<article class="panel drawer-section"><div class="panel-head"><h3>跨配置实测对比</h3><small>各配置独立基线；不做跨配置平均</small></div><div class="table-scroll"><table class="result-table"><thead><tr><th>配置</th><th>ΔSPEC06</th><th>ΔINT</th><th>ΔFP</th><th>证据口径 / 基线</th></tr></thead><tbody>${configs || '<tr><td colspan="5">未关联实测结果</td></tr>'}</tbody></table></div></article><article class="panel drawer-section"><div class="panel-head"><h3>完整 29 程序收益下钻</h3><label>配置<select id="detail-config">${v.results.map(row => `<option value="${row.transition_id}" ${row.transition_id === state.detailResult ? 'selected' : ''}>${escape(row.config + (row.variant ? ` / ${row.variant}` : ''))}</option>`).join('')}</select></label><label>排序<select id="detail-order"><option value="delta">按涨跌幅度</option><option value="name">按程序名</option></select></label></div><div id="detail-benchmarks" class="chart">${benchmarkChart(r, 'delta')}</div><p class="footnote">未测项用空心圆保留位置。子集向量仅表示共同实测点；不能按全量 SPEC 签收。</p></article><article class="panel drawer-section"><div class="panel-head"><h3>修改源码文件 · 点击反查历史同类改动</h3><small>${v.paths.length} 个文件</small></div><div class="panel-body"><h3>核心微架构文件（${core.length}）</h3><div class="file-list">${fileList(core)}</div><h3 style="margin-top:15px">配置、测试与其他文件（${others.length}）</h3><div class="file-list">${fileList(others)}</div></div></article><article class="panel drawer-section"><div class="panel-head"><h3>历史相似 Feature · Top 5</h3></div><div class="panel-body">${neighbors.map(n => `<div class="similar-item">${featureButton(n.v)}<p>${n.files.length ? `同文件 ${n.files.length} 个（${escape(n.files.slice(0, 2).join('、'))}）；` : ''}${n.modules.length ? `同模块：${n.modules.map(s => escape(data.modules[s])).join('、')}；` : ''}${n.match ? `涨跌指纹余弦 ${number(n.match.cosine * 100, 1)}%（${n.match.overlap} 程序）` : '无足够指纹重叠'}</p></div>`).join('') || empty()}</div></article>`);
    $('#detail-drawer').hidden = false;
    $('#drawer-backdrop').hidden = false;
    document.body.classList.add('drawer-open');
    $('#detail-drawer').scrollTop = 0;
    $('#close-drawer').focus({preventScroll: true});
  }

  function closeFeature() {
    $('#detail-drawer').hidden = true;
    $('#drawer-backdrop').hidden = true;
    $('#tooltip').hidden = true;
    document.body.classList.remove('drawer-open');
    state.detail = null;
    lastFocus?.focus({preventScroll: true});
  }

  function matrixStats(features, module, benchmark) {
    const observations = features.filter(v => v.subsystems.includes(module)).map(v => selectedResult(v)?.benchmark_deltas[benchmark]).filter(v => v != null);
    const threshold = Number(data.meta.threshold_pct);
    if (!observations.length) return null;
    return {n: observations.length, significant: observations.filter(v => Math.abs(v) > threshold).length,
      positive: observations.filter(v => v > 0).length, negative: observations.filter(v => v < 0).length,
      mean_abs: sum(observations.map(Math.abs)) / observations.length, mean: sum(observations) / observations.length,
      worst: Math.min(...observations), best: Math.max(...observations)};
  }

  function renderMatrix(features) {
    const metric = $('#heat-metric').value;
    const cells = data.benchmarks.map(b => data.micro_modules.map(s => matrixStats(features, s, b)));
    const value = cell => metric === 'count' ? cell.significant : metric === 'worst' ? cell.worst : cell.mean_abs;
    const max = Math.max(1, ...cells.flat().filter(Boolean).map(c => Math.abs(value(c))));
    const rows = data.benchmarks.map((b, i) => `<tr><th><button data-workload="${b}">${b}</button></th>${data.micro_modules.map((s, j) => {
      const c = cells[i][j];
      const tip = c ? `${b} × ${data.modules[s]}\n样本 ${c.n} / 显著 ${c.significant} / 正 ${c.positive} / 负 ${c.negative}\n均值 ${pct(c.mean)} / 平均绝对波动 ${pct(c.mean_abs)}\n最差 ${pct(c.worst)} / 最好 ${pct(c.best)}` : '无实测证据';
      const v = c ? value(c) : null;
      const background = v == null ? '#f1f3f7' : `rgba(${v < 0 ? '198,79,70' : metric === 'worst' ? '8,124,109' : '58,127,246'},${.06 + Math.abs(v) / max * .52})`;
      return `<td><button class="heat-cell ${state.targetModule === s ? 'selected' : ''}" style="background:${background}" data-target-module="${s}" data-tip="${escape(tip)}">${v == null ? '—' : metric === 'count' ? v : pct(v, 1)}</button></td>`;
    }).join('')}</tr>`);
    put('#heat-map', `<table class="heat-table"><thead><tr><th>SPEC2006</th>${data.micro_modules.map(s => `<th><button data-target-module="${s}">${escape(data.modules[s])}</button></th>`).join('')}</tr></thead><tbody>${rows.join('')}</tbody></table>`);
  }

  function moduleCases() {
    const cases = data.features.filter(v => CLEAN.includes(v.granularity) && v.subsystems.includes(state.targetModule) && primary(v)?.delta_spec06_pct != null).sort((a, b) => primary(b).delta_spec06_pct - primary(a).delta_spec06_pct);
    return [...cases.filter(v => primary(v).delta_spec06_pct > 0).slice(0, 2), ...[...cases].reverse().filter(v => primary(v).delta_spec06_pct < 0).slice(0, 2)];
  }

  function renderTargets() {
    const target = data.targets[state.targetModule], layers = target.layers;
    const card = (title, note, html) => `<article class="target-card"><h3>${title}</h3><p>${note}</p>${html || '<p>暂无足够实测证据</p>'}</article>`;
    const rows = (items, role) => items.map(t => {
      const e = role === 'guard' ? t.guardrail_evidence : t.sensitivity_evidence;
      const value = role === 'ideal' ? t.ideal_headroom.gap_pct : role === 'guard' ? e.worst_pct : e.mean_abs_pct;
      const note = role === 'ideal' ? `${t.ideal_headroom.date} · ${data.status_labels[t.ideal_headroom.comparability_status] || t.ideal_headroom.comparability_status}` : `${e.platform} ${e.config} · ${e.transitions} 条${e.reliability === 'low_sample' ? ' · 低样本' : ''} · ${e.subset_observations} 条子集`;
      return `<div class="target-row"><button data-workload="${t.benchmark}">${t.benchmark}</button><strong class="${role === 'guard' ? 'bad' : 'good'}">${pct(value)}</strong><small>${escape(note)}</small></div>`;
    }).join('');
    const classic = moduleCases().map(v => `<div class="target-row">${featureButton(v, `${v.platform} ${prLabel(v)}`)}<strong class="${tone(primary(v).delta_spec06_pct)}">${pct(primary(v).delta_spec06_pct)}</strong><small>${escape(v.description_zh)}</small></div>`).join('');
    put('#target-layers', card('① 核心高敏 Top 6', `${data.modules[state.targetModule]} · 平均绝对波动 × 高敏率`, rows(layers.core_sensitive, 'core')) + card('② 高危回归哨兵 Top 6', '按回归率与最差跌幅排序', rows(layers.regression_sentinels, 'guard')) + card('③ 理想空间 Top 6', '最新匹配点集下的理想空间', rows(layers.ideal_opportunities, 'ideal')) + card('④ 历史正负经典案例', `剩余保底覆盖 ${layers.remaining_coverage.length} 个程序`, classic));
  }

  function renderHeadroom() {
    const family = $('#gap-family').value;
    const gaps = data.gaps.filter(g => !family || (family === 'int') === data.specint.includes(g.benchmark));
    const max = Math.max(1, ...gaps.map(g => g.gap_pct));
    put('#headroom', gaps.map(g => `<button class="gap-row" data-workload="${g.benchmark}" data-tip="${escape(`${g.benchmark}\nkmhv3 ${number(g.base_score, 3)} / idealkmhv3 ${number(g.ideal_score, 3)}\n剩余空间 ${pct(g.gap_pct)}\n${g.date} · ${g.dataset} · ${data.status_labels[g.comparability_status] || g.comparability_status}`)}"><span>${g.benchmark}</span><span class="bar-track"><i style="width:${Math.max(0, g.gap_pct) / max * 100}%;background:${g.gap_pct > 10 ? COLORS.blue : g.gap_pct >= 3 ? COLORS.green : COLORS.muted}"></i></span><strong>${pct(g.gap_pct)}</strong></button>`).join('') || empty());
  }

  function renderTrend() {
    const benchmark = $('#workload-select').value, gap = data.gaps.find(g => g.benchmark === benchmark);
    const records = data.curves[benchmark] || [];
    const modules = data.micro_modules.map(s => ({s, stat: matrixStats(data.features.filter(v => CLEAN.includes(v.granularity)), s, benchmark)})).filter(r => r.stat).sort((a, b) => b.stat.mean_abs - a.stat.mean_abs);
    const mini = (name, value, note = '') => `<div class="mini-kpi">${name}<strong>${value}</strong><small>${escape(note)}</small></div>`;
    put('#workload-card', mini('当前 kmhv3 分数', number(gap?.base_score, 3), gap?.date || '') + mini('当前理想模型分数', number(gap?.ideal_score, 3), '最新同提交/点集配对') + mini('剩余理想空间', pct(gap?.gap_pct)) + mini('历史分数记录数', records.length) + mini('最敏感模块', modules[0] ? escape(data.modules[modules[0].s]) : '无证据', '按历史平均绝对波动'));
    const enabled = new Set([...document.querySelectorAll('#trend-series input:checked')].map(el => el.value));
    const points = records.map(([rid, value, formula, coverage]) => ({rid, value, formula, coverage, ...data.runs[rid]})).filter(p => enabled.has(`${p.platform}|${p.config}`));
    if (!points.length) { put('#trend', empty('所选系列没有程序分数记录')); put('#turning-points', ''); return; }
    const groups = new Map();
    for (const p of points) {
      const key = `${p.group_key}|${p.formula}|${p.coverage}`;
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key).push(p);
    }
    const times = points.map(p => Date.parse(p.date)), tmin = Math.min(...times), tmax = Math.max(...times);
    const x = t => 68 + (t - tmin) / Math.max(86400000, tmax - tmin) * 895;
    const max = Math.max(...points.map(p => p.value)), min = Math.min(...points.map(p => p.value)), pad = Math.max(1, (max - min) * .15);
    const {y, html} = yAxis(Math.max(0, min - pad), max + pad, {unit: '', bottom: 275});
    let body = html + '<text x="68" y="17" class="axis-label">程序分数（越高越好）</text>';
    for (let i = 0; i < 6; i++) {
      const time = tmin + (tmax - tmin) * i / 5;
      body += `<text x="${x(time)}" y="300" text-anchor="middle">${new Date(time).toISOString().slice(0, 10)}</text>`;
    }
    const colors = {'GEM5|kmhv3': COLORS.blue, 'GEM5|idealkmhv3': COLORS.green, 'RTL|DefaultConfig': '#a576c7'};
    const turns = new Map();
    for (const group of groups.values()) {
      group.sort((a, b) => a.date.localeCompare(b.date) || a.rid.localeCompare(b.rid));
      const color = colors[`${group[0].platform}|${group[0].config}`];
      let segments = [];
      const flush = () => { if (segments.length > 1) body += `<path d="${segments.join(' ')}" fill="none" stroke="${color}" stroke-width="1.5" opacity=".6" pointer-events="none"/>`; segments = []; };
      for (const p of group) {
        const px = x(Date.parse(p.date)), py = y(p.value);
        const candidates = p.changes.filter(c => c.status === 'dataset_change' || Math.abs(c.benchmark_deltas[benchmark] || 0) >= .3);
        candidates.sort((a, b) => Number(!CLEAN.includes(a.granularity)) - Number(!CLEAN.includes(b.granularity)) || Math.abs(b.benchmark_deltas[benchmark] || 0) - Math.abs(a.benchmark_deltas[benchmark] || 0));
        const boundary = p.changes.find(c => c.status === 'dataset_change');
        const change = boundary || candidates[0];
        if (boundary) flush();
        segments.push(`${segments.length ? 'L' : 'M'}${px} ${py}`);
        const v = change ? byId[change.feature_id] : null;
        const tip = `${p.date} · ${p.platform} ${p.config}\n${benchmark} 分数 ${number(p.value, 4)}\n${p.title}\n${p.dataset}\n${change?.status === 'dataset_change' ? '换切片边界：不作 PR 收益归因' : change ? `关联 Feature ${prLabel(v)} · ${pct(change.benchmark_deltas[benchmark])}` : '历史观测点'}\n${change ? data.granularity_labels[change.granularity] : ''}`;
        const attrs = `data-tip="${escape(tip)}" ${v ? `data-feature="${v.feature_id}" tabindex="0" role="button"` : ''}`;
        if (change?.status === 'dataset_change') body += `<path d="M${px} ${py - 6}l6 6-6 6-6-6Z" fill="#fff" stroke="${COLORS.red}" stroke-width="2" ${attrs}/>`;
        else body += `<circle cx="${px}" cy="${py}" r="${change ? 4.8 : 2}" fill="${change ? ((change.benchmark_deltas[benchmark] || 0) >= 0 ? COLORS.green : COLORS.red) : color}" opacity="${change ? 1 : .65}" ${attrs}/>`;
        if (change) {
          const key = `${p.platform}|${v.target_commit || v.feature_id}`;
          const existing = turns.get(key);
          const item = {v, change, point: p};
          if (!existing || (change.status === 'dataset_change' && existing.change.status !== 'dataset_change') ||
            (existing.change.status !== 'dataset_change' && p.config === 'kmhv3' && existing.point.config !== 'kmhv3')) turns.set(key, item);
        }
      }
      flush();
    }
    body += '<text x="963" y="324" text-anchor="end">蓝：GEM5 kmhv3 · 绿：理想模型 · 紫：RTL</text>';
    put('#trend', svg(body, 1000, 345, `${benchmark} 历史分数趋势`));
    const turnList = [...turns.values()].sort((a, b) => Number(b.change.status === 'dataset_change') - Number(a.change.status === 'dataset_change') || Math.abs(b.change.benchmark_deltas[benchmark] || 0) - Math.abs(a.change.benchmark_deltas[benchmark] || 0)).slice(0, 18);
    put('#turning-points', `<h3>去重后的关键拐点（${turns.size} 项，展示变化最大与换切片边界）</h3><div class="turns">${turnList.map(({v, change, point}) => `<button class="turn-item" data-feature="${v.feature_id}"><span>${escape(point.date)} · ${escape(v.platform)} ${escape(prLabel(v))}<br>${escape(v.description_zh)}<br><small>${escape(point.config)} · ${escape(data.granularity_labels[change.granularity])}${change.status === 'dataset_change' ? ' · 换切片边界' : ''}</small></span><strong class="${tone(change.benchmark_deltas[benchmark])}">${change.status === 'dataset_change' ? '◇ 换切片' : pct(change.benchmark_deltas[benchmark])}</strong></button>`).join('') || empty('当前系列没有显著拐点')}</div>`);
  }

  function renderOpportunity() {
    const rows = data.insights.opportunity.filter(r => r.gap_pct != null);
    if (!rows.length) { put('#opportunity', empty()); return; }
    const xmax = Math.max(1, ...rows.map(r => r.activity)) * 1.15;
    const ymin = Math.min(0, ...rows.map(r => r.gap_pct)), ymax = Math.max(11, ...rows.map(r => r.gap_pct)) * 1.16;
    const x = v => 75 + v / xmax * 820, {y, html} = yAxis(ymin, ymax, {left: 75, right: 940, top: 48, bottom: 405});
    const mid = rows.map(r => r.activity).sort((a, b) => a - b)[Math.floor(rows.length / 2)];
    let body = `<rect x="75" y="48" width="${x(mid) - 75}" height="${Math.max(0, y(10) - 48)}" fill="#edf4ff"/>` + html;
    body += `<path d="M${x(mid)} 48V405 M75 ${y(10)}H940" stroke="#809bc4" stroke-dasharray="5 5"/><text x="85" y="39" class="axis-label">空间大、活跃度低：优先研究候选</text><text x="75" y="17">剩余理想空间（%）</text>`;
    for (let i = 0; i < 6; i++) body += `<text x="${x(xmax * i / 5)}" y="429" text-anchor="middle">${number(xmax * i / 5, 0)}</text>`;
    const placed = [];
    for (const row of [...rows].sort((a, b) => b.gap_pct - a.gap_pct)) {
      const px = x(row.activity), py = y(row.gap_pct);
      const width = row.benchmark.length * 6.5 + 4;
      let label;
      for (let radius = 0; radius <= 140 && !label; radius += 14) {
        const offsets = [[10, -8 - radius], [10, 14 + radius], [-width - 10, -8 - radius], [-width - 10, 14 + radius],
          [10 + radius, -8], [-width - 10 - radius, -8], [10 + radius, 14 + radius], [-width - 10 - radius, 14 + radius]];
        for (const [dx, dy] of offsets) {
          const box = {x: px + dx, y: py + dy, width};
          if (box.x < 77 || box.x + width > 1030 || box.y < 61 || box.y > 402) continue;
          if (placed.some(p => box.x < p.x + p.width + 5 && box.x + width + 5 > p.x && Math.abs(box.y - p.y) < 17)) continue;
          label = box; break;
        }
      }
      label ||= {x: px + 10, y: py - 8, width};
      placed.push(label);
      const lx = label.x, ly = label.y;
      const attrs = `data-workload="${row.benchmark}" data-tip="${escape(`${row.benchmark}\n剩余空间 ${pct(row.gap_pct)}\n近半年干净 Feature 显著正向次数 ${row.activity}`)}" tabindex="0" role="button"`;
      body += `<path d="M${px} ${py}L${Math.max(lx, Math.min(px, lx + width))} ${ly - 3}" stroke="#c4cfdf"/><circle cx="${px}" cy="${py}" r="5" fill="${row.activity <= mid && row.gap_pct > 10 ? COLORS.blue : COLORS.green}" ${attrs}/><text x="${lx}" y="${ly}" ${attrs}>${row.benchmark}</text>`;
    }
    body += `<text x="500" y="468" text-anchor="middle" class="axis-label">近半年显著正向次数（≥0.3%） · 活跃度分界 ${mid} 次</text>`;
    put('#opportunity', svg(body, 1080, 490, '理想空间与历史优化活跃度四象限'));
  }

  function renderInsights() {
    put('#insight-modules', `<table class="result-table"><thead><tr><th>模块</th><th>干净 / 已测</th><th>正向率</th><th>平均收益</th><th>最大单次收益 PR</th><th>最大踩坑 PR</th><th>易受牵连程序</th></tr></thead><tbody>${data.insights.modules.map(r => `<tr><td><button class="link-btn" data-module="${r.module}">${escape(data.modules[r.module])}</button></td><td>${r.count} / ${r.measured}</td><td>${r.measured ? number(r.positive / r.measured * 100, 1) + '%' : '未测'}</td><td class="${tone(r.mean_pct)}">${pct(r.mean_pct)}</td><td>${r.best ? featureButton(byId[r.best], `${byId[r.best].platform} ${prLabel(byId[r.best])} ${pct(primary(byId[r.best]).delta_spec06_pct)}`) : '—'}</td><td>${r.worst ? featureButton(byId[r.worst], `${byId[r.worst].platform} ${prLabel(byId[r.worst])} ${pct(primary(byId[r.worst]).delta_spec06_pct)}`) : '—'}</td><td>${r.vulnerable.map(([b, n]) => `${b} (${n})`).join('、') || '无记录'}</td></tr>`).join('')}</tbody></table>`);
    const maximum = Math.max(1, ...data.insights.modules.map(r => r.count));
    let profile = '<text x="210" y="20">干净 Feature 数 · 绿色正向 / 红色负向 / 灰色持平或未测</text>';
    for (const [i, row] of data.insights.modules.entries()) {
      const y = 45 + i * 27;
      profile += `<text x="25" y="${y + 8}" data-module="${row.module}">${escape(data.modules[row.module])}</text>`;
      let x = 210;
      for (const [n, color] of [[row.positive, COLORS.green], [row.negative, COLORS.red], [row.count - row.positive - row.negative, COLORS.muted]]) {
        const width = n / maximum * 690;
        profile += `<rect x="${x}" y="${y - 5}" width="${width}" height="16" fill="${color}" data-module="${row.module}" data-tip="${escape(`${data.modules[row.module]}：干净 ${row.count} / 已测 ${row.measured} / 正向 ${row.positive} / 负向 ${row.negative}`)}"/>`;
        x += width;
      }
      profile += `<text x="${x + 8}" y="${y + 8}">${row.count}</text>`;
    }
    $('#insight-modules').insertAdjacentHTML('afterbegin', `<div class="chart">${svg(profile, 1000, 380, '十二大模块干净 Feature 收益分布')}</div>`);
    renderOpportunity();
    put('#cross-platform', data.insights.cross_platform.slice(0, 6).map(pair => {
      const rtl = byId[pair.rtl], gem = byId[pair.gem5];
      const scope = v => { const r = primary(v); return `${v.platform} ${granularityLabel(v)} · ${r?.config || '未测'} · ${r?.subset_only ? '子集' : '全量口径'}`; };
      return `<div class="pair"><h3>${escape(pair.topics.join(' / '))}</h3><p>${featureButton(rtl)}<br>${featureButton(gem)}</p><p>共同主题：${escape(pair.shared_words.join('、'))} · 共同受益：${escape(pair.common_positive.join('、') || '无共同实测受益项')}</p><p>${escape(scope(rtl))}<br>${escape(scope(gem))}</p></div>`;
    }).join('') + '<p class="footnote">自动候选关联；不同基线、参数与点集不代表等价实现或收益复现。</p>');
    const rows = data.insights.fragile.slice(0, 10), max = Math.max(1, ...rows.map(r => r.count));
    put('#fragile', rows.map(r => `<div class="fragile-item"><button class="link-btn" data-workload="${r.benchmark}">${r.benchmark}</button><span class="bar-track" data-tip="${escape(`退化 >1%：${r.count}/${r.observations}\n主要模块：${r.modules.map(([s, n]) => `${data.modules[s]} ${n} 次`).join('、')}`)}"><i class="bar-negative" style="width:${r.count / max * 100}%"></i></span><strong>${r.count}</strong></div><p class="muted" style="font-size:10px">${r.cases.slice(0, 1).map(c => featureButton(byId[c.feature_id], `${byId[c.feature_id].platform} ${prLabel(byId[c.feature_id])} ${pct(c.delta_pct)}`)).join('')}</p>`).join('') + '<p class="footnote">严格退化超过 1%；一条干净 Feature 每程序只计一次。点击典型 PR 查看受益与回归耦合。</p>');
  }

  function download(name, content, type) {
    const blob = new Blob([content], {type}), url = URL.createObjectURL(blob), link = document.createElement('a');
    link.href = url; link.download = name; document.body.append(link); link.click(); link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
  const csv = rows => '\uFEFF' + rows.map(row => row.map(v => `"${String(v ?? '').replace(/"/g, '""')}"`).join(',')).join('\r\n');
  function exportCurrent(format) {
    const features = catalogFeatures(filteredFeatures());
    if (format === 'json') download('feature_selection.json', JSON.stringify({filters: {...state, detail: undefined}, features}, null, 2), 'application/json');
    else download('feature_selection.csv', csv([['日期', '平台', 'PR', '标题', '粒度', '模块', '配置', '证据范围', 'ΔSPEC06(%)', 'ΔINT(%)', 'ΔFP(%)', '文件数', 'GitHub PR'], ...features.map(v => {
      const r = selectedResult(v);
      return [v.date, v.platform, prLabel(v), v.title, granularityLabel(v), v.subsystems.map(s => data.modules[s]).join(' / '), r?.config, r?.subset_only ? '子集' : r ? '全量口径' : '未测', r?.delta_spec06_pct, r?.delta_specint_pct, r?.delta_specfp_pct, v.paths.length, v.pr_links.join(' ')];
    })]), 'text/csv;charset=utf-8');
  }
  function exportTargets(format) {
    const target = data.targets[state.targetModule];
    if (format === 'json') download('target_layers.json', JSON.stringify({module: state.targetModule, ...target, classic_features: moduleCases()}, null, 2), 'application/json');
    else {
      const rows = [['模块', '档位', '程序', '平台', '配置', '观察数', '平均绝对波动(%)', '最差变化(%)', '理想空间(%)', '子集数', '样本可靠性', '案例 PR', '案例 ΔSPEC06(%)']];
      for (const [layer, items] of Object.entries(target.layers)) for (const t of items) {
        const e = layer === 'regression_sentinels' ? t.guardrail_evidence : t.sensitivity_evidence;
        rows.push([data.modules[state.targetModule], {core_sensitive: '核心高敏', regression_sentinels: '回归哨兵', ideal_opportunities: '理想空间', remaining_coverage: '其余保底覆盖'}[layer], t.benchmark, e?.platform, e?.config, e?.transitions, e?.mean_abs_pct, e?.worst_pct, t.ideal_headroom?.gap_pct, e?.subset_observations, e?.reliability]);
      }
      for (const v of moduleCases()) rows.push([data.modules[state.targetModule], '历史正负经典案例', '', v.platform, primary(v).config, '', '', '', '', '', '', v.pr_links.join(' '), primary(v).delta_spec06_pct]);
      download('target_layers.csv', csv(rows), 'text/csv;charset=utf-8');
    }
  }

  function refresh() {
    const features = filteredFeatures();
    renderOverview(features); renderCatalog(features); renderMatrix(features); renderSearch();
  }
  function setSearchMode(mode) {
    state.mode = mode;
    document.querySelectorAll('[data-mode]').forEach(el => el.classList.toggle('selected', el.dataset.mode === mode));
    $('#search-input').placeholder = {query: '例如：MBTB victim cache，或输入中文微架构想法', files: '每行一个修改文件，如 src/cpu/o3/lsq.cc', perf: 'mcf:-13.9, milc:+23.2, gobmk:-9.2，或粘贴 JSON 对象'}[mode];
  }
  function setTarget(module) {
    state.targetModule = module; $('#target-module').value = module;
    renderMatrix(filteredFeatures()); renderTargets();
  }
  function selectWorkload(benchmark) {
    $('#workload-select').value = benchmark; renderTrend();
    $('#trend-panel').scrollIntoView({behavior: 'smooth', block: 'start'});
  }

  function bindEvents() {
    for (const key of ['platform', 'config', 'module', 'direction', 'evidence']) $('#' + key).addEventListener('change', event => { state[key] = event.target.value; refresh(); });
    $('#reset').addEventListener('click', () => {
      state.scope = 'clean';
      for (const key of ['platform', 'config', 'module', 'direction', 'evidence']) { state[key] = ''; $('#' + key).value = ''; }
      $('#catalog-query').value = ''; $('#search-clean').checked = true;
      document.querySelectorAll('[data-scope]').forEach(el => el.classList.toggle('selected', el.dataset.scope === 'clean'));
      refresh();
    });
    $('#catalog-query').addEventListener('input', () => renderCatalog(filteredFeatures()));
    $('#run-search').addEventListener('click', renderSearch);
    $('#search-input').addEventListener('keydown', e => { if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) renderSearch(); });
    $('#search-clean').addEventListener('change', renderSearch);
    $('#heat-metric').addEventListener('change', () => renderMatrix(filteredFeatures()));
    $('#target-module').addEventListener('change', event => setTarget(event.target.value));
    $('#gap-family').addEventListener('change', renderHeadroom);
    $('#workload-select').addEventListener('change', renderTrend);
    $('#trend-series').addEventListener('change', renderTrend);
    $('#export-json').addEventListener('click', () => exportCurrent('json'));
    $('#export-csv').addEventListener('click', () => exportCurrent('csv'));
    $('#targets-json').addEventListener('click', () => exportTargets('json'));
    $('#targets-csv').addEventListener('click', () => exportTargets('csv'));
    for (const id of ['revival-module', 'revival-tier', 'revival-saturated']) $('#' + id).addEventListener('change', renderRevival);
    $('#revival-export').addEventListener('click', () => download('revival_candidates.json', JSON.stringify({...data.context.revival, candidates: revivalSelection(), total_candidates: revivalSelection().length}, null, 2), 'application/json'));
    $('#close-drawer').addEventListener('click', closeFeature);
    $('#drawer-backdrop').addEventListener('click', closeFeature);
    $('#drawer-content').addEventListener('change', e => {
      if (['detail-config', 'detail-order'].includes(e.target.id)) {
        state.detailResult = $('#detail-config').value;
        const r = byId[state.detail].results.find(r => r.transition_id === state.detailResult);
        put('#detail-benchmarks', benchmarkChart(r, $('#detail-order').value));
      }
    });
    document.addEventListener('click', e => {
      const button = e.target.closest('[data-feature],[data-module],[data-scope],[data-mode],[data-example],[data-sort],[data-file],[data-target-module],[data-workload]');
      if (!button || e.target.closest('a')) return;
      const d = button.dataset;
      if (d.feature) openFeature(d.feature);
      if (d.module) { state.module = d.module; $('#module').value = d.module; refresh(); $('#overview').scrollIntoView({behavior: 'smooth'}); }
      if (d.scope) { state.scope = d.scope; $('#search-clean').checked = d.scope === 'clean'; document.querySelectorAll('[data-scope]').forEach(el => el.classList.toggle('selected', el === button)); refresh(); }
      if (d.mode) { setSearchMode(d.mode); renderSearch(); }
      if (d.example != null) {
        const examples = [['query', 'MBTB victim cache'], ['query', 'L2 prefetch queue depth stream'], ['files', 'src/cpu/o3/lsq.cc'], ['perf', 'mcf:-13.9, milc:+23.2, gobmk:-9.2, bwaves:+6.0']];
        const [mode, input] = examples[Number(d.example)]; setSearchMode(mode); $('#search-input').value = input; renderSearch();
      }
      if (d.sort) { state.sortDir = state.sort === d.sort ? -state.sortDir : -1; state.sort = d.sort; renderCatalog(filteredFeatures()); }
      if (d.file) { closeFeature(); setSearchMode('files'); $('#search-input').value = d.file; renderSearch(); $('#search').scrollIntoView({behavior: 'smooth'}); }
      if (d.targetModule) setTarget(d.targetModule);
      if (d.workload) selectWorkload(d.workload);
      $('#tooltip').hidden = true;
    });
    document.addEventListener('keydown', e => {
      if (e.key === 'Escape' && state.detail) closeFeature();
      if (['Enter', ' '].includes(e.key) && e.target.matches('svg [data-feature],svg [data-workload],tr[data-feature]')) { e.preventDefault(); e.target.dispatchEvent(new MouseEvent('click', {bubbles: true})); }
      if (e.key === 'Tab' && state.detail) {
        const focusable = [...$('#detail-drawer').querySelectorAll('button,a,select,[tabindex="0"]')];
        const first = focusable[0], last = focusable.at(-1);
        if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
        else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
      }
    });
    document.addEventListener('pointermove', e => {
      const target = e.target.closest('[data-tip]'), tooltip = $('#tooltip');
      if (!target) { tooltip.hidden = true; return; }
      tooltip.textContent = target.dataset.tip; tooltip.hidden = false;
      tooltip.style.left = Math.max(8, Math.min(e.clientX + 16, innerWidth - tooltip.offsetWidth - 12)) + 'px';
      tooltip.style.top = Math.max(8, Math.min(e.clientY + 16, innerHeight - tooltip.offsetHeight - 12)) + 'px';
    });
    document.addEventListener('pointerout', e => { if (!e.relatedTarget || !e.relatedTarget.closest?.('[data-tip]')) $('#tooltip').hidden = true; });
    document.addEventListener('focusin', e => {
      const target = e.target.closest('[data-tip]');
      if (!target) { $('#tooltip').hidden = true; return; }
      const box = target.getBoundingClientRect(), tip = $('#tooltip');
      tip.textContent = target.dataset.tip; tip.hidden = false;
      tip.style.left = Math.min(Math.max(8, box.left), innerWidth - tip.offsetWidth - 12) + 'px';
      tip.style.top = Math.min(box.bottom + 6, innerHeight - tip.offsetHeight - 12) + 'px';
    });
    const observer = new IntersectionObserver(entries => {
      for (const entry of entries) if (entry.isIntersecting) document.querySelectorAll('.rail-nav .nav').forEach(el => el.classList.toggle('active', el.hash === '#' + entry.target.id));
    }, {rootMargin: '-15% 0px -70% 0px'});
    document.querySelectorAll('main section').forEach(section => observer.observe(section));
  }

  async function init() {
    try {
      data = root.__XS_FEATURE_DB__;
      if (!data) {
        const response = await fetch('data/feature_db_data.json');
        if (!response.ok) throw new Error(`本地数据读取失败：${response.status}`);
        data = await response.json();
      }
      byId = Object.fromEntries(data.features.map(v => [v.feature_id, v]));
      state = {scope: 'clean', platform: '', config: '', module: '', direction: '', evidence: '', mode: 'query', sort: 'date', sortDir: -1, targetModule: 'bpu', detail: null};
      const options = items => items.map(([value, label]) => `<option value="${escape(value)}">${escape(label)}</option>`).join('');
      $('#config').insertAdjacentHTML('beforeend', options(sorted(new Set(data.features.flatMap(v => v.results.map(r => r.config)))).map(c => [c, c])));
      $('#module').insertAdjacentHTML('beforeend', options(Object.entries(data.modules)));
      $('#revival-module').insertAdjacentHTML('beforeend', options(Object.entries(data.modules)));
      put('#target-module', options(data.micro_modules.map(s => [s, data.modules[s]])));
      put('#workload-select', options(data.benchmarks.map(b => [b, b])));
      $('#workload-select').value = 'mcf'; $('#target-module').value = state.targetModule;
      $('#snapshot-date').textContent = `近半年分析窗口：${data.meta.since} — ${data.meta.as_of}`;
      $('#heat-threshold').textContent = number(Number(data.meta.threshold_pct), 1);
      bindEvents(); refresh(); renderTargets(); renderHeadroom(); renderTrend(); renderInsights(); renderRevival();
      $('#load-status').hidden = true; $('#dashboard').hidden = false;
      const query = new URLSearchParams(location.search).get('q');
      if (query) {
        $('#catalog-query').value = query;
        $('[data-scope="all"]').click();
        $('#catalog').scrollIntoView();
      }
      root.__XS_FEATURE_READY__ = true;
    } catch (error) {
      $('#load-status').textContent = `页面加载失败：${error.message}`;
      $('#load-status').classList.add('bad');
      root.__XS_FEATURE_ERROR__ = error.message;
    }
  }

  root.XSFeatureWeb = {tokens, performanceInput, cosine, similar, primary, init};
  if (typeof document !== 'undefined') init();
})(typeof window !== 'undefined' ? window : globalThis);
