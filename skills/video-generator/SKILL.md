---
name: video-generator
description: 根据照片、插画、设计稿、录屏或视频片段制作并交付 MP4。适用于城市与旅行宣传片、家庭相册、活动回顾、产品展示、教学演示、知识短片和横竖屏社交视频。支持写实、电影、水墨、复古、霓虹、漫画、柔彩、黑白八种预设；可检索并下载公开素材、分析切点、剪辑、配字幕和本地合成音乐。也适用于纯代码动画、程序化 3D 渲染、FPS 风格战斗演示。仅写文案/分镜或要求用生成模型直接文生视频时不适用。
compatibility: 需要 uv。Python 依赖由 uv run --script 和 PEP 723 管理。优先用系统 FFmpeg（libx264、AAC）；中文字幕需要系统中文字体。Wikimedia 搜索与素材下载可选，不需要密钥。
metadata:
  version: "2.4.0"
---

# 多用途视频生成与剪辑

交付可播放的 MP4。普通照片片走快速流程；复杂视频剪辑在决策尚不确定时再做低清样片。兼容已有 `plan.json`、图片版权 sidecar 和 `promo.py` 工作流。

## 开工前：先判断，再搜索或渲染

先读当前请求、前文和已有项目。只在内部核对：用途与受众、素材来源与制作方式、主体和必现动作、镜头与风格、声音和字幕、时长/画幅/清晰度/帧率、禁止事项。不要把清单整张发给用户。

- 没有主题或可用输入：先问「想让观众看到什么？可以发素材，或用一句话描述主体和动作。」
- 若答案会改变制作方式、必须补交素材或硬约束冲突，一次只问最影响成片的一件事。给可行选项和推荐理由；等回答后只补剩余阻塞项，不先下载或长渲染。
- 例如「做个科幻射击视频」→「你要 A 原创程序动画，还是 B 剪辑真实游戏录像？没有录像推荐 A，可做成第一人称推进、点射、击毁无人机的连续镜头；选 B 请发录像。」
- 已说明「纯代码 3D、禁 AI 生图、约 20 秒、第一人称点射无人机、HUD、枪声和电子乐、高清 MP4」→ 不再问素材、风格或帧率，简述拟用规格后执行。用户说自由发挥时自行决定创意，不替用户放宽硬约束。仅缺次要参数直接用默认值。
- 继续任务先按下方第 1 条定位项目。纯代码或程序动画走专用流程，跳过素材搜索和剪辑流程；其余走下方默认流程。禁止联网时只用本地资源和已缓存依赖，缺必要输入就说明缺口。

## 默认流程

1. **继续现有项目**：先读已存在的计划、final 检查报告和视频路径。用户只要路径时直接回复，不搜索或重渲染。
2. **复用已验证环境**：同一会话已经运行 doctor 后，不重复诊断或检查帮助和目录。只在环境未知或报错时诊断。
3. **已有素材**：不联网。普通照片项目查看一次 `sources.jpg`，一次完成 `plan.json`。
4. **只有主题且适合照片片、允许联网**：优先用 `commons.py collect`。一次搜索、筛选、取回许可元数据并下载。任意网络错误、HTTP 429、繁忙或超时后，停止当前任务所有联网工作。继续用已核验素材。
5. **普通照片宣传片**：查看一次素材总览，直接输出 final，不先渲染 draft。只查看本次 final 的 `preview.jpg` 与 `check.json` 一次。无明显问题就交付；发现内容或字幕错误才修复并重渲染。
6. **复杂剪辑**：含视频动作、关键切点、教程步骤、原声、多风格比较或版式不确定时，先渲染并检查 draft，再输出 final。
7. 字幕只写画面能够支持的地点和内容。用户要求保留原视频声音时，注意当前 renderer 会替换源音轨，需按需提供新音频。

## 需求与默认值

已明确的题材和输出约束不重复确认。只给题材时默认 30 秒、16:9、写实风格、中文短字幕、本地合成器乐、无旁白。短视频平台按需默认 9:16。用户明确要求其他时长、风格、画幅或声音时依照其要求。

复杂剪辑确有未知决策时只问一个影响成片的问题。不可核实的时间、人物、商标和地点不写成事实。区分视频解码通过与人眼确认。

## 程序动画专用流程（不调用 promo.py 或 collect）

