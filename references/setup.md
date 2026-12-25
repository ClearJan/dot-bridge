# 配置、固定私库与授权

下文的 `DB` 指技能安装目录里的 `bin/dot-bridge`，写成绝对路径。

## 诊断

- 首次配置或排查问题时运行 `DB doctor`。它只读，不建库、不派单。
- `setup.github_error`：区分工具缺失、网络问题和账号问题。确实需要登录时，运行 `gh auth login --hostname github.com --web`，由本人完成授权。不要自动切换账号。
- `setup.ready` 只说明本机配置通过。
- `setup.hints` 里可能有两类提示：Git 代理只配在 `~/.gitconfig` 里（Dot Bridge 不读取它，请改用 `HTTPS_PROXY` 环境变量）；Codex 和反重力的技能版本不一致（在源码目录运行 `python3 install.py --target both`）。

## 绑定本人 Dot

- 已有绑定就直接复用，不重复配置。
- 未绑定时，用宿主浏览器打开 [Dot 列表](https://chatgpt.com/dots)：只有一个可确认的本人 Dot 就直接进入；有多个候选时只问名称。没有浏览器时，请本人提供完整的对话地址。
- 只接受 `https://chatgpt.com/dots/…` 形式的地址，并通过**标准输入**交给 `configure`，不要放在命令参数里，也不要写进项目或工单。
- 只要求配置时不派单。

## 固定一个私库，长期复用

- 用户要求固定、复用唯一私库或不再建库时，只设置一次：
  - 已绑定 Dot：`DB use-repo OWNER/NAME`
  - 首次绑定：`DB configure --repo OWNER/NAME`，Dot 地址从标准输入读取
- 已有固定仓库时不重复设置。只有用户**明确要求切换**时才运行 `use-repo`。
- 只有用户明确允许「没有私库就建一个并一直复用」时，才可以用 `configure --ensure-repo`（首次）或 `DB ensure-repo`（已绑定）。这两条命令会优先复用固定库或本人的 `dot-bridge-tasks`，只在确认本人没有任何私库时创建一次。有其他私库但用户没选时，只问一次仓库名。遇到权限不足、结果不明或原库失效时停止，**禁止换个名字重建**。
- 尚未固定且需要候选时，用 `DB repos` 列出。不要默认选择工具自身的安装仓库。
- 用户明确要新建一个私库并派单时，用 `DB dispatch --new --repo NAME`，默认用 README 初始化。

## 没有固定私库时派单

- 用户明确给出本人私库名时，可以单次运行 `DB quick OWNER/NAME '任务正文'`。不能为 `dot-bridge` 保存长期授权。
- 要在当前项目派单、又没给仓库名时，在项目根目录运行 `DB dispatch`，它会识别 origin。**已经固定私库时，dispatch 一律投到固定库，不会按 origin 改投。**
- 组织私库、其他所有者的仓库、要求新建、同步文件、正文不适合放进命令参数或需要复杂转义时，用 `DB dispatch --repo OWNER/NAME`，任务说明通过带单引号分隔符的 heredoc 从标准输入传入。通知步骤与主流程相同。
- 不要因为 `dot-fixed` 或 `quick` 被拒绝就换别的命令绕过授权，先向用户说明原因。

## 反重力一次授权

- 用户明确要求减少确认时，只建议本人在反重力的原生提示里**记住安装路径下的 `bin/dot-fixed`**。这条授权允许本机对话向已固定的私库建单、读取通知信息。不带正文单独运行 `dot-fixed` 只做核验，不建单。
- 禁止对通用的 `dot-bridge` 选择始终允许，即使弹窗上显示的是 `quick default`。
- Dot 第一次实际向 github.com 上传时，可能出现站点授权选项。只有本人明确接受「覆盖 GitHub 全站」后，才可以选「始终允许向 github.com 上传」。授权不是派单的前提，禁止自动点击。
