# 查看进度与取回代码

下文的 `DB` 指技能安装目录里的 `bin/dot-bridge`，写成绝对路径。全部按需执行，不做后台轮询。

| 想做的事 | 命令 | 说明 |
| --- | --- | --- |
| 看本机任务列表 | `DB list` | 读本机缓存，`checked_at` 是上次核对 GitHub 的时间 |
| 一次刷新所有未结束任务 | `DB list --refresh` | 只发一次 GitHub 请求，只更新进度；基准和差异要用 status 核对 |
| 查一单的完整状态 | `DB status 任务ID` | 包括基准核验、PR 链接和改动文件 |
| 看差异 | `DB diff 任务ID` | 只含本任务的改动，基于固定的提交号，之后的推送不会改变结果 |
| 取到独立目录 | `DB checkout 任务ID` | 报告目录路径；是 detached HEAD 副本，没有推送远端，文件可以改，但不会自动推送 |

## 理解 status 的结果

- `state`：`queued` 已建单、等 Dot 接单；`working` 已接单或已有分支；`blocked` Dot 报告受阻；`open` PR 等待审核；`merged` 已合并；`closed` 已关闭；`changed` 被阻断，原因写在 `blocked_by` 里。
- `warnings` 只是提醒，不影响查看差异和取回代码：
  - `base_advanced`：目标分支在派单后有新提交，比如合并了别的任务。共用一个私库时这很常见。
  - `rebased_onto_newer_base`：Dot 把分支更新到了较新的目标分支上。
- `blocked_by` 表示需要人工核对，此时不能看差异或取回：`retargeted`（PR 改投了其他分支）、`head_moved`（源分支刚变化，稍后重查）、`base_missing`（目标分支被删）、`base_rewritten`（目标分支的历史被改写）、`lineage`（任务分支不包含派单起点）、`empty_pr`（PR 没有可核对的改动）。

来源或基准有变化时先向用户报告。不要强推、发布或删除远程内容，不要运行取回的代码。