1. **续作优先**：按项目名和前文路径找工作区 W，核对用户最新要求、脚本参数和已验证成片。匹配则直接交付；只换声音时复用视频流 `-c:v copy`。中断时仅复用参数、输入和种子一致且验证过的完整分段，不向残缺 MP4 追加；没有分段时从已有脚本重跑。多个项目无法区分才问路径。
2. **一次配置**：在 W 复用或编写场景脚本，不假设已内置游戏引擎。未指定时用 20 秒、1280×720、30 fps、MP4，竖屏互换宽高；声音按题材，不套宣传字幕。只检查实际需要的本地渲染器与 FFmpeg。简单图形用矢量绘制，低多边形 3D 可用空间坐标、相机投影和深度排序，复杂光影优先用可用的 3D 引擎；无法满足硬要求时先说明，不用静帧冒充动画。
3. **共用时间轴**：把镜头、动作、声音与随机种子集中配置。总帧数 `N=round(秒数*fps)`，按 `t=i/fps` 渲染，音效从 `round(t*采样率)` 开始。一次射击事件同时驱动弹药、火光、后坐与枪声，命中和击毁独立触发，避免重复计数。缓存静态几何和音效，预混与视频等长的音轨。仅在构图或同步不确定时先抽首帧、动作峰值、尾帧或试渲 1–2 秒，不默认跑两遍全片。
4. **逐帧编码**：以偶数宽高、连续 uint8 BGR 三通道帧写入 FFmpeg 标准输入，不落盘图片序列。以下为参数模板，替换尺寸、帧率与路径；RGB 输入改为 rgb24，无声去掉第二输入和音频参数。关闭输入并检查退出码。

```bash
ffmpeg -v error -f rawvideo -pix_fmt bgr24 -s 1280x720 -r 30 -i pipe:0 -i mix.wav -c:v libx264 -preset veryfast -crf 17 -pix_fmt yuv420p -c:a aac -b:a 192k -movflags +faststart take.mp4
```

5. **交付前**：用 `ffprobe -v error -show_entries stream=codec_name,width,height,avg_frame_rate,nb_frames,duration,channels take.mp4` 对照要求核对画幅、帧率、帧数、时长与预期音轨。无 ffprobe 时结合 FFmpeg 日志和实际写帧数。运行 `ffmpeg -v error -xerror -i take.mp4 -f null -` 检查解码。抽看关键动作与遮挡，能试听时复核同步；报告未检查项，不把技术通过当作画质认可。仅交付验证后的成片和实际规格。

## 路径和环境

`S` 是本技能目录，`W` 是当前运行工作区。产物默认保存到 `$PWD/.agents/out/YYYYMMDD/video-generator/项目名/`，素材、计划、样片和成片不放入技能目录。用户指定了输出路径时遵从指定路径。

所有 Python 命令使用 `uv run --script`。检查 `uv --version`。已验证的 Python 环境使用 `--offline` 运行本地任务。搜索和下载仍需网络。

```bash
S='/absolute/path/to/video-generator'
W="$PWD/.agents/out/$(date +%Y%m%d)/video-generator/city-film"
M="$W/media"
P="$W/edit"
mkdir -p "$M"
EDITOR_SCRIPT="$S/scripts/promo.py"
COMMONS_SCRIPT="$S/scripts/commons.py"
```

以下 doctor 和素材操作仅适用于剪辑。新环境或环境未知时运行：

```bash
uv run --script "$EDITOR_SCRIPT" doctor
```

需要中文字体时，doctor 返回 `chinese: false`，为 doctor 和每次 render 指定 `--font /绝对路径/字体.ttf`。本机没有 FFmpeg 时，脚本会尝试使用 `imageio-ffmpeg`。无需 PowerPoint 或 ffprobe。

## 风格

无指定时使用 `realistic`。样式来自原素材的色彩、字幕、运镜和合成音乐编排，不会凭空增加动作、地点或角色表演。

| 表达 | `style` | BPM | 剪辑方向 |
|---|---|---:|---|
| 写实、纪实、自然 | `realistic` | 96 | 自然色彩、环境全景与生活细节交替 |
| 电影、预告片 | `cinematic` | 80 | 冷影暖光，缓慢推近主体 |
| 水墨、国风 | `ink` | 72 | 青墨纸白，留白和轮廓 |
| 复古胶片 | `vintage` | 90 | 暖色、褪黑 |
| 赛博霓虹 | `neon` | 120 | 青紫光和快剪 |
| 漫画、卡通 | `comic` | 120 | 高饱和分色、描边 |
| 清新、治愈 | `pastel` | 90 | 柔和自然光 |
| 黑白光影 | `noir` | 80 | 黑白反差、剪影 |

