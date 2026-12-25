# 同步本机文件夹与多个项目

只有用户明确要求同步本机文件时才做。下文的 `DB` 指技能安装目录里的 `bin/dot-bridge`，写成绝对路径。

## 一个私库，多个项目（推荐）

固定私库里每个项目占一条独立分支 `projects/<项目名>`，分支根目录就是这个项目。Dot 只能看到当前项目，合并一个项目的 PR 不会影响其他项目的任务。

1. **定项目名**：只能用小写字母、数字和连字符，例如 `website`。一个项目名只对应一个本机文件夹；已有的项目用 `DB projects` 查看。
2. **预览**：运行 `DB preview "/项目绝对路径"`，和本人一起核对文件清单、排除项和 `digest`。不上传密钥、浏览器数据或无关内容。
3. **同步并派单**：
   ```sh
   DB dispatch --project website --folder "/项目绝对路径" --digest "预览得到的值" <<'TASK'
   任务正文和验收要求
   TASK
   ```
   - 项目第一次同步时，会创建一条全新的独立分支。
   - 之后再同步，只上传「本机改过、而 GitHub 上没动过」的文件。本机没改过的文件保留 GitHub 上的版本，Dot 已合并的修改不会被冲掉。工具从不删除远端文件，也从不强推。
   - 某个文件本机和 GitHub 上都改过时，命令会停下并列出这些文件，什么都不上传。处理方式有两种，**都需要本人确认后加 `--overwrite-remote`**：
     - 先用 `DB checkout 任务ID` 取回 Dot 的修改，在本机文件夹里手动合并，重新预览，再带 `--overwrite-remote` 上传合并结果；
     - 或者本人确认不要 GitHub 上的那份修改，直接带 `--overwrite-remote` 用本机版本覆盖。
     本机文件夹不跟踪 GitHub 的历史，所以手动合并后工具无法自动判断「已经合并过」，不加这个选项会一直提示冲突。
   - 文件夹的 origin 不属于本人 GitHub 账号（比如公司组织的仓库）时，命令会停下。只有本人确认允许把这份代码复制进个人私库，才加 `--allow-foreign-origin`。
4. **不同步、只派单**：项目已经同步过，只想基于 GitHub 上的现状派单时，用 `DB dispatch --project website`，不带 `--folder`。
5. PR 的目标是 `projects/website`。通知 Dot 的步骤与主流程相同。

`dot-fixed` 只投默认分支，不会根据当前目录自动选择项目。

## 本地 origin 就是固定私库（旧方式）

项目文件夹的 origin 正好是目标私库时，可以不用项目名：`DB dispatch --repo OWNER/NAME --folder "/项目绝对路径" --digest "预览值"`。有改动时会生成独立的 `dot/input-*` 快照分支，PR 以快照为目标。

## 新建私库并导入

用户明确要求新建时：`DB dispatch --new --repo NAME --folder "/项目绝对路径" --digest "预览值"`。只导入当前文件，不上传本地 Git 历史。
