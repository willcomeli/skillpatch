# SkillPatch 工程技术实现方案

> **核心设计不变量（Core Invariant）：** 原始 Skill 文本只读冻结（Immutable），任何演进流程均不得修改原始条款正文；所有 Patch 作为独立元数据层存储，仅在执行渲染阶段非侵入式挂载到对应条款下方。

---

## 1. 模块架构与目录结构

将 SkillPatch 实现为一个与具体 Agent/Benchmark 解耦的独立 Python 包，通过抽象接口注入 LLM、Embedding 和环境执行器：

```text
skillpatch/
├── config.py          # 全局超参数配置
├── schemas.py         # 核心数据结构 (Pydantic v2)
├── interfaces.py      # 外部依赖抽象接口 (LLMClient, EmbeddingClient, TaskExecutor)
├── parser.py          # Skill 文档原子条款切分与只读校验
├── renderer.py        # 非侵入式 Patch 渲染器 (核心文本 + 挂载补丁)
├── localization.py    # 模块一：Cross-Rollout Patch Localization
├── patching.py        # 模块二：Patching Contextual Clarification
├── calibration.py     # 模块三：Contrastive Scope Calibration (含冲突与回归门控)
├── prompts.py         # 所有 LLM 调用的系统提示词与 JSON Schema 约束
├── store.py           # Skill / Trace / Patch 持久化与版本管理
└── pipeline.py        # 端到端主控编排流程
```

---

## 2. 核心数据结构与抽象接口

### 2.1 数据模型 (`schemas.py`)

统一使用 Pydantic v2 保证 LLM 结构化输出的强校验：

```python
from typing import List, Literal, Optional, Tuple
from pydantic import BaseModel, Field


class SkillClause(BaseModel):
    clause_id: str          # 稳定 ID，如 "c_01", "c_02"
    index: int
    section: str            # 所属章节标题
    text: str               # 原始条款文本（严禁修改）


class SkillDocument(BaseModel):
    skill_id: str
    raw_text: str           # 完整原始 Markdown
    clauses: List[SkillClause]
    checksum: str           # raw_text 的 SHA256，用于断言核心内容未被篡改


class TrajectoryStep(BaseModel):
    step_idx: int
    thought: Optional[str] = None
    action: str             # 工具名及参数字符串
    observation: str        # 环境返回结果（实现时需支持截断以控制 token）


class RolloutTrace(BaseModel):
    trace_id: str
    task_id: str
    skill_id: str
    task_query: str
    steps: List[TrajectoryStep]
    tool_sequence: List[str]
    success: bool
    error_summary: Optional[str] = None


class DivergenceSnippet(BaseModel):
    fail_trace_id: str
    succ_trace_id: Optional[str] = None   # 冷启动无成功轨迹时为 None
    anchor_clause_id: str
    fail_step_range: Tuple[int, int]
    succ_step_range: Optional[Tuple[int, int]] = None
    fail_excerpt: str                     # 截取的关键错误执行片段
    succ_excerpt: Optional[str] = None    # 截取的对照成功执行片段
    observed_gap: str                     # 定位出的具体场景/理解差异
    confidence: float = Field(ge=0.0, le=1.0)


class AnchorEvidenceBundle(BaseModel):
    skill_id: str
    anchor_clause_id: str
    anchor_text: str
    snippets: List[DivergenceSnippet]
    fail_task_ids: List[str]
    contrastive_succ_task_ids: List[str]  # 直接透传给模块三作为近邻反例


class SkillPatch(BaseModel):
    patch_id: str
    skill_id: str
    anchor_clause_id: str
    trigger_scope: str                    # 何时触发（具体场景条件）
    clarification: str                    # 具体操作解释与消歧说明
    exclusion_note: Optional[str] = None  # 何时不触发（防误伤边界说明）
    version: int = 1
    status: Literal["candidate", "calibrated", "active", "rejected"] = "candidate"
    provenance_task_ids: List[str] = Field(default_factory=list)
```

