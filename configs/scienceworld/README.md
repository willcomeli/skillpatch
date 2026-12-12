# ScienceWorld 实验

从仓库根目录执行。三组方案使用同一执行 Agent 和同一份 test 清单。普通 SkillPatch 与 Boundary-Aware 还共享 Stage 1 诊断及来源任务回放清单。

## 安装和配置

本地执行需要 Python 3.12、`scienceworld==1.2.3`、`requests` 和 Java。node01 的实验环境使用 OpenJDK 11。方法阶段默认使用 OpenHands，安装和本地修补步骤见 [仓库 README](../../README.md)。Vanilla 只需要执行环境，ScienceWorld 的两种 SkillPatch 路径无需安装 SkillOpt 或 PyYAML。

```bash
uv venv .venvs/methods --python 3.12
uv pip install --python .venvs/methods/bin/python scienceworld==1.2.3 requests
cp configs/scienceworld/scienceworld.env.example configs/scienceworld/scienceworld.env
cp configs/scienceworld/scienceworld_evolve.env.example configs/scienceworld/scienceworld_evolve.env
```

在对应文件里填写模型地址和密钥。系统环境中已设置的值优先。由 [experiment.toml](experiment.toml) 汇总所用文件，换实验时可传入 `--experiment`。

| 阶段 | Agent 和模型 | 提示词来源 |
|---|---|---|
| 采轨迹、回放、测试 | Native `ScienceWorldActionAgent`，`scienceworld.env` 的 `EXECUTION_MODEL` | [ScienceWorld 动作提示词](../../prompts/execution/scienceworld_action.md) |
| Stage 1，两个策略共用 | `AgentClient`，默认 OpenHands，`scienceworld_evolve.env` 的 `METHOD_MODEL` | `evolution.toml` 的 `[stage1]` |
| 普通版 Stage 2、3 | 同一个方法 Agent 配置 | `[stage2]`、`[stage3]` |
| Boundary-Aware Stage 2、3 | 同一个方法 Agent 配置 | `[boundary_aware.stage2]` 的 Inductor / Proposer，`[boundary_aware.stage3]` 的整合提示词 |

两份 env 样例记录本次实验的模型名，执行为 `deepseek-flash`，方法为 `openai/gpt-5.6-sol`。所有 Stage 1–3 提示词路径在 [evolution.toml](evolution.toml) 中。下面的命令显示实际解析到的模型、harness、提示词与摘要及任务清单。

```bash
.venvs/methods/bin/python -m set_up.cli scienceworld describe
```

[execution.toml](execution.toml) 设置原始 Skill、自由动作、8 步历史、单次模型输出上限 4096 和环境步数上限 100。训练清单中的 `recommended_max_steps` 可以覆盖 Agent 的任务步数。默认使用 [ScienceWorld 分集](../../data/scienceworld/README.md) 的 train 96 条和 test 211 条。数据来自固定公开索引的重建，重建方式及与 EviSkill 包装文件的已知差异见 [来源核对](../../data/scienceworld/SOURCE_AUDIT.md)。

## 自动运行

```bash
scripts/scienceworld/run.sh runs/scienceworld/reproduction --method all
```

`--method` 可选 `standard`、`boundary-aware`、`vanilla` 或 `all`。默认执行全部三组。使用相同参数和输出目录续跑。可用 `--train-run DIR` 复用既有训练批次，可重复传入历史补跑目录。用 `--issues FILE` 从已有的 Stage 1 问题索引开始，也接受旧版 ScienceWorld Stage 2 计划。脚本按顺序执行所选方法，三组对比写到输出根目录的 `test_comparison.json`。

## 分步运行

```bash
py=.venvs/methods/bin/python
run=runs/scienceworld/reproduction

"$py" -m set_up.cli scienceworld collect --output "$run/train"
"$py" -m set_up.cli scienceworld diagnose --train-run "$run/train" --output "$run/stage1"
"$py" -m set_up.cli scienceworld evolve --issues "$run/stage1/issues.json" \
  --induction standard --output "$run/standard"
"$py" -m set_up.cli scienceworld evolve --issues "$run/stage1/issues.json" \
  --induction boundary-aware --output "$run/boundary-aware"

"$py" -m set_up.cli scienceworld evaluate --output "$run/vanilla"
"$py" -m set_up.cli scienceworld evaluate --stage3-run "$run/standard/stage3" \
  --output "$run/standard/evaluation" --server-port-start 8911
"$py" -m set_up.cli scienceworld evaluate --stage3-run "$run/boundary-aware/stage3" \
  --output "$run/boundary-aware/evaluation" --server-port-start 9011

"$py" -m set_up.cli scienceworld compare --vanilla "$run/vanilla" \
  --standard "$run/standard/evaluation" --boundary-aware "$run/boundary-aware/evaluation" \
  --output "$run/test_comparison.json"
```

