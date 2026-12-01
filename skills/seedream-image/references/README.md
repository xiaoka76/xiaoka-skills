# Seedream 提示词模板索引（17 类 · 93 个模板）

本目录是 Seedream 5.5 / 5.0 系列的内置提示词模板库，共 **17 类 93 个模板**，覆盖 UI 样机、产品视觉、海报、插画、地图、信息图、技术架构图、学术配图与编辑工作流等场景。

## 使用方法

1. 根据任务类型在下方完整索引中定位最接近的 `.md` 模板文件并读取
2. 模板中的 `{argument name="..." default="..."}` 为需要替换或向用户确认的参数
3. 将填充后的 JSON 结构展开为**连贯自然语言 prompt 字符串**，传给 `seedream draw` / `edit`
4. **引号硬要求**：部分模板 JSON 为避免转义在 `default` 里用了单引号 `'文字'`，展开成最终自然语言 prompt 时**必须把入画文字包裹在双引号 `"文字"` 或 `“文字”` 中**

> 模板里的 JSON **只是“提示词信息结构”，不是 API 请求体**；真正发给接口的是展开后的自然语言字符串。

## 方法论与参考文档

| 文件 | 说明 |
|------|------|
| [`cli-reference.md`](cli-reference.md) | CLI 参数与接口细节：安装、端点套餐、多模型规格差异、各子命令完整参数表、分辨率像素表、参考图约束、精细图层拆分与富文本 OCR、`mark` 绘制规则、`--optimize`、编辑模板匹配 |
| [`prompt-guide.md`](prompt-guide.md) | 官方《Seedream 4.0-5.0 提示词指南》及 5.5 实践要点：5 条通用规则、文生图/图生图/多图输入/原生 RGBA/多轮编辑范例、与 5.5/5.0 的差异 |
| [`prompt-writing.md`](prompt-writing.md) | JSON 提示词模板总规范：模板怎么组织、字段怎么设计、参数如何区分必问/默认/随机 |
| [`run-format.md`](run-format.md) | 生成记录（run）的文件格式：`run.json` / `inputs/` / `outputs/` / `index.jsonl` 字段说明 |

---

## 全量模板索引（17 类 · 93 个）

### `academic-figures/` — 学术配图（9）
- [`academic-figures/graphical-abstract.md`](academic-figures/graphical-abstract.md) — Graphical Abstract / 图形摘要模板
- [`academic-figures/mechanism-diagram.md`](academic-figures/mechanism-diagram.md) — 机理示意图模板
- [`academic-figures/method-pipeline-overview.md`](academic-figures/method-pipeline-overview.md) — 论文方法 Pipeline 总览图模板
- [`academic-figures/multi-condition-comparison.md`](academic-figures/multi-condition-comparison.md) — 多工况 / 多条件结果对比图模板
- [`academic-figures/neural-network-architecture.md`](academic-figures/neural-network-architecture.md) — 神经网络架构图模板
- [`academic-figures/publication-chart.md`](academic-figures/publication-chart.md) — Publication-Ready 数据图表模板
- [`academic-figures/qualitative-comparison-grid.md`](academic-figures/qualitative-comparison-grid.md) — 多方法 Qualitative 对比网格模板
- [`academic-figures/research-overview-poster.md`](academic-figures/research-overview-poster.md) — 开题 / 答辩 / 汇报研究总览图模板
- [`academic-figures/scientific-schematic.md`](academic-figures/scientific-schematic.md) — 概念 / 原理示意图模板

### `assets-and-props/` — 素材与道具（2）
- [`assets-and-props/game-screenshot-mockup.md`](assets-and-props/game-screenshot-mockup.md) — 游戏内截图 Mockup 模板
- [`assets-and-props/retro-skeuomorphic-icons.md`](assets-and-props/retro-skeuomorphic-icons.md) — 拟物 / 复古图标集模板

