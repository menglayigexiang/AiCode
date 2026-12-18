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

2. 状态脚本会复核实际状态。仅当退出码为 0、JSON 中 `enabled` 为 `true` 且 `changed` 为布尔值时继续。脚本缺失、执行失败或结果异常时，说明无法确认开启，提示检查 `observe-me` 的安装及本机权限，然后停止。不手动创建标记、不读写缓存、不更改其他配置。
3. 每次确认开启后，用同一 Python 解析观察缓存目录的绝对路径，仅检查目录是否存在，不创建目录或读取缓存内容：

   ```bash
   python -I -B -c "from pathlib import Path; p = Path.home() / '.aicode' / 'observations'; print(p); print(p.exists())"
   ```

4. 按以下顺序简短回复：
   - `changed` 为 `true` 时回复“观察已开启。”，为 `false` 时回复“观察已处于开启状态。”
   - 两种情况都另起一行显示“观察缓存目录：<上一步输出的绝对路径>”。
   - 仅当目录检查返回 `False` 时，另起一行提示“提示：首次记录观察内容时将自动创建该目录。”
   - 若目录检查失败，保留已确认的开启状态，说明无法确认缓存目录，不猜测路径。

从下一轮交互起由 `work-with-me` 检查开关，按 `observe-me` 的要求采集。
