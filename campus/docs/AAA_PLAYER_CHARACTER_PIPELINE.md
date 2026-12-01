# 科大云宇宙 · 3A 写实可操控角色全链路资产流与经验沉淀

> 本文档沉淀了 **科大云宇宙（USTC Cloud Universe）** 全部 5 位 3A 写实主角从 **Codex 生图设定 → 正交三视图 → 云端混元 3D V3.6 建模 → 冠军自动化绑骨/独立分件/双眼对称/分人设动捕 → Godot 4.7.1 Forward+ 实机 IK 与防穿裙物理 → 60 FPS 展示视频录制** 的完整生产标准、Prompt 模板、参数配置与踩坑总结，供团队直接复用扩充新角色。

---

## 一、Codex ImageGen 3A 角色生图与三视图经验沉淀

### 1. 工具与调用配置原则
- **首选生图引擎**：优先使用 **Codex 内置 ImageGen**（经实测，在 3A 次世代写实东亚人物五官审美、服饰材质纹理、布料褶皱与整体光影一致性上明显优于 Nano Banana 等通用生图模型）。
- **推理与算力配置**：使用 `gpt-6.2-sol`（`high` / `xhigh`）或 `gpt-6.2-astra`（`high` / `xhigh` / `ultra`）驱动任务。
- **单次单图原则（防 MCP 超时）**：通过 `codex_run` / `codex_reply` 调用 ImageGen 时，**每次 MCP 调用严格只生成 1 张图**（确保稳定在 3 分钟 MCP 超时以内）；多张图通过同一 `thread_id` 串联 `codex_reply` 连续生成，既能保持人物脸型与穿搭高度一致，又不会触发超时中断。

### 2. 第一步：主概念定妆图 Prompt 模板（Concept Sheet）
目标：先锁死“颜值、身材比例、材质层次与人设辨识度”，获得团队/用户认可后再出三视图。

```text
Ultra-detailed AAA next-gen 3D CG character render (Unreal Engine 5 / Stellar Blade / Final Fantasy VII Remake visual fidelity), full-body standing portrait of a [height & age, e.g., 20-year-old East Asian university female student], [persona & expression, e.g., cool aloof serene beauty, porcelain skin, sharp symmetrical almond eyes, subtle coral eyeshadow, delicate lips].
Hairstyle: [exact hairstyle, e.g., sleek long straight jet-black hair / high energetic ponytail with loose face-framing bangs].
Outfit: [explicit layered modular outfit with material callouts — e.g., tailored matte charcoal wool cropped blazer over white ribbed cotton tube top, pleated dark plaid wool mini-skirt with metallic silver buckle, semi-sheer thigh-high stockings, glossy leather combat boots / slim stiletto heels].
Lighting & Backdrop: Soft neutral studio daylight with subtle rim light, clean seamless neutral light-gray studio backdrop (#B4BAC2), natural balanced standing pose, sharp focus from head to toe, 8K PBR skin/fabric/leather micro-texture detail.
Strict constraints: Photorealistic 3A game CG quality (not 2D flat anime), perfectly symmetrical left and right eyes, anatomically accurate 5 fingers on each hand, zero text, zero watermark, zero extra limbs, zero props held in hands.
```

### 3. 第二步：正交三视图 Prompt 模板（3-View Orthographic Turnaround）
目标：为云端多视图 3D 重建提供**几何完全一致、零遮挡、零透视畸变**的正面 / 左侧 / 背面三视图。

