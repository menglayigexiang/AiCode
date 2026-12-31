---
name: ac_git-bridge
description: 仅在用户主动调用时使用。通过 Windows 本地命名管道和独立的 MyNet 任务为原生 Git 提供 GitHub SSH 传输，支持查询、克隆、同步与确认后推送。
disable-model-invocation: true
---

# GitHub 本地桥接

仅响应用户对本技能的明确调用。只执行本次指定的操作，遵守目标仓库规则。禁止把本技能当作其他技能失败时的自动回退。仅在有权访问仓库且网络策略允许时使用。

## 准备

在当前用户的可信安装目录使用完整技能副本。要求 Windows、已登录的交互用户、Git for Windows、CPython 3.11 以上及可用于 GitHub 的 SSH 私钥。私钥保留在用户目录，不能放进技能、仓库或日志。第一版使用文件密钥，不支持交互式口令或 SSH Agent。

先将 PowerShell 的 `$skill` 设为本文件所在目录，`$py` 设为该安装使用的 Python 解释器绝对路径。建议在仓库外单独创建虚拟环境。确定 `$setup` 和 `$bridge` 后可切换到目标仓库。

```powershell
$setup = Join-Path $skill 'scripts\setup.py'
$bridge = Join-Path $skill 'scripts\git_bridge.py'
```

首次安装会为当前用户创建一个可见的按需计划任务，无定时触发器，无需管理员权限。取得安装授权后，在已确认的虚拟环境执行以下操作。用 `ssh -G github.com` 核对 IdentityFile，`$key` 取已选定的私钥绝对路径。不要读取或输出私钥内容。已安装时只运行最后一行检查状态。每步检查退出码，出错即停。

```powershell
& $py -m pip install -r (Join-Path $skill 'requirements.txt')
& $py -B $setup install --key $key
& $py -B $setup status
```

注册时绑定解释器、服务脚本和密钥路径。更换路径或移除技能前，先从原位置执行 `& $py -B $setup uninstall`。主动卸载需用户授权。服务不常驻，每次传输各自启动并退出。任务无法启动时报告错误，勿改用其他传输。

## 操作

在目标仓库执行。克隆时从目标目录的父目录执行。每次按用户需求选择一项。

| 需求 | PowerShell |
| --- | --- |
| 查询当前 origin | `& $py -B $bridge ls-remote` |
| 查询指定仓库 | `& $py -B $bridge ls-remote OWNER/REPO` |
| 克隆到新目录 | `& $py -B $bridge clone OWNER/REPO $target` |
| 更新远程跟踪分支 | `& $py -B $bridge fetch` |
| 快进当前同名分支 | `& $py -B $bridge pull $branch` |

支持标准 GitHub SSH 地址及无凭据的 github.com HTTPS 地址，统一由 MyNet 访问 ssh.github.com 的 443 端口并校验主机指纹。仅本次 Git 子进程使用 ext。克隆保留常规 SSH 地址。现有仓库须为可信仓库，先检查 Git 钩子、过滤器及额外 URL 改写。跳过 LFS 自动下载和子模块递归，第三方钩子与过滤器可能独立联网，有此类需求时先说明边界。

## 推送

推送需要支持配置式 pre-push 钩子的 Git（已验证 Git for Windows 2.55）。工具在本次推送中附加检查，核实 Git 实际收到的旧 SHA。保留已有钩子，无法启用检查时停止。

1. 核对工作区、目标分支、提交清单和敏感信息。检查 `git remote get-url --all origin` 和 `git remote get-url --push --all origin` 的结果，要求唯一且一致。不要展示含凭据的地址。
2. 从本技能的 ls-remote 结果取同名 refs/heads 分支完整 SHA，确实不存在才用 `missing`。本地 SHA 用 `git rev-parse --verify "refs/heads/$branch"` 获取。两者相同就结束。缺少远端对象时先按授权 fetch，确认快进关系。
3. 列出仓库地址、分支、远端当前 SHA、本地完整 SHA 及本次 GitBridge 推送方式。取得对这些具体信息的明确确认后执行一次。将确认值原样传入，禁止临时重新取值替代。
4. 仅当回读的远端 SHA 一致才报告成功。断开、报错或结果不明时只读复查，不自动重试写入。禁止强推。

```powershell
& $py -B $bridge push $branch --confirm-url $url --confirm-sha $sha --expected-remote $previous
```

`relay` 和 `mynet.py` 供传输内部调用。不要将其作为独立推送入口。主机指纹不匹配时停止并核对 [GitHub 官方指纹](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/githubs-ssh-key-fingerprints)。
