# DS-STAR · 多文件数据分析 Agent 复现

[作品集项目页](https://fdu-zeus.github.io/projects/ds-star/) · [代码与数据来源](SOURCES.md) · [运行说明](docs/reproduction.md)

面对一份支付流水、一套费率规则和多张维表，Agent 如何决定先看哪个文件、怎样编写分析代码，以及何时需要重新计算？

本项目在 [DABstep](https://huggingface.co/datasets/adyen/DABstep) 上复现 [Google Research 的 DS-STAR](https://github.com/google-research/ds-star)，并运行 DABstep 提供的基础 CodeAgent 作为对照。复现工作集中在模型接口、执行环境、批量任务恢复与答案校验。多角色算法和基础提示沿用上游实现。

## 结果与边界

| 方法 | 模型 | 开发集答对 | 正式集唯一 ID | 非空回答 | 空字符串 |
|---|---|---:|---:|---:|---:|
| [M0 · DS-STAR](reports/M0.json) | `deepseek-flash` | 5/10 | 450 | 444 | 6 |
| [B0 · CodeAgent](reports/B0.json) | `glm-5.3-flash` | 4/10 | 450 | 437 | 13 |

**正式集准确率尚未取得官方评分。** 两次导出都覆盖了 450 个唯一任务 ID。旧校验只检查了缺失值，复核原始导出文件时发现部分回答是空字符串，表中将其单独列出。非空计数只描述输出格式，无法判断答案对错。

两组实验使用的模型和推理服务不同。开发集只有 10 题，其中 6 个 ID 也出现在正式集。仅凭开发集相差的 1 题，无法判断多角色流程相对基础 Agent 的独立收益。

## 本地复核

在仓库根目录使用 Python 3.11 运行，只需标准库。

```bash
python scripts/verify_reports.py
python -m unittest discover -s tests -v
```

第一条命令核对两组汇总数据中的任务数、ID 交集、计分比例、版本分布与 token 记账。第二条命令用合成样本检查输入与标签分离、顺序恢复、重复 ID、失败记录和空回答。公开版只包含任务 ID 与汇总记录，无法从中还原原始回答或重新评分。

## 一道题如何运行

| 环节 | M0 · DS-STAR | B0 · CodeAgent |
|---|---|---|
| 读入数据 | [文件分析器](upstream/ds-star/agents/analyzer.py) 分别分析七个业务文件 | [上游工厂](upstream/dabstep/baseline/utils.py) 创建标准 CodeAgent，自行编写读取代码 |
| 推理和执行 | [规划、编程与验证](upstream/ds-star/agents/ds_star.py) 根据执行结果修订步骤 | [执行进程](scripts/b0_agent.py) 保留跨步骤变量，最多执行 10 步 |
| 模型接入 | [M0 适配器](upstream/ds-star/tools/llm.py) 记录并发、重试与用量 | [B0 适配器](scripts/b0_llm.py) 由父进程发出请求，执行进程不接收模型密钥 |

两条路径共享 [批处理入口](scripts/run_batch.py)。每次尝试保留独立目录和结果，恢复时跳过已完成的任务。开发集由 [评分脚本](scripts/score_dev.py) 在运行后读取标准答案。正式集由 [导出脚本](scripts/export_answers.py) 按任务清单排序，检查记录完整性并统计空回答。

## 复核时值得注意的两件事

- **任务完成与重试**。M0 的正式集记录包含 43 次基础设施失败和 51 次服务阻断，B0 包含 18 次基础设施失败。这些是尝试次数，同一道题可以尝试多次。两组最终都有 450 条完成记录。
- **用量缺口**。M0 正式阶段有 594 次调用缺少服务商用量回报，B0 有 1 次。汇总文件只累计已知用量。两种方法也都在运行期间更新过适配器，结果包含多个版本。

重新执行需要 Linux、独立的受限环境、上游数据和自备模型服务。请先阅读 [运行说明](docs/reproduction.md)。上游代码保留 [DS-STAR 的 Apache 2.0 许可](upstream/ds-star/LICENSE) 与 [DABstep 的 CC BY 4.0 署名](upstream/dabstep/LICENSE)。
