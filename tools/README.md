# 工具源码

## GitBridge 和 MyNet

仅修改 `tools/GitBridge` 和 `tools/MyNet` 中的 Python 源文件。运行环境、安装与用户操作见 [ac_git-bridge](../skills/ac_git-bridge/SKILL.md)。运行时只需要该技能目录和安装好的 Python 依赖，无需保留本目录。

```text
Git remote-ext ⇄ GitBridge ⇄ 本机命名管道 ⇄ MyNet ⇄ GitHub SSH
                    └─ 请求 Windows 任务计划程序启动本次 MyNet
```

- GitBridge 生成 128 位随机会话标识。管道只允许当前用户访问，拒绝远程客户端。Windows 任务按需并行启动，每个实例只接收一个会话标识。
- 桥接端先发服务名与仓库路径，后续消息传输原始 Git 数据。空消息表示 Git 上行结束。MyNet 返回的消息以 O、E、X 分别标识标准输出、错误输出和退出码。禁止将日志混入标准输出。
- MyNet 仅接受 GitHub 的 upload-pack 和 receive-pack，检查仓库路径和主机指纹。不要在源码、任务参数或日志内写入密钥内容。
- 启动管道连接等待 30 秒，SSH 连接、握手及认证分别设置 20 秒超时。传输阶段没有总时长限制。关闭管道时结束对应通道，网络中断后先核实远端结果。
- Git 只在本次调用中重写 URL。推送时附加一次性 pre-push 检查，精确匹配分支与新旧 SHA，保留原有钩子，不强推。

## 开发和发布

从仓库根目录使用安装了技能依赖的 Windows CPython 3.11 以上解释器执行。测试需要支持配置式 pre-push 钩子的 Git for Windows，已在 2.55 验证。

```powershell
python -B -m unittest discover -s tools/GitBridge/tests -v
python -B -m unittest discover -s tools/MyNet/tests -v
python -B tools/sync_git_bridge.py
python -B tools/sync_git_bridge.py --check
```

离线测试在临时仓库执行推送和克隆，通过真实 Windows 管道传递二进制数据，用本地 Git 服务替代 SSH 通道。测试不会注册任务、读取私钥或向 GitHub 写入。发行前检查生成文件与源码一致，并从独立技能副本验证实际任务调度与只读传输。临时安装用原位置的 setup.py uninstall 移除。
