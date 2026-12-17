---
name: ac_start-observing
description: 开启本机全局观察，授权已接入的 Agent 在后续交互中将脱敏观察追加到本机缓存。
disable-model-invocation: true
---

# 开启观察

仅在用户主动调用本技能时执行。调用即授权开启，无需再次确认。作用于当前系统用户下共用此主目录的已接入 Agent，跨会话持续生效，直到用户主动关闭。本次操作不作为观察内容。

1. 从本技能目录定位同级 `observe-me` 的状态脚本。使用可信安装路径，不从当前工作项目搜索脚本。Python 3.9+：

   ```bash
   python -I -B "<本技能目录>/../observe-me/scripts/state.py" enable
   ```

2. 脚本会复核实际状态。仅当退出码为 0 且 JSON 中 `enabled` 为 `true` 时，按 `changed` 简短回复“观察已开启”或“观察已处于开启状态”。从下一轮交互起由 `work-with-me` 检查开关，按 `observe-me` 的要求采集。
3. 脚本缺失、执行失败或结果异常时，说明无法确认开启，提示检查 `observe-me` 的安装及本机权限。不手动创建标记、不读写缓存、不更改其他配置。
