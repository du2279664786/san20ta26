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

公开路线提供质量基准，另用 assisted 路线合并已核对来源并提交。Kaggle 规则 C.14(a) 要求参赛者对提交的原创性及授权权利作出保证。公开 CSV 的指令重放只能验证结果是否合法，提交前仍需确认来源与参赛资格。[比赛规则](https://www.kaggle.com/competitions/santa-2026/rules)

## 公开辅助提交

在 GitHub Actions 的 Santa 2026 public refresh 看 Summary。北京时间每 2 小时第 17 分钟检查更新（01:17、05:17、09:17、13:17、17:17、21:17 做完整搜索，其余偶时段做轻量同步），每天计划 6 轮完整任务和 6 轮轻量任务。公开刷新单独排队，不再排在 Hansen 或 Wang 后面。三条路线只在实际上传时共用 `santa-kaggle-submit`，避免同一分钟交两次。推送代码只预检，手动运行默认允许达标提交。设置仓库变量 `SANTA_ASSISTED_SUBMIT=false` 只预检，设置 `SANTA_SCHEDULE_ENABLED=false` 暂停这条定时路线。

1. 按分数升序查 50 个 Notebook、按最近运行补充最多 30 个不重复的 Notebook，再查最多 20 个数据集。完整任务还检查固定源和最近 20 个讨论。只处理数据，不执行下载的代码。列表有重叠，也可能没有可读输出。按题合并有效程序，保留历史最佳。Summary 中的样本排名只覆盖本轮可验证的高分列表。覆盖不足时查看公开基准 report.json 的 sync 和 inputs，以及辅助结果 report.json 的 coverage。每轮决策同时记录公开榜前 10% 和前 5% 的参考分数和严格超过同分所需的步数。
2. 参赛候选来自 [Ishan Karnick 的 Frontier Programs](https://www.kaggle.com/datasets/ishankarnick/santa-2026-frontier-programs)、[Alex Chilton 的 Rudolph](https://www.kaggle.com/datasets/alexchilton/santa-2026-rudolph-programs)、[zhurunda](https://www.kaggle.com/datasets/zhurunda/santa-2026-verified-frontier-programs) 和 [viktorbarbarich](https://www.kaggle.com/datasets/viktorbarbarich/santa-2026-value-graph-lns-programs)。检查版本、Apache-2.0 或 CC0-1.0 许可和来源清单。保留 Frontier 的 CREDITS.md 与每题原作者，CC0 部分仍为 CC0。历史解和备选保存在 assisted 检查点。其他来源只参与基准。完整轮会把许可同为 Apache-2.0 或 CC0-1.0、且至少有一题短于当前候选的数据集写进 `admission_candidates`。核对压缩包里的文件名和署名后，再手工加入 `reviewed_sources.json`。
3. 对全体题合并中间值、尝试删去节点并重排寄存器，再冻结同一轮输入。40 道深搜题都跑两种 Wang 搜索。Closure-Pair 和 Recipes 在过去七天去重收益为 0 时只抽这 40 题里的前 8 题做探测；某一周收益大于 0 后，该算法回到 40 题。四组记录独立改善和去重后的净改善。优先考虑新纪录和不同中间值，另留名额给访问最少的题。搜索引用 Hansen0223/Santa_2026 的 generative/wang，源自 [Wang Jakie](https://www.kaggle.com/code/wangjakie/santa-2026-arithmetic-recipe-pool-and-milp)，保留上游 Apache-2.0 许可与 NOTICE。改动是新增图重排和调度搜索。
4. 两个解释器复验。取得本轮可复验的高分 Notebook 样本、达到公开逐题融合基准且严格优于 Kaggle 已评分最佳时才上传。记录哈希、提交编号与实际分数。accepted_pending 表示已接收、尚待评分。若单次上传未确认，核对 Kaggle 历史后再处理。每次可从 Actions 下载 santa-assisted-state，长期归档请在到期前保存。
5. [比赛规则](https://www.kaggle.com/competitions/santa-2026/rules) 和 [开源使用答复](https://www.kaggle.com/competitions/santa-2026/discussion/765559) 适用。来源标注依据数据集发布者的记录，不能保证上游每条指令的权属、奖牌或排名。独立路线保留独立性。

本地使用 Python 3.13、Kaggle CLI 2.2.5 和 C++20 编译器。以下最后一条只做预检，换成 `--submit` 才会上传。每轮更换 batch。

```sh
./run.sh --track public --sync --discover 20 --discover-recent 30 --discover-score 50 --discussion-limit 20 --baseline data/sample_submission.csv
python3 -B assisted.py --batch 1
python3 -B assisted.py --check-submit
```

## 独立路线自动提交

先用 `./run.sh --check-submit` 预检。它会双重复验独立结果，再查询 Kaggle 上的提交记录。确认独立路线上的输入来源和授权权利后，可用 `--submit` 代替 `--check-submit` 启用上传。可以与 `--experiment` 一起使用。

只有更好的新结果且 Kaggle 有剩余名额时才上传；首次参赛且没有已评分记录时，可提交第一份。若有待评分记录或前一次上传未确认，本轮跳过。提交描述包含 CSV 的 SHA-256，`out/independent/submissions.json` 保存提交状态及编号。历史达到 200 条时使用 SDK 翻页，读不到完整历史就停止上传。

云端使用时，把提交记录和独立路线的上一版结果一起持久化，并限制实际上传同一时间只执行一份。手动提交或另一个自动任务应避开同一时段。

如需单独验证 API Token 提交，在 Kaggle 生成个人 Token 后，可用以下命令进行本地测试。设置时输入不会显示，Token 保存在本机忽略目录中。

```sh
.runtime/tools/kaggle/bin/python -B token_submit.py setup
.runtime/tools/kaggle/bin/python -B token_submit.py check
.runtime/tools/kaggle/bin/python -B token_submit.py submit
```

`check` 用 Token 只读查询名额。`submit` 是一次真实测试提交，会占用名额。两者直接向 Kaggle SDK 传入 Token。云端安装 Kaggle SDK 后，从 GitHub Actions Secret 注入 `KAGGLE_API_TOKEN` 即可省去 `setup`，无需复制本地凭据文件。

## 增量同步和实验

- 在 `reviewed_sources.json` 配置已审核的数据集、许可和 ZIP 内的文件名。加入前检查作者和上游使用条件。每轮检查版本与许可，异常来源不进入本轮合并，全部不可用时保留上轮结果并停止上传。旧版来源仍保留在历史程序及署名里，如撤销许可需同时审查受影响的历史解。
- `report.json` 中的 `source_index` 记录已处理的版本、文件哈希及验证结果。它随已验证的逐题最短解和备选一起跨机器恢复，避免保存大量第三方原始文件。校验器、题目或登记配置变化后重建索引。轻量轮在已恢复状态下跳过无版本的额外来源和深搜。完整和轻量两轮都需复核候选，且有当前有效高分样本。首次运行无检查点时执行完整求解。
- 完整搜索中两种新算法借鉴 [KuantumKnight 的思路](https://github.com/KuantumKnight/Santa2026)，用本地 C++ 实现。Closure-Pair 同时改写共享节点的两个使用者；使用者多于两个时，每次试其中两个分支，单节点最多 8 对。Recipes 尝试构造新中间值，供一个或两个目标复用。过去七天没有去重收益时，这两种各只测 8 题，Wang 仍测满 40 题。以重排后的解为共同起点，四种算法全部跑完后每题只认一个最短结果。每题试验与失败写入 `experiment.trials`，收益写入 `algo_events`。对照算法使用同一轮基准、种子和 40 秒上限，实际耗时见 `solver_seconds`。
- 近七天按首次带来最终更短解的来源归因，同一题同分只计一次。公开基准和参赛候选分开统计。遇到下载限流时每轮最多退避 60 秒重试一次，仍受限时继续使用版本匹配的已核验 Notebook。没有程序输出的 Notebook 同一版本缓存一天，不计作高分样本。用 `week.errors` 观察采集异常，`week_gain` 观察参赛来源净贡献。
- GitHub 使用 Kaggle SDK 按游标读完历史，保存 `account-best.json`，与提交日志一起恢复。遇到重复分页、待评分或未确认上传时不发起新上传。自动提交仍按 UTC 每天最多 5 次，并受实时额度限制。

## GitHub Actions

设置仓库 Secret `KAGGLE_API_TOKEN` 后，工作流每天在 GitHub Runner 上运行。

| 北京时间 | 工作流 | 工作内容 |
| --- | --- | --- |
| 每 2 小时 :17 | Santa 2026 public refresh | 01:17/05:17/09:17/13:17/17:17/21:17 执行完整搜索，其余轮只增量同步。发现公开基准，融合有来源记录的程序，重排与轮换搜索，达标后提交 |
| 12:17（默认关闭） | Santa 2026 Wang search | 需设置 `SANTA_WANG_ENABLED=true` 才定时启动；也可手动触发。从独立程序池出发搜索 |
| 18:17（默认关闭） | Santa 2026 independent | 需设置 `SANTA_INDEPENDENT_ENABLED=true` 才定时启动；也可手动触发。用 Hansen 标准配置构造和改进独立程序 |

Wang 和 Hansen 分开计算，共用独立历史程序池。提交任务在锁内与最新独立检查点逐题合并，再复核并发布，避免两个并发结果互相覆盖。定时运行会复验并自动提交符合条件的独立改进。手动运行默认只做提交预检，可在启动时勾选提交选项。公开基准和公开辅助路线各自保存，后者手动启动默认勾选提交。

默认分支更新搜索或工作流代码时，公开与 Wang 工作流会运行小规模云端验证。该事件只做提交预检。

公开检查点 `santa-public-state` 和 `santa-assisted-state` 完整轮保留 14 天，轻量轮 2 天，独立检查点 `santa-independent-verified-state` 保留 14 天，产物中可以查看每轮的 `report.json`。独立检查点只继承新工作流的验证产物，首次部署可恢复指定的变更前验证结果。如果检查点过期，工作流会重新生成起点。Kaggle API 请求失败时，已验证的搜索结果仍会保存。

在仓库 **Settings → Secrets and variables → Actions → Variables** 把 `SANTA_SCHEDULE_ENABLED` 设为 `false` 可暂停公开刷新定时任务；把 `SANTA_WANG_ENABLED` 或 `SANTA_INDEPENDENT_ENABLED` 设为 `true` 才启用对应的独立路线定时任务。

```sh
python3 -B -m unittest -v test_pipeline test_submission test_assisted test_upgrade
```
