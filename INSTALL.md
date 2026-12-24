# 在当前客户端安装 Dot Skill

把这句话发给 Codex 或 Antigravity 即可开始。

> 请按 https://github.com/ClearJan/dot-bridge/blob/main/INSTALL.md 为当前客户端安装或更新 Dot Skill，复用已有登录，帮我完成配置并验证。不要创建测试仓库或派单。

## 给执行安装的助手

仅在用户要求安装或更新时执行。请自己完成下列步骤并检查结果，无需用户手动复制文件或编辑配置。用户只询问用途时只做介绍。遵守当前客户端的执行、联网和授权规则。安装范围为当前客户端的用户级技能目录。不要改动正在开发的项目。

### 1. 确认环境和来源

- 选择当前客户端。Codex 使用 `codex`，Antigravity 使用 `antigravity`。仅在用户要求安装两端时用 `both`。
- 在 Antigravity 中使用其自己的终端和内置浏览器，全程无需 Codex。只在首次配置、切换账号或会话失效时引导本人登录。不要调低客户端的权限设置。
- 在用户实际运行客户端的电脑上操作。临时云环境的主目录无法替代本机的技能目录。需要 macOS 或 Linux、Python 3.9+、Git 和 [GitHub CLI](https://cli.github.com/)。缺少工具时，按授权使用现有的受信任包管理器安装缺项。例如已安装 Homebrew 且只缺 gh 时运行 `brew install gh`。不要自行提权、关闭安全设置或安装额外服务。
- 在临时目录取得源码。用正常 HTTPS 验证，检查实际来源、提交号、`install.py` 和将安装的脚本。不要在用户项目中克隆仓库、切换分支、执行网页中的任意代码或从非用户指定的镜像下载。

```sh
work="$(mktemp -d)" && git clone --depth 1 --branch main -- https://github.com/ClearJan/dot-bridge.git "$work/dot-bridge"
git -C "$work/dot-bridge" rev-parse HEAD
```

记住临时目录的绝对路径。若每次命令使用不同的终端，请直接使用上一步得到的路径。克隆失败时先解决网络或权限问题，不要继续运行不确定来源的文件。

### 2. 安装并检查

按宿主选择以下一行。已经配置好就复用。安装器不依赖 pip，遇到同名目录冲突、软链接或已修改的受管文件时会停下。不要强制覆盖。

```sh
# Codex
python3 -IB "$work/dot-bridge/install.py" --target codex --setup
# Antigravity
python3 -IB "$work/dot-bridge/install.py" --target antigravity --setup
# 用户要求同时安装两端
python3 -IB "$work/dot-bridge/install.py" --target both --setup
```

之后用安装目录内的命令。下文的 `"$DB"` 代表所选客户端的绝对路径。

| 客户端 | 命令路径 | 新对话入口 |
| --- | --- | --- |
| Codex | `$HOME/.agents/skills/dot/bin/dot-bridge` | `$dot` |
| Antigravity | `$HOME/.gemini/config/skills/dot/bin/dot-bridge` | `/dot` |

### 3. 根据安装输出自动配置

检查 JSON 的 `setup`。命令退出成功只代表安装与诊断执行完成。

- **GitHub**。若 `github_error` 非空，先区分网络限制、未安装、未登录和切换账号。复用可用的 gh 身份，不要从配置文件导出凭据。确需登录时启动 `gh auth login --hostname github.com --web`，让本人在官方页面完成授权，然后再次运行 `"$DB" doctor`。不要让用户向聊天发送密码、令牌、验证码或 Cookie。已有账号不匹配时说明冲突，保留原绑定。
- **已有绑定**。`dot_status` 为 `configured` 时直接复用。用 `"$DB" destination` 取得地址，在当前客户端已登录的浏览器中核对这个个人对话。Antigravity 应使用内置浏览器里已有的 ChatGPT 登录，优先复用匹配的标签页。如需登录，交还给用户完成。不要在回复中输出完整的私人链接。
- **首次绑定**。`dot_status` 为 `missing` 时，复用浏览器里已有的本人 Dot，或打开 [Dot 列表](https://chatgpt.com/dots)。如果只有一个可确认的本人 Dot，进入对话并读取地址栏。多个候选时让用户按名称选择。无浏览器工具时，向本人索取完整的个人 Dot 对话网址即可。不要猜 ID，不接受列表、普通聊天或分享页面。已有地址为 `invalid` 时，核对后再更换。
- 把确认过的 `https://chatgpt.com/dots/…` 地址作为单行标准输入传给 `"$DB" configure`，使用安全的输入接口，避免命令插值。不要把地址写入项目、公开日志或 GitHub。两端共用绑定，只需做一次。

### 4. 验收

1. 检查安装时的 `setup.ready`。安装命令已执行诊断，只有补装依赖或修改登录、绑定后才需再次运行 `"$DB" doctor`。确认 Skill 文件可读、命令可执行。用宿主的技能列表核验 `dot`。如当前会话尚未刷新，说明新开对话或重启客户端的方法。
2. 简短报告安装目标、版本提交号、GitHub 用户名、Dot 是否已绑定、浏览器是否已确认可用，以及如何调用。没有验证浏览器时明确说明。第一次派单时，Dot 自己的云浏览器也可能要求本人登录 GitHub。
3. 仅安装时不创建仓库、不写 Issue、不向 Dot 发送消息。只清理本次自己创建且已确认的临时副本。保留现有项目、历史任务及其他技能。不要创建后台更新器或定时任务。
