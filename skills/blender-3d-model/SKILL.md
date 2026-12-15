---
name: blender-3d-model
description: 用 Blender 根据文字、参考图或现有工程创建、修改和导出可编辑的静态 3D 模型。适用于产品、道具、家具、建筑和角色手办，支持 Blender MCP 实时调整、后台批量建模、多角度预览、.blend 保存和 GLB 回读校验。用户说“帮我做个三维模型”“用 Blender 建模”“把这个手办换个姿势”“只导出这个集合”时使用。仅需二维效果图、视频剪辑或单纯安装软件时不适用。
metadata:
  version: "1.1.0"
---

# Blender 静态建模

按用户要求交付真实三维几何。先确认主体、用途、比例、风格和输出格式。已有信息直接沿用。仅在缺失信息会改变关键结果时追问，如实际装配尺寸。普通展示模型可自行选取合理的尺寸和视角，交付时说明。参考图没有展示的部位按结构补全，注明推断。

## 选择入口

- **角色或手办**。先读[角色成品验收](references/modeling.md)和[连续曲面示例](examples/piccolo-figurine.py)。复用 [figurine_kit.py](scripts/figurine_kit.py)，只重写目标角色的 build(group)，不复制函数或给示例换色交付。旧脚本若自带 capsule_limb，改用 fk.capsule_limb；不要复用旧函数。几何输入统一用毫米。
- **其他新模型**。从 [starter.py](scripts/starter.py) 复制一份到项目，修改 `build(group)`。内置台灯只用于试跑。按目标重新设计主体、比例、独立零件和材质。产品、角色、文字浮雕的造型方法见 [造型与验收](references/modeling.md)。
- **已有文件**。先看源工程的活动场景、集合层级、修改器和单位。需要编辑时在副本上操作。只导出、换角度时复用现有几何，使用下方的集合导出命令。
- **用户希望在当前窗口看改动**。先读 [MCP 与窗口选择](references/live.md)。核对目标文件和未保存状态，使用可用的 Blender MCP 工具调整。独立后台脚本只用于后台进程。区分已在窗口生效、已保存到磁盘和仅生成了副本。

## 角色成品验收（两个发布脚本均适用）

1. 按参考或描述确定角色版本、剪影、姿态和识别特征。先用 loft 和 sweep 做连续主体与肢体，贴面细节用 surface_patch。除明确的分节风格，禁止用独立球串、悬浮五官或球体拳头充当完成品。
2. 分件全身像在命名完成后调用 fk.contacts，逐侧登记头颈、肩至手、髋至脚及支撑点。故意离地或连成一个网格的部位无需虚构接触。发布日志 checked 应包含声明的数量。仅检查已登记的接触对，不能据此断言角色完整。
3. 先仅输出 PNG，亲自检查 front、right、back、hero 和面部近景。缺件、悬浮、叠片、明显穿插、关键特征不符均退回建模；同类问题连续两轮未改善就更换造型方法。未通过或无法看图时，说明缺项，只报告预览状态，不标为成品。文件回读通过不能代替视觉验收。

## 快速生成

脚本在 Blender 4.5 LTS 的内置 Python 下测试，依赖内置 NumPy、Cycles 和 glTF 2.0 插件。后台流程可离线运行。用已安装的 Blender 可执行文件。下例为 PowerShell，`$S` 指向本次读取的 SKILL.md 所在目录，`$B` 指向 blender.exe。示例从含 `skills` 的仓库根目录定位技能，在独立的工作目录中生成模型时替换 `$S` 为技能目录的绝对路径。其他系统保持参数顺序，将可执行文件换成本机路径。

```powershell
$S = (Resolve-Path '.\skills\blender-3d-model').Path
$B = (Get-ChildItem "$env:ProgramFiles\Blender Foundation\Blender 4.5\blender.exe").FullName
[IO.File]::Copy("$S\scripts\starter.py", (Join-Path (Get-Location) 'build-model.py'), $false)
```

挑选空闲的脚本名，已有建模脚本就复用。角色手办类新脚本可直接导入 [figurine_kit.py](scripts/figurine_kit.py)：定义 `build(group)` 后调用 `fk.run(build)`，无需复制助手函数。包装脚本 [run-build.ps1](scripts/run-build.ps1) 自动定位 blender.exe 并组装 finish.py 参数：`-BuildScript .\build-model.py -Out .\work\look01 -Preview`。编辑 `build-model.py` 后从低采样预览开始。命令按顺序执行，先建模，再取景和导出。`--` 后是 [finish.py](scripts/finish.py) 的参数。

```powershell
& $B --background --factory-startup --disable-autoexec --python-exit-code 1 --python .\build-model.py --python "$S\scripts\finish.py" -- --out .\work\look01 --formats png --views hero front right back --size 448 --samples 4
```

打开预览，按轮廓、接触、材质和构图逐项修正。最终输出换用新文件名前缀。默认生成可编辑工程、GLB 和一张主视图。只交付用户需要的格式。

```powershell
& $B --background --factory-startup --disable-autoexec --python-exit-code 1 --python .\build-model.py --python "$S\scripts\finish.py" -- --out .\out\model-v01 --size 1200 --samples 24
```

从已有工程选择一个集合导出，用其准确名称替换 `Model`。此命令读取最后保存到磁盘的版本。

```powershell
& $B --background --factory-startup --disable-autoexec .\source.blend --python-exit-code 1 --python "$S\scripts\finish.py" -- --collection "Model" --out .\out\part-v01 --formats glb png --views front right
```

## 脚本约定

- `--out` 是不含扩展名的路径前缀。写入前检查同名文件。如已存在，换用新版本号。`--formats` 可组合 `blend png glb`。`--views` 可组合 `hero front right back left top`，首个视角作为默认相机。图像命名为 `前缀-视角.png`。
- `Model` 及子集合只放要交付的网格和空物体，包含它们的父级。采用 Z 朝上、正面朝 −Y。模板的几何剖面按毫米输入，坐标最终换算成米。用其他单位时正确设置 `scene.unit_settings.scale_length`。
- 在副本中把曲线、文字、实例转成网格后使用脚本。需要保留字体、骨骼、现场灯光或特殊相机时，单独保存原生工程。`finish.py` 提供单场景展示模板，重设摄影棚和相机。复杂工程仅用 `--formats png glb` 或直接在原流程中导出。
- 指令返回码为 0 且日志内 `status` 为 `ok` 时，读取 `data.paths`、`size_m` 和 `checked`。`.blend` 会重新打开，GLB 会在干净场景重新导入，对比网格对象数和三轴边界。PNG 检查文件头和分辨率，视觉效果还要看图。失败时按报错修正，避免把上次文件当成本次结果。
- 回复中给出成品链接、关键假设和实际通过的检查。静态手办不等同于已绑定骨骼或已通过切片检查。按任务说明仍有影响的限制。
