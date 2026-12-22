# 项目协作约定

本文件适用于本仓库中的代理协作，并随 Git 提交同步到其他电脑。
仅检查当前项目，不扫描或修改无关项目。
以下 Git 检查规则补充现有约定；继续遵循 `README.md` 中的开发、运行、
数据处理和发布说明，以及 `.github/workflows/` 中的检查和发布要求。
修改本文件时保留已有约定，仅按任务需要增补或调整。

## 开工：检查 Git 更新

每次开始本项目的新任务、长时间中断后恢复，或用户说换了电脑时，
在修改文件前执行：

1. 检查当前分支、工作区和暂存区，记录已有改动，避免把用户原有工作当作本次修改：

   ```sh
   git status --short --branch
   git branch -vv
   git remote -v
   ```

2. 确认当前分支的 upstream，执行 `git fetch <remote>` 获取其远端最新状态
   （将 `<remote>` 替换为实际远端名，不固定假设为 `origin` 或 `main`）。
   如果没有 upstream、处于 detached HEAD，或 fetch 因网络/权限失败，
   明确报告该情况；不能据此声称“已是最新”或“全部已推送”。
   没有 upstream 时可先检查已配置远端，但不要擅自设置跟踪关系。

3. 成功 fetch 且存在 upstream 后，检查同步差异：

   ```sh
   git rev-list --left-right --count 'HEAD...@{upstream}'
   ```

   左侧为本地领先的提交数（ahead），右侧为本地落后的提交数（behind）。
   开工时简要报告当前分支、已有改动、ahead/behind，尤其提醒远端新增提交。

4. 当前分支仅落后时，只有工作区和暂存区完全干净、没有进行中的 Git 操作、
   实验采集或其他任务使用该工作目录，才在说明后执行
   `git merge --ff-only '@{upstream}'`。条件无法确认时只报告状态。
   存在未提交改动、分支分叉或冲突时，先保留现场并说明差异；不自动 stash、
   reset、clean、覆盖文件、切换分支或重写历史来完成同步。
   只有需要用户选择处理方式时才询问，能独立进行的工作继续推进。
   同步后重新读取本文件和本次任务涉及的约定。

## Release inventory

Before publishing, follow [the release checklist](docs/en/release-checklist.md).
Account for all relevant development clones, including those on lab PCs. Compare
each outstanding path with its original base and the candidate. Report exclusions
and unverified checkouts explicitly. Run `python scripts/release_check.py` before
pushing a candidate and again before updating main, using the configured remote
and any additional checkout paths. Review unmerged branch tips for omissions.
Record required source commits with `DPTK-Include` trailers when preserving their
ancestry. Keep local configuration and measurement data private.

## 获得推送授权后更新 main

更新 `main` 默认无需 PR。先按上面的约定获取远端状态，确认待推送提交包含最新的远端
`main`。将该提交推到同一远端的临时分支 `codex/main-check/<提交短哈希>`，
等待 GitHub Actions 在这个提交上完成必需的 `quick-checks`。
只有检查成功后才将同一个完整提交哈希以普通推送更新远端 `main`，不强推。
检查失败、取消或未运行时不更新 `main`。如需合入新的远端改动，按原有授权边界处理，
对合并后的新提交重新检查。推送后核实远端提交和同步状态。该流程不授予额外推送权限。

## 收尾：提醒未提交和未推送

每次任务结束前（包括只检查、暂未提交或遇到阻碍的任务），
以及用户说“收工”“今天到这里”或“准备换电脑”时：

1. 重新执行 `git status --short --branch`，检查已暂存、未暂存和未跟踪文件。
   有遗留改动时，在最终回复中明确提醒“存在未提交改动”，列出相关文件或简要范围，
   并区分本次修改与开工时已存在的改动。
   有未提交或未推送内容时，提醒这些内容仍只在本机，换电脑前需要提交并推送。

2. 检查当前分支与 upstream 的 ahead/behind；需要确认远端最新状态时先 fetch。
   ahead 大于 0 时，明确提醒“当前分支有 N 个提交尚未推送”，注明分支及 upstream，
   可用 `git log --oneline '@{upstream}..HEAD'` 查看具体提交。
   behind 大于 0 或已分叉时也要报告。没有 upstream 或远端检查失败时，
   说明“推送/同步状态尚未确认”，不要将未知状态当作 0。

3. 用户未要求提交或推送时，提醒即可；用户已经要求时，完成授权范围内的提交和推送，
   不重复询问。只提交本次任务相关文件，不捎带其他改动；不以收尾为由强制推送。
   遵守 `.gitignore`，避免提交凭据、本机配置、虚拟环境、日志、缓存及未经要求
   纳入版本管理的数据，不用全量暂存跳过审查。
   推送失败时保留本地提交，报告原因和仍未推送的状态。

4. 提交前检查 `git diff --check` 和拟提交内容，并进行与改动相称的验证。
   推送后刷新远端，确认目标提交到达预期分支，再核对工作区及 upstream 差异。
   只有工作区干净且当前分支与已核实的 upstream 一致时才报告“已全部同步”。
   最终回复附一句简短中文：当前分支、未提交改动（包括未跟踪文件）、未推送提交，
   以及待拉取更新或远端未核实；发生提交/推送时同时简要写明提交号和推送目标。
   上述同步结论默认针对当前分支；
   不把当前分支已同步表述成所有本地分支均已同步。

本文件应保持在仓库根目录并纳入 Git 跟踪，不写入仅本机有效的绝对路径，
也不只保存到本机全局配置，以便其他电脑拉取后遵循同样的规则。
这些约定在代理执行任务时生效，不是后台定时任务，也不承诺在应用关闭或电脑关机时
自动同步。其他电脑拉取本文件后可用于本项目；这不代表其全局 Codex 配置已同步。
