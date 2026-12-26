# 查看进度与取回代码

下文的 `DB` 指技能安装目录里的 `bin/dot-bridge`，写成绝对路径。全部按需执行，不做后台轮询。

| 想做的事 | 命令 | 说明 |
| --- | --- | --- |
| 看本机任务列表 | `DB list` | 读本机缓存，`checked_at` 是上次核对 GitHub 的时间 |
| 刷新未结束任务 | `DB list --refresh` | 每批最多 25 张，仅更新进度。另一客户端已更新的记录会跳过，`refreshed` 为实际写入数 |
| 查一单的完整状态 | `DB status 任务ID` | 包括基准核验、PR 链接和改动文件 |
| 看差异 | `DB diff 任务ID` | 对开放的 PR 使用查询时的目标分支提交与 PR 源提交做三点比较，已结束的 PR 使用历史基点 |
| 取到独立目录 | `DB checkout 任务ID` | 报告目录路径；是 detached HEAD 副本，没有推送远端，文件可以改，但不会自动推送 |

## 理解 status 的结果

- `state`：`queued` 已建单、等 Dot 接单；`working` 已接单或已有分支；`blocked` Dot 报告受阻；`open` PR 等待审核；`merged` 已合并；`closed` 已关闭；`changed` 被阻断，原因写在 `blocked_by` 里。
- `warnings` 只是提醒，不影响查看差异和取回代码：
  - `base_advanced`：目标分支在派单后有新提交，比如合并了别的任务。共用一个私库时这很常见。
  - `rebased_onto_newer_base`：Dot 把分支更新到了较新的目标分支上。
  - `files_truncated` 表示 [GitHub 比较接口](https://docs.github.com/en/rest/commits/commits#compare-two-commits) 只列出前 300 个文件，请到 PR 上核对其余文件。
- `blocked_by` 表示需要人工核对，此时不能看差异或取回：`retargeted`（PR 改投了其他分支）、`head_moved`（源分支刚变化，稍后重查）、`base_missing`（目标分支被删）、`base_rewritten`（目标分支的历史被改写）、`lineage`（任务分支不包含派单起点）、`empty_pr`（PR 没有可核对的改动）。
- `blocked_by=diff_unverified` 表示无法确认开放 PR 的比较基点或文件数量。已合并或关闭的 PR 保留终态。涉及 PR 时，若 `diff_base` 为空，暂停查看差异和取回，去 GitHub 核对。
- 列表里的 `verified=false` 表示只有进度信息。要确认交付请用 `status`。如果查询期间另一客户端已更新记录，请重新查询该单。

取回时会先检查完整 Git 文件树，再核对落盘的文件、目录和差异。如果名称仅大小写或 Unicode 写法不同，或文件不完整，命令会报错并清理本次生成的目录。向用户说明原因，并提供 GitHub 上的 PR 链接。不要把失败的取回报告为成功。

来源或基准有变化时先向用户报告。不要强推、发布或删除远程内容，不要运行取回的代码。
