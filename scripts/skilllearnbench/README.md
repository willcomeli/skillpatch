# SkillLearnBench 实验编排

## 多轮轨迹联合输入 SkillPatch

独立入口在固定同一份原始 Skill 的情况下，为每类训练种子执行 k 次。
每轮使用独立执行目录和新任务环境；收集完成后，一次性把该任务全部轨迹
交给 SkillPatch 联合分析，再把分析结果直接交给补丁生成。
成功、失败和执行返回的错误记录全部保留，不按评分或成功状态过滤。

```bash
.venvs/alfworld-smoke/bin/python -m scripts.skilllearnbench.multi_rollout \
  --env-file .env.scienceworld --rounds 3 \
  --output runs/skilllearnbench/multi-rollout
```

`--tasks court-form-filling` 可选择类别；省略则处理所有类别的 `<family>-1`。
`--collect-only` 只采集，不需要方法模型配置或凭据。
采集后的 `rollouts.json` 可单独输入方法，不重新采集：

```bash
.venvs/alfworld-smoke/bin/python -m scripts.skilllearnbench.multi_rollout \
  --env-file .env.scienceworld \
  --manifest runs/skilllearnbench/multi-rollout/court-form-filling-1/rollouts.json \
  --output runs/skilllearnbench/multi-rollout-analysis
```

方法层不经过原有 DiagnosisAdapter、成功跳过、诊断/引用/锚点校验、
patch schema 校验、问题数量限制、评分筛选或执行验证，也不加方法会话时限。
底层模型 harness 仍负责进程运行、凭据处理和 JSON 报告传输。
生成提示词沿用原有 `status`、`reason`、`when_to_use`、`how_to_interpret`
字段，多条补丁放在 `patches` 列表中；这是输出约定，程序不做字段校验。
原始输出分别保存为 `method/analysis.json`
和 `method/patches.json`。该入口止于生成；不自动接入要求标准 patch 结构的
部署/整合/测试流程。现有六方法实验入口保持原流程。

每个任务的 `skill/` 是采集前的 Skill 副本，`rollouts/000001` 等为各轮归档，
`rollouts.json` 记录每轮归档路径和完整执行结果。不同轮次之间不更新 Skill。
输出使用新目录；本入口暂不实现自动续采。

仅新增 scripts/skilllearnbench、configs/skilllearnbench 和对应编排测试；不修改 method/ 的学习、生成或验证实现。
执行直接使用已注册的 SkillLearnBenchExecutionAdapter + Executor + BenchFlowBackend。

## 协议

默认发现 tasks/<family>/<instance>/instruction.md，使用 skills/human_authored/<family> 的外部参考包。
服务器数据为20类、100个实例。按用户确认的官方实例使用方式：

- 训练：每类 `<family>-1`，共20个种子实例。
- 验证：需要验证的方法复用上述训练实例，共20个，不另划独立验证集。
- 测试：全部100个实例，包含20个种子实例。未见的80个实例不进入训练或验证。
- 各类任务分别学习自己的 Skill 包，不把20类 Skill 混为一个检索池。

SkillPatch、SkillOpt、Trace2Skill、EvoSkill 先收集20个种子的共享参考轨迹，再依次执行训练，
默认每阶段最多两个任务并行，方法任务使用独立进程，模型角色沿用 EXECUTION_* / METHOD_*。

各任务类别、方法、Skill 均从独立的原始参考版本开始，不串用其他类别或测试实例反馈。
SkillOpt 保留原 trainer、选择 gate 和 best_skill.md；Trace2Skill 保留原分析和演化入口。
SkillPatch 的诊断、候选生成及原有候选验证仅使用种子实例。每个补丁分别记录，
用原 sidecar 渲染器把所有补丁作为独立条目部署到同一个类别 Skill 包，不做语义合并或按分数选优。
全部方法训练完成后冻结每类最终 Skill 包和文件哈希，才进入100个实例的测试。
同类实例始终加载相同的冻结包，测试阶段不学习、不改共享包、不用测试反馈选优。

新增方法沿用 ALFWorld 的接法：

- **No Skill**：不收集参考轨迹、不训练、不注入 Skill 或 guide，直接执行100个实例。
  单独运行时不需要参考 Skill 包或 METHOD_* 凭据；原任务中的 bundled Skills 由现有适配器移除。
