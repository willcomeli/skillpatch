# AppWorld on node01

主控程序使用仓库现有的 Python 3.12 环境 `.venvs/methods`。AppWorld 服务使用独立的 Python 3.11 环境 `.venvs/appworld`，安装版本固定为 `appworld==0.1.3.post1`。

安装流程参考 [AppWorld 官方说明](https://github.com/StonyBrookNLP/appworld#-installation)。

## 环境和数据

从仓库根目录执行。完整依赖固定在 `requirements.lock.txt`，AppWorld 数据位于仓库旁的 `../appworld/data/`，不会进入 Git。

```bash
uv venv --python 3.11.18 .venvs/appworld
uv pip install --python .venvs/appworld/bin/python -r configs/appworld/requirements.lock.txt
.venvs/appworld/bin/python -m appworld.cli install
.venvs/appworld/bin/python -m appworld.cli download data --root ../appworld
.venvs/appworld/bin/python -m appworld.cli verify tests --root ../appworld
.venvs/appworld/bin/python -m appworld.cli verify tasks --root ../appworld
```

node01 的 uv 位于 `/home/fengyuyuan/.local/bin/uv`。移动数据或环境后，请修改两份执行配置中的 `data_dir` 和 `server_python`。配置内的相对路径以 TOML 文件所在目录为基准。

官方任务清单已核对为 train 90、dev 57、test_normal 168、test_challenge 417。三组正式比较计划使用同一份 test_normal 清单。

## 配置入口

| 文件 | 用途 |
| --- | --- |
| `execution.toml` | 共享训练轨迹采集配置 |
| `execution.full.toml` | 完整官方 train 实验配置，临时模型请求错误允许重试 2 次 |
| `evolution.toml` | Stage 1–3 的方法 Agent、普通版和 Boundary-Aware 提示词 |
| `optimizer.toml` | AppWorld experiment/smoke 的方法模型和 harness 映射 |
| `appworld.env.example` | 可以提交到 Git 的模型变量样例 |
| `appworld.env` | 本机私有模型连接和凭据，Git 忽略，权限 0600 |
| `../../skills/appworld/initial/SKILL.md` | 新实验共用的初始 Skill |
| `initial_skill.md` | 保留的原始配置副本，兼容历史路径 |
| `train_tasks.json` | 现有官方 train 任务引用 |
| `dev_tasks.json` | 官方 dev 任务引用，仅在需要验证的协议中使用 |
| `test_tasks.json` | 官方 test_normal 任务引用 |

`appworld.env` 的执行和方法模型连接复制自本机 ScienceWorld 的两份环境设置，原文件不修改。模型设置如下。

| 角色 | 模型 | Agent |
| --- | --- | --- |
| 采集、回放、测试 | `deepseek-flash` | Native AppWorldActionAgent |
| SkillPatch Stage 1–3 | `openai/gpt-5.6-sol` | AgentClient / OpenHands |

执行端使用 `EXECUTION_MODEL`、`EXECUTION_API_KEY`、`EXECUTION_BASE_URL`。方法端使用 `METHOD_MODEL`、`METHOD_API_KEY`、`METHOD_BASE_URL`，harness 使用 `SKILLPATCH_HARNESS=openhands`。非空进程环境变量优先于 env 文件。

`evolution.toml` 与 ScienceWorld 使用相同的通用 SkillPatch 提示词。AppWorld 的动作提示词位于 `excutor/appworld_runners/prompts.py`，官方 ReAct 示例位于 `excutor/appworld_runners/appworld_official_react.txt`。

初始 Skill 与 `method/eviskill/skills/appworld_initial.md` 内容完全一致，SHA-256 为 `f25021a67ae7700798b5dad59d301b502852a03cd7b3eea435654ab23a7e3435`。本次安装保留该文件。

## 当前可运行入口

只准备采集计划，不调用模型或启动环境。

```bash
.venvs/methods/bin/python -m set_up.cli appworld collect \
  --config configs/appworld/execution.full.toml \
  --env-file configs/appworld/appworld.env \
  --limit 3 --prepare-only \
  --output runs/appworld/collection-preview
```

正式采集使用相同命令，移除 `--prepare-only`；`--limit 0` 选择完整 train。实际运行时使用新的输出目录。

仅选择普通 SkillPatch 的单轮实验。

```bash
.venvs/methods/bin/python -m set_up.cli appworld experiment \
  --config configs/appworld/execution.full.toml \
  --env-file configs/appworld/appworld.env \
  --optimizer-config configs/appworld/optimizer.toml \
  --methods skillpatch \
  --output runs/appworld/standard
```

单条 Stage 1、Stage 2 和 Stage 3 命令均可传入 `--config configs/appworld/evolution.toml --env-file configs/appworld/appworld.env`。单条 Stage 2 支持 `--induction standard|boundary-aware`。

旧 AppWorld 批量 experiment 包含采集、诊断、普通候选生成和独立候选回放。共享 Stage 1 之后的双策略批量生成、Stage 3 补丁包交付现已接入 appworld evolve；统一三组最终测试与 compare 已接入；来源任务的最终包 replay 仍是单独待接入步骤。历史实验脚本说明见 `scripts/appworld/README.md`。

## 本机安装验证

2026-11-20 已通过官方应用/包测试 1,691 项、官方 train/dev 参考任务环境验证 147/147 项，以及仓库 AppWorld 工程测试 34 项。仓库实际启动服务后，初始化、API 执行和官方评分接口检查通过；采集和单轮实验的准备模式均通过。

报告位于 `runs/appworld/setup-20261120/verification.json`。这些是安装和流程检查，不是模型实验成绩，模型请求数为 0。

技能目录已经整理至 [skills/](../../skills/README.md)，三组实验的步骤和待接入脚本见 [运行计划](../../scripts/appworld/THREE_VARIANTS.md)。可运行的准备检查为 `bash scripts/appworld/preflight.sh OUTPUT`。

单条 Stage 1 可使用 `bash scripts/appworld/diagnose_trajectory.sh --run-dir TASK_JSON --output NEW_DIR --prepare-only` 检查输入，移除准备标志后才调用方法模型；成功轨迹自动跳过。批量共享诊断索引已通过 `appworld diagnose` 接入。

批量 Stage 1 使用 bash scripts/appworld/diagnose_trajectories.sh --trajectory-manifest MANIFEST --output DIR --workers 2；它会验证原训练存档、Skill 锚点和证据引用后发布共享 issues.json，不启动 Stage 2/3。

## 共享 Stage 1 之后的 Stage 2 / Stage 3

AppWorld 和 ScienceWorld 复用 method/skillpatch 下相同的批量生成及整合实现。数据集入口为 set_up/appworld_evolution.py，普通版和 Boundary-Aware 均读取同一个已验证的 issues.json。每组输出须使用独立目录。

~~~bash
bash scripts/appworld/evolve.sh \
  --issues runs/appworld/YOUR_RUN/stage1/issues.json \
  --induction standard \
  --stop-after stage2 \
  --workers 2 \
  --output runs/appworld/YOUR_RUN/standard

bash scripts/appworld/evolve.sh \
  --issues runs/appworld/YOUR_RUN/stage1/issues.json \
  --induction boundary-aware \
  --stop-after stage2 \
  --workers 2 \
  --output runs/appworld/YOUR_RUN/boundary-aware
~~~

YOUR_RUN 替换为实际运行目录。脚本只转发到统一 CLI，不包含额外方法逻辑。默认配置为 configs/appworld/evolution.toml，私有连接为 configs/appworld/appworld.env；覆盖参数为 --evolution-config 和 --evolution-env-file（也支持 --env-file）。

加 --prepare-only 可验证全部训练存档、诊断及提示词并冻结 plan.json，不请求模型。正常执行写入 result.json、stage2/issue-NNNN/attempt-NNNN/ 和 stage2/candidates.json。候选索引只包含 generated 的最终补丁；unpatchable 和 insufficient_evidence 保留在对应 attempt 中，不生成候选。

--stop-after 默认是 stage3：同一个输出目录下把参数改为 --stop-after stage3，可以复用已完成 Stage 2 并继续整合，输出 stage3/candidate_skill 和 bundle_receipt.json。两种格式使用同一整合流程，Skill key 为 appworld_initial。

重复命令复用有效结果，只为失败或未完成的 issue 新建 attempt。输入、模型或提示词改变会拒绝复用。整个 evolve 不执行来源回放、dev 或 test；它不会调用旧 appworld experiment 的“诊断后立即逐候选回放”流程。

共享 replay_sources 保留所有有效失败任务，即使其中某任务的诊断没有可支持的 anchor。两种方法的候选数可以不同，后续回放任务集合必须相同。

## Stage 3 与三组正式测试

已完成共享 train / Stage 1 / Stage 2 后，可用同一个运行根目录继续。脚本只调用统一 CLI，运行范围为两组 Stage 3 及 Vanilla、普通版、Boundary-Aware 的 test_normal。

~~~bash
bash scripts/appworld/evaluate_three_variants.sh runs/appworld/YOUR_RUN --prepare-only
bash scripts/appworld/evaluate_three_variants.sh runs/appworld/YOUR_RUN
~~~

准备模式要求两组 Stage 3 已完成，以便校验真实的最终包；不会调用模型。正式模式对缺少最终包的两组调用 appworld evolve --stop-after stage3，然后并行调用三次 appworld evaluate。已存在的最终包直接复用。此脚本从已完成的 Stage 2 开始，不重新采集训练或诊断。

评测默认读取 configs/appworld/test_tasks.json，要求与官方 test_normal 完整顺序一致（168 条），并检查 train/dev 的任务和场景不重叠。只读取 dev 的身份清单核验隔离，不执行 dev。

执行模型、端点、温度、max_tokens、max_steps、历史长度、请求重试和随机种子，均来自 train/trajectory_manifest.json 绑定的原始执行配置。三组只改变 Skill 交付内容和运行隔离位置，服务起始端口为 24800、25000、25200。最终包支持普通 schema 1 和 Note/Example schema 2。

单组入口如下；不传 --stage3-run 即为 Vanilla。

~~~bash
bash scripts/appworld/evaluate.sh \
  --trajectory-manifest runs/appworld/YOUR_RUN/train/trajectory_manifest.json \
  --stage3-run runs/appworld/YOUR_RUN/boundary-aware/stage3 \
  --server-port-start 25200 \
  --output runs/appworld/YOUR_RUN/boundary-aware/evaluation
~~~

评测读取最终整合包，不拼接全部 Stage 2 候选。每条任务检查精确 Skill 正文、补丁 digest、官方二元成功分数，以及实际执行配置。每条有效评分写入 tasks/TASK_ID/verified.json；普通任务失败也是有效评分，恢复时直接复用。模型/环境瞬时错误在无有效评分时最多尝试 3 次，保留全部 attempt；缺失或无效反馈不会伪装成 0 分。

各组进度为 VARIANT/evaluation/result.json，完整逐任务列表为 tasks.json，日志为 VARIANT/evaluation.log。正常任务已评分后，中断再执行同一命令只补缺失项。每组和整组都有文件锁，服务器可用 tmux 保持运行。

三组结束后脚本自动调用下面的配对比较。它要求任务、原始 Skill、执行模型、端点、预算和执行器版本一致，结果写入 comparison.json。覆盖不足时标记 incomplete，不宣布完整实验完成。

~~~bash
.venvs/methods/bin/python -m set_up.cli appworld compare \
  --vanilla runs/appworld/YOUR_RUN/vanilla/evaluation \
  --standard runs/appworld/YOUR_RUN/standard/evaluation \
  --boundary-aware runs/appworld/YOUR_RUN/boundary-aware/evaluation \
  --output runs/appworld/YOUR_RUN/comparison.json
~~~

实现划分：
- set_up/appworld_evaluation_inputs.py：最终包及来源绑定、测试分集、输入冻结、官方评分和任务 receipt 校验。
- set_up/appworld_evaluation.py：测试编排、缺失任务恢复、进度及配对汇总。
- scripts/appworld/evaluate.sh：单组 CLI 转发。
- scripts/appworld/evaluate_three_variants.sh：两组 Stage 3 与三组测试的 shell 编排。
- set_up/cli.py：注册 evaluate / compare；原 evaluate --training ... --experiment ... 参数继续转交旧入口。

这条最终测试链路不要求先运行独立候选 replay。最终包的来源任务 replay 仍是单独步骤；其任务集合应继续使用共享索引中的 replay_sources，不能按候选或测试结果筛选。
