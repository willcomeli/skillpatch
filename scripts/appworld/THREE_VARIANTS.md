# AppWorld 三组实验运行计划

本页的三组为 Vanilla Skill、普通 SkillPatch、Boundary-Aware SkillPatch。现有 appworld experiment 的默认方法列表是 Trace2Skill、SkillOpt、SkillPatch；本轮明确不使用该默认列表。

## 已经准备好的内容

- 主控 Python 3.12 与独立 AppWorld 0.1.3.post1 服务环境已安装、验证。
- train 90、dev 57、test_normal 168、test_challenge 417 已下载并核对。当前比较使用 train 与 test_normal，不运行 dev 验证。
- 新实验读取 skills/appworld/initial/SKILL.md，来源和内容与原始 EviSkill 文件一致。
- configs/appworld/appworld.env 复用 ScienceWorld 的执行模型 deepseek-flash、方法模型 openai/gpt-5.6-sol 和对应连接，harness 为 OpenHands。
- configs/appworld/evolution.toml 已管理 Stage 1–3 以及 Boundary-Aware 的 Inductor、Proposer、Consolidation 提示词。
- 通用 Stage 2、Stage 3 和底层 sidecar 交付已经具备两种补丁格式。

## 实验步骤

| 步骤 | 输入与输出 | 当前状态 |
| --- | --- | --- |
| 1. 预检查 | 检查数据、初始 Skill、模型配置；准备 train、普通版与 Vanilla test 计划 | preflight.sh 已实现 |
| 2. 采集共享训练轨迹 | 同一执行配置和初始 Skill，运行 train 90；生成 trajectory_manifest.json | appworld collect 已实现 |
| 3. Stage 1 共享诊断 | 读取失败训练轨迹，验证 report 的 anchor/evidence；冻结 issues.json 和来源任务集合 | 单任务和批量 appworld diagnose 已实现，索引发布前强制校验 |
| 4. Stage 2 + Stage 3 | 普通与 Boundary-Aware 从同一 issues.json 生成候选，分别整合、冻结最终技能包 | appworld evolve / evolve.sh 已接入，共用方法批处理；可停在 Stage 2 |
| 5. 来源任务回放 | 两组最终整合包回放同一批来源任务；原分数复用初始训练存档 | 独立普通候选回放已有，最终包回放和 Note/Example 支持待接入 |
| 6. 正式测试 | 三组分别运行同一 test_normal 168；固定执行模型、预算和任务清单 | appworld evaluate 已支持原 Skill/两种最终包、逐任务续跑；evaluate_three_variants.sh 已接入 |
| 7. 比较和归档 | 配对汇总三个方法，导出 AppWorld 版本到 skills/ | appworld compare 已接入完整任务配对；通用技能导出器已有，已评测版本可随后归档 |

回放不能按某方法生成了哪些候选而分别挑任务。应从共享问题索引预先冻结同一批来源任务；回放使用最终整合包，测试反馈不参与优化。test_normal 三组合计 504 次任务执行，来源任务回放数量要等 train 与 Stage 1 完成后才能确定。

## 当前可以执行的命令

以下预检查只写计划，不连接模型或启动环境服务。输出目录须为新目录。

~~~bash
bash scripts/appworld/preflight.sh runs/appworld/three-variants-preflight
~~~

正式采集命令如下。它会真实执行训练任务并调用执行模型。

~~~bash
.venvs/methods/bin/python -m set_up.cli appworld collect \
  --config configs/appworld/execution.full.toml \
  --env-file configs/appworld/appworld.env \
  --limit 0 \
  --output runs/appworld/three-variants/train
~~~

完成后共享清单为 runs/appworld/three-variants/train/trajectory_manifest.json。若需要先做小规模连通检查，可改成 --limit 3 并使用独立目录；小样本清单不能当作完整 train 实验。

## 还需要写哪些代码

批量 Stage 1 位于 appworld_patching.py，Stage 2–3 入口位于 appworld_evolution.py。方法批处理位于 method/skillpatch；最终包测试、配对比较与 evaluate_three_variants.sh 也已实现；从采集开始的全流程总控可继续编排现有 CLI。