### 2.2 外部依赖接口 (`interfaces.py`)

```python
from typing import List, Protocol, Type, TypeVar
import numpy as np
from pydantic import BaseModel
from .schemas import RolloutTrace

T = TypeVar("T", bound=BaseModel)


class LLMClient(Protocol):
    def complete_structured(
        self,
        system_prompt: str,
        user_prompt: str,
        response_model: Type[T],
        temperature: float = 0.0,
    ) -> T:
        """强制返回符合 Pydantic response_model 的结构化对象，内置 JSON 解析重试。"""
        ...


class EmbeddingClient(Protocol):
    def embed(self, texts: List[str]) -> np.ndarray:
        """返回 shape=(len(texts), dim) 的 L2 归一化向量。"""
        ...


class TaskExecutor(Protocol):
    def run_task(self, task_id: str, rendered_skill: str) -> RolloutTrace:
        """使用渲染后的 Skill 文本在真实环境中执行指定任务，返回新轨迹。"""
        ...
```

---

## 3. 前置基础设施：解析器与非侵入式渲染器

### 3.1 条款解析 (`parser.py`)

* **切分规则：** 将原始 Skill 的 Markdown 文本按显式结构（编号列表 `1.`, `2.`、无序列表 `-`/`*`、或独立指令段落）确定性切分为原子条款 `SkillClause`，保留原始行号/偏移量信息以便无损重建。
* **只读保护：** 计算 `sha256(raw_text)` 写入 `SkillDocument.checksum`。全流程任何模块均不得修改 `SkillDocument` 内的 `raw_text` 或 `clauses[i].text`。

### 3.2 非侵入式渲染 (`renderer.py`)

* **核心函数：** `render_skill_with_patches(skill: SkillDocument, patches: List[SkillPatch]) -> str`
* **渲染逻辑：**
  1. 过滤出当前需要挂载的补丁（`status == "active"` 或正在测试的候选补丁），按 `anchor_clause_id` 分组。
  2. 逐条输出原始 `clause.text`（一字不改）；若该 `clause_id` 下存在补丁，紧跟其后插入标准化缩进说明块：

```markdown
[Original Clause Text Verbatim]
  > **[Usage Clarification]**
  > - **When applicable:** {patch.trigger_scope}
  > - **Guidance:** {patch.clarification}
  > - **Do not apply when:** {patch.exclusion_note}
```

  3. 渲染后执行断言校验：剥离所有 `> **[Usage Clarification]**` 块后，剩余文本必须与 `skill.raw_text` 的 `checksum` 严格一致。

---

## 4. 三大核心模块实现细节

### 4.1 模块一：Cross-Rollout Patch Localization (`localization.py`)

**目标：** 只负责定位“哪一条指令需要澄清”并打包正反对比证据，**不生成任何补丁文本**。

#### Step 1.1 相似成功轨迹检索 (`retrieve_similar_successes`)

* **输入：** 失败轨迹 `fail_trace`、同 Skill 的成功轨迹池 `succ_pool: List[RolloutTrace]`、`top_k`（默认 `3`）。
* **冷启动处理：** 若 `succ_pool` 为空，返回空列表 `[]`，后续走单轨迹回退归因。
* **混合相似度排序（无需全量扫 LLM，保障可扩展性）：**
  1. **语义相似度 $s_{\text{sem}}$：** 用 `EmbeddingClient` 计算 `fail_trace.task_query` 与每条 `succ.task_query` 的余弦相似度。
  2. **行为结构相似度 $s_{\text{tool}}$：** 计算双方 `tool_sequence` 的 Jaccard 相似度（或最长公共子序列比例），确保两者在技能内走过相近的执行路径。
  3. **综合得分：** $s = \alpha \cdot s_{\text{sem}} + (1 - \alpha) \cdot s_{\text{tool}}$（默认 $\alpha = 0.7$）。
  4. 取 Top-$M$（如 $M=6$）粗排结果；若 `config.enable_llm_rerank=True`，再由 LLM 根据初始状态和前几步工具调用精选出 Top-$k$。

