# Dot Bridge

在 Codex 或 Antigravity（反重力）的聊天里，把任务交给自己的 Dot。选一个 GitHub 私库，或新建一个。Dot 可以在云端改代码、跑测试、提 PR，你再回来查结果。

## 发这一句话就能安装

```text
请按 https://github.com/ClearJan/dot-bridge/blob/main/INSTALL.md 为当前客户端安装或更新 Dot Skill，复用已有登录，帮我完成配置并验证。不要创建测试仓库或派单。
```

把整句发给本机的 Codex 或 Antigravity。需要两个客户端时，把「当前客户端」改为「Codex 和 Antigravity」。[安装指引](INSTALL.md)会让助手检查依赖、安装到对应目录并核对已有的 Dot 绑定。升级时也可以使用这句话。

需要可运行本机命令的客户端、macOS 或 Linux、Python 3.9+、Git、GitHub CLI 和可用的个人 Dot。没有额外的 Python 依赖。首次授权由本人完成。只有一个可确认的 Dot 时，助手可以从已登录的浏览器取得对话地址。多个 Dot 时选一个。没有浏览器权限时，可提供自己的 Dot 对话链接。

## 开始使用

新对话中，在 Codex 输入 `$dot`，在 Antigravity 输入 `/dot`。如果还没出现，重启客户端。选中技能后直接说明要做什么。

| 想做的事 | 可以这样说 |
| --- | --- |
| 选择项目 | 帮我选一个已有私库，或者新建一个。 |
| 直接派单 | 用当前项目的私库，给日期解析加边界测试，跑完测试后提 PR。 |
| 创建项目 | 新建私库 my-notes，用 README 初始化，做一个离线笔记页。 |
| 同步文件 | 把当前项目的改动同步到对应私库，先给我看文件清单。 |
| 审核成果 | 查上一单的状态，展示 PR 差异，取到单独的目录。 |

仅在你要求时创建工单或检查状态。客户端通过已登录的浏览器尝试通知 Dot 一次。受登录、浏览器工具或权限限制时，助手会提供原工单的派单文本，方便手动发送。**已建单、已通知、已接单和已提交 PR 是四种不同的状态。** 未确认结果时先查原单，避免重复派发。

## 哪些东西会被共享

- **这个公开仓库只分发 Skill。** 实际代码与工单放在使用者自己的 GitHub 私库，要求有写权限且启用 Issues。对该私库有权限的成员可见。请勿把私有代码、账号配置或任务记录发到公开仓库。
- **默认只使用远端版本。** 明确要求同步本机文件后才预览和上传。已有项目要求本地 origin 匹配。有变化时生成独立快照分支，PR 以快照为目标。新私库只导入当前文件，不上传本地 Git 历史。检查排除项与敏感信息，过滤器无法识别所有凭据。
- **配置跟随本机用户。** macOS 使用 `~/Library/Application Support/Dot Bridge/`，Linux 使用 `~/.local/share/dot-bridge/`。可设 `DOT_BRIDGE_HOME` 隔离账号。安装器不会把这些文件写进 Skill。GitHub CLI、本机 ChatGPT 和 Dot 云浏览器分别管理各自的登录。
- **按需工作。** 没有后台服务、定时轮询或自动合并。取回的代码放在 `~/Dot Reviews/` 下的新目录，不自动执行。Skill 本身不调用模型 API，但宿主对话和实际使用的服务可能计入用量。

## 开发与核验

[SKILL.md](SKILL.md) 定义对话流程。[install.py](install.py) 只安装列出的运行文件，保留其他技能，遇到本地修改时停止。支持分别安装到 [Codex](https://developers.openai.com/codex/skills/) 和 [Antigravity](https://antigravity.google/docs/skills/) 的用户级目录。

```sh
python3 -B -m unittest discover -s tests
./bin/dot-bridge --help
```

测试只用临时目录、模拟账号和本地 Git 仓库。正式派单需要网络。当前在 macOS 验证，Linux 未做完整客户端测试。