- `collect` 把计分轨迹和续跑位置保存到 `train/result.json`。用 `--train-manifest` 可选择带 `split = "train"` 的子集。
- `diagnose` 读取原始任务结果，归档 Agent 的报告，并经现有校验器校验结构和引用。通过校验且已有 Skill 锚点的条目进入 `issues.json`。
- `evolve` 在同一个问题索引上生成普通版或 Boundary-Aware 候选。同一目标的多个候选交给 Stage 3 提案，单候选直接打包。产物包括 `stage2/candidates.json`、`stage3/result.json`、`stage3/bundle_receipt.json` 和 `stage3/candidate_skill/`。
- `evaluate` 有补丁包时默认依次回放和测试；Vanilla 只测试。可用 `--phase replay` 或 `--phase test` 单独执行。用 `--prepare-only` 核对评测输入和补丁交付。跳过的任务保留在待计分清单，续跑只处理缺失任务。评分写到 `patched/replay/result.json`、`patched/test/result.json` 或 `initial/test/result.json`。
- `compare` 核对任务清单、执行模型和原 Skill 摘要，以相同 task ID 配对。未计分的任务列在 `missing`，部分结果会标为 `incomplete`。

只调试单条报告或候选时，使用 `set_up.cli stage1`、`stage2`、`stage3`。三个命令都可传入 `configs/scienceworld/evolution.toml` 和同一个 `--env-file`。单条 `stage3` 的输出是整合提案，批量 `scienceworld evolve` 负责将提案交付为可执行补丁包。

## 后台运行

可以在服务器的 tmux 中运行整个脚本。已有补丁包且需要同一评测目录里每小时看一次进度时，可使用 `set_up.cli scienceworld supervise --stage3-run DIR --output DIR`。它调用同一 CLI 的两个评测命令，状态写到 `status.json` 和 `checks.jsonl`。

## Skill 阅读入口

原始 Skill、普通版和 Boundary-Aware 版已导出至 [skills/](../../skills/README.md)。完整阅读版为各版本的 `effective_skill.md`，`bundle/` 保留与历史评测一致的三文件包。原运行目录、来源文件和本配置的 Skill 引用继续保留。

批量 scienceworld evolve 默认仍执行 Stage 2 + Stage 3。增加 --stop-after stage2 可以只生成候选；--prepare-only 只校验并冻结计划，不请求模型。相同目录以后可继续运行到 Stage 3，生成和整合实现与 AppWorld 共用 method/skillpatch 下的 batch.py，历史输出布局和 Skill key 保持兼容。


## SkillOpt / Trace2Skill baselines

统一入口 `scienceworld baselines --method skillopt|trace2skill` 复用原始 Stage 1 计划中有有效评分的训练轨迹；不读取 SkillPatch 的诊断结论。缺失轨迹保持缺失，并记录在新实验的 plan.json。SkillOpt 保留上游验证接受门控，使用完整独立 val；Trace2Skill 分析成功和失败轨迹，不跑 val。配置见 [baselines.toml](baselines.toml)，执行模型仍读 scienceworld.env，优化模型仍读 scienceworld_evolve.env。当前单轮设置与 AppWorld 一致：完整来源批次、保留 gate、关闭可选 slow/meta 更新。

```bash
scripts/scienceworld/run_baselines.sh RUN_ROOT ORIGINAL_STAGE1_PLAN ORIGINAL_EVALUATION BOUNDARY_EVALUATION
```

脚本通过统一 CLI 并行启动两个方法，各自完成优化后导出最终 Skill，再在相同 test 清单上评分。`--reference-evaluation` 要求模型、端点、预算、初始 Skill 和 test 清单与旧评测计划一致。原评分只读复用；`scienceworld compare` 新增 `--skillopt`、`--trace2skill` 以汇总五组结果。