#### Step 1.2 步骤级对齐与对比归因 (`attribute_divergence`)

* **输入：** `skill.clauses`、`fail_trace`、检索出的 `top_k_succ_traces`。
* **轨迹压缩（防超长上下文）：** 对单条轨迹每步的 `observation` 截断至 `max_obs_chars`（如 `600` 字符），保留完整的 `step_idx`、`thought` 和 `action`。
* **LLM 结构化输出契约 (`AttributionResult`)：**

```python
class AttributionResult(BaseModel):
    is_execution_slip: bool           # True 表示纯偶发手滑/环境超时/拼写错，非技能理解偏差
    slip_reason: Optional[str]
    anchor_clause_id: Optional[str]   # 必须是 skill.clauses 中合法的 clause_id
    fail_step_range: Tuple[int, int]  # 失败轨迹中首次发生偏离的步骤窗口 [start, end]
    best_succ_trace_id: Optional[str] # 最具对照价值的成功轨迹 ID
    succ_step_range: Optional[Tuple[int, int]]
    observed_gap: str                 # 对比双方后提炼出的场景与理解差异（1-2句话）
    confidence: float
```

* **拒识过滤：** 若 `is_execution_slip == True` 或 `anchor_clause_id` 不合法或 `confidence < config.min_attr_confidence`（默认 `0.6`），直接丢弃该次归因。
* **片段截取：** 按返回的 `fail_step_range` / `succ_step_range`（前后各扩 1 步作为局部上下文）从原轨迹中提取 `fail_excerpt` 和 `succ_excerpt`，构造 `DivergenceSnippet`。

#### Step 1.3 锚点级跨轨迹证据聚合 (`aggregate_by_anchor`)

* **输入：** 技能 $S$ 下所有失败轨迹产出的 `List[DivergenceSnippet]`、对应的检索成功任务映射。
* **聚合逻辑：**
  1. 按 `anchor_clause_id` 对所有 `DivergenceSnippet` 分组。
  2. **频次与置信度门控：**
     * 若某锚点聚集的独立失败任务数 $\ge \text{min\_support}$（默认 `2`），直接入选；
     * 若样本池较小（总失败数小于 `config.small_sample_threshold`，如 `4` 条）或 `min_support == 1`，允许单条高置信度（`confidence >= 0.85`）的锚点入选，避免小数据集漏召回。
  3. **多模式子聚类（防同一锚点混入互不相关的错误）：** 若同一锚点下 `snippets` 超过 1 条，对各条 `observed_gap` 计算 Embedding 相似度做连通分量/层次聚类（阈值 `0.75`），每个聚类输出一个独立的 `AnchorEvidenceBundle`（单包最多保留按置信度排序的 Top-5 条片段）。
  4. **透传正反任务 ID：** 将该聚类涉及的所有 `fail_task_ids`（去重）和它们检索出的 `contrastive_succ_task_ids`（按相似度汇总取 Top-5 去重）写入 `AnchorEvidenceBundle`，供模块三直接使用。

---

### 4.2 模块二：Patching Contextual Clarification (`patching.py`)

**目标：** 基于模块一的局部证据包，在不改动核心条款的前提下，生成或整合结构化情境说明补丁。

#### Step 2.1 情境差诱导与补丁生成 (`synthesize_patch`)