| 文件 | 需要实现的职责 |
| --- | --- |
| set_up/appworld_patching.py（已实现） | Stage 1 诊断，输出经过校验的共享 issues.json |
| set_up/appworld_evolution.py、scripts/appworld/evolve.sh（已实现） | 两策略共用 Stage 1，校验来源后调用方法目录的 Stage 2/3 批处理；支持准备、停在 Stage 2、恢复和继续整合 |
| set_up/appworld_evaluation.py、appworld_evaluation_inputs.py（已实现） | 消费最终包，统一三组 test / compare，校验官方评分和实际 Skill 交付，支持缺失任务恢复；来源 replay 另行接入 |
| scripts/appworld/evaluate_three_variants.sh（已实现） | 从已有共享 Stage 2 继续两组 Stage 3 与三组 test / compare，使用独立输出、端口和文件锁 |
| set_up/cli.py、set_up/appworld_experiments.py（修改） | 批量 diagnose/evolve 已注册，evaluate/compare 与最终包参数已接入，保留旧训练参数，保留已有命令兼容；不要用只替换 --methods 列表的方式假装 Boundary-Aware 已接通 |
| method/skillpatch/patch_validation/appworld_patch_validation/pipeline.py（修改） | 保留原文、quote 和摘要校验，支持 NoteExamplePatch 与 sidecar schema 2；当前 load_source/render_candidate 明确只接受普通 SkillPatch |
| set_up/appworld_patch_test.py（保留旧模式） | --training/--experiment 继续转发旧协议；最终包测试交给新的 appworld_evaluation.py，避免混淆两种输入 |

ScienceWorld 批量工作流中的可复用部分可提取为共享函数，保留其现有入口。AppWorld 的任务身份、清单、评分与环境生命周期仍走 AppWorld 适配层。

## 正式总控脚本应怎样组织

以下是待实现的编排顺序，不是当前可执行的完整脚本。当前 CLI 已提供 AppWorld collect/diagnose/evolve/evaluate/compare。下列完整流程仍可继续组装；本轮的 evaluate_three_variants.sh 已覆盖 Stage 3、三组 test 与 compare。

~~~text
run_three_variants.sh OUTPUT
  collect 90 train                         采集一次，或复用完整清单
  diagnose                                 两种补丁策略共享 Stage 1
  evaluate vanilla --phase test             168 个任务
  evolve --induction standard               Stage 2 + Stage 3
  evaluate standard --phase both            来源回放 + 168 test
  evolve --induction boundary-aware         Stage 2 + Stage 3
  evaluate boundary-aware --phase both      同一来源回放 + 同一 168 test
  compare                                  核验任务与执行配置一致后配对比较
  export-skills                            归档已冻结的版本与结果
~~~

先顺序跑通。随后可以并行各组测试，但需分别分配服务端口、runtime 目录和输出目录；每组只允许一个写入进程。长期运行可使用 tmux，任务断点与重试仍由 Python 工作流管理。

AppWorld 的完整三组链路在上述接口接通、通过模拟测试与少量真实任务连通检查后，再启动全量实验。详细安装与配置见 configs/appworld/README.md；技能目录见 skills/README.md。

## 单条 Stage 1 输入检查与诊断

`diagnose_trajectory.sh` 固定使用本数据集的 evolution.toml 和 appworld.env，转发到统一 CLI 的 stage1。输入必须是已完成的单任务原生结果 JSON。输出目录应放在 train/execution/ 外，使用全新目录。

~~~bash
bash scripts/appworld/diagnose_trajectory.sh \
  --run-dir runs/appworld/YOUR_RUN/train/execution/tasks/task_000001.json \
  --output runs/appworld/YOUR_RUN/stage1/task_000001 \
  --prepare-only
~~~

上述 YOUR_RUN 是待替换的运行目录。移除 `--prepare-only` 才会对有效失败轨迹调用方法模型；成功任务正常跳过。该入口只处理一条轨迹，不启动 Stage 2/3。

当前 run_discovery 保存原始诊断报告，状态包含 `report_validation=disabled`。新批量入口会调用 `load_diagnosis` 完成目标、证据引用和摘要校验后才发布共享索引。单任务 `completed` 不能替代这一步校验。

## 批量 Stage 1 诊断和定位

~~~bash
bash scripts/appworld/diagnose_trajectories.sh \
  --trajectory-manifest runs/appworld/YOUR_RUN/train/trajectory_manifest.json \
  --output runs/appworld/YOUR_RUN/stage1 \
  --workers 2
~~~

该脚本调用统一 CLI 的 appworld diagnose，默认读取 configs/appworld/evolution.toml 和 configs/appworld/appworld.env。它只运行 Stage 1，跳过成功轨迹。可加 --prepare-only 检查全部失败轨迹输入。

输出包含 plan.json、input/ 的冻结配置和清单、各任务 tasks/TASK_ID/attempt-NNNN/ 下的 context/report，以及进度 result.json。全部报告通过目标和证据校验后，发布 issues.json；无效报告保留原文但不会进入索引。

重复同一命令复用有效报告，为失败或无效任务创建新尝试。已发布的索引不允许覆盖更改；需要重新诊断时使用新目录。issues.json 的 replay_sources 固定为本批有效失败轨迹，供后续两种补丁策略共用。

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
