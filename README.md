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

有可用的 C++20 编译器后，运行方案里的 Wang 对照实验。默认用最近有改进的题、等长备选结构不同的题和随机题组成 30 题。两组各用 3 个固定种子，每次最多 30 秒，整体上限约 90 分钟，另计构建与验证。可用 `--seconds 2` 做快速接线测试。

```sh
./run.sh --track public --experiment
./run.sh --track public --experiment --holdout
```

先看报告中的 `merge_gain`、`search_gain` 与两组的 `saved_per_core_hour`，再决定扩大哪一组。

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

将部署材料中「1-直接上传」的文件上传至仓库根目录，再在 GitHub 网页创建 `.github/workflows/santa-sync.yml` 和 `.gitignore`。将「2-GitHub 配置」里的 `santa-sync.yml` 和 `gitignore.txt` 分别粘贴到这两个目标文件中。工作流会检出固定版本的三个公开参考仓库，本机的 `tools/`、`.runtime/`、`data/`、`downloads/` 和 `out/` 留在本地。

1. 到仓库的 **Settings → Secrets and variables → Actions → Secrets**，添加一枚新的 `KAGGLE_API_TOKEN`。
2. 在默认分支上进入 **Actions → Santa 2026 public refresh → Run workflow** 做首次运行。首次用官方样例兜底，随后恢复最近一次的 `santa-public-state` Artifact 并继续逐题融合。原始比赛题目每次由 Runner 从 Kaggle 获取。
3. 在 **Actions → 本次运行 → Artifacts** 检查 `submission.csv` 和 `report.json`。再手动运行一次，确认日志恢复了前次产物。
4. 首次与续跑都正常后，在 **Settings → Secrets and variables → Actions → Variables** 创建 `SANTA_SCHEDULE_ENABLED`，值为 `true`。计划为北京时间每天 09:17，Mac 可以关机。清空变量会暂停计划任务。

这份工作流运行公开同步、融合和双重复验。产物保留 30 天，找不到未过期产物时会从官方样例重建。Kaggle CPU 搜索适合后续单独运行私有 Notebook，产出的候选增量仍由同一套逐题验证合并。Wang 两个实现是 CPU 程序，切换 GPU 需要另外接入能使用 GPU 的算法和单独跑耗时与收益对照。

```sh
python3 -B -m unittest -v test_pipeline test_submission
```
