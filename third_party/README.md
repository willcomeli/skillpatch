# 固定版本的上游方法

本目录由 Git 子模块保存原仓库，修改与实验适配放在 ../method/，不直接改动上游文件。

| 子模块 | 上游 | 固定 commit |
|---|---|---|
| skillopt | https://github.com/microsoft/SkillOpt | 1a44050fc53aa4938a7a3927b6cca550491bfe51 |
| trace2skill | https://github.com/Qwen-Applications/Trace2Skill | 3d0b52a140f002a512930252b613c49048f7d5ac |

## 只准备两个 baseline

在 SkillPatch 根目录执行：

```bash
git submodule update --init third_party/skillopt third_party/trace2skill
uv venv .venvs/methods --python 3.12
uv pip install --python .venvs/methods/bin/python -r method_input_adapters/requirements.lock.txt
uv pip install --python .venvs/methods/bin/python --no-deps -e ./third_party/skillopt
.venvs/methods/bin/python -m set_up.cli baselines --help
```

已有 .venvs/methods 时跳过创建环境。Trace2Skill 由 method/trace2skill/upstream.py 加载固定源码；SkillOpt 以 editable 包安装。目录移动后应重新执行 editable 安装，不复用旧路径。

## 方法和执行

AppWorld 完整训练通过 appworld experiment --methods skillopt trace2skill 选择方法；--trajectory-manifest 复用完整冻结 train，--prepare-only 只准备，不调用模型或启动环境。SkillsBench 使用 skillsbench experiment。通用 baselines skillopt-train / trace2skill-evolve 使用明确的模型名和凭据环境变量参数；默认连接配置与 AppWorld experiment 的 optimizer 配置并非自动等同。

完整测试需要冻结各方法最终 Skill，再交给同一个执行器和测试清单。AppWorld experiment 本身不执行最终 test_normal。模型协议、依赖、数据集环境和最终评分都要单独验证。

迁移前 Trace2Skill 的 190 个源码快照文件已与固定 commit 的克隆逐字节核对一致。原始许可证及完整源码由各子模块保留；升级时同时更新 Git 子模块记录、method/SOURCES.json 和本表。