* **输入：** `AnchorEvidenceBundle`、`existing_anchor_patches: List[SkillPatch]`（该锚点上已有的 `active` 补丁）。
* **核心 Prompt 约束：**
  * **严禁改写原始条款：** 明确告知 LLM，原始条款 `anchor_text` 不可修改，生成内容将作为附注展示在其下方。
  * **聚焦正反片段差异：** 要求对比 `fail_excerpt` 与 `succ_excerpt`，只解释在什么具体语境下容易误解原有条款、该如何正确操作，以及哪些常见成功场景不应受此说明干扰。
  * **补丁层整合检查：** 若 `existing_anchor_patches` 非空，要求 LLM 先判断新问题是否与已有某条补丁高度重叠：
    * `action="create_new"`：生成一条独立新补丁；
    * `action="merge_with_existing"`：指定 `target_patch_id`，在补丁层内部修订合并为新版本（仍不动原始 Skill 正文）。
* **LLM 结构化输出契约 (`PatchSynthesisOutput`)：**

```python
class PatchSynthesisOutput(BaseModel):
    action: Literal["create_new", "merge_with_existing"]
    target_patch_id: Optional[str] = None
    trigger_scope: str       # 简洁、可判定的场景触发条件（不超过 35 词）
    clarification: str       # 具体的操作澄清与消歧说明（不超过 60 词）
    exclusion_note: str      # 明确排除的相似正常场景（不超过 35 词）
```

* **输出：** 状态为 `"candidate"` 的 `SkillPatch` 对象（若为 merge，则版本号 `+1` 并在验证通过前暂不覆盖原 `active` 补丁）。

---

### 4.3 模块三：Contrastive Scope Calibration (`calibration.py`)

**目标：** 利用真实环境执行反馈，迭代校准补丁的适用范围松紧度，最终通过全局冲突检测与回归门控决定去留。

#### Step 3.1 局部对比测试集构建 (`build_contrastive_suite`)

* **正例集 $\mathcal{T}_{\text{pos}}$：** 从 `bundle.fail_task_ids` 取最多 `config.max_local_pos`（默认 `3`）个失败任务。
* **近邻反例集 $\mathcal{T}_{\text{neg}}$：** 从 `bundle.contrastive_succ_task_ids` 取最多 `config.max_local_neg`（默认 `3`）个此前做对的相似任务。

#### Step 3.2 真实执行反馈迭代校准循环 (`calibrate_patch_scope`)

最多运行 `config.max_calib_iters`（默认 `3`）轮：

```python
best_patch = None
best_score = -float("inf")

current_patch = candidate_patch
for it in range(config.max_calib_iters):
    # 1. 构造临时补丁集合（如为 merge 模式，用 current_patch 临时替换 target_patch_id）
    temp_patches = build_temp_patch_set(active_patches, current_patch)
    rendered_skill = render_skill_with_patches(skill, temp_patches)

    # 2. 在真实环境中并行/顺序执行局部正反例
    pos_traces = [executor.run_task(tid, rendered_skill) for tid in T_pos]
    neg_traces = [executor.run_task(tid, rendered_skill) for tid in T_neg]

    pos_fixed = [t for t in pos_traces if t.success]
    pos_still_failed = [t for t in pos_traces if not t.success]
    neg_regressed = [t for t in neg_traces if not t.success]

    # 3. 计算当前版本综合得分（强惩罚反例退化）
    pos_rate = len(pos_fixed) / max(len(pos_traces), 1)
    neg_reg_rate = len(neg_regressed) / max(len(neg_traces), 1)
    score = pos_rate - config.regression_penalty * neg_reg_rate  # 默认 penalty = 2.0

    if len(pos_fixed) > 0 and score > best_score:
        best_score = score
        best_patch = current_patch.model_copy(deep=True)

    # 4. 收敛条件：修复所有正例且近邻反例零退化
    if len(pos_still_failed) == 0 and len(neg_regressed) == 0:
        break

    # 5. 按失败方向选择定向精炼模式（最后一轮不再调用 LLM 精炼）
    if it < config.max_calib_iters - 1:
        if len(neg_regressed) > 0:
            # 优先级最高：出现误伤 -> 收紧 trigger_scope，强化 exclusion_note
            mode = "tighten_scope"
        else:
            # 正例未修好且无误伤 -> 细化 clarification 或适当放宽 trigger_scope
            mode = "clarify_or_broaden"

        current_patch = refine_patch_with_feedback(
            llm=llm,
            skill_clause=anchor_text,
            patch=current_patch,
            mode=mode,
            pos_failed_traces=pos_still_failed,
            neg_regressed_traces=neg_regressed,
        )
```