### `avatars-and-profile/` — 头像与人设（5）
- [`avatars-and-profile/character-grid-portrait.md`](avatars-and-profile/character-grid-portrait.md) — 角色 n×n 网格肖像模板
- [`avatars-and-profile/cultural-portrait-series.md`](avatars-and-profile/cultural-portrait-series.md) — 文化 / 历史人物系列肖像模板
- [`avatars-and-profile/sticker-set.md`](avatars-and-profile/sticker-set.md) — 贴纸套装 / Sticker Set 模板
- [`avatars-and-profile/style-transfer-selfie.md`](avatars-and-profile/style-transfer-selfie.md) — 风格化自拍 / 人设转换模板
- [`avatars-and-profile/themed-3d-icon.md`](avatars-and-profile/themed-3d-icon.md) — 主题 3D 图标头像模板

### `branding-and-packaging/` — 品牌与包装（6）
- [`branding-and-packaging/beverage-label-design.md`](branding-and-packaging/beverage-label-design.md) — 饮料 / 食品标签设计模板
- [`branding-and-packaging/brand-identity-board.md`](branding-and-packaging/brand-identity-board.md) — 品牌识别系统板模板
- [`branding-and-packaging/character-merch-board.md`](branding-and-packaging/character-merch-board.md) — 角色 IP × 周边商品板模板
- [`branding-and-packaging/cosmetic-packaging.md`](branding-and-packaging/cosmetic-packaging.md) — 化妆品 / 护肤品包装模板
- [`branding-and-packaging/full-mascot-brand-doc.md`](branding-and-packaging/full-mascot-brand-doc.md) — 18+ 模块吉祥物全流程品牌设计文档模板
- [`branding-and-packaging/mascot-brand-kit.md`](branding-and-packaging/mascot-brand-kit.md) — 吉祥物品牌套装模板

### `editing-workflows/` — 编辑工作流（5）
- [`editing-workflows/background-replacement.md`](editing-workflows/background-replacement.md) — 背景替换工作流模板
- [`editing-workflows/local-object-replacement.md`](editing-workflows/local-object-replacement.md) — 局部对象替换工作流模板
- [`editing-workflows/object-removal.md`](editing-workflows/object-removal.md) — 杂物去除工作流模板
- [`editing-workflows/portrait-local-edit.md`](editing-workflows/portrait-local-edit.md) — 人像局部修改工作流模板
- [`editing-workflows/product-retouching.md`](editing-workflows/product-retouching.md) — 产品精修工作流模板

### `grids-and-collages/` — 网格与拼贴（5）
- [`grids-and-collages/ad-banner-multi-grid.md`](grids-and-collages/ad-banner-multi-grid.md) — 跨行业混合广告 Banner 网格模板
- [`grids-and-collages/anime-pitch-board.md`](grids-and-collages/anime-pitch-board.md) — 动漫立项 Pitch Board 模板
- [`grids-and-collages/banner-grid-2x2.md`](grids-and-collages/banner-grid-2x2.md) — 2×2 营销 Banner 网格模板
- [`grids-and-collages/lookbook-grid.md`](grids-and-collages/lookbook-grid.md) — Lookbook / 9 宫格信息图模板
- [`grids-and-collages/mixed-style-multi-panel.md`](grids-and-collages/mixed-style-multi-panel.md) — 多风格混合多面板拼贴模板

### `infographics/` — 信息图（6）
- [`infographics/bento-grid-infographic.md`](infographics/bento-grid-infographic.md) — 便当格 / 模块化信息图模板
- [`infographics/comparison-infographic.md`](infographics/comparison-infographic.md) — 对比信息图模板
- [`infographics/hand-drawn-infographic.md`](infographics/hand-drawn-infographic.md) — 手绘风信息图模板
- [`infographics/kpi-dashboard-infographic.md`](infographics/kpi-dashboard-infographic.md) — KPI 仪表盘式信息图模板
- [`infographics/legend-heavy-infographic.md`](infographics/legend-heavy-infographic.md) — 高图例密度信息图模板
- [`infographics/step-by-step-infographic.md`](infographics/step-by-step-infographic.md) — 步骤 / 流程信息图模板

### `maps/` — 地图类视觉（5）
- [`maps/food-map.md`](maps/food-map.md) — 手绘城市美食地图模板
- [`maps/illustrated-city-map.md`](maps/illustrated-city-map.md) — 手绘城市风貌地图模板
- [`maps/itinerary-day-trip-map.md`](maps/itinerary-day-trip-map.md) — 一日游 / 单日行程图模板（左侧 stops + 右侧画面地图）
- [`maps/store-distribution-map.md`](maps/store-distribution-map.md) — 门店分布图模板
- [`maps/travel-route-map.md`](maps/travel-route-map.md) — 旅行路线图模板