- **EvoSkill**：使用原上游 proposer、generator、循环、采样和验证 frontier，完整部署 Skill 及资源。
  每类任务的 train/val 角色引用同一个种子实例；原生循环看不到测试实例。
  `evoskill.toml` 的 5轮、frontier=3、无提升5轮和 hard score 与 ALFWorld 一致。
  每类训练任务内环境调用串行，类别任务通过现有进程调度并行，不新增嵌套环境并发。
- **SkillAligner**：沿用仓库已有的独立论文复现，并非作者代码。无需训练或参考轨迹。
  先冻结每类原始参考包，再对每个测试实例的公开 instruction 和该类 Skill 做一次任务级适配。
  适配模型用 EXECUTION_MODEL；不额外设置输出 token 或 HTTP 请求时限。
  只把生成的 guide 作为活动 Skill，保留原包的辅助资源；不读取 verifier、答案或测试执行反馈。
  不把100个测试实例的适配结果累积回共享 Skill。
准确率先计算每类实例通过率，再对任务类别取平均；缺少有效评分时不输出完整准确率，也不补零。
当前实现汇总任务结果分数；官方的 Skill 质量和轨迹 LLM 评分尚未在此编排中实现。

本次修改只落实上述数据协议；参考 Skill 来源、SkillOpt 优化参数、失败恢复策略等其他既有设置仍需另行确认。

任务预算来自原 task.toml，不增加总时限、步数或 token 限额。
budgets.py / benchflow_cli.py 是实验入口兼容层，不修改方法、执行器或 BenchFlow 源文件。
任务未声明 agent.timeout_sec 时，将后端内部的0哨兵转换为 asyncio 的 None（无时限）；
明确声明的正数时限原样传递。关闭额外的宿主整次运行时限及空闲时限，保留原任务的
agent / verifier / build 预算和内存配置。未额外下发任务步数上限。
用户明确允许后，可通过 `SKILLLEARNBENCH_CPU_CAP=2` 将超过 2 核的 Docker CPU
额度适配为 2 核；原来为 1 核或 2 核的任务保持原值，task.toml 文件不修改。
每个后端任务的 cpu-adaptation.json 记录原始与有效额度；结果应注明这一硬件适配。
方法模型请求在实际 SDK 边界移除输出 token 上限和 HTTP 超时，方法本身的循环、
重试、采样与评分不变。wire-budget.jsonl 记录实际请求的有效预算；上游方法产物中
可能保留其名义默认值，以实际边界记录为准。SkillPatch 额外会话计时也在运行副本中关闭。
基础设施错误记 failed，缺少有效参考轨迹的方法任务记 blocked，不把它们填成零分。

## 运行

```bash
# 只冻结计划，不启动容器、不请求模型。
bash scripts/skilllearnbench/experiment.sh --prepare-only \
  --output runs/skilllearnbench/preview

# 正式执行：输出必须是新目录。
bash scripts/skilllearnbench/experiment.sh \
  --env-file .env.scienceworld --baseline-workers 2 --concurrency 2 \
  --output runs/skilllearnbench/full

# 相同配置恢复：已记录成功/失败任务均保留，不自动重复执行失败项。
bash scripts/skilllearnbench/experiment.sh --resume \
  --env-file .env.scienceworld --baseline-workers 2 --concurrency 2 \
  --output runs/skilllearnbench/full
```

--tasks 选择任务类别名并包含其全部实例；--methods 可选
skillpatch / skillopt / trace2skill / evoskill / no-skill / skillaligner；noskill、no_skill 是 no-skill 的别名。
--config 指定实验配置；SKILLLEARNBENCH_PYTHON 可指定依赖齐备的 Python。
preview 只用于准备，不能作为正式实验输出恢复。

`--concurrency` 控制共享种子收集和每个 baseline 的任务进程数，
`--baseline-workers` 控制同时运行的独立 baseline 数；训练、冻结和测试按依赖顺序执行。
当前服务器使用 `--baseline-workers 2 --concurrency 1`，并设置
`SKILLLEARNBENCH_CPU_CAP=2`；共享参考轨迹按 1 个任务进程收集。
一个 baseline 的测试反馈不会进入其他 baseline 的训练。
调度器保留已记录失败项，继续执行其他任务和 baseline，不自动重跑失败项。
通过 tmux 启动入口后，SSH 断开不影响服务器上的调度器及其任务进程。