* **提前淘汰：** 若循环结束后 `best_patch is None`（从未修好过任何正例）或 `best_patch` 在局部近邻反例上仍有退化，直接标记为 `"rejected"` 并退出，省去后续全局回归开销。

#### Step 3.3 全局冲突检测与回归门控 (`verify_and_gate`)

对通过局部校准的 `best_patch` 执行两道最终关口：

1. **多补丁语义冲突检测 (`check_patch_conflicts`)：**
   * 将 `best_patch` 与该 Skill 当前所有 `active_patches` 一并交给 LLM，检查是否存在：
     * 触发条件重叠但操作指导相互矛盾（Direct Contradiction）；
     * 与已有补丁语义冗余重复（Redundancy）。
   * 若检测到矛盾，允许最多 `1` 次自动消解（调 LLM 进一步界定 `best_patch` 的 `trigger_scope` / `exclusion_note` 以消除重叠），随后在 $\mathcal{T}_{\text{pos}} \cup \mathcal{T}_{\text{neg}}$ 上复验；仍冲突则直接 `"rejected"`。
2. **全局历史成功任务回归测试 (`run_global_regression_gate`)：**
   * 从历史成功池 $\mathcal{D}^+_S$ 中剔除已在局部测试过的 $\mathcal{T}_{\text{neg}}$，构建全局回归集 $\mathcal{R}_S$（全量测试，或当规模大于 `config.max_global_reg_tasks` 如 `20` 时，按任务多样性分层抽样）。
   * 渲染加入 `best_patch` 后的完整 Skill，逐一执行 $\mathcal{R}_S$。
   * **准入策略（严格防退化）：**
     * 默认仅当 `global_regressions <= config.max_regression_tolerance`（默认 `0`）时，将 `best_patch.status` 置为 `"active"` 并写入 `PatchStore`，同时更新相关任务的最新轨迹进入 $\mathcal{D}^+_S$；
     * 否则丢弃该补丁（`status="rejected"`），保留原状态不变。

---

## 5. 端到端主流程编排 (`pipeline.py`)

单轮 Skill 演进主函数 `evolve_skill_with_patches(skill_id: str)` 执行顺序如下：

1. **加载状态：** 读取冻结的 `SkillDocument`、当前所有 `active` 补丁、该 Skill 的历史成功轨迹池 $\mathcal{D}^+_S$ 与待处理失败轨迹集 $\mathcal{D}^-_S$。
2. **模块一（定位）：** 对每条 $\tau^- \in \mathcal{D}^-_S$ 检索 Top-$k$ 相似成功轨迹并做步骤级对比归因；按锚点聚类过滤，产出有序的 `List[AnchorEvidenceBundle]`（按覆盖的失败任务数降序排列，优先修高频痛点）。
3. **模块二 + 模块三（逐锚点顺序挂载与验证）：**

```python
for bundle in evidence_bundles:
    # 模块二：生成候选情境说明补丁
    anchor_patches = store.get_active_patches(skill_id, bundle.anchor_clause_id)
    candidate = synthesize_patch(llm, bundle, anchor_patches)

    # 模块三 A：局部对比范围校准
    calibrated = calibrate_patch_scope(
        llm, executor, skill, store.get_active_patches(skill_id), candidate, bundle
    )
    if calibrated is None:
        store.log_rejected(candidate, reason="failed_local_calibration")
        continue

    # 模块三 B：全局冲突检测 + 回归门控
    accepted, reason = verify_and_gate(
        llm, executor, skill, store.get_active_patches(skill_id), calibrated, bundle, succ_pool
    )
    if accepted:
        store.commit_patch(calibrated)
    else:
        store.log_rejected(calibrated, reason=reason)
```