### `portraits-and-characters/` — 人物与角色肖像（5）
- [`portraits-and-characters/character-sheet.md`](portraits-and-characters/character-sheet.md) — 角色设定 / 三视图模板
- [`portraits-and-characters/founder-portrait.md`](portraits-and-characters/founder-portrait.md) — 创始人 / 媒体大片肖像模板
- [`portraits-and-characters/pose-reference-sheet.md`](portraits-and-characters/pose-reference-sheet.md) — 姿势 / 动作参考表 N×N 模板
- [`portraits-and-characters/professional-portrait.md`](portraits-and-characters/professional-portrait.md) — 职业肖像模板
- [`portraits-and-characters/virtual-host.md`](portraits-and-characters/virtual-host.md) — 虚拟主播 / VTuber 形象模板

### `poster-and-campaigns/` — 海报与品牌主视觉（8）
- [`poster-and-campaigns/banner-hero.md`](poster-and-campaigns/banner-hero.md) — Web Banner / Hero 模板
- [`poster-and-campaigns/biomimetic-concept-poster.md`](poster-and-campaigns/biomimetic-concept-poster.md) — 仿生 / 工业设计概念海报模板
- [`poster-and-campaigns/brand-poster.md`](poster-and-campaigns/brand-poster.md) — 品牌主海报模板
- [`poster-and-campaigns/campaign-kv.md`](poster-and-campaigns/campaign-kv.md) — Campaign Key Visual 模板
- [`poster-and-campaigns/character-catalog-poster.md`](poster-and-campaigns/character-catalog-poster.md) — 角色清单 / 系列卡片信息图海报模板
- [`poster-and-campaigns/editorial-cover.md`](poster-and-campaigns/editorial-cover.md) — 杂志 / 编辑封面模板
- [`poster-and-campaigns/lineup-comparison-poster.md`](poster-and-campaigns/lineup-comparison-poster.md) — 系列产品 / 型号 Lineup 对比信息图海报模板
- [`poster-and-campaigns/vintage-editorial-infographic.md`](poster-and-campaigns/vintage-editorial-infographic.md) — 复古档案 / 编辑式信息图海报模板

### `product-visuals/` — 产品视觉（6）
- [`product-visuals/ecommerce-marketing-board.md`](product-visuals/ecommerce-marketing-board.md) — 中式电商一图全销售看板模板
- [`product-visuals/exploded-view-poster.md`](product-visuals/exploded-view-poster.md) — 产品爆炸视图海报模板
- [`product-visuals/lifestyle-product-scene.md`](product-visuals/lifestyle-product-scene.md) — 生活方式产品场景图模板
- [`product-visuals/packaging-showcase.md`](product-visuals/packaging-showcase.md) — 包装展示图模板
- [`product-visuals/premium-studio-product.md`](product-visuals/premium-studio-product.md) — 高级影棚产品图模板
- [`product-visuals/white-background-product.md`](product-visuals/white-background-product.md) — 白底电商主图模板

### `scenes-and-illustrations/` — 场景插画（4）
- [`scenes-and-illustrations/concept-scene.md`](scenes-and-illustrations/concept-scene.md) — 概念 / 大场景插画模板
- [`scenes-and-illustrations/healing-scene.md`](scenes-and-illustrations/healing-scene.md) — 治愈系场景插画模板
- [`scenes-and-illustrations/minimalist-mood-scene.md`](scenes-and-illustrations/minimalist-mood-scene.md) — 极简氛围插画模板
- [`scenes-and-illustrations/picture-book-scene.md`](scenes-and-illustrations/picture-book-scene.md) — 童书 / 绘本场景插画模板

