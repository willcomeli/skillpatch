# Trace2Skill 集成

固定上游实现位于 ../../third_party/trace2skill。此目录维护原始执行日志到 Skill 演化的接入。

- results.py：完整轨迹导出为成功/失败日志，不截断输入。
- upstream.py：加载固定源码，替换 SpreadsheetBench 领域措辞。
- pipeline.py：evolve(...) 调用上游文本分析器、解析器和 CombinedParallelSkillEvolver。

流程是完整日志 → 成功/失败分析 → 解析记录 → MAP / REDUCE / TRANSLATE / APPLY → 输出 skill/。不使用 SkillPatch 的 Stage1 report.json，也不经过 SkillPatch 的 consolidation。

初始目录只读，演化发生在复制目录，仅允许修改 SKILL.md 和 references/ 文档。可选 validation_manifest 调用共享执行器分别验证初始与候选，但不会自动选择或激活候选。上游快照缺少 quick_validate.py 的状态会写入结果；适配层检查非空 Skill、路径范围和受保护文件。

这是原仓库的纯文本日志分支适配。原生执行环境交付正文和文本参考文件，不支持可执行/二进制 Skill 资源。

公共入口：from method.trace2skill.pipeline import evolve。命令行：python -m set_up.cli baselines trace2skill-evolve --help。
