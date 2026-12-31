---
name: git-solutions
description: 仅在需要执行 Git 操作或排查 Git 故障时自动加载。优先使用原生 Git，按失败原因选择 SSH、HTTPS、Python 或 GitHub 网页与 API，支持克隆、同步、提交、推送和远端核验。
---

# git-solutions

遵循当前项目的分支、提交和授权规则。先核对仓库、工作区、目标分支及操作范围。普通代码阅读、讨论 Git 概念或浏览 GitHub 资料时无需加载。

## 先判断平台再选择工具（必须遵守）

1. 先根据 `origin`、目标 URL 或用户明确提供的平台，判断当前操作是否针对 GitHub。`github.com`、`ssh.github.com` 和 `api.github.com` 均视为 GitHub 目标。
2. 如果是 GitHub，先判断 GitHub 专用工具是否支持当前操作。支持时优先使用专用工具；不支持时直接回退到原生 Git、HTTPS 或其他已授权方式，不重复尝试明显不适用的路径。
3. 如果不是 GitHub，直接按通用 Git 规则选择原生 Git、SSH 或 HTTPS。GitHub 专用脚本、网页和 API 不作为默认路径。

## 按任务选择工具

| 任务或现象 | 执行方式 |
| --- | --- |
| 本地检查和提交 | 原生 Git 执行 `git status -sb`、`git diff`、`git diff --cached`。只暂存确认的路径，核对后提交，用 `git rev-parse HEAD` 记录结果。 |
| 克隆、查询、同步 | 先按上文判断平台和工具支持情况。GitHub 专用工具支持时优先使用；否则使用已配置的 SSH 或 HTTPS。核对分支和本地改动后按项目规则合入，要求快进时用 `git merge --ff-only origin/<分支>`。 |
| 常规推送 | 先按上文判断平台和工具支持情况，再按下文「推送与验证」确认后执行。通用 Git 推送使用 `git push origin <已确认的完整SHA>:refs/heads/<分支>`，完成后回读远程 SHA。若推送地址与读取地址不同，须核对并从实际推送目标验证。 |
| 连接不上远端 | 先区分网络、主机指纹、身份认证和仓库权限。仅在网络策略允许、已有授权时切换 SSH 或 HTTPS。已知当前环境某条路径不可用时，可直接选择验证过的方式。 |
| GitHub 原生连接失败 | 可用 Python 的 Dulwich 处理 Git 对象和协议，Paramiko 连接 SSH 443。附带脚本仅支持 GitHub 的 `probe`、`clone`、`verify`、`push`，不提供 fetch 或 pull。其他平台使用原生 Git 和对应平台授权工具。 |
| Dulwich 读取本地对象失败 | 原生 Git 能验证对象时，按「隔离推送」选择内存或临时仓库。认证、权限或非快进错误按「异常处理」排查。 |
| Git 工作流需要先建 GitHub 仓库 | 使用已授权的 GitHub 工具、官网或 API。仅有 Git SSH 认证不能创建仓库。 |
| 只需发布文件，允许产生新提交 | 按「网页发布」另行确认。需要保留本地提交 SHA 时不能用网页编辑或 Contents API 替代推送。 |

## GitHub 空仓库首次交付