```text
Strict 3-view orthographic 3D character modeling turnaround sheet on a flat uniform neutral studio gray background (#B4BAC2): LEFT panel = exact front view, CENTER panel = exact left-side profile view, RIGHT panel = exact back view.
Character identity: 100% faithful match to the approved concept design ([hairstyle, face, outfit, shoes, accessories]), identical head height, shoulder level, waist level, skirt hem level, and sole ground line aligned horizontally across all three views.
MANDATORY A-POSE FOR RIGGING:
- Arms angled symmetrically downward at 38–42 degrees away from the torso (clear open armpit gap, hands well away from hips/skirt).
- Palms facing slightly inward/downward with all 5 fingers naturally straight and slightly separated (no clenched fists, no fused fingers).
- Legs standing straight and slightly apart (15–20 cm clear gap between inner thighs, knees, calves, and boots so inner-thigh topology stays completely clean).
- Head facing strictly straight forward in front view, perfectly symmetrical left and right eyes gazing straight ahead.
Lighting: Flat, even, shadowless Delight studio lighting (no dramatic side shadows, no colored neon reflections, no floor shadow) so 3D reconstruction extracts clean albedo PBR textures.
Strict negative constraints: NO perspective foreshortening, NO dynamic pose, NO turning head, NO crossed legs, NO text labels, NO measurement lines, NO grid, NO watermark, NO props.
```

### 4. 三视图切分与上传防坑清单（直接决定 3D 脸型对称度！）
- **严禁只传单张图或整张拼接图**：将三视图精准裁切为 3 张独立方形/竖幅图（`tripo_01_front.png`、`tripo_02_left.png`、`tripo_03_back.png`），三张图的**头顶与脚底留白比例必须保持一致**。
- **大小眼根因预防**：单图生成或正/侧视眼位高度未对齐时，3D 重建极易出现左右大小眼；除三视图严格对齐外，我们在下游管线内置了 3D+4K 贴图双域对称修复（见第三节）。
- **头发与衣服防粘连**：如后续要做高马尾物理，三视图中马尾在侧面应与后背留出清晰轮廓；裙摆下沿应完整露出大腿根与鞋靴轮廓。

---

## 二、云端 3D 写实重建工作流（严禁本地重推理）

> **硬件红线**：严禁在本地 PC 运行 PyTorch / 扩散模型 / Hunyuan3D 等重型本地 AI 推理（极易导致显存/内存耗尽死机）。全部 3D 生成均走云端算力，本地仅运行轻量 Blender 脚本、Godot 引擎与 FFmpeg 转码。

1. **主力方案：腾讯混元 3D V3.6 云端工作室（首选）**
   - 入口：`https://3d.hunyuan.tencent.com/studio/creation/model/high`
   - 输入模式：**多视图（正 / 左 / 背 3 张裁切图）**
   - 导出规格：**高精度 200 万面（~1.8M–2.0M polys）+ 8K Delight PBR 贴图 GLB**（单源模约 170–193 MB，归档在本地 `campus/references/<id>/hunyuan_v36_2m_8k_raw.glb`，不入 Git 仓库）。
   - 实测效果：五官、十指、织物褶皱与首饰精度较开源 2.1 高出两代，本项目 5 位主角已 5/5 全部采用 V3.6 源模。
2. **云端备选方案：Google Colab Pro / Ultra（L4 24GB / A100 40–80GB）**
   - 云端脚本归档：[USTC_AAA_Character_Factory_A100.ipynb](../tools/USTC_AAA_Character_Factory_A100.ipynb)（用于 V3.6 每日免费额度耗尽或定制开源流程时）。

---

## 三、冠军自动化绑骨、分件与分人设动捕管线（`champion_rig_pipeline`）

经角色 01 客观双轨对决测试后，正式确立以 **Codex `gpt-6.2-astra`（`ultra`）绑骨动捕内核 + Antigravity Godot Forward+ PBR 材质守卫** 作为全部角色的唯一量产标准：

- 管线源码目录：[campus/blender/scripts/champion_rig_pipeline/](../blender/scripts/champion_rig_pipeline/README.md)
- 核心依赖模块：[build_aaa_hero.py](../blender/scripts/build_aaa_hero.py)、[modular_cloth_splitter.py](../blender/scripts/modular_cloth_splitter.py)
- 开源 CC0 动捕库：Quaternius Universal Animation Library（`AnimationLibrary_Godot_Standard.gltf`，克隆至 `campus/references/open_source_mocap/quaternius_ual/`）

