# 方法实现与集成

我们维护的方法逻辑放在本目录；固定版本的 SkillOpt、Trace2Skill 原仓库放在 ../third_party/。来源、commit 和集成路径记录在 [SOURCES.json](SOURCES.json)。

```text
method/
├── skillopt/
│   ├── pipeline.py     # 配置与训练入口，调用原始 ReflACTTrainer
│   ├── adapter.py      # 上游 EnvAdapter 的共享执行器实现
│   └── results.py      # 原始轨迹转换为 SkillOpt 的输入契约
├── trace2skill/
│   ├── pipeline.py     # 成功/失败分析、解析、演化、可选验证
│   ├── upstream.py     # 固定上游源码加载及领域措辞适配
│   └── results.py      # 完整轨迹转换为上游日志
└── skillpatch/         # 诊断、补丁生成、整合及验证
```

## 公共入口

```python
from method.skillopt.pipeline import train
from method.trace2skill.pipeline import evolve
```

命令统一通过 set_up.cli，方法目录不再复制一套命令行解析。旧 method_input_adapters.skillopt / trace2skill 模块保留兼容别名，实际函数和模块对象均指向这里，新调用应使用上面的路径。

## 职责边界

- method_input_adapters/archive.py 读取原始存档，execution.py 提供共享执行桥，chat_compat.py 处理 API 参数兼容。
- set_up/ 保留数据集清单、配置快照、实验调度和最终评分；AppWorld 方法编排复用这里的 train/evolve。
- configs/ 管理模型连接和实验设置；上游原有 prompts 保留在 third_party/ 的固定版本内，实际请求写入运行目录。
- 各方法使用自己的分析、更新及选择机制，不消费其他方法生成的诊断结果，不强制经过 SkillPatch 的 Stage 1–3。

## 当前协议

SkillOpt 使用原始训练器并保留 dev 接受门控。AppWorld experiment 的一轮配置关闭 slow/meta update；这不是原仓库默认完整训练配置。Trace2Skill 接入原仓库的纯文本分析分支，使用成功与失败日志，进行领域措辞适配。

源代码加载、离线测试通过与正式模型实验完成分别报告。安装见 [third_party/README.md](../third_party/README.md)，输入契约和命令见 [方法适配说明](../method_input_adapters/README.md)。


## AppWorld 完整 baseline 评测

先安装 third_party/README.md 的环境，再通过 scripts/appworld/run_baselines.sh RUN_ROOT TRAJECTORY_MANIFEST [ENV_FILE] [REFERENCE_ROOT] 运行。脚本只调用统一 set_up.cli：

1. appworld experiment --methods skillopt trace2skill：复用完整冻结 train，运行原方法。SkillOpt 保留 dev 门控。
2. baselines export-skill：将 SkillOpt 的 best_skill.md、Trace2Skill 的 skill/ 导出为带训练来源和哈希的 final/skill 与 receipt.json。
3. appworld evaluate --baseline-run FINAL：使用相同的完整 test_normal 和冻结执行预算；各自优化完成就开始测试，独立端口允许与另一个方法的优化、测试重叠。
4. appworld compare：汇总 baseline；提供 REFERENCE_ROOT 时只读复用已有 Vanilla、普通版和 Boundary-Aware 评分。

合法官方评分（成功或失败）均写入 verified.json，恢复时不重跑。只有未评分的执行错误才重试。完整 baseline Skill 不经过 SkillPatch Stage3，文本参考文档以与训练执行桥相同的格式追加交付。--patch-skill-dir 用于补丁 sidecar，不接收完整改写的 Skill。

直接 API 调用会去掉 LiteLLM 的 openai/ 传输前缀。GPT-5.6 的连接和当前请求参数已完成小请求检查；正式长报告、演化与测试的完成状态以各运行目录为准。测试结果不用于修改 Skill、prompt、模型或预算。


## ScienceWorld baselines

`set_up.cli scienceworld baselines --method skillopt|trace2skill` 调用相同的 method/ 核心，来源冻结与端到端编排位于 `set_up/scienceworld_trajectories.py`、`set_up/scienceworld_baselines.py`，参数位于 `configs/scienceworld/baselines.toml`。SkillOpt 的来源绑定按 benchmark 分流，保留 AppWorld 的原有校验；ScienceWorld 使用自己的轨迹清单和独立 val。完整 Skill 通过共享 Native ScienceWorld 执行器交付，测试支持断点续跑，原三组结果只读复用。脚本见 `scripts/scienceworld/run_baselines.sh`。