1. 用已授权的 GitHub 管理工具检查账号和同名仓库。缺少建仓功能时，可用 Browser MCP 操作已登录的 Chrome 打开 [GitHub 建仓页](https://github.com/new)，登录和授权由用户完成。已有同名仓库先停止核实用途。
2. 核对所有者、名称、描述和可见性。私有项目明确选 **Private**，空仓库关闭 README、.gitignore 和 License 初始化。创建后重新打开仓库核对可见性和空仓库状态。
3. 克隆到不存在的路径，核对 `origin`、初始分支和工作区。导入原稿时逐文件比对内容，检查敏感信息、忽略规则和暂存清单，再按项目规则提交。
4. 远程目标分支不存在时，明确说明将新建分支。取得确认后只推送一次，回读完整 SHA，核对默认分支、可见性、本地跟踪关系和工作区。

**实测记录（2026-12-18）**：Browser MCP 完成 GitHub 私有空仓库创建，Python SSH 443 克隆，原生 Git 提交。Dulwich 打包报 `Not a known type 7`，原生 OpenSSH 连接也被拒绝。原生 Git 完整性检查通过后，逐个读取并校验 17 个对象，Dulwich 在内存中打包，Paramiko 发送，回读远端 SHA 与原提交一致。以下脚本将该操作封装为 `--in-memory`。此前也验证过磁盘临时仓库方式。具体可用性以当前环境为准。

凭据只在本机使用。不要输出私钥、令牌、认证头或含凭据的 URL，不修改终端安全策略。

## 准备并运行

从技能目录执行。确认目标为 GitHub 且选择 GitHub 专用 Python SSH 方式后，先尝试导入依赖，缺失时安装到可复用的临时目录。若已有旧版依赖缓存，可直接将下方 `$gitDeps` 指向已有目录。再用 `ssh -G github.com` 读取当前电脑对 GitHub 生效的 `IdentityFile` 配置，按配置顺序选取实际存在的私钥。若命令不可用，查看 `~/.ssh/config` 中匹配 GitHub 的 `Host` 条目及其 `Include` 文件，或用已知的 GitHub SSH Host 别名重新查询。多个身份可用时，优先使用已知能访问目标仓库的身份。下面的示例使用查询到的第一个有效候选，必要时将 `$gitKey` 设为已确认的私钥路径。

```powershell
$gitDeps = Join-Path ([IO.Path]::GetTempPath()) 'git-solutions-python'
$env:PYTHONPATH = (@($gitDeps, $env:PYTHONPATH) | Where-Object { $_ }) -join [IO.Path]::PathSeparator
python -c "import dulwich, paramiko" 2>$null
if ($LASTEXITCODE -ne 0) {
    python -m pip install --target $gitDeps 'dulwich>=1.2,<2' 'paramiko>=4,<6'
    if ($LASTEXITCODE -ne 0) { throw 'Python Git dependencies unavailable' }
}
$gitSshConfig = ssh -G github.com 2>$null
$gitKey = $gitSshConfig | ForEach-Object {
    if ($_ -match '^identityfile\s+(.+)$') {
        $gitCandidate = $Matches[1].Trim('"')
        if ($gitCandidate -match '^~[/\\]') {
            $gitCandidate = Join-Path $env:USERPROFILE $gitCandidate.Substring(2)
        }
        if ($gitCandidate -notlike '*.pub' -and (Test-Path -LiteralPath $gitCandidate -PathType Leaf)) {
            $gitCandidate
        }
    }
} | Select-Object -First 1
if (-not $gitKey) { throw 'Select an existing GitHub IdentityFile from the SSH configuration' }
$gitRepo = 'OWNER/REPO'
$gitScript = '.\scripts\github_ssh.py'
python $gitScript --key $gitKey --repo $gitRepo probe
python $gitScript --key $gitKey --repo $gitRepo clone --target 'E:\Github\REPO'
```

目标目录须尚未存在，父目录须存在。已有仓库时先核对 `origin`。空远程会生成空克隆。远程未提供默认分支时，本地初始分支使用 `main`。完成后检查本地分支、`origin` 和工作区状态。

## 找不到可用的 SSH 私钥

1. 确认当前查询的是目标仓库对应的 GitHub Host 或别名，并区分三种情况。配置路径不存在时，询问用户是否已有密钥可选。只有 `.pub` 文件时，询问用户是否能找到配对的私钥。密钥存在但认证失败时，先核对 GitHub 登记和仓库权限。
2. 确认没有可用私钥后，一次只问一个问题，给出 ① 新建专用密钥（推荐）、② 指定现有私钥路径、③ 暂停。预计选 ① 后还有一次用户操作，在 GitHub 登记公钥。用户明确选择新建后，才指导其在本机交互式终端执行下方命令。用户自行输入口令。
3. 将 `.pub` 公钥登记到预期 GitHub 账号的 **Settings → SSH and GPG keys → New SSH key → Authentication Key**。如目标仓库属于要求 SSO 的组织，按组织流程为该密钥授权。私钥和口令保留在本机。等待用户确认登记后继续。[登记 SSH 公钥](https://docs.github.com/en/authentication/connecting-to-github-with-ssh/adding-a-new-ssh-key-to-your-github-account) · [为组织 SSO 授权 SSH 密钥](https://docs.github.com/en/authentication/authenticating-with-saml-single-sign-on/authorizing-an-ssh-key-for-use-with-saml-single-sign-on)
4. 将新密钥路径作为 `--key` 参数，并用目标仓库执行 `probe`。若密钥有口令，本技能的 Python 脚本当前不会请求口令或使用 ssh-agent。此时用支持交互式输入口令的 OpenSSH，先按下面的说明配置 SSH，再以 `git ls-remote` 验证目标仓库读取权限。读取成功才继续克隆。推送仍按下节逐次确认，读取权限与推送权限分别验证。

### Windows 生成和复制公钥

在 PowerShell 中运行。选择 GitHub 专用文件名并设置口令。如果任一文件已存在，另选文件名。 [生成 SSH 密钥](https://docs.github.com/en/authentication/connecting-to-github-with-ssh/generating-a-new-ssh-key-and-adding-it-to-the-ssh-agent)

```powershell
$gitSshDir = Join-Path $env:USERPROFILE '.ssh'
$gitNewKey = Join-Path $gitSshDir 'id_ed25519_github'
if ((Test-Path -LiteralPath $gitNewKey) -or (Test-Path -LiteralPath "$gitNewKey.pub")) {
    throw 'Choose an unused key filename'
}
New-Item -ItemType Directory -Path $gitSshDir -Force -ErrorAction Stop | Out-Null
ssh-keygen -t ed25519 -C 'github-access' -f $gitNewKey
if ($LASTEXITCODE -ne 0) { throw 'SSH key generation failed' }
Get-Content -Raw -LiteralPath "$gitNewKey.pub" | Set-Clipboard
```

用户希望后续自动发现该密钥，或需要用 OpenSSH 输入密钥口令时，在 `~/.ssh/config` 中合并下方设置。已有匹配条目时检查现有配置和其他账号的用途，再决定使用原条目还是新建 Host 别名。若使用别名，将示例中的 `github.com` 换成该别名，并在对应 SSH 远程地址中使用同一别名。

```sshconfig
Host github.com
    HostName ssh.github.com
    Port 443
    User git
    IdentityFile ~/.ssh/id_ed25519_github
    IdentitiesOnly yes
```

用 `ssh -G github.com` 检查生效配置。OpenSSH 路径用 `git ls-remote git@github.com:OWNER/REPO.git` 测试读取，空仓库可能没有输出，检查退出码。认证失败时先检查密钥是否登记到正确账号。认证成功但目标仓库访问失败时检查仓库权限和组织 SSO。

## 推送与验证

1. 核对 `origin` 的实际推送地址、同名本地分支、待推送的完整 SHA 和远程当前 SHA。只推送已提交内容；远程已指向目标 SHA 时直接报告一致，不重复写入。
2. **每次推送前**，列出仓库、分支、完整 SHA 和执行方式，等待用户再次明确确认。用户先前提出推送请求时也执行这一步。切换推送方式、重试写入、目标或提交发生变化时，重新确认。
3. 只执行普通快进推送或已确认的新建分支。脚本在发送前检查来源、快进关系及待发对象；预检期间分支变化时停止。不要通过强制推送、重建提交或更换目标来消除错误。
4. 以远程同名分支实际 SHA 等于确认 SHA 为完成条件。中断后先核实结果，不能把命令退出或连接成功当作推送成功。

```powershell
$gitWorktree = 'E:\Github\REPO'
$gitBranch = git -C $gitWorktree branch --show-current
if ($LASTEXITCODE -ne 0 -or !$gitBranch) { throw 'Select a local branch first' }
$gitSha = git -C $gitWorktree rev-parse --verify "refs/heads/$gitBranch"
if ($LASTEXITCODE -ne 0) { throw 'Resolve the local branch first' }
python $gitScript --key $gitKey --repo $gitRepo verify --branch $gitBranch
if ($LASTEXITCODE -ne 0) { throw 'Verify the remote branch first' }
```

核对并确认上述目标和 `$gitSha` 后，Python 常规模式执行：

```powershell
python $gitScript --key $gitKey --repo $gitRepo push --worktree $gitWorktree --branch $gitBranch --confirm-sha $gitSha
```

### 隔离推送

适用于 Dulwich 读取本地对象失败（例如 `Not a known type 7`），但本机 Git 能正常读取同一提交的情况。先用 `git -C $gitWorktree fsck --no-dangling --no-reflogs $gitSha` 检查对象。对象缺失或损坏、无读取授权、源仓库不明时停止。不要对认证、网络或写权限问题使用此模式。

两种模式均需要支持 `--no-lazy-fetch` 的本机 Git。小仓库可用 `--in-memory` 将已确认提交的全部可达对象保存在内存中。历史较大或可用内存有限时选 `--isolated`。两者互斥，均用原生 Git 的 `rev-list` 和 `cat-file --batch` 读取对象并逐个校验 ID。确认时注明具体模式。

使用 `--isolated` 时，脚本把已确认提交可达的历史导入独立临时对象库，逐个核对对象 ID，保持原提交和父提交不变。不会复制工作区、暂存区和源仓库配置。大仓库需预留历史对象所需的临时空间。正常结束及异常退出时清理临时库；清理失败须说明残留位置。

完成同一套推送确认后，磁盘模式用以下命令，内存模式将末尾的 `--isolated` 换为 `--in-memory`。用选定的命令**替代**常规推送，不要连续执行两条推送命令：

```powershell
python $gitScript --key $gitKey --repo $gitRepo push --worktree $gitWorktree --branch $gitBranch --confirm-sha $gitSha --isolated
```

### 异常处理

| 现象 | 处理方式 |
| --- | --- |
| SSH 主机指纹不匹配 | 立即停止，查阅 [GitHub 官方指纹](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/githubs-ssh-key-fingerprints)，不要关闭校验。 |
| 认证失败或仓库拒绝写入 | 分别核对 SSH 身份、公钥登记、仓库权限及分支保护规则。 |
| 非快进、分支或 SHA 变化 | 停止并说明差异，获取远程变更后重新确认范围。 |
| 只读查询遇到短暂断线 | 同一路径最多重试两次。不要将只读重试规则用于推送。 |
| 发送中断或结果未知 | 脚本优先只读复查。若复查也失败，单独执行 `verify`；SHA 一致则结束，不一致或无法确认时停止，不自动重推。 |

### 离线测试

在技能目录中，使用已配置上述依赖的 Python 执行 `python -B -m unittest discover -s tests -v`。测试使用临时仓库和模拟远程，不连接 GitHub，不读取私钥。离线通过不代表具备远程写权限。

## 网页发布

此流程将文件提交到 GitHub 上的新分支，**会生成新提交 SHA，不会上传已有本地提交或保留其历史**。发布前列出目标仓库和可见性、基准分支及 SHA、拟创建的分支、要发布的文件及其差异；说明 SHA 会变化，等待用户确认。只提交已确认可上传的文件，不附带其他工作区内容。

1. 在 GitHub 登录有仓库写权限的账号，切到已确认的基准分支（通常是 `main`）。先核对基准 SHA 和目标分支是否已存在；基准 SHA 有变化、目标分支已存在或权限不足时，停止并重新确认。
2. 新增文件时，从仓库根目录选择 **Add file → Create new file**，填写仓库相对路径；更新文件时，打开目标文件并选择 **Edit this file**。输入已确认的内容并检查差异。
3. 选择 **Commit changes… → Create a new branch for this commit**，使用已确认的分支名，不直接提交到基准分支。完成后打开新分支，核对父提交、文件差异和新提交 SHA。需要创建 PR 时另行确认。

[GitHub 官方：创建文件](https://docs.github.com/en/repositories/working-with-files/managing-files/creating-new-files)

### REST API 备选

需要自动化且已有授权凭据时，按同一发布确认流程执行。细粒度令牌需要目标仓库的 `Contents: write` 权限；从本地安全配置读取凭据，不在对话或日志中展示。先用 [Git references API](https://docs.github.com/en/rest/git/refs#create-a-reference) 从确认的基准 SHA 创建目标分支，再用 [Contents API](https://docs.github.com/en/rest/repos/contents#create-or-update-file-contents) 提交文件，明确指定 `branch`；更新文件时同时提供该分支上的现有文件 blob SHA。写入后读取远端分支和文件差异，核对新提交 SHA。公开 API 可达不代表具备写入权限。
