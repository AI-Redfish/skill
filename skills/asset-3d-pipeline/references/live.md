# MCP 与窗口选择

在用户要实时看改动、处理未保存场景，或明确要求使用 Blender MCP 时查看本页。单独生成文件可直接走后台流程。

## 连接与核对

1. 优先使用宿主已暴露的 Blender 工具。通过 `get_scene_info` 查活动场景、文件、模式和现有对象。根据实际工具签名调整参数。多个窗口要核对路径和场景名，端口只用来定位服务。
2. 工具列表尚未刷新时，可用 [mcp_scene.py](../scripts/mcp_scene.py) 查询本地插件。它使用安装了 `mcp` 和 `mcp-for-blender` 的 Python 环境，通过 stdio 调用固定只读查询。该脚本仅识别窗口，不修改场景。下例对应 Windows 上已有的独立虚拟环境，可替换为实际路径。

```powershell
$P = Join-Path $env:LOCALAPPDATA 'Programs\BlenderMCP\Scripts\python.exe'
& $P -B "$S\scripts\mcp_scene.py" --port 9876
```

3. 核对 `path`、`scene`、`modified`、`mode` 和 `collections`。端口以插件界面为准。连接失败先检查窗口和插件是否已启动、实际监听端口以及 Python 环境。插件监听本机地址。项目和包名以 [MCP for Blender](https://github.com/ahujasid/blender-mcp) 为准。只有用户要求安装或配置时才变更宿主设置。
4. 用户只要“用 Blender 打开”已生成的成品文件时，无需 MCP：后台启动 GUI 直接载入 .blend（Git Bash 中命令末尾加 `&`，避免阻塞终端），用 `tasklist` 确认进程已启动。窗口内改动不自动落盘，提醒用户手动保存。

## 实时编辑

- 用宿主的 `execute_blender_code` 执行自己写好并审过的小段 bpy 操作。缺少宿主入口时，可复用已验证的本机 MCP 客户端，或在项目里按只读脚本的会话写一个限定当前任务的调用。确认返回中没有执行错误。若仅能离线出文件，说明这一点。
- 在同一次写调用开头检查目标文件、场景和对象是否仍然匹配。先读再改，区分已命名工程与同名的未保存场景。新模型使用独立集合或独立窗口。当前窗口有未保存工作时保留现场。后台模板包含清空临时场景的操作，只能在新进程执行。
- 每批只改一组几何或材质，执行 `bpy.context.view_layer.update()` 后读回对象、变换和尺寸。超时后先重新读取结果，避免重复生成。长时间渲染在已保存的工作副本上后台运行。
- 要把未保存的修改交给后台处理时，先在用户指定的项目目录选一个未占用文件名，使用 `bpy.ops.wm.save_as_mainfile(filepath=..., copy=True)` 保存副本。核实源窗口仍指向原文件。后台导出时选副本和正确的集合，检查输出。若用户要求留在编辑状态，最后回到正确窗口确认文件与取景。
