# 环境定位与窗口验证（Windows 实测）

适用：blender 不在 PATH、Microsoft Store 版 Blender、查看已生成模型、验证 GUI 渲染。来源：2026-12-16 实测（商店版 4.5.17 LTS COM 激活启动、导入 382 网格、还原最小化窗口并截图核验）。

## 定位

1. `where.exe blender`；失败再扫常见目录（`C:\Program Files\Blender Foundation\Blender 4.x\blender.exe` 等）。
2. 商店版：PowerShell `Get-StartApps | Where-Object Name -match '^Blender'` 取 AUMID（实测 `BlenderFoundation.Blender4.5LTS_ppwjx1n5r4v9t!BLENDER`）；安装位置 `C:\Program Files\WindowsApps\<包名>\Blender\blender.exe` 只能读不能直接执行——CreateProcess 报 WinError 5 拒绝访问。
3. pip 的 bpy wheel 在开启应用控制策略的机器上导入失败（`DLL load failed: 应用程序控制策略已阻止此文件`）——不要依赖 pip bpy 跑建模，改用桌面 Blender 后台进程。

## 启动

- 桌面版后台流程：`-b --factory-startup --disable-autoexec --python-exit-code 1 -P <脚本>`（SKILL.md 主线）。
- 要看 GUI（查看/确认）：
  - 桌面版直接 `Start-Process`；Git Bash 里命令末尾加 `&` 避免阻塞终端。
  - 商店版经 COM 激活：`IApplicationActivationManager`（CLSID `45BA127D-10A8-46EA-8AB7-56EA9078943C`，IID `2e941141-7f97-4756-ba1d-9decde894a3d`），`ActivateApplication(aumid, 参数行, 0, &pid)` 返回真实 PID；参数行用 `list2cmdline` 拼接，只传固定审阅脚本：`--factory-startup --disable-autoexec -P <script.py> -- <data arguments>`。
  - GUI 导入脚本写入 `-P` 指定的本地 Python 文件。脚本仅将 `--` 后参数作为数据读取，依次执行：核对目标路径 → 打开 .blend 或导入 GLB → 断言网格数与关键部件名 → 设视口材质/灯效 → 用 `bpy.app.timers.register(fn, first_interval≈0.5)` 推迟取景（导入后布局才稳定）→ 取景后按视口实际投影微调 `view_distance`（目标占视口 ~87%）。
  - 进度回传：脚本把阶段标记写入临时目录（`launched-` / `importing` / `loaded-<n>` / `ready-<pid>-...` / `failed-<异常名>-<行号>`），主调方轮询目录到出现 ready/failed，再读 `Get-Process -Id <pid>` 的 MainWindowTitle/Responding。

## 窗口核验

1. 窗口最小化的判据：`GetWindowRect` 返回 160×28 的小矩形（坐标在 −32000 附近）。
2. 还原：`AttachThreadInput(当前线程, 窗口线程, True)` → `ShowWindow(hwnd, SW_RESTORE)` → `SetForegroundWindow` → `AttachThreadInput(..., False)`，睡 ~1s 再操作。
3. 截图：`PrintWindow(hwnd, memDC, PW_RENDERFULLCONTENT=2)` → `GetDIBits`（32bpp，biHeight 取负 = top-down）→ numpy BGRA→RGB 存 PNG。
4. 全黑（亮度均值 <3）时退回 `BitBlt` 屏幕窗口区域。
5. 边界：PrintWindow 在 GPU 渲染窗口上偶发旧帧；窗口截图只证明「打开且渲染非空」，关键视觉验收以 Blender 内部渲染或 `glb_preview.py`/五视图为准。
