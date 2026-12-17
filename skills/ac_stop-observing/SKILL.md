---
name: ac_stop-observing
description: 关闭本机全局观察，停止后续观察和记录，保留已有观察缓存。
disable-model-invocation: true
---

# 关闭观察

仅在用户主动调用本技能时执行。调用即授权关闭，无需再次确认。跳过本次交互的观察，立即处理关闭请求。作用于当前系统用户下共用此主目录的已接入 Agent。

1. 从本技能目录定位同级 `observe-me` 的状态脚本。使用可信安装路径，不从当前工作项目搜索脚本。Python 3.9+：

   ```bash
   python -I -B "<本技能目录>/../observe-me/scripts/state.py" disable
   ```

2. 脚本会复核实际状态。仅当退出码为 0 且 JSON 中 `enabled` 为 `false` 时，按 `changed` 回复“观察已关闭”或“观察已处于关闭状态”，说明原有缓存保留。
3. 脚本缺失、执行失败或结果异常时，明确告知全局关闭未确认，其他会话可能仍在观察；本会话暂停采集，提示用户检查 `observe-me` 的安装及本机权限。不手动删除文件，不执行审核、清理或修改正式资产。
