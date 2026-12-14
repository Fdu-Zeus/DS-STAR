# 上游来源与公开范围

## 代码

| 内容 | 固定版本 | 本仓库保留的部分 |
|---|---|---|
| Google Research DS-STAR | [6c05b01](https://github.com/google-research/ds-star/tree/6c05b01e30f01489af12708e99eda932e44d10ba) | [标准流程、文件分析器与提示](upstream/ds-star/agents/)，以及为复现实验适配的 [模型与执行工具](upstream/ds-star/tools/) |
| DABstep Space | [d4431c2](https://huggingface.co/spaces/adyen/DABstep/tree/d4431c2e4a695cbe43c33aab2adaa304a37ae64a) | [基础 CodeAgent 所需模块](upstream/dabstep/baseline/) 以及 [开发评分器](evaluation/official_scorer.py) |
| DABstep 数据集 | [ec45ecb](https://huggingface.co/datasets/adyen/DABstep/tree/ec45ecb2f526e60fb54553b2c35ad49d7f790b75) | [文件清单](configs/data_source.json) 和 [任务 ID](configs/task_manifest.json) |

DS-STAR 原始代码遵循 [Apache License 2.0](upstream/ds-star/LICENSE)。本项目对 `tools/llm.py` 和 `tools/utils.py` 做了修改，接入推理服务，增加并发和失败记录，并在单独的执行目录运行分析代码。

DABstep: Data Agent Benchmark for Multi-step Reasoning © 2025 by Alexander David Egg, Martin Iglesias Goyanes, Andreu Mora, Friso H. Kingma, Thomas Wolf, Leandro Von Werra. [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) · [上游许可文本](upstream/dabstep/LICENSE)。[基础模块清单](configs/b0_source.json) 和 [评分器路径](evaluation/evaluator_source.json) 记录了版本与来源。模型代理和执行适配放在 `scripts/`，通过运行时替换模型包装器保留基础 Agent 的解析和反馈流程。

## 结果

[两份汇总](reports/) 来自原实验的任务运行记录、开发集评分及正式导出校验。整理公开版时，逐项比对任务清单和导出顺序，核对了正式回答与所选运行记录，并用开发集评分器重算了答对数。空字符串计数来自此次复核。

历史实验中的 M0 开发题使用 v1，正式题混用 v2、v3、v4、v6 和 v7。B0 开发题使用 v3，正式题中 54 道使用 v3，396 道使用 v4。公开代码以最终适配为基础，另将 B0 服务改为通过环境变量指定，降低示例并发，补充数据准备和答案校验。历史结果没有因这些改动重新生成。

业务数据、题目正文、开发答案、正式答卷、模型请求和回复、逐题日志、历史配置快照均不随仓库发布。
