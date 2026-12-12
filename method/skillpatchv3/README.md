# SkillPatch v3

独立实现用户提供的 v3 工程方案（`SPEC.md`）。核心流程：跨成功/失败轨迹定位 →
生成结构化情境说明 → 真实训练任务局部校准 → 冲突检查与历史成功任务回归门控 →
逐补丁串行提交 → 冻结最终 Skill → 完整测试集评分。

## 文件

| 文件 | 职责 |
|---|---|
| `config.py` / `schemas.py` / `interfaces.py` | 超参数、Pydantic v2 数据契约、可注入外部接口 |
| `parser.py` / `renderer.py` | 确定性条款与字符范围、原文不变的附注渲染及恢复校验 |
| `localization.py` | 语义+工具检索、LLM步骤对齐、按锚点和问题模式聚合证据 |
| `patching.py` / `prompts.py` | 补丁生成、合并提案、反馈定向精炼与各阶段提示词 |
| `calibration.py` | 局部正反任务真实执行、一次冲突消解及全局回归门控 |
| `store.py` / `pipeline.py` | 不可覆盖历史、原子提交、断点恢复及核心主函数 |
| `clients.py` / `embedding_worker.py` | 原有 AgentClient、独立 CPU 向量模型环境 |
| `native.py` / `experiment.py` / `cli.py` | 两数据集适配、冻结与评分、命令入口 |

v3 核心通过接口接入外部依赖，不调用旧方法的诊断、补丁生成或 Stage 3 流程。
公共 Agent 会话归档工具和原生执行器继续复用。独立入口避免修改旧实验已冻结的
`set_up/cli.py` 源文件，保持其恢复时的来源哈希可验证。

## 模型与配置

完整配置：`configs/scienceworld/skillpatchv3.toml`、`configs/appworld/skillpatchv3.toml`。
方法继承各数据集 `evolution.toml` 的 GPT 模型与连接配置，默认
`openai/gpt-5.6-sol`；执行继承原配置的 `deepseek-flash`。v3 的输入已由程序组织为
结构化材料，因此默认 `models.method_backend="streaming"`，直接以流式 Chat Completions
调用相同 GPT，并在本地做 Pydantic 校验和 JSON 重试。无需工具 harness 才能读到输入。
可选 `method_backend="harness"` 继续使用旧 OpenHands 会话适配器。
方法提示词在 `prompts.py`，通用 harness 指令在 `prompts/skillpatchv3/structured.md`。
密钥只从现有 env 文件读取，不写入方法输入或实验归档。

本次按用户选择设置 `execution.max_tokens=0`，表示省略客户端输出上限，仍受供应商
默认限制。此设置对两个数据集有效，由 v3 原生配置对象传递；无需放宽旧 AppWorld
TOML 配置器的限制。结果明确标注与旧 4096-token 主实验不同预算。温度、步数、
初始 Skill、任务和环境参数继续继承并冻结。
方法与执行接口均启用流式传输，兼容当前代理分组的 streaming-only 要求；不修改
旧方法的客户端或原有 env 文件。流式 SDK/HTTP 错误保留诊断，不能当作任务失败或定位结果。

向量检索使用本地 `sentence-transformers/all-MiniLM-L6-v2`，通过 FastEmbed CPU
执行，不调用额外付费模型。安装在独立 `.venvs/skillpatchv3-embeddings`；首次下载时
冻结 Hugging Face revision 和每个模型文件的 SHA-256，运行时仅允许本地读取。
模型与接口来源：<https://qdrant.github.io/fastembed/examples/Supported_Models/>。

## 运行

```bash
scripts/skillpatchv3/prepare_embeddings.sh

.venvs/methods/bin/python -m method.skillpatchv3 scienceworld experiment \
  --trajectory-manifest SCIENCEWORLD_TRAIN_MANIFEST.json \
  --test-manifest SCIENCEWORLD_TEST_TASKS.json \
  --output runs/skillpatchv3/scienceworld

.venvs/methods/bin/python -m method.skillpatchv3 appworld experiment \
  --trajectory-manifest APPWORLD_TRAIN_MANIFEST.json \
  --output runs/skillpatchv3/appworld
```

`prepare` 只冻结和校验输入；`evolve` 只运行定位、生成和训练集门控；`evaluate` 只
评分已冻结的最终 Skill；`experiment` 串联所有阶段。同一输出目录可以恢复，已归档
且通过验证的官方成功和失败都复用。执行/评分异常保留现场并作为未评分处理。

两组并行运行（新 tmux 会话即可防止本地断连影响）：

```bash
scripts/skillpatchv3/run.sh RUN_ROOT SW_TRAIN_MANIFEST AW_TRAIN_MANIFEST SW_TEST_MANIFEST
```

端口隔离：ScienceWorld 校准37400、测试37600；AppWorld 校准37000、测试37200。
回归只使用历史成功的训练任务；测试集不进入检索、归因、精炼或补丁选择。

## 实现约束

- 原始 Skill 的全部字节保留，含标题、空行、CRLF、Unicode 和无结尾换行的情况。
  新说明是可剥离的独立注释块；每次渲染均校验恢复后正文及 SHA-256。
- 按文档 §4.1.3 先以锚点下独立失败任务数检查支持门槛，再按问题模式拆分
  证据子簇；通过门槛后子簇可只含一个任务。同任务多次失败不虚增支持数。
- 证据由模型返回的合法步骤范围从原轨迹程序性截取，保留前后一步；LLM不负责抄写证据。
- 局部最佳版本必须至少修复一个正例且无局部反例退化，记录该版本对应的真实反馈；
  不会因分数并列而误选仍有退化的版本。
- 冲突消解后重新执行局部正反任务并再次检查冲突；随后全局门控默认允许0个退化。
- 合并提案在验证前不替换旧 active 版本。拒绝后旧补丁集合保持不变。
- 冻结输入、模型可见配置、向量模型、补丁、最终交付 Skill 和评分文件都有来源收据。
  测试开始后任何最终 Skill 或收据变化都会停止执行。
- 当前实验复用原始训练档案（ScienceWorld有效80条、AppWorld90条）；是跨已有运行
  的正反对照，没有另行收集每任务三条新轨迹。ScienceWorld原96条中的16条缺失档案
  明确列为排除，不伪造结果。

测试：

```bash
.venvs/methods/bin/python -m unittest discover -s tests -p 'test_skillpatchv3*.py' -q
.venvs/methods/bin/python -m unittest discover -s tests -q
```
