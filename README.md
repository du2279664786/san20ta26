# Santa 2026

把 Kaggle 的 `puzzles.csv` 放在 `data/`，在当前目录执行下列命令。脚本优先使用项目内已经安装的 Python 3.13 和 Kaggle CLI，其他环境需要 Python 3.12 或更新版本。参考仓库保留在上一级的 `tools/`。参见 [改进方案](改进方案.md) 和 [Kaggle 数据页](https://www.kaggle.com/competitions/santa-2026/data)。

```sh
./run.sh --bootstrap
```

这会用 Hansen quick 建立独立基线。若已有自己生成的完整 CSV，可用 `--baseline 路径`。每次成功运行都会更新 `out/independent/latest/`，其中包含可复验的 `submission.csv` 和带逐题来源的 `report.json`。历史运行保留在同一目录下的 `run-*`。

要融合公开来源，先安装并登录 [Kaggle CLI](https://github.com/Kaggle/kaggle-cli)。可以运行固定来源的下载和动态发现，也可以用 `--candidate` 添加本地 CSV 或 CSV 文件夹。公开来源和其衍生结果应输入 `public` 路线。

```sh
./run.sh --track public --bootstrap --sync --discover 5
./run.sh --track public --candidate '路径/题目补丁.csv'
```

公开结果在 `out/public/latest/`。完整 CSV 和单题补丁按行验证。坏行保留诊断，合并不会删除原先的有效解。下载缺失或失败会写入报告，仍可用上一轮缓存生成结果。退出码 2 表示本地结果已保存，但同步或实验中有错误。退出码 1 表示本轮未发布结果。

有可用的 C++20 编译器后，运行方案里的 Wang 对照实验。默认用最近有改进的题、等长备选结构不同的题和随机题组成 30 题。每组使用 3 个种子，每次最多 30 秒。用 `--search-workers` 设置并行题数，用 `--seed-batch` 为后续运行选一组不同的种子。

```sh
./run.sh --track public --experiment
./run.sh --track public --experiment --holdout
```

报告分别记录 `merge_gain` 和 `search_gain`。并行运行时可用 `saved_per_solver_hour` 比较每个求解进程累计运行一小时的收益，单进程运行还会记录实际 CPU 核小时收益。

公开路线用于对照。Kaggle 规则 C.14(a) 要求参赛者对提交的原创性及授权权利作出保证。公开 CSV 的指令重放只能验证结果是否合法，提交前仍需确认来源与参赛资格。[比赛规则](https://www.kaggle.com/competitions/santa-2026/rules)

## 自动提交

先用 `./run.sh --check-submit` 预检。它会双重复验独立结果，再查询 Kaggle 上的提交记录。确认独立路线上的输入来源和授权权利后，可用 `--submit` 代替 `--check-submit` 启用上传。可以与 `--experiment` 一起使用。

只有更好的新结果且 Kaggle 有剩余名额时才上传；首次参赛且没有已评分记录时，可提交第一份。若有待评分记录或前一次上传未确认，本轮跳过。提交描述包含 CSV 的 SHA-256，`out/independent/submissions.json` 保存提交状态及编号。CLI 读不到完整历史时会跳过，当前历史查询最多 200 条。

云端使用时，把提交记录和独立路线的上一版结果一起持久化，并限制工作流同一时间只运行一份。手动提交或另一个自动任务应避开同一时段。

如需单独验证 API Token 提交，在 Kaggle 生成个人 Token 后，可用以下命令进行本地测试。设置时输入不会显示，Token 保存在本机忽略目录中。

```sh
.runtime/tools/kaggle/bin/python -B token_submit.py setup
.runtime/tools/kaggle/bin/python -B token_submit.py check
.runtime/tools/kaggle/bin/python -B token_submit.py submit
```

`check` 用 Token 只读查询名额。`submit` 是一次真实测试提交，会占用名额。两者直接向 Kaggle SDK 传入 Token。云端安装 Kaggle SDK 后，从 GitHub Actions Secret 注入 `KAGGLE_API_TOKEN` 即可省去 `setup`，无需复制本地凭据文件。

## GitHub Actions

设置仓库 Secret `KAGGLE_API_TOKEN` 后，工作流每天在 GitHub Runner 上运行。

| 北京时间 | 工作流 | 工作内容 |
| --- | --- | --- |
| 05:17 | Santa 2026 public refresh | 下载高分和近期更新的 Notebook 输出、Dataset 与固定来源，逐题融合后用 Wang 搜索 |
| 12:17 | Santa 2026 Wang search | 从独立程序池出发搜索，公开结果只提供题目排序所需的步数 |
| 18:17 | Santa 2026 independent | 用 Hansen 标准配置构造和改进独立程序 |

独立路线的两份工作流共用一个并发组和同一个历史程序池。定时运行会复验并自动提交符合条件的独立改进。手动运行默认只做提交预检，可在启动时勾选提交选项。公开路线保存独立于提交池的对照与搜索结果。

默认分支更新搜索或工作流代码时，公开与 Wang 工作流会运行小规模云端验证。该事件只做提交预检。

公开检查点 `santa-public-state` 和独立检查点 `santa-independent-verified-state` 保留 30 天，产物中可以查看每轮的 `report.json`。独立检查点只继承新工作流的验证产物，首次部署可恢复指定的变更前验证结果。如果检查点过期，工作流会重新生成起点。Kaggle API 请求失败时，已验证的搜索结果仍会保存。

在仓库 **Settings → Secrets and variables → Actions → Variables** 把 `SANTA_SCHEDULE_ENABLED`、`SANTA_WANG_ENABLED` 或 `SANTA_INDEPENDENT_ENABLED` 设为 `false`，可以暂停相应的定时工作流。

```sh
python3 -B -m unittest -v test_pipeline test_submission
```