```bash
uv run --offline --script "$EDITOR_SCRIPT" styles
uv run --offline --script "$EDITOR_SCRIPT" styles --image "$M/01.jpg" --output "$W/looks.jpg"
```

对比图不含字幕与音乐。用户只需要一种风格时，不生成比较图，不额外渲染多版样片。

## 素材

### 有本地素材

优先使用用户授权的本地图片、设计图和录屏。不因本地文件而推定作者或使用许可。支持 JPG/JPEG、PNG、WebP、MP4、MOV、M4V、WebM、MKV、OGV。顶层选择 1–60 个媒体文件，建议按文件名排序编号。

### 只有题材：一次 collect

城市宣传片使用一个简短的组合搜索词，同时写入城市和主要主题或地标。一次返回最多 20 条候选，按作者、许可、图片分辨率、画幅和文件大小过滤。

```bash
uv run --offline --script "$COMMONS_SCRIPT" collect "$M" 'Hangzhou West Lake skyline' --count 4 --max-mib 24 --timeout 90
```

`collect` 默认下载 4 张已授权照片，每个实际下载文件最多 24 MiB；如果原始照片超过上限，脚本会尝试下载适合的缩略图。搜索和串行下载总预算 90 秒。可以将 `--count` 降为 1–3 以进一步缩短下载时间。该命令复用搜索结果自带的文件元数据，不对每张图片再发元数据请求。至少有 1 张图片通过许可与解码检查时，会返回成功；若少于目标数量，返回 `partial: true` 和已取得文件，不丢弃有效素材。没有合格图片时返回错误。

只在需要指定确切文件名、混合视频和照片、或恢复手工素材选择时，运行 `search` 一次，并把返回的确切 `File:` 标题写入 UTF-8 `selection.json`，然后使用 `batch`：

```json
[
  {"name":"01-station","title":"File:十堰市火车站.JPG"},
  {"name":"02-temple","title":"File:紫霄宮.JPG"}
]
```

```bash
uv run --offline --script "$COMMONS_SCRIPT" batch "$M" "$W/selection.json" --max-mib 256 --timeout 90
```

`batch` 每批 1–20 个文件，只查询一次 imageinfo。整批默认限时 90 秒，允许 `--timeout` 设为 1–300 秒。响应按实际文件名匹配，不依赖 API 返回顺序。中断后再次运行可复用文件名、署名和文件均已验证的素材。单项 `get` 不覆盖已有文件。

两个命令的 JSON 均报告 `elapsed_seconds`、`network_requests`。搜索或下载遇到任何 HTTP 错误、429、繁忙或超时后，立即停止剩余请求。不要等待重试、换连接或继续逐一搜索其他地点。继续使用已有有效素材，必要时缩小题材并在交付中说明。媒体必须完成图片解码或视频首帧解码才会保存。

脚本只接纳可核对的一部分许可，不能代替授权审查。CC BY-SA 作品的改编和再发布需要确认许可条件，最终附上 `credits.txt`。

## 工程与镜头

### 建工程

```bash
uv run --offline --script "$EDITOR_SCRIPT" plan "$M" "$P" --title '杭州' --seconds 30 --style realistic
```

竖屏添加 `--portrait`。所有素材确认有同一署名时才传 `--credit`。工程存在时直接编辑 `plan.json`，不要重复建工程。

### 照片剪辑

普通照片片查看一次 `sources.jpg`，直接在同一个 `plan.json` 中排好镜头、时长、字幕和景别。同一张图可用 `region`、`focus`、`motion` 构造远近变化，credit 始终对应原图。不要逐个打开同一批照片。

```json
{
  "title": "杭州",
  "ending": "西湖之畔，遇见杭州",
  "media": "/absolute/path/to/media",
  "seconds": 30,
  "portrait": false,
  "style": "realistic",
  "music": "auto",
  "shots": [
    {"file":"01.jpg", "credit":"由 plan 自动填写", "seconds":4, "region":[0.05,0.2,0.95,0.85], "focus":[0.5,0.5], "motion":"in", "caption":"湖光与城"},
    {"file":"01.jpg", "credit":"相同来源", "seconds":4, "region":[0.3,0.35,0.75,0.85], "motion":"out", "caption":"湖上轻舟"}
  ]
}
```