### 1. 五大核心技术壁垒
1. **双眼 3D 几何 + 4K 贴图精准对称修复（`eye_symmetry` + `eye_z`）**
   - 在 `prepare_surface.py` 调用 `build_aaa_hero.apply_eye_symmetry_and_polish(..., eye_z=profile.eye_z)`，按每个角色实际瞳孔高度（例如高马尾 `hero_female_b` 为 `1.540 m`，细高跟无高马尾 `hero_female_d` 为 `1.582 m`）自动锁定眼眶与眉峰包络，将更美观一侧的 **3D 顶点与 4K Albedo / Normal（含切线 X 翻转）/ ORM** 精确重心坐标镜像到另一侧，彻底消除大小眼与眉高差，且绝不触碰额前刘海。
2. **AAA 模块化服装分件与防穿帮内衬重建（`geometry.py` / `surface_labels.py`）**
   - 绝不保留“衣服与皮肤焊死”的整体网格，自动拆分为 5 大独立组件：`Hero_Body_Skin`、`Hero_Hair`、`Hero_Outer_Jacket`、`Hero_Pleated_Skirt`（女）/ `Hero_Cloth_Trousers`（男）、`Hero_Boots_Accessories`。
   - **女角色裙底工艺**：沿真实水平切面轮廓重建内侧大腿、生成封口黑色安全裤内衬、为裙摆底边执行 **644–1856 边 UV 清洗卷边**（仰视跳跃零破洞），并对后背长发/马尾分离处执行双侧封口（`close_free_hair_interfaces`）。
   - **男角色长裤工艺**：长裤与夹克腰线、切尔西靴口执行共享拓扑权重锁定，实测接缝开裂 **`0.0 mm`**、双腿串权重 **`0.0%`**。
3. **三角面切片十指拟合与腋下约束权重（`hands.py` / `rig.py`）**
   - 直接对真实手部三角面做三截面切片反算 10 指 30 节骨骼与掌面法向；采用共享拓扑权重场 + 腋下约束图平滑 + 独立十指胶囊 + 严格 Top-4 归一化，实现 **`100.0%` 平滑着色、`0` 非归一、`0` 超 4 骨影响、`0.0%` 跨腿/裙腿/发胸串权重**。
4. **Godot 4.7 Forward+ ORM 红色通道防黑屏守卫（关键避坑！）**
   - **踩坑实录**：混元 3D V3.6 导出的 `ORM` 贴图仅填充 `G=Roughness`、`B=Metallic`，其 **`R` 通道全为 `0.0`**。如果把 `R` 误连到 `glTF Material Output -> Occlusion`，Blender EEVEE 会忽略而显示正常，但 **Godot 4.7 Forward+ 会将其当作 `0.0` AO，导致角色正面漆黑！**
   - **永久守卫**：导出前强制检测 `orm_red_mean > 0.05` 才允许连 AO，同时用 `modular_cloth_splitter._clone_part_material()` 为皮肤/织物/头发/靴饰分别隔离金属度、光泽度与 Sheen 通道，并在审计阶段强制校验所有 GLB 材质 JSON 零假 `occlusionTexture`。
5. **分人设仪态动捕 + 微分无滑移鞋底接地 IK（`config.py` / `motion.py`）**
   - 摒弃“男女共用同一套田径短跑（`Sprint_Loop`）与大劈叉跳跃”导致女生动作大开大合的问题：
     - **4 位女生**均采用 **`Walk_Formal_Loop`**（9–13 cm 窄轨/猫步走姿）+ **`Jog_Fwd_Loop`**（6°–12° 挺拔轻跑，小臂贴身内收）+ **并膝雅致轻跃** + **15–18 cm 贴身垂臂待机**，并按高跟/长靴/玛丽珍/马丁靴定制足滚角度与步幅。
     - **男神（1.82 m）**采用挺拔冷峻的 3A 校园走/跑/跳仪态（24 cm 待机、15.5° 利落前倾）。
   - 直接在真实靴底/鞋跟顶点云上积分无滑移滚动接触方程 $\mathrm{d}y_{\text{ankle}} / \mathrm{d}\theta = z_{\text{contact}}(\theta)$，配合 Godot `.glb.import` 的 **`animation/fps = 384.0`** 与 **`AnimationPlayer optimizer/enabled = false`**，在 Godot 实机 **768 Hz** 采样下达成 **`≤ 0.68 mm` 鞋底接地误差、`0.009–0.052 mm` 支撑脚漂移、`0.0 mm / 0.0°` 循环闭合、全程零穿地**。