### `slides-and-visual-docs/` — 幻灯片与讲解图（4）
- [`slides-and-visual-docs/dense-explainer-slides.md`](slides-and-visual-docs/dense-explainer-slides.md) — 高密度讲解型 Slides 模板
- [`slides-and-visual-docs/educational-diagram-slide.md`](slides-and-visual-docs/educational-diagram-slide.md) — 教学示意 Slide 模板
- [`slides-and-visual-docs/policy-style-slide.md`](slides-and-visual-docs/policy-style-slide.md) — 政策 / 政府风说明 Slide 模板
- [`slides-and-visual-docs/visual-report-page.md`](slides-and-visual-docs/visual-report-page.md) — 商业视觉报告页模板

### `storyboards-and-sequences/` — 分镜、漫画与流程板（8）
- [`storyboards-and-sequences/anime-key-visual.md`](storyboards-and-sequences/anime-key-visual.md) — 动漫 Key Visual 单图模板
- [`storyboards-and-sequences/character-relationship-diagram.md`](storyboards-and-sequences/character-relationship-diagram.md) — 人物关系图模板
- [`storyboards-and-sequences/cinematic-storyboard-grid.md`](storyboards-and-sequences/cinematic-storyboard-grid.md) — 电影感叙事分镜 contact sheet 模板
- [`storyboards-and-sequences/four-panel-comic.md`](storyboards-and-sequences/four-panel-comic.md) — 4 格漫画模板
- [`storyboards-and-sequences/manga-spread-page.md`](storyboards-and-sequences/manga-spread-page.md) — 漫画跨页 / 多分镜页模板
- [`storyboards-and-sequences/process-photo-board.md`](storyboards-and-sequences/process-photo-board.md) — 真人摄影流程图 / 装备穿戴 / 操作流程板模板
- [`storyboards-and-sequences/product-tvc-storyboard.md`](storyboards-and-sequences/product-tvc-storyboard.md) — 产品 TVC 商业广告分镜板模板
- [`storyboards-and-sequences/recipe-process-flowchart.md`](storyboards-and-sequences/recipe-process-flowchart.md) — 食谱 / 流程步骤图模板

### `technical-diagrams/` — 技术架构图（7）
- [`technical-diagrams/er-diagram.md`](technical-diagrams/er-diagram.md) — ER 图 / 数据模型图模板
- [`technical-diagrams/flowchart-decision.md`](technical-diagrams/flowchart-decision.md) — 流程图 / 决策图模板
- [`technical-diagrams/mind-map-tech.md`](technical-diagrams/mind-map-tech.md) — 技术主题思维导图模板
- [`technical-diagrams/network-topology.md`](technical-diagrams/network-topology.md) — 网络拓扑图模板
- [`technical-diagrams/sequence-diagram.md`](technical-diagrams/sequence-diagram.md) — 时序图模板
- [`technical-diagrams/state-machine.md`](technical-diagrams/state-machine.md) — 状态机 / 生命周期图模板
- [`technical-diagrams/system-architecture.md`](technical-diagrams/system-architecture.md) — 系统架构图模板

### `typography-and-text-layout/` — 字体与版式（2）
- [`typography-and-text-layout/bilingual-layout-visual.md`](typography-and-text-layout/bilingual-layout-visual.md) — 双语 / 多语版式视觉模板
- [`typography-and-text-layout/title-safe-poster.md`](typography-and-text-layout/title-safe-poster.md) — 大字主张 / Title-Safe 海报模板

### `ui-mockups/` — UI 样机（6）
- [`ui-mockups/chat-interface-scene.md`](ui-mockups/chat-interface-scene.md) — 聊天界面 / 对话气泡场景模板
- [`ui-mockups/landing-page-case-study.md`](ui-mockups/landing-page-case-study.md) — 长页面 Landing Page / Case Study UI 样机模板
- [`ui-mockups/live-commerce-ui.md`](ui-mockups/live-commerce-ui.md) — 电商直播 / 社交直播 UI 样机模板
- [`ui-mockups/product-card-overlay.md`](ui-mockups/product-card-overlay.md) — 商品卡叠加样机模板
- [`ui-mockups/short-video-cover-ui.md`](ui-mockups/short-video-cover-ui.md) — 短视频封面 / Stream 缩略图 UI 模板
- [`ui-mockups/social-interface-mockup.md`](ui-mockups/social-interface-mockup.md) — 社交平台界面样机模板
