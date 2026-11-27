# ALFWorld 六个 baseline 的全量实验脚本

## 单任务多轮 SkillPatch 连通测试

```bash
.venvs/alfworld-smoke/bin/python -m scripts.alfworld.multi_rollout \
  --env-file .env.scienceworld --rounds 2 \
  --gamefile /path/to/train/task/game.tw-pddl \
  --output runs/alfworld/multi-rollout-smoke
```

固定同一份 initial Skill，每轮启动独立环境。全部轮次的原始轨迹共同输入
SkillPatch，不按成功/失败筛选，不经过诊断和补丁内容校验。
`rollouts.json` 保存各轮归档位置；`method/analysis.json` 和
`method/patches.json` 保存联合分析及补丁原始输出。
`--collect-only` 只采集；`--skill` 可以指定其他初始 Skill 文件。
此入口止于补丁生成，不运行补丁评测。

多轨迹 + boundary-aware + Stage3 的完整实验：

```bash
.venvs/alfworld-smoke/bin/python -u -m scripts.alfworld.multi_rollout_full \
  --env-file .env.scienceworld --rounds 2 --workers 10 \
  --output runs/alfworld/multi-rollout-full
```

沿用当前 seed-42 协议：96 train、48 val、134 test；val 不参与候选选择。
每个 train 固定原始 Skill 执行 k 次，再联合分析、生成初版补丁、提出 INV/CON
场景、修订补丁。之后 Stage3 读取全部训练来源和场景，按原文位置与决策语义
决定 keep/merge/defer，输出完整补丁列表；任务来源在索引中分别保留。
这一多轨迹路径沿用 `when_to_use/how_to_interpret`，不调用旧版的锚点与格式
校验器。与旧版 Stage3 不同，目标分组交由整合 Agent 分析，不由程序强制绑定。
最终将补充文本附加到原始 Skill 后冻结，才开始 initial/skillpatch 两组完整 test。
训练任务（包括两轮执行及其方法会话）最多同时 10 个；测试任务同样最多 10 个。
`status.json` 记录阶段与任务状态，`summary.json` 保存最终比较，原始证据在各任务目录。
首次运行输出必须为新目录。停止旧调度器及子进程后，可使用同一输出目录和
`--resume --workers 5` 续跑。复用已完成的执行归档和方法阶段报告，失败或中断
的执行/方法阶段移动到 attempts 中保留后重试；不按任务成功或失败筛选轨迹。
续跑继承原计划的任务列表和轮数，当前并发记录在 status.json 的 workers 中。
方法进程失败将保留现场并标记失败。

本目录准备和运行 EvoSkill、Trace2Skill、SkillOpt、No Skill、SkillAligner、SkillPatch。
**准备命令不会启动环境任务、调用模型或训练。实际实验必须显式执行 `run` 或单方法脚本。**

## 共同输入

初始 Skill 直接复制 `method/eviskill/skills/alfworld_initial.md`，不增删正文；
`plan.json` 保存源路径及 SHA-256，准备目录保存逐字节一致的 `inputs/initial_skill/SKILL.md`。
EviSkill 是初始 Skill 的来源；EvoSkill 是独立的 baseline，二者不是同一个方法。
No Skill 不注入初始 Skill。其余五种方法从同一文本开始。

新增独立对照 `initial-skill`：不训练、不验证、不适配、不生成补丁，直接使用
冻结的原始 initial Skill 评测同一批 test。入口为 `initial-skill.sh --plan <已有计划>`。
它不改写旧计划的六方法列表、冻结输入或调度器；结果保存在
`methods/initial-skill/`，状态在 `initial-skill-status.json`，七方法对照快照在
`comparison-with-initial-skill.json`。原调度器尚有未启动方法或已占满 baseline
槽位时，该入口只排队；获得空位后沿用原计划的内部并发及执行预算。
`--prepare-only` 只检查并登记，不调用模型；再次运行同一入口可核验并复用已完成测试。

默认从实际可运行且 `solvable=true` 的 `game.tw-pddl` 建清单，固定使用官方划分：

| 实验划分 | 官方目录 | 当前服务器数量 | 用途 |
| --- | --- | ---: | --- |
| train | `json_2.1.1/train` | 3,553 | 学习方法可使用的数据池 |
| val | `json_2.1.1/valid_seen` | 140 | 验证、原方法候选选择 |
| test | `json_2.1.1/valid_unseen` | 134 | 最终评测 |

