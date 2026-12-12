# SkillPatch 方法代码

本目录保存与数据集无关的诊断、补丁生成和整合实现。命令行解析、任务分集及来源轨迹校验位于 set_up；执行环境和评分位于 excutor。

~~~text
set_up/cli.py
  ├─ scienceworld → set_up/scienceworld_evolution.py
  └─ appworld     → set_up/appworld_patching.py   (Stage 1)
                    set_up/appworld_evolution.py (Stage 2–3)
                          │
                          ▼
patch_generation/batch.py → patch_generation/pipeline.py::run_stage2
  ├─ standard: 一次生成会话 → when_to_use + how_to_interpret
  └─ boundary-aware: boundary_aware_patch_induction/pipeline.py
       INITIALIZE p0 → 提出 INV/CON → REVISE → note + example
                          │
                          ▼
                   stage2/candidates.json
                          │
                          ▼
patch_consolidation/batch.py → 按原始 Skill anchor 分组
  ├─ 单候选直接保留
  └─ 多候选调用 patch_consolidation/pipeline.py::run_consolidation
                          │
                          ▼
                   stage3/candidate_skill/
~~~

- patch_generation/pipeline.py 处理一条已定位 issue；batch.py 管理多条 issue 的并发、恢复、来源校验和候选索引。任务键为 (task_id, issue_id)，因为 issue ID 仅在单份诊断报告内唯一。
- Boundary-Aware 的边界案例由方法模型提出，不执行额外环境 rollout。初始化补丁和边界案例属于中间结果，candidates.json 只索引最终候选。
- patch_consolidation/batch.py 接收数据集入口传入的 skill_key，不包含 ScienceWorld 或 AppWorld 专用逻辑。
- artifacts.py 只负责不可覆盖的 JSON 记录和 attempt 编号。每次失败尝试保留原始产物；恢复时复用有效终态，不改变原诊断与轨迹。
- Agent 调用复用 harness.agent_client.AgentClient。提示词和模型由 configs/DATASET/evolution.toml 管理；私有模型连接通过各数据集 env 文件传入。

两个数据集的 evolve 默认执行 Stage 2 + Stage 3；--stop-after stage2 只生成候选，--prepare-only 只校验来源和冻结计划。对同一目录恢复时必须保持输入、模型和提示词一致。生成与整合不会启动 replay 或 test。
