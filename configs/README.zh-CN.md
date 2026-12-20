# SuperNav 配置

[English](README.md) | **简体中文**

`experiments/` 中的配方是示例模板。运行实验前，需自行准备：

1. 场景资产或数据集，以及兼容的仿真环境。
2. 适配本机的运行配置，包括模型、凭证、路径和服务。
3. 任务指令或清单，以及对应的场景、初始位姿和目标。

GT 按评分要求提供。通过 `supernav config list` 查看模板。
填写一份完整 JSON 后运行 `supernav run --config /path/to/experiment.json`。
单条运行使用 `supernav run-one --config /path/to/experiment.json`，
并在 selection 中明确选择一条任务和一个 arm。
`benchmarks/` 提供通用提示模板。

| 示例配方 | 用途 |
| --- | --- |
| `habitat-geo-based-executor` | 使用几何执行器和原生 Skills 的 Habitat 导航 |
| `habitat-learned-executor` | 使用学习型局部策略和原生 Skills 的 Habitat 导航；需部署策略服务 |
| `ai2thor-primitive` | 使用原子动作的 AI2-THOR 需求驱动导航 |

实验 JSON 唯一确定模型名、推理等级、API、凭证引用、超时、工具白名单、
Skills、图像历史、场景资产、硬件和任务选择。任务清单只描述 scene ID、初始位姿、
Prompt 和目标。旧任务清单须一次性移除 scene_dataset_config_file。
缺失必填字段、重复配置键和继承配置均报错。凭证通过 auth_file 或 provider.env_key 引用。