`valid_train` 不混入上述集合。任务 ID、游戏文件哈希、配置和实现版本都会冻结。
不会把 ALFRED 的全部 `traj_data.json` 数量当成可运行文本任务数；不会向方法输入导出
walkthrough、专家 plan 或评分器。游戏文件仍由官方环境内部加载。

## 六种方法的具体协议

| 方法 | 学习或适配入口 | 最终评测使用 |
| --- | --- | --- |
| EvoSkill | 固定子模块的原生 `SelfImprovingLoop`、proposer、generator、frontier 和独立 Git workspace | 原生 validation frontier 的最佳 program |
| Trace2Skill | 全部 train 的初始 Skill 轨迹 → 上游文本成功/失败分析 → CombinedParallelSkillEvolver | 最终演化后的 Skill 和文本参考文件 |
| SkillOpt | 原生 ReflACTTrainer + 共享 ALFWorld 执行器 | 上游按 validation 选出的 `best_skill.md` |
| No Skill | 不训练、不注入任何 Skill | 基础执行 Agent |
| SkillAligner | 对每个测试任务的公开初始目标和真实接口 specification 做一次适配；不看执行反馈 | 本次生成且在本任务中固定的 execution guide |
| SkillPatch | 全部 train 的同一初始 Skill 轨迹 → Stage1 → Stage2 → 相同原文锚点的 Stage3 | 直接冻结最终补丁；无补丁则使用初始 Skill；不使用 val |

全量指完整数据池和全部最终 test。EvoSkill 保留原生采样及默认 5 次迭代，
**不声称逐条遍历了 3,553 个 train 任务**；配置在 `configs/alfworld/experiment.toml`。
SkillOpt 保留上游默认 4 epochs、40 个任务一批、slow/meta 更新及 validation gate，
保留分析并发 1、关闭训练器内部 test，由统一脚本在 Skill 冻结后单独运行最终 test。
按用户要求，最多 2 个 baseline 同时运行，每个 baseline 最多并行执行 2 个环境任务；
学习、诊断、生成、合并按各方法原有顺序执行。SkillOpt rollout 使用脚本层的并行适配器，
EvoSkill 和 SkillOpt 的环境任务在独立进程中执行，不改方法和执行器源码。
两种不训练的方法不额外执行无意义的 train rollout。

SkillPatch 原 Skill 始终不改写。Stage3 只整合同一版本、同一锚点上的候选；keep/defer
保留独立候选，merge 使用正式提案。训练完成后直接冻结最终补丁供 test 评测，
不运行验证集，也不按验证集表现选择补丁。Trace2Skill 保留现有文本分析分支及候选选择方式。
SkillAligner 是仓库已有的论文独立复现，不是作者代码；使用同一初始 Skill 作为固定检索候选，
适配模型与执行 backbone 都取 `EXECUTION_MODEL`，不额外引入不公开的技能库。

## 依赖和模型角色

沿用已跑通 ALFWorld 的 Python 3.12 CPU 环境 `.venvs/alfworld-smoke`。
`ALFWORLD_PYTHON` 可以显式指定另一个 Python；`ALFWORLD_DATA`、`ALFWORLD_PATH`、
`ALFWORLD_CONFIG` 可覆盖环境位置。默认寻找仓库旁的 `datasets/alfworld-data` 和 `datasets/alfworld`。

```bash
bash scripts/alfworld/install.sh
```

安装方法依赖并初始化 EvoSkill/SkillOpt 固定子模块；不会训练或调用模型。
不直接安装方法层的全量 lock 文件，因为它的 NumPy 2 pin 与当前 ALFWorld NumPy 1 环境不同。
运行 EvoSkill 方法 Agent 和 SkillPatch Codex harness 还需要已安装的 `codex` CLI。

凭据使用仓库外配置或被 Git 忽略的 `.env.scienceworld`，不写入脚本或提交：

- 执行模型：`EXECUTION_MODEL`、`EXECUTION_API_KEY`、`EXECUTION_BASE_URL`。
- 学习方法模型：`METHOD_MODEL`、`METHOD_API_KEY`、`METHOD_BASE_URL`。
- 当前 SkillPatch harness：`SKILLPATCH_HARNESS=codex`。

