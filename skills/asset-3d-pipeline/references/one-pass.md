# 一次请求交付彩色静态模型

适用：文字、参考图、已有静态工程；尤其是「渲染有色，打开却是灰色」。来源：全身手办建模、曲面胸徽遮挡和 18 种材质视口失色的实测。调用：在 asset-3d-pipeline 请求中指定 references/one-pass.md。这里的一次指用户只需说明一次，AI 负责内部预览和纠错。脚本不直接理解照片。

## 先确定造型与色板

- 沿用已确认的版本、姿态与目标，不要求重复上传可用图。只追问会改变结果的歧义。普通展示手办默认约 200 mm 高、全身静态、可编辑，面数受预算约束。
- 逐张打开核实。全身图定比例和站姿，近景定五官与配色，侧背图补厚度。排除不同版本、截断下半身、背景混入和过曝图。未见面按结构推断并说明。注明图源，参考图不等于商用许可。
- AI 从中间亮度区域选主色、辅色、边饰、文字与眼睛等独立色块，避开高光、阴影和背景。无图时按描述和材质设计协调色板，不用随机色。默认自动上色，不等用户再提出。材质名按部位稳定命名；需要不同颜色的部位不可共享同一材质。
- 新建：用 [造型指南](modeling.md)、[手办助手](../scripts/figurine_kit.py) 或 [产品模板](../scripts/starter.py) 编写只负责几何和材质的 build.py。不要内嵌发布代码或直接交付模板。现有模型只调色时跳过重建。实时窗口另读 [live.md](live.md)。
- 手办先定头身、肩胯、手足，再做表情、衣褶、文字。连续截面塑形，沿路径放置纹路。浮雕底面随主体弯曲，留可见厚度，斜视检查边框；肌肉分节沿肢体轴倾斜，检查末端埋入、拳头穿腿、脚底接地。背面不能只靠正面贴片。摄影棚单独分组。

## 一次发布

使用 [color-publish.py](../scripts/color-publish.py) **替代**第二个脚本 finish.py，复用其取景、导出及回读函数，不串联两次发布。用本机 Blender 内置 Python、NumPy、Cycles、glTF；5.2.2 LTS 实测。以下为 PowerShell，$B 为已定位的 Blender 可执行文件，$Build 是 AI 准备的可信建模脚本绝对路径。默认集合 Model，只含网格及空父物体，Z 朝上、正面朝 −Y。

~~~powershell
$S = (Resolve-Path '.agents/skills/asset-3d-pipeline').Path
$P = Join-Path $S 'scripts/color-publish.py'
$dir = Join-Path (Get-Location) ('.agents/out/' + (Get-Date -Format yyyyMMdd) + '/asset-3d-pipeline')
$out = Join-Path $dir ('model-' + (Get-Date -Format HHmmssfff))
& $B -b --factory-startup --disable-autoexec --python-exit-code 1 --python $Build --python $P -- --out $out --formats blend glb png --views hero --size 1200 --samples 24
~~~

- 已有 .blend：将上例的 --python $Build 换成源文件路径参数 $Source。只读取磁盘版本，另存新前缀；原相机与摄影棚保留在副本中。PNG 单独用临时预览棚。按需传 --collection。不要把工作脚本、临时渲染放入技能目录。
- 颜色：建模时赋 Principled BSDF 纯色；已有色自动同步至视口及单材质物体。按需重复传 --paint 'Cloth=182E49' 覆盖精确材质名；无材质槽的物体用 --paint '@Boot=AF6434'。使用六位 sRGB，脚本只转线性一次。AI 负责提供这些绑定，不能让用户逐件填色。缺槽绑定、错误名称、全灰纯色默认失败；有意单色才用 --allow-gray。共享材质影响所有使用者，局部调色先在副本隔离材质。
- 贴图和复杂着色器：不替换已连接的基色，切换材质预览。逐项核对 review_shaders、UV、贴图路径与 GLB 效果；程序纹理有需要先烘焙。自动 RGB 对比限直接接入输出的标准纯色材质，不代表不同光照下像素完全相同。

## 快验与交付

复杂造型先用独立前缀加 --formats png --views hero right back --size 448 --samples 4 做预览，实际看图，修正遮挡后再出高清。仅修复视口色可直接 --formats blend glb。检查网格法线、非流形、穿插与预算，必要时局部调整；不要把回读成功当作可打印证明。

退出码 0 且 status=ok 才可交付。核对 paths、checked、size_m、triangles_source、viewport_fixes、flat_materials、review_shaders 及 GLB 的 images。脚本检查保存后视口、材质槽、纯色 RGB、网格数和包围盒；PNG 检查尺寸。出错按具体对象、材质或路径修正，换空闲前缀重跑。给出成品绝对路径、来源、许可与实测范围。用户要求打开时在独立窗口打开彩色成品并核对标题，不替换未保存场景。
