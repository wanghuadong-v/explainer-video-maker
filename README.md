# explainer-video-maker · 技术讲解视频制作器

把一个**技术知识点**或一句需求，自动制作成一条 **1080p 讲解视频**：自动写稿并核查事实、按段落配音、生成逐句字幕时间轴、用单文件 HTML 做确定性动画、逐帧渲染并合成 MP4。

适用于「把 X 做成讲解视频」「做个知识点视频」「讲讲 HashMap 扩容」「搞个原理动画」这类**技术类**讲解需求。不用于产品宣传片、口播 Vlog 或纯网页演示。

## 它能做什么

一条片子从输入到成片的完整流水线：

```
知识点/需求
  → 拆要点、写旁白稿（事实可核查）
  → 画面分析与审查、画分镜卡
  → 草稿时间轴 + 画面草稿确认（draft.html）
  → 分段配音（edge-tts）+ 词边界字幕
  → 单文件 HTML 确定性动画（DOM + Canvas2D）
  → 混入背景乐
  → 逐帧渲染 + 合成 MP4
  → 交付 MP4 / 可预览 HTML / 旁白脚本 / 时间轴
```

每条片子带**固定三件套**：片头卡、**知识一览静默页**（无口播无字幕，固定 24 秒）、片尾卡。

## 目录结构

```
explainer-video-maker/
├── SKILL.md                  # 技能主文档（含 name/description 头元数据）
├── requirements.txt          # Python 依赖
├── LICENSE
├── scripts/                 # 全部可执行脚本
│   ├── check_env.py         # 环境体检
│   ├── init_project.py      # 初始化工程骨架
│   ├── speech_estimate.py   # 字数→时长估算
│   ├── draft_timeline.py    # 配音前的草稿时间轴
│   ├── build_voice.py       # 分段配音 + 词边界字幕
│   ├── retime.py            # 调整段间空隙后重混音轨
│   ├── preview.py           # 模板→index.html（画面预览）
│   ├── style_sample.py      # 三套风格打样
│   ├── storyboard_board.py  # 分镜卡 / 线框图
│   ├── plan_lint.py         # 分镜与画面文字检查
│   ├── lint_motion.py       # 动效代码静态检查
│   ├── lint_knowledge.py    # 知识一览语体检查
│   ├── genre_lint.py        # 体裁检查
│   ├── probe_page.py        # 页面版式/确定性预检
│   ├── motion_check.py      # 逐帧静止时长 / 末拍稳定期
│   ├── stills.py            # 抽帧 + 接触表
│   ├── check.py             # 成片参数核验（时长/分辨率/音频）
│   ├── verify.py            # 一键跑全部校验
│   ├── compose_review.py    # 音画合成复核
│   ├── render.py            # 逐帧渲染 + 合成 MP4
│   ├── add_bgm.py           # 混入背景乐
│   ├── pack.py              # 打包交付物
│   ├── upgrade_project.py   # 旧工程升级到当前模板
│   ├── test_upgrade_project.py  # 升级逻辑单测
│   └── test_render.py       # 渲染冒烟测试
├── references/              # 规范文档（分镜、校验、讲稿、排错、形体语法等）
└── assets/
    ├── starter/             # 可运行的七场景模板（index.template.html + script.json）
    ├── styles/              # 风格样例
    └── bgm/default-bgm.wav  # 自带背景乐（约 8 MB）
```

## 环境要求

- **Python** 3.10+（开发验证用 3.12）
- **ffmpeg / ffprobe**：需在 PATH 上（合成 MP4、混音）
- **edge-tts**：配音与词边界字幕，**需要联网**
- **playwright + Chromium**：逐帧渲染与版式/动效校验
- **Pillow**：抽帧、拼接触表
- **node**（可选）：旧工程升级时的 JS 语法检查，缺失会自动跳过

## 安装

```powershell
# 1. 装 Python 依赖
py -m pip install -r requirements.txt

# 2. 装 playwright 的 Chromium
py -m playwright install chromium

# 3. 确认 ffmpeg / ffprobe 在 PATH 上，然后跑环境体检
py scripts\check_env.py
```

`check_env.py` 会逐项验证 ffmpeg 能写文件、edge-tts 能联网合成、playwright 的 Chromium 能启动，而不是只检查"装没装"。

## 快速开始

假设已有一个工程目录 `video/<slug>`（用 `init_project.py` 生成骨架，或按 `assets/starter` 自建）：

```powershell
# 环境体检
py scripts\check_env.py

# 生成草稿时间轴并做出可播放的画面草稿（配音前先确认画面）
py scripts\draft_timeline.py --project video/<slug>
py scripts\preview.py --project video/<slug>        # 产出 draft.html，给用户看画面

# 用户确认画面后，配音 + 字幕
py scripts\build_voice.py --project video/<slug>

# 混入背景乐
py scripts\add_bgm.py --project video/<slug>

# 逐帧渲染并合成 MP4
py scripts\render.py --project video/<slug> --jobs 0

# 一键验收
py scripts\verify.py --project video/<slug>
```

> 中途有三道用户关卡：讲稿定稿 → **配音前的画面草稿确认** → 配音后的音画同步确认，过了才继续下一步。

## 校验与验收

- `verify.py`：一键跑 `lint_motion → stills → motion_check → check`，全过才算交付。
- `probe_page.py`：页面版式（出界/压字幕/重叠/对比度）与逐帧确定性预检。
- `motion_check.py`：逐帧量静止时长与每镜末拍稳定期，防止"画面冻住"或"末拍还在动就切走"。
- `plan_lint.py` / `lint_knowledge.py` / `genre_lint.py`：分镜、知识一览语体、体裁检查。

## 说明与边界

- **确定性**：逐帧渲染要求同一时刻永远得到同一画面，禁用 CSS `transition/animation`、`Math.random()`、`Date.now()`；所有动画都是 `render(t)` 的纯函数。
- **单条不超过 5 分钟**，超了拆成系列。
- **不自动发布**：只产出本地文件，上传平台由用户完成。
- 自带背景乐 `assets/bgm/default-bgm.wav` 约 8 MB，可直接随仓库分发；如想精简可用 Git LFS 或改用用户自带素材。

## 许可

见 [LICENSE](LICENSE)（MIT）。