按用户要求，实验脚本将 `max_steps` 设为大数 `2147483647`，
通过原有 `max_tokens = false` 关闭附加输出 token 上限，并在 Python 配置对象中
传入 `timeout_sec=None` 关闭附加请求超时。TOML 不支持 null，因此请求超时由
`runtime.execution_config` 传递，不能直接用通用 CLI 代替本实验入口。
EvoSkill 和 SkillOpt 的训练执行使用实验脚本中的 `ExperimentBridge`，与最终评测保持相同配置；
原方法训练算法、执行器源码及通用配置解析器不变。
ALFWorld/TextWorld 原生终止规则与环境配置保持原样。
temperature=0、3 次临时请求重试及各方法优化阶段配置保持原值。
baseline 并发 2、每个 baseline 的环境任务并发 2；Trace2Skill 和 SkillPatch
共用初始训练轨迹，通过文件锁避免同一轨迹被两个进程同时写入。
没有额外设置整轮实验墙钟超时。
EvoSkill Codex SDK 显式绑定 `METHOD_*`，不将执行模型的兼容 key 用作方法 key。

## 只准备，不运行

```bash
bash scripts/alfworld/experiment.sh prepare \
  --env-file .env.scienceworld \
  --output runs/alfworld/full-baselines-prepared
```

产物包括 `plan.json`、`readiness.json`、分集 manifest、初始 Skill、执行配置、各方法配置和提示词。
`readiness.json` 区分依赖/凭据检查与真实方法连通性；`live_method_smoke_tested=false`。
它不会因 Python import 成功而声称模型网关、Agent 工具调用或方法收益已经验证。
只有明确添加 `--train-limit`、`--val-limit`、`--test-limit` 才会抽取前 N 条，计划标记 `subset`；
省略限制表示全量，0 也表示全部。

## 以后显式启动实验时使用

SkillPatch 可在新计划中选择已有的 boundary-aware 生成流程，并冻结对应提示词：

```bash
bash scripts/alfworld/experiment.sh prepare \
  --output runs/alfworld/skillpatch-boundary-aware \
  --env-file .env.local-migration --methods skillpatch \
  --skillpatch-induction boundary-aware --workers 10
```

该选项使用原生边界用例提出、补丁修订和同锚点 Stage3 整合，交付 Note/Example
格式的补丁；初始 Skill 正文保持不变。`--workers` 控制训练和测试环境任务并发，
方法的诊断、生成及整合仍按原入口顺序执行。默认 `standard` 流程保持可用。

目前仅完成准备，不自动执行以下命令。

```bash
# 单方法：将名称替换为下方六种之一。
bash scripts/alfworld/evoskill.sh \
  --plan runs/alfworld/full-baselines-prepared --env-file .env.scienceworld

# 全部方法：各方法在独立 Python 进程中运行，最多同时运行 2 个。
bash scripts/alfworld/experiment.sh run \
  --plan runs/alfworld/full-baselines-prepared --env-file .env.scienceworld
```

独立脚本为 `evoskill.sh`、`trace2skill.sh`、`skillopt.sh`、`no-skill.sh`、
`skillaligner.sh`、`skillpatch.sh`，都接受同样的 `--plan` 和 `--env-file` 参数。
可在已有 tmux 会话中显式运行。`run-status.json` 记录总状态，`methods/<方法>/run.log`
保存日志，`test-summary.json` 保存每个 test 任务的原生结果位置、成功率和均分。

重跑同一命令会检查冻结输入、源码版本及已完成任务绑定，不重复正式评分完整且未修改的任务。
环境/网络错误与官方零分分开；错误不会以 0 分填补后继续宣称全量完成。
已完成的方法阶段会核验产物哈希后复用；未完成的 Trace2Skill/SkillOpt/EvoSkill 优化阶段
会保留旧 attempt 并在新 attempt 重启，**不承诺优化阶段的逐步精确续训**。
同一计划只允许一个调度器、同一方法只允许一个 worker；调度器最多启动 2 个方法。
更换模型、配置、数据或代码须准备新计划。

## 离线验证

实验启动脚本将临时文件写入仓库同级的 `skillpatch-tmp/alfworld` 目录，
通过 `TMPDIR`、`TMP`、`TEMP` 传给所有子进程，避免占用服务器 RAM 支持的 `/tmp`。
可用 `ALFWORLD_TMPDIR` 指定其他磁盘目录。服务器当前目录为
`/root/skillpatch-tmp/alfworld`；直接运行 Python 时需先导出这些变量，
建议统一通过 `experiment.sh` 或各 baseline 的 `.sh` 脚本启动。

```bash
.venvs/alfworld-smoke/bin/python -m unittest tests.test_alfworld_experiment -v
```

测试验证任务划分、初始 Skill 一致性、无答案输入、no-skill 交付、最终 test 隔离、
无效评分/基础设施错误、冻结输入和任务/阶段恢复。测试不请求模型。