最终文件为 `METHOD/final/skill/`、`METHOD/final/delivered_skill.md`、`METHOD/final/receipt.json`；完整测试评分在 `METHOD/evaluation/baseline/test/result.json`。测试只消费冻结的完整 Skill，不经过 SkillPatch Stage 3，也不回流修改 Skill。再次运行相同命令只恢复缺失测试评分；已有优化目录却没有最终收据时会停止，保留现场，避免隐式从头优化。合法的成功和失败均保留，只有未取得评分的临时执行错误或空输出预算错误最多重试三次。

## SkillOpt epochs 与中断恢复

SkillOpt 上游默认是 4 epochs，适配入口保留默认实验的 1 epoch，并允许
scienceworld baselines --skillopt-epochs 3 或 --skillopt-epochs 5。每个 epoch 覆盖完整的
80 条有效训练任务；仅首次训练 rollout 复用冻结的初始轨迹，其余使用当前 Skill
重新执行。保留上游 48 条独立 val 的接受门控，最终导出 best_skill.md。

旧实验 runs/scienceworld/baselines-20261125-1745 的 SkillOpt 在初始 val 的 26/48 处退出，
当时执行模型用完了 4096 completion tokens，未返回动作。执行模型、prompt、步数和 token
上限保持不变。恢复能力解决续跑与评分保留，无法保证服务端永远返回有效动作。

旧运行绑定了旧代码哈希，也没有新版恢复收据，应在新目录显式复用它的初始 val：
--reuse-initial-validation runs/scienceworld/baselines-20261125-1745。
入口逐条检查任务、原始 Skill、执行配置、模型端点与评分有效性；已评分的成功与失败均复用，
只执行其余未评分任务。新计划记录复用来源和哈希，不修改旧目录。

    .venvs/methods/bin/python -m set_up.cli scienceworld baselines \
      --method skillopt \
      --source-plan runs/scienceworld/20261108-192240-train-pJTJ5L/stage1-gpt56-sol-20261110T094948Z-M2yvuq/plan.json \
      --skillopt-epochs 3 \
      --reuse-initial-validation runs/scienceworld/baselines-20261125-1745 \
      --output runs/scienceworld/skillopt-epochs3-20261126 \
      --prepare-only

移除 --prepare-only 才开始优化和最终测试。把 3 改为 5 时使用另一新目录。
新版运行若在优化中断，可在同一冻结目录使用：
scienceworld baselines --method skillopt --output RUN_ROOT --resume-optimization。
只有最终测试缺评分、且已有 final/receipt.json 时，按原入口恢复即可，无须 --resume-optimization。

恢复会核对训练配置与 Skill、逐 rollout 收据和原始评分哈希，禁止在同一目录改 epoch、
模型或预算；发现不一致会拒绝，并保留原状态。未评分中断单次最多尝试 3 次，随后退出留待显式恢复。
Trace2Skill 保留原版单次成功/失败分析与完整 Skill 演化，没有新增 epoch 循环。

## 取消执行请求的客户端 token 上限

scienceworld baselines --execution-max-tokens 0 会把冻结的执行配置设置为 max_tokens=0；
共享 ChatClient 将省略 API 请求中的 max_tokens，使用服务端默认上限。0 不会作为 API 参数发送。
模型和服务端仍有自身上限，步数、history、temperature 和 timeout 保持原配置。

该参数覆盖实时方法 rollout 与最终测试。共享 80 条初始训练轨迹仍按其原始 4096 配置逐条核验，
在新计划中同时记录 training_source_max_tokens=4096 与 execution_max_tokens=0。
新预算的初始 val 应重新完整执行，不能导入旧预算的 26 条 val；旧运行与评分保持只读。
预算不同的评测保存在独立目录，统一 compare 会检查 execution_digest，拒绝合并为同预算比较。

    .venvs/methods/bin/python -m set_up.cli scienceworld baselines \
      --method skillopt --skillopt-epochs 1 --execution-max-tokens 0 \
      --source-plan runs/scienceworld/20261108-192240-train-pJTJ5L/stage1-gpt56-sol-20261110T094948Z-M2yvuq/plan.json \
      --output runs/scienceworld/skillopt-no-token-cap-20261126 \
      --prepare-only

首次启动移除 --prepare-only。之后只传 --method skillopt --output 同一目录即可读取冻结配置；
优化中断需要额外 --resume-optimization。新目录中的有效成功和失败评分均不重跑。
