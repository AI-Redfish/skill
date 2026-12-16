# Sculta MCP 与混合管线

适用：快速参数化硬表面件、封闭实体、Sculta+Blender 混合装配。来源：2026-12-16 路飞手办实测（Sculta 六部件 + Blender 既有部件装配，21 分钟出 382 网格成品，全部部件封闭、接触间隙微米级可控）。只写实测结论，未实测处注明。

## 通道与配置

1. MCP 配置源是工作空间 `.agents/mcp.json` 的 `mcpServers`；宿主已注入时直接用宿主的 Sculta 工具，工具名与参数以 `tools/list` 实测为准。
2. 宿主未注入时的直连配方：`sculta-mcp` 在 PATH（npm 全局）时直接起子进程；否则 `npm install --prefix <工作目录> sculta-3d --ignore-scripts` 后用 `node <prefix>/node_modules/sculta-3d/bin/sculta-mcp.mjs`。
3. stdio JSON-RPC 帧序列（每行一个 JSON，按 id 匹配响应，通知无 id）：
   `initialize`（protocolVersion 2024-11-05）→ `notifications/initialized` → `tools/list` → `tools/call {name:"eval", arguments:{code, strict:true}}` → `tools/call {name:"export", arguments:{scene:true, path:<绝对路径.glb>}}`。
4. eval 几何语言实测要点：`units("mm")` 后声明变量；`revolve(轮廓, segs=N)` 把 (r,h) 轮廓绕竖直轴旋转成封闭实体。闭合轮廓末点重复与否均实测可行（带重复端点与不带都得到封闭网格）；凹陷轮廓（如帽檐上翘）允许 r 随 h 回摆。
5. 导出的 GLB 单位是米（毫米 ×0.001）；revolve 对称轴对应 GLB 的 +Y（上），水平面为 XZ（实测：帽冠 y 0–22.4、x/z 对称 ±24.85）。

## 坐标与装配（量测，不目测）

- 解析导出 GLB 的 accessor，逐部件算包围盒；部件天然封闭流形，用 `glb_qa.py` 复核。
- 在目标接触面（如帽檐斜面）上取局部标架：法向 up（帽檐实测约 `[0.075, 1, -0.139]` 归一）、切向由 `cross(up, Z)` 等构造；部件摆放 = 原点 O + 尺寸缩放 + 基旋转矩阵。
- 贴合件（手指等）按目标间隙反推平移：先测当前最小间隙（可负=穿插），沿 up 平移 `(目标间隙 − 当前间隙)`，改节点 translation 后重验。实测可达 0.0005mm 级控制。

## 分工判据（混合管线核心）

- 回转体/规则件（底座、帽、道具、字牌、容器）→ Sculta：单部件秒级，参数化改轮廓即重生成。
- 有机形体（头、手、衣褶）与材质灯光 → Blender：雕刻/修改器上限高，但单轮 MCP 调用失败率高于 Sculta（操作符上下文敏感）。
- 装配与总验收 → Blender 或 `glb_qa.py` 数值回读 + 五视图看图。
- 不要在 Sculta 里雕有机细节——声明式代码建模表达力上限低，耗时反增（架构推断，未穷尽实测）。

## 混合管线（推荐流程）

1. Sculta 生成规则件并导出 GLB，每部件独立命名（宿主工具或直连均可）。
2. `glb_qa.py` 回读：封闭体积、翻转面数、包围盒。
3. 有机部件用 Blender 既有资产或新建；量测 Sculta 件实际包围盒后写装配坐标（毫米思维、米落盘）。
4. Blender 装配（或 GLB 合并后由 Blender 统一导出），自渲染多角度对比参考。
5. 终检：`glb_qa.py` 接触间隙 + 五视图人工/AI 看图；两者都过才交付。

实测预算：382 网格装配+校验 21 分钟。速度瓶颈在 Blender 侧迭代轮数，不在 Sculta 出件。
