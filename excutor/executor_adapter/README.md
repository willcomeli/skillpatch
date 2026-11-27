# Benchmark 执行架构

三个 benchmark 的 Runner 包与 `excutor_runners/` 同级，均直接位于 `excutor/` 下。
`executor_adapter/` 负责适配器、参数校验与注册分发；`runner_common/` 存放共用运行组件。

```text
excutor/
├── excutors.py
├── excutor_runners/       # 现有外部执行后端
├── appworld_runners/
│   ├── runner.py         # AppWorld 环境连接、执行和评测
│   ├── agent.py          # Python 动作与对话组织
│   ├── prompts.py        # 提示词及配套官方 ReAct 文本
│   └── manifests.py      # 官方数据划分和任务清单
├── alfworld_runners/
│   ├── runner.py
│   ├── agent.py
│   ├── prompts.py
│   └── task_family.py
├── scienceworld_runners/
│   ├── runner.py
│   ├── agent.py
│   ├── prompts.py
│   ├── task_family.py
│   └── scripts/serve_scienceworld_env.py
├── runner_common/
│   ├── launcher.py       # 模型客户端、输入快照、Skill 加载、结果保存和清理
│   ├── agents.py         # Agent 基类和通用动作解析
│   ├── action_runtime.py
│   ├── model_errors.py
│   ├── json_utils.py
│   ├── bundles.py
│   ├── prompt_common.py  # 上游共用提示定义
│   ├── prompts.py        # 上游跨 benchmark 提示选择兼容接口
│   └── task_family.py    # 上游跨 benchmark 任务族选择兼容接口
└── executor_adapter/
    ├── appworld.py       # AppWorldAdapter，绑定 Runner、Agent，管理运行输出目录
    ├── alfworld.py       # AlfWorldAdapter
    ├── scienceworld.py   # ScienceWorldAdapter
    ├── native.py         # NativeBenchmarkAdapter，参数校验与 Runner 构造
    ├── skillsbench.py    # SkillsBenchExecutionAdapter
    ├── skilllearnbench.py # SkillLearnBenchExecutionAdapter，共用 BenchFlow 后端
    ├── base.py
    ├── models.py
    ├── storage.py
    └── registry.py
```

## 原生执行流程

```python
from excutor.executor_adapter.registry import get_native_adapter
from excutor.runner_common.launcher import run_native

adapter = get_native_adapter("appworld")
options = adapter.runner_arguments(config, output)  # 仅校验，不启动环境
result = run_native(config, output, environment, prepare_only=True)
```

`run_native()` 通过 registry 选择 adapter，再由 adapter 创建对应 benchmark 包中的
Agent 和 Runner。共享启动流程负责模型请求重试、输入快照、补丁 Skill 预检、
逐任务结果保存、凭据脱敏和 Runner 关闭。各 Runner 包只依赖自身实现与共享组件，
加载一个 adapter 不会加载另外两个 benchmark。

原生 Runner 的 `run_task()`、`run_task_set()` 和结果字典保持兼容，官方环境评测仍由
各自 Runner 完成。原有 TOML 中的 `runtime.backend="eviskill"` 保持可用。

## 与 SkillsBench 的接口区别

`get_native_adapter()` 返回 `NativeBenchmarkAdapter`，用于构造直接与环境交互并评测的
原生 Runner。`get_execution_adapter("skillsbench")` 返回 `ExecutionAdapter`，提供
`prepare()` 和 `evaluate()`，配合外部 `RunBackend` 使用。两种执行契约保持兼容；
原生 adapter 不直接传给 `Executor`。

真实执行仍需要单独安装相应环境及数据；此次结构调整不安装环境、不启动服务。

## SkillLearnBench 任务适配

`get_execution_adapter("skilllearnbench")` 返回 `SkillLearnBenchExecutionAdapter`，
复用 SkillsBench 的独立快照、文件哈希、外部 Skill 包部署和 reward/CTRF 评分读取。
执行经过同一个 `Executor` 和 `excutor_runners.BenchFlowBackend`，无需增加原生 Runner。

`task.path` 必须指向单个实例目录，例如
`tasks/court-form-filling/court-form-filling-1/`，包含 `instruction.md`、`task.toml`、
`environment/Dockerfile` 和 `tests/test.sh`。保留官方说明、测试、solution 和环境资源，
沿用 BenchFlow 支持的 Harbor 分离布局，不重写官方评分脚本。

适配后的 `task.toml` 将上游 `[task]` 人类可读标签及 `[evaluation]` 元数据保存在
`metadata.skilllearnbench`，由实例目录名标识后端任务；将 `environment.required_env`
转换为 `environment.env` 中的 `${NAME}` 模板，凭据由运行时提供。原始 TOML 保存在
快照的 `.skilllearnbench/task.toml`，转换记录及必需环境变量名写入 `manifest.json`。

`no-skill` 快照提供空 `environment/skills` 以满足官方 Dockerfile 的 COPY；
`with-skill` 必须显式指定一个任务族的外部 `skills_dir`，内容为 `<name>/SKILL.md`
及其脚本、资源。源任务中自带的 Skill 不作为隐含 oracle 使用。混合原生/分离布局、
缺失文件、无效 TOML 及无效环境变量声明会在准备阶段报错。

示例配置：`configs/examples/skilllearnbench.toml`。准备单个任务：

```bash
python -m set_up.cli prepare --config configs/examples/skilllearnbench.toml --output runs/skilllearnbench-preview
```

将示例模型及运行依赖配置好后，可用同一配置调用 `run`。本适配器只读取官方任务 verifier
的执行结果；SkillLearnBench 的额外 Skill 质量和轨迹 LLM 评分、批量实验编排尚未接入。
