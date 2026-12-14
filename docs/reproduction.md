# 重新运行 DABstep 任务

[离线复核](../README.md) 只依赖 Python 标准库。下文用于重新执行模型实验，会下载上游材料、调用外部模型并执行模型生成的 Python 代码。

## 执行前提

原实验按 Linux 和 Python 3.11 设计，依赖 `/usr/bin/python3.11`、`ldd`、`chroot`、`mknod`、`timeout` 和 `sudo -n`。建议在单独的可销毁虚拟机中运行，用外层网络策略限制出站访问，避开挂载个人目录和敏感文件。

准备脚本会创建 `.execution/root`，复制依赖和业务文件，创建设备节点并修改运行目录的所有权。每次尝试分配独立 UID/GID 和工作区，执行进程只接收显式构造的环境变量。`chroot` 本身不提供独立网络或内核隔离。准备代码需要管理员权限，请先检查 [M0 准备脚本](../scripts/prepare_runtime.py) 和 [B0 准备脚本](../scripts/prepare_b0_runtime.py)。

## 获取固定版本的数据

```bash
python3.11 scripts/download_data.py
```

脚本根据 [数据清单](../configs/data_source.json) 下载七个业务文件和两份任务文件，并与 [历史任务 ID](../configs/task_manifest.json) 核对。任务输入写入 `data/inputs/`，只保留 ID、问题、作答要求和难度。开发集答案写入 `evaluation/dev_gold.json`，仅供评分使用。已有完整的 `data/tasks/dev.jsonl` 和 `data/tasks/all.jsonl` 时，可用 `--offline` 只重建输入。若字段或 ID 不符合预期，先检查数据版本。

## 安装依赖并准备工作区

```bash
/usr/bin/python3.11 -m venv .venv-m0
.venv-m0/bin/python -m pip install -r configs/requirements-m0-installed.txt
.venv-m0/bin/python scripts/prepare_runtime.py
```

B0 在同一运行目录增加独立的包目录和基础 Agent，因此也需要先准备上面的运行环境。

```bash
/usr/bin/python3.11 -m venv .venv-b0
.venv-b0/bin/python -m pip install -r configs/requirements-b0-installed.txt
.venv-b0/bin/python scripts/prepare_b0_runtime.py
```

依赖文件记录原环境实装版本，重新安装取决于相应软件包是否仍可取得。完整模型流程未在本次公开版整理中重新执行。

## 从一道开发题开始

用受信任的密钥管理工具向父进程注入所需的环境变量。M0 使用 `DEEPSEEK_API_KEY`。B0 使用 `B0_API_KEY` 和 `B0_BASE_URL`，要求服务支持 HTTPS、Chat Completions 和配置中的 `glm-5.3-flash`。URL 不应包含凭据、查询串或片段。无需把密钥写入仓库。

```bash
.venv-m0/bin/python scripts/run_batch.py --method M0 --stage dev --workers 1 --limit 1
.venv-b0/bin/python scripts/run_batch.py --method B0 --stage dev --workers 1 --limit 1
```

去掉 `--limit 1` 将处理开发集剩余任务。确认资源预算、模型服务和数据使用范围后再扩大任务规模。开发集评分命令如下。

```bash
.venv-m0/bin/python scripts/score_dev.py --method M0
.venv-b0/bin/python scripts/score_dev.py --method B0
```

评分写入 `runs/<方法>/dev_scores.json`。若还有待处理任务，准确率显示为 `null`。

## 恢复与导出

- 再次执行同一批处理命令，会读取现有结果并跳过已完成和算法停滞的任务。基础设施失败最多重试两次。如果出现 `blocked.json`，先确认服务和预算状态，修复后将阻断记录移入本地归档再恢复。
- 将 `--stage dev` 换为 `--stage default` 可运行正式任务。单组有 450 道题，模型调用量可能很大。全部任务完成后，导出器按清单顺序写入 `submissions/`。它会拒绝任务缺失、重复 ID、空值和未完成状态，并单独统计仅含空白或为空字符串的回答。
- `runs/`、`data/`、`.execution/` 和 `submissions/` 可能包含模型交互、任务正文或答卷，应保留在本地。正式准确率以 [DABstep 官方评分](https://huggingface.co/spaces/adyen/DABstep) 为准。
