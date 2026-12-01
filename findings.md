# Findings

- Initial repository is empty, on main, with no commits or other worktrees.
- Specified method skill read at /nfs/home/wujiabin/work/tea-analysis-39234318080/skills/gem5-tea-optimization/SKILL.md.

- Remote xs-dev verified using external-network command prefix: b54e9fed56de4df35523d1fa8d116aff44a32668.
- GEM5 original has unrelated dirty tracked files and untracked dependencies; source DB tooling also has substantial dirty work. Both protected.
- open27 home filesystem is NOT shared with compute-node home. Explicit rsync and returned evidence are required. node033/030 have zero GEM5 initially; other preferred nodes >120 GEM5 and cannot be admitted.
- Existing audit_identity validates build/binary/source only; REF and INI require independent additional checks.
- Strict same-binary comparison requires fresh OFF runs after each changed binary; old frozen baseline cannot substitute. Gate1 equivalence on a few points does not establish binary identity for subsequent comparisons.
- Authoritative historical dataset has 145 parents, 55 inputs, 29 benchmarks. Formal windows must use original checkpoint, not warmstate/short replay.
- quota command unavailable; df reports 1.4 TiB available on open27; compute home is a separate mount.
