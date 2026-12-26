# 在当前客户端安装 Dot Skill

可直接复制 [README 中的安装提示词](README.md#第一次使用)。

## 给执行安装的助手

已有安装意图时直接开始。只收到链接且意图不明时先确认。复用已有授权和登录，集中询问缺少的信息。不要逐个读取远程文档或访问 raw 子域，所有安装文件都在 Git 仓库中。只在用户实际运行客户端的电脑上操作。反重力使用自己的终端与浏览器，不调用 Codex。遵守客户端审核规则，不能替用户批准自身权限、修改权限文件或降低审核级别。仅安装时不发工单、不发消息、不上传文件、不开定时任务。

### 1. 只下载一次，在本地检查

需要 macOS 或 Linux、Python 3.9+、Git 和 [GitHub CLI](https://cli.github.com/)。缺少工具时按授权用受信任的包管理器补齐。已有本次请求的浅克隆时直接复用，不再下载。否则用正常 HTTPS 取得临时副本，输出绝对路径和提交号。检查本地 `INSTALL.md`、`install.py`、技能和运行代码。不要逐个请求 GitHub 上的文件，也不要改动用户项目。

```sh
work="$(mktemp -d)" && git clone --depth 1 --branch v1.0.0 -- https://github.com/ClearJan/dot-bridge.git "$work/dot-bridge" && printf '%s\n' "$work/dot-bridge" && git -C "$work/dot-bridge" rev-parse HEAD
```

指定版本时核对临时副本的标签。安装后，`bin/dot-bridge --version` 可离线查看版本号。安装器随 Skill 分发 [MIT 许可证](LICENSE)，升级时保留个人配置和原有任务记录。

### 2. 准备登录并安装

浏览器助手从客户端内置浏览器复用已登录的本人 Dot 对话；如果它因额度或错误停止，先告诉本人并等待指示，不要自行换模型。必要时打开 [Dot 列表](https://chatgpt.com/dots)。只有一个可确认的本人 Dot 时直接进入，多个候选时只问名称。没有浏览器工具时才请本人提供完整对话链接。不要猜 ID，列表、普通聊天和分享页均无效。已配置时无需重复输入。

根据用户意图只运行下面一条。把路径换成实际临时副本的绝对路径。首次绑定时，把已核实的个人对话地址作为**单行标准输入**交给安装命令，优先直接传入，不把私人链接作为命令参数或写入项目、工单及公开日志。若工具必须借助临时文件，请在项目外的专用临时目录中创建仅本人可读的文件，用完即清理。安装器自动检查 GitHub 登录、校验私库并保存绑定。已绑定时忽略标准输入。Codex 使用 `--target codex`，明确要求两端才用 `--target both`。如果另一端已经装过 Dot Skill，更新时请用 `--target both`，避免两端版本不一致（两端共用同一份本机记录）。

```sh
# 用户已允许没有私库时自动建一个。优先复用，只有核实本人没有私库才会创建。
python3 -IB "$work/dot-bridge/install.py" --target antigravity --setup --ensure-repo
# 用户指定已有私库。替换 OWNER/NAME，无权创建仓库。
python3 -IB "$work/dot-bridge/install.py" --target antigravity --setup --repo OWNER/NAME
# 只更新或检查，尚未授权选择或创建仓库
python3 -IB "$work/dot-bridge/install.py" --target antigravity --setup
```

- 指定了仓库选项时，退出成功、`dot_configured` 为真且 `repo` 正确即完成绑定。未指定时看 `setup.github_error`、`setup.dot_status` 和 `setup.fixed_repo`。正常路径无需再次执行 `gh auth status`、`gh repo view` 或 `doctor`。遇到目录冲突或本地修改时先停止。
- `--ensure-repo` 按顺序复用已固定的库、本人同名私库 `dot-bridge-tasks`。都没有时，最多查询一条本人私库记录并核对账号的私库计数。两者均为零才创建同名私库，带初始提交和 Issues。有其他私库时请本人指定一个，不能擅自选项目。无权限、同名库不合要求、账号不一致、计数不明时不建库。建库响应中断后重试只核验同名库，禁止改名或再次提交创建请求。
- 如果 GitHub 登录失败，先区分网络或账号问题。确需登录时启动 `gh auth login --hostname github.com --web`，让本人完成。不要导出凭据或索取密码、令牌、验证码、Cookie。登录后重试原步骤。不要切换已有账号或覆盖原绑定。
- 下文 `DB` 表示已安装的命令。反重力使用 `$HOME/.gemini/config/skills/dot/bin/dot-bridge`，Codex 使用 `$HOME/.agents/skills/dot/bin/dot-bridge`。若仅剩绑定步骤，首次绑定用 `"$DB" configure --repo OWNER/NAME` 或经授权用 `"$DB" configure --ensure-repo`，同样从标准输入读取地址。已绑定 Dot 仅需选库时用 `"$DB" use-repo OWNER/NAME` 或经授权用 `"$DB" ensure-repo`。已固定时仅在用户明确要求切换时用 `use-repo`。

### 3. 反重力一次授权

用户明确要求减少确认时，先说明两处独立的权限。已有规则就复用。安装器不会写入客户端授权。

1. **终端只授权固定私库派单。** 使用安装输出中的核验命令。它是以 `/bin/dot-fixed` 结尾的完整绝对路径，例如 `/home/demo/.gemini/config/skills/dot/bin/dot-fixed`。先告诉用户只对下一条 dot-fixed 专用命令选择长期允许。单独原样执行，不加正文、引号、变量、管道或其他命令。无正文时仅核验，成功返回 `action=ready`，不创建仓库或工单，不通知 Dot。后续加上正文会允许本机反重力各对话在当前固定私库建单、读取通知参数。换库需要独立操作。
2. **保存或撤销。** 仅当用户确认本次原生提示对应独立的 `dot-fixed` 时才建议本人选择「是，且始终允许」。范围不明时用「仅本次允许」。备用方法是进入**设置 → 权限 → 高级 → 工具权限 → 此电脑 → 终端命令 → 添加**，选择「允许」，仅填上面的完整核验命令。保存后核对规则。撤销时从同一列表移除这一条。部分版本会自动截断参数，只保存程序名。因此绝不能对 `dot-bridge quick default` 选「始终允许」。不要放行通用的 `dot-bridge`、`dispatch`、`gh`、Python、shell 或所有命令，不修改现有拒绝或询问规则。路径含特殊字符、没有输出建议时保留逐次审核。参见 [Antigravity 权限说明](https://antigravity.google/docs/permissions/?app=antigravity)。
3. **Dot 的云浏览器上传。** 第一次真的要上传时，核对任务、文件和完整域名。接受覆盖 GitHub 所有页面才由本人选「始终允许向 github.com 上传」。如出现「Always allow this tool?」再次核对域名并确认。不能只限某个私库或任务。不要允许所有网站。共享设备或不愿长期授权时选「允许一次」。安装阶段不为触发授权而试传。云端 GitHub 首次登录也需本人完成。

### 4. 验收和第一次使用

简短报告提交号、登录名、固定仓库、Dot 和浏览器核验结果、已完成和仍待确认的授权。没有证据时不要声称已授权。保留用户项目、其他技能和历史记录。提示在新对话选 `/dot`（Codex 用 `$dot`）直接写任务。若还没显示，重新打开客户端。每次直接使用固定私库，不重复配置或建库。
