---
name: xs-paper-flow
description: 在 xs-paper-flow 中探索论文机制对香山的净性能收益，进行 GEM5 验证和按需 RTL 迁移，复用现有实验和证据门禁。
---

# xs-paper-flow

阅读 [自主探索 Prompt](../../../prompts/ai_entrypoint.md)，先用共享数据库检索历史，再做瓶颈定位、论文核心机制解构、可证伪实验、根因诊断与演进。每个阶段通过 `scripts/xpf` 即时记录，默认共享目录 `/nfs/home/share/xs-paper-flow`。

命令和数据字段见 [README](../../../README.md)，案例证据见 [案例提炼](../../../docs/cases.md)。构建、仿真和 CI 使用目标仓库已有工具。保护现有修改、复用运行与原件、遵守预算；临时文件用 `~/.tmp`，禁止在 node033/node035 仿真。每次交付只维护一份结论，不自动采纳优化。