计划示例中的署名文字仅为说明。成片使用的 `credit` 必须来自文件 sidecar 或经核实的许可来源。首镜 caption 为空时显示 title；末镜 caption 为空时显示 ending。

### 视频剪辑

视频首帧不足以证明动作内容时，再运行 `scan`。先粗扫动作区，再精扫候选切点。视频入点 `start` 以原片秒数计算；留在镜头内，不跨入片头、字幕、黑帧或下个镜头。不能确认时不称已核验。

```bash
uv run --offline --script "$EDITOR_SCRIPT" scan "$M/02.webm" "$P/look-02.jpg" --start 45 --span 12 --step 0.5
```

### 字幕、时长和音频

- 字幕为单行，最长 80 字符。不要添加未经素材核实的具体拍摄日期。
- 总片长为 1–120 秒，24 fps。每镜至少 0.5 秒；视频长度需足够。视频会丢弃源音轨并使用合成器乐；需要保留旁白或同期声时，应先提供新混音。
- `region` 仅用于图片，坐标是 EXIF 校正后的 `[左,上,右,下]`，各取值为 0–1。先取正面积区域，再应用 focus 和运镜。不要放大到图像模糊。
- `focus` `[x,y]` 决定裁剪中心，0 为上/左，1 为下/右。照片 `motion` 可设 `in`、`out`、`still`。
- 默认 `music: auto` 为本地合成音乐。使用自选音乐时在媒体目录提供音频文件，并在 plan 中给 `music_credit`。自动音乐会压低音轨峰值。不会识别自选音乐节拍。
- 用户有固定镜长时按帧数核对总和；否则保留部分镜长为空，让程序自动分配和对齐节拍。

## 渲染、验收和速度

### 普通照片片：一次 final

计划完成并通过一次拼图审查后直接导出：

```bash
uv run --offline --script "$EDITOR_SCRIPT" render "$P"
```

只查看本次成功输出目录中的 `preview.jpg` 和 `check.json` 一次。验收 `full_decode: true`、`missing_credits: []`，核对字幕及主体。无明显错误即交付，不再渲染 draft 或相同成片。

### 仅在存在剪辑不确定性时出样片

```bash
uv run --offline --script "$EDITOR_SCRIPT" render "$P" --draft
uv run --offline --script "$EDITOR_SCRIPT" render "$P"
```

先审查 draft，改正后再导出 final。用户要求多风格比较时才单独渲染每种候选风格。新输出使用 `draft`、`draft-02`、`final`、`final-02` 等目录，不覆盖旧结果。样片失败后检查具体错误，不将旧检查报告当作新验收。

渲染默认自动选择最多 4 个并行线程。内存不足时用 `--workers 1`。检查时间时使用当前本地时区记录开始和结束。总任务墙钟时间包括网络等待、素材选择、计划编写、人工审查和渲染；另行记录 final 渲染用时。Commons 报告中的 `elapsed_seconds` 和 `network_requests` 用作素材网络时间的证据，不要把编码时间误报成总耗时。

### 失败处理

- Commons 出现 HTTP 429、繁忙、超时或其他网络错误后停止剩余联网请求，继续使用有效素材。不要重新搜索别的地点。
- 只有命令成功且 `status: ok` 后才读取 `data`。错误消息先修复再重试本地操作。
- `missing_credits` 不为空时补充核验后才导出。
- `full_decode: true` 代表全片帧数、时长、画幅和音轨已完成技术检查；不代表人眼检查、素材事实或使用许可通过。

## 输出

提供可点击 MP4、可复制的绝对路径、总墙钟耗时与 final 渲染时间、时长、画幅、技术核验、封面和署名。Windows 路径使用反斜杠并单独放在代码块内。最终目录包含 `film.mp4`、`cover.jpg`、`preview.jpg`、`credits.txt`、`check.json`。

## 触发示例

- 帮我生成杭州写实宣传片：`collect` 一次取材、一次总览、一次 final。
- 把我的旅行照片剪成 45 秒相册：本地素材、一个 plan 和一次图片拼图审查。
- 把录屏剪成 20 秒操作教程：找出关键步骤并核对画面时序，必要时先做样片。
- 对比水墨和霓虹两版：同一个计划，按需要分别渲染并检查。

不适用于只写分镜、制作 PPT 或调用文生视频模型。程序渲染是模拟画面，不得冒充实机录屏或真实事件影像。