### 2. 一键量产与复检命令
```powershell
# 单角色完整重做（从 2M 源模到桌面 4K + 网页 2K GLB + 审图 + 发布）
$env:OPENBLAS_NUM_THREADS='1'
python -B campus/blender/scripts/champion_rig_pipeline/run.py hero_female_d --from-stage prepare --through publish

# 仅修改动作仪态（直接复用缓存 rig.blend，全 5 角色仅需几分钟）
python -B campus/blender/scripts/champion_rig_pipeline/run.py --from-stage export --through publish

# 执行 Godot 4.7.1 导入、384 Hz 配置与 768 Hz 原生骨骼/鞋底审计
python -B campus/blender/scripts/champion_rig_pipeline/run.py --engine-only
```

---

## 四、Godot 4.7.1 Forward+ 运行时系统与防穿裙物理

| 脚本文件 | 核心能力 |
| :--- | :--- |
| [player_avatar.gd](../godot/scripts/player_avatar.gd) | 5 主角 + 经典同学 `F6` 实时热切换；皮肤独占 Forward+ SSS；按角色定制步频播放倍率；**双独立 `SpringBoneSimulator3D` 解耦物理** |
| [aaa_ik_modifier.gd](../godot/scripts/aaa_ik_modifier.gd) | 原生 `SkeletonModifier3D`（叠在弹簧物理之前）：实时地形双骨足部 IK、加减速脊柱倾角、转向侧倾与视线追踪（Head Look-At） |
| [second_order_dynamics.gd](../godot/scripts/second_order_dynamics.gd) | 二阶动力学弹簧求解器，提供丝滑启停惯性与第三人称镜头阻尼 |
| [character_reel_recorder.gd](../godot/scripts/character_reel_recorder.gd) | 零 HUD 60 FPS 电影焦段展示录制器（配合 `--write-movie --fixed-fps 60` + FFmpeg CRF 19 一键出片） |
| [hero_showcase_qa.gd](../godot/scripts/hero_showcase_qa.gd) / [skirt_diag_qa.gd](../godot/scripts/skirt_diag_qa.gd) | 自动化实机樱花大道 5 角色巡检与裙摆近景防穿模回归工具 |

### 防穿裙物理关键设计（解决 9.4 m/s 实机穿模的根因与方案）
- **根因**：早期将高马尾与 8 向裙摆放在同一个世界空间 `SpringBoneSimulator3D` 中并施加 `0.55` 反向风阻，同时缺少 `Hips` 骨盆/臀部碰撞体，导致 9.4 m/s 奔跑时前裙被吹进大腿、后裙因世界速度惯性滞后向上翻折穿臀。
- **终版解法**：
  1. **`AAAHairSpringBones`** 独立管理高马尾（`CENTER_FROM_WORLD_ORIGIN = 0` + 微风与风阻 + `ColHead` / `ColChest`），高速奔跑依然飘逸。
  2. **`AAASpringBones`** 独立管理 8 向裙摆与微幅物理，改用 **`CENTER_FROM_BONE = 2`（`center_bone_name = "Hips"`）** + 零反向风阻 + `stiffness = 3.85 / drag = 0.74`，并按每位女角色真实静息骨架动态生成 **7 组下半身碰撞体**：`ColPelvis`（骨盆中心球）+ `ColGluteL/R`（左右臀部防穿球）+ `ColThighL/R`（贴合真实腿长的大腿胶囊）+ `ColHipGuardL/R`（大腿根护盾球）。

---

## 五、全部 5 位 3A 主角资产注册表与终版验收指标

全员通过 768 Hz Godot 实机审计（[all_5_summary.json](../references/champion_eval/all_5_summary.json)：`passed = true`，`godot_import_exit_code = 0`）：