> **串行提交约束：** 采用逐条串行验证提交（而非批量盲目合并），确保每一条新入库的补丁都是在最新 `active_patches` 集合上通过冲突检测和回归验证的。

---

## 6. 关键超参数默认配置 (`config.py`)

| 参数名 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `top_k_similar_success` | `3` | 模块一每条失败轨迹检索的相似成功轨迹数 |
| `retrieval_alpha` | `0.7` | 语义相似度与工具序列相似度的加权系数 |
| `min_attr_confidence` | `0.6` | 步骤归因的最低置信度阈值 |
| `min_anchor_support` | `2` | 锚点触发补丁的最小失败任务数（小样本下可降为 `1`） |
| `gap_cluster_threshold` | `0.75` | 同锚点下失败差异向量的聚类余弦阈值 |
| `max_local_pos` / `max_local_neg` | `3` / `3` | 模块三局部迭代校准使用的正/反例任务上限 |
| `max_calib_iters` | `3` | 模块三范围校准最大迭代轮次 |
| `regression_penalty` | `2.0` | 局部校准打分时对反例退化的惩罚权重 |
| `max_global_reg_tasks` | `20` | 全局回归门控最大抽样任务数（全量小于此值则全跑） |
| `max_regression_tolerance` | `0` | 全局回归门控允许退化的最大任务数（严格零退化为 `0`） |

---

## 7. Prompt 设计要点与验收测试清单

### 7.1 Prompt 工程硬性约束 (`prompts.py`)

* **归因 Prompt（模块一）：** 明确提供编号后的全部 Skill 条款列表；强制要求 LLM 先判断 `is_execution_slip`（是否仅因模型打错字、API 偶发报错、网络超时），再输出锚点 ID；显式要求锚点必须是**首个导致行为偏离成功轨迹的关键条款**，而非最后报错的收尾步骤。
* **生成与精炼 Prompt（模块二 & 三）：**
  * 严禁出现“修改原步骤”的表述，所有输出必须严格填充 `trigger_scope`、`clarification`、`exclusion_note` 三字段；
  * 当 `mode == "tighten_scope"` 时，必须向 LLM 同时展示**原本做对、加补丁后做错的轨迹对比片段**，要求它提炼两者区别并写入 `exclusion_note`；
  * 限制每个字段的最大词数，防止生成冗长段落污染上下文。

### 7.2 必跑单元测试 (`tests/`)

实现完成后，使用 Mock 的 `LLMClient`、`EmbeddingClient` 和 `TaskExecutor` 跑通以下 5 项测试：

1. **核心文本不可变测试（Immutability Test）：** 渲染挂载 0 条、1 条、多条补丁以及 merge 补丁后，验证 `SkillDocument.checksum` 和剥离补丁后的正文与原始文本字节级一致。
2. **冷启动与偶发噪声过滤测试：** 验证 `succ_pool=[]` 不崩溃；验证 `is_execution_slip=True` 的轨迹被正确过滤不产出 `AnchorEvidenceBundle`。
3. **锚点聚类与透传测试：** 验证指向同一锚点的多条相似失败被合并为一个 bundle，且 `contrastive_succ_task_ids` 正确去重透传。
4. **双向校准分支测试：** 构造 Mock `TaskExecutor`，分别模拟“第 1 轮反例退化 -> 触发 `tighten_scope` -> 第 2 轮零退化收敛”与“第 1 轮正例未修好 -> 触发 `clarify_or_broaden` -> 第 2 轮修好”两条路径。
5. **回归门控拦截测试：** 模拟全局回归集中有 1 个旧任务失败，验证补丁被拦截为 `"rejected"` 且 `PatchStore` 中 `active` 集合保持原样。