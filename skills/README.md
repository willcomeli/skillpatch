# Skills

这里收录初始 Skill 和已经冻结、评测的技能版本。完整轨迹、诊断、p0、INV/CON、候选、整合记录和运行日志继续保存在 runs/。

| 版本 | 阅读入口 | 正式技能包 | 状态 | ScienceWorld test |
| --- | --- | --- | --- | --- |
| ScienceWorld 初始版 | [SKILL.md](scienceworld/initial/SKILL.md) | 原始 Markdown | 已评测 | 130/211，均分 0.7383 |
| ScienceWorld 普通 SkillPatch | [effective_skill.md](scienceworld/versions/standard-20261112/effective_skill.md) | [bundle/](scienceworld/versions/standard-20261112/bundle/) | 已评测，10 条补丁 | 148/211，均分 0.8023 |
| ScienceWorld Boundary-Aware | [effective_skill.md](scienceworld/versions/boundary-aware-20261112/effective_skill.md) | [bundle/](scienceworld/versions/boundary-aware-20261112/bundle/) | 已评测，14 条补丁 | 152/211，均分 0.8420 |
| AppWorld 初始版 | [SKILL.md](appworld/initial/SKILL.md) | 原始 Markdown | 初始版本 | 尚未进行模型实验 |

## 文件含义

- 初始目录只包含 SKILL.md。版本来源、摘要和已完成的评测信息统一记录在 [catalog.json](catalog.json)。
- 修改版本的 bundle/ 保留 SKILL.md、SKILL_PATCHES.md、SKILL_PATCHES.json。它与历史最终评测使用的包逐文件一致。
- effective_skill.md 通过现有 PatchedSkillBank.format_for_prompt 导出，是模型实际接收的完整 Skill 文本，便于阅读、展示和比较。
- manifest.json 位于 bundle/ 外，记录来源运行、原始 Skill 摘要、技能包摘要、补丁数和评测来源。它不会改变原包的目录摘要。
- “已评测”记录实验状态。原 Stage 3 回执仍为 candidate，此处没有将它改成已接受或已激活。
- source 路径以仓库根目录为基准，供 node01 上追溯。原始 runs/ 不随仓库分发，已导出的文件可以独立阅读和核验。

后续需要单独讨论的候选可以放在各数据集的 drafts/，默认由 Git 忽略。全部中间产物仍归档在 runs/；方法候选状态与 Git 提交状态分别记录。

## 导出与检查

从仓库根目录执行。

~~~bash
# 根据 sources.json 的固定来源重新导出，已有版本内容不一致时拒绝覆盖。
.venvs/methods/bin/python -m scripts.export_skills

# 只核验仓库中的文件，不需要历史 runs/，不调用模型。
.venvs/methods/bin/python -m scripts.export_skills --check
~~~

初始文件和历史运行目录均保留。ScienceWorld 的历史配置继续引用原始来源路径。AppWorld 新实验的两份执行配置改为读取 skills/appworld/initial/SKILL.md，文件内容与原配置中的初始 Skill 完全一致。

AppWorld 三组实验的执行步骤与待接入脚本见 [运行计划](../scripts/appworld/THREE_VARIANTS.md)。
