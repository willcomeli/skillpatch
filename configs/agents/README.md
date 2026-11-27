# 当前服务器的模型角色

在 `/root/skillpatch/.env.scienceworld` 保存凭据，以 `--env-file .env.scienceworld`
加载。该文件权限为 600，已由仓库的 `.env.*` 规则忽略；不提交到 Git。

| 角色 | 模型 | 协议 |
| --- | --- | --- |
| ALFWorld 原生执行 | `deepseek-flash` | Chat Completions |
| SkillLearnBench 的 OpenHands 执行 | `openai/deepseek-flash` | OpenAI 兼容 Chat Completions，线上模型名为 `deepseek-flash` |
| SkillPatch 方法阶段 | `gpt-6.1-sol`，Codex harness | Responses |

执行和方法角色分别读取 `EXECUTION_*`、`METHOD_*`，互不共用凭据。
网关 API 根路径经探测为 `https://api.ciyuan.fast/v1`；环境文件中的
`OPENAI_API_KEY`、`OPENAI_BASE_URL` 为容器执行后端提供执行角色的兼容变量。
SkillLearnBench 配置通过 `excutor/excutor_runners/benchflow_cli.py` 将
`EXECUTION_BASE_URL` 和 `EXECUTION_API_KEY` 显式传入 OpenHands 的 provider
解析器，避免 BenchFlow 的默认 OpenAI 地址覆盖自定义网关；密钥不写入任务配置。
容器内执行用户使用 `agent`。BenchFlow 在 agent 超时后仍会进入官方验证，
验证前仅清理该用户的进程；不要配置为 `root`，否则其按用户清理会停止容器主进程。

`evolution.toml` 为 Stage1/2/3 共用配置；`optimizer.toml` 为已有方法工作流的
方法模型配置。单实例执行配置分别位于 `configs/alfworld/execution.toml` 和
`configs/skilllearnbench/execution.toml`。准备输入而不执行：

```bash
python3 -m set_up.cli prepare --config configs/alfworld/execution.toml --env-file .env.scienceworld --output runs/alfworld-agent-preview
python3 -m set_up.cli prepare --config configs/skilllearnbench/execution.toml --env-file .env.scienceworld --output runs/skilllearnbench-agent-preview
```

BenchFlow 已从仓库附带源码快照安装为 `0.7.7.dev0`，使用 Python 3.12，独立环境位于
`/root/skillpatch/.venvs/benchflow`；`/usr/local/bin/bench` 指向该环境的入口。
可运行 `bench --version`，无需激活环境。安装副本位于 `.venvs/benchflow-source`，
仓库中的参考源码保持原样。

这些配置准备模型角色，不代替数据环境安装。ALFWorld 仍需其 Python
环境；SkillLearnBench 仍需 Docker 及容器内的执行 Agent。正式实验的
任务列表、方法和并发需另行设置；未将 ScienceWorld 模板中的 10 并发及无限重试
复制到当前两个数据集，也不使用其中的 macOS `JAVA_HOME`。