| # | 角色 ID / 名称 | 身高 & 特色配置 | 桌面 4K / 网页 2K 资产 | 骨骼 / 物理链 | 768 Hz 接地误差 / 漂移 | 60 FPS 实机展示视频 |
| :---: | :--- | :--- | :--- | :---: | :---: | :--- |
| **01** | `hero_female_b`<br>高马尾甜酷女神 | `1.70 m` · 双眼对称(`1.540m`) · 高马尾 + 百褶裙 | [hero_female_b.glb](../godot/assets/hero_female_b.glb) (`71.2 MB`)<br>[web](../godot/assets/hero_female_b_web.glb) (`34.7 MB`) | 76 骨 · 11 链 | `0.683 mm` / `0.020 mm` | [01_高马尾甜酷女神.mp4](../showcase_videos/01_%E9%AB%98%E9%A9%AC%E5%B0%BE%E7%94%9C%E9%85%B7%E5%A5%B3%E7%A5%9E_hero_female_b.mp4) |
| **02** | `hero_female_a`<br>黑长卷高定御姐 | `1.72 m` · T 台 10 cm 窄步轨 · 过膝靴 + 百褶裙 | [hero_female_a.glb](../godot/assets/hero_female_a.glb) (`66.5 MB`)<br>[web](../godot/assets/hero_female_a_web.glb) (`33.3 MB`) | 71 骨 · 10 链 | `0.678 mm` / `0.019 mm` | [02_黑长卷高定御姐.mp4](../showcase_videos/02_%E9%BB%91%E9%95%BF%E5%8D%B7%E9%AB%98%E5%AE%9A%E5%BE%A1%E5%A7%90_hero_female_a.mp4) |
| **03** | `hero_female_c`<br>清冷学院女神 | `1.70 m` · 轻静学院步伐 · 格纹百褶裙 + 玛丽珍 | [hero_female_c.glb](../godot/assets/hero_female_c.glb) (`72.1 MB`)<br>[web](../godot/assets/hero_female_c_web.glb) (`35.7 MB`) | 71 骨 · 10 链 | `0.659 mm` / `0.017 mm` | [03_清冷学院女神.mp4](../showcase_videos/03_%E6%B8%85%E5%86%B7%E5%AD%A6%E9%99%A2%E5%A5%B3%E7%A5%9E_hero_female_c.mp4) |
| **04** | `hero_female_d`<br>新中式冷美人 | `1.70 m` · 双眼对称(`1.582m`) · 细高跟 9 cm 碎步 + 樱花裙 | [hero_female_d.glb](../godot/assets/hero_female_d.glb) (`67.9 MB`)<br>[web](../godot/assets/hero_female_d_web.glb) (`34.0 MB`) | 71 骨 · 10 链 | `0.597 mm` / `0.009 mm` | [04_新中式冷美人.mp4](../showcase_videos/04_%E6%96%B0%E4%B8%AD%E5%BC%8F%E5%86%B7%E7%BE%8E%E4%BA%BA_hero_female_d.mp4) |
| **05** | `hero_male_e`<br>冷峻校园男神 | `1.82 m` · 修身长裤零缝 · 切尔西靴 + 挺拔步态 | [hero_male_e.glb](../godot/assets/hero_male_e.glb) (`67.3 MB`)<br>[web](../godot/assets/hero_male_e_web.glb) (`30.5 MB`) | 53 骨 · 0 链 | `0.623 mm` / `0.052 mm` | [05_冷峻校园男神.mp4](../showcase_videos/05_%E5%86%B7%E5%B3%BB%E6%A0%A1%E5%9B%AD%E7%94%B7%E7%A5%9E_hero_male_e.mp4) |

### 60 FPS 展示视频复录命令
```powershell
# 录制单个角色（idx: 0=高马尾, 1=高定御姐, 2=学院女神, 3=新中式, 4=校园男神）
Godot_v4.7.1-stable_win64_console.exe --audio-driver Dummy --resolution 1600x900 --fixed-fps 60 `
  --write-movie raw.avi --path campus/godot -- --character-reel=0
# 按日志 REEL_META.start_frame 裁掉启动帧并压制通用 H.264 MP4
ffmpeg -y -ss <trim_sec> -i raw.avi -c:v libx264 -preset medium -crf 19 -pix_fmt yuv420p -movflags +faststart -an out.mp4
```