六种方法均有同名 `.sh` 入口（另有 `noskill.sh` 别名）。例如只准备 No Skill，不运行实验：

```bash
bash scripts/skilllearnbench/no-skill.sh --prepare-only --output runs/skilllearnbench/no-skill-preview
```

这些入口使用当前 CLI 的 `--output`，不是 ALFWorld 的 `--plan`；恢复执行时添加 `--resume`。
新增方法后须准备新计划，不能将旧三方法计划直接解释成六方法实验。

## 调用连接

configs/skilllearnbench/experiment.toml 已绑定参考轨迹、四种训练方法、SkillAligner 初始化和统一测试入口。
handlers.py 构造真实执行请求；methods.py 沿用现有三方法编排，evoskill.py 和 skillaligner.py 接入新增方法。
bindings.py 通过独立函数命名空间注入归档读取和执行依赖，不修改原模块全局变量。
diagnosis_inputs.py / validation_source.py 复用原严格输入校验，使用真实 skilllearnbench 标识和 instruction.md。
原学习算法、提示词、验证决策与目标评分器均保持原实现。

上游个别 Skill 的目录名与声明名不同。reference_pack 只在运行副本中统一目录名，
每个文件字节保持原样；skill-directory-mapping.json 保存映射。使用原提示词组件解析名称，
不会为读取 name 而额外要求整段描述符合 YAML，也不修改 Skill 正文或上游目录。

## 冻结、恢复与输出

plan.json 冻结任务/原Skill哈希、实现和配置哈希，运行时绑定模型、网关与 harness。
相同输出持有独占锁；恢复时检查原输入、完成归档及模型身份。
已写完 stage-result.json 但父进程未收集的阶段可直接核验复用；未完成目录不自动覆盖重跑。
不承诺方法内部任意一步的精确续训；需新尝试时使用独立输出，保留旧证据。

顶层输出包括 plan.json、run-status.json、summary.json、logs/<method>.log；
shared/references.json 记录共享参考轨迹。methods/<method>/ 下包含
result.json、trajectory_manifest.json、summary.json，
各阶段保留 job.json、stage-result.json、真实归档、方法日志及训练候选分数差值。
plan.json 另存 train/validation/test 实例清单；frozen_skills 保存每类最终包及其来源哈希。
test/ 保存每个测试实例的执行结果，summary.json 仅使用这些测试结果计算各方法的宏平均。
凭据只从运行环境传入，日志和方法产物按已知凭据脱敏。

任务原生 agent 执行时限耗尽后，只要官方评分正常完成、reward 有效，就保留
原始 timeout 状态和超时证据，并接纳其轨迹与分数进入训练、候选比较和测试统计；
reward=0 同样接纳，轨迹中断不等于评分无效。HTTP/API、传输或评分程序异常
仍阻塞该记录，不能伪装成任务得分 0。脚本不修改执行器、方法实现或原生时限。

用户明确指定的评分时限例外保存在 configs/skilllearnbench/verifier-timeouts.toml：
nlp-paper-reproduction-1 的 verifier 为 1800 秒（30 分钟），agent 仍为原生 900 秒。
其余实例保持原生评分预算。启动包装器只覆盖内存中的任务配置，原始数据集文件
不改写；计划记录覆盖表与配置哈希，历史归档和暂停实验的冻结计划保持原样。

## 验证

```bash
.venvs/alfworld-smoke/bin/python -m unittest \
  tests.test_skilllearnbench_experiment tests.test_skilllearnbench_bindings \
  tests.test_skilllearnbench_baselines \
  tests.test_skilllearnbench_adapter -v
```

测试使用合成轨迹和模拟方法，不把测试结果称为真实实验收益。
真实数据的 prepare_reference 检查经过现有 Executor 和适配器，但不调用后端或模型。
方法依赖导入验证与付费模型连通性验证分开；本次没有启动正式训练。

历史检查曾通过100/100真实任务准备；不能替代新数据协议的验证，也不代表完整实验成功。
当前全量启动前还需在服务器运行环境配置 GH_TOKEN；不要把凭据写入实验配置或计划。
