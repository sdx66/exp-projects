"""
config.py - 全局常量与可调参数

数值的“唯一事实来源”现在是 data/*.json（共 9 个，由 gamedata.py 启动时读取）：
  - 科技树/科技效果   → data/tech.json
  - 配方/工具/武器/材料 → data/recipes.json
  - 敌人类型/掉落      → data/enemies.json
  - 刷怪点种类/侦察兵  → data/spawners.json
  - 波次构成          → data/waves.json
  - 塔属性           → data/towers.json
  - 传送带类型        → data/belts.json
  - 电线类型          → data/wires.json
  - 电力（电站/电池/燃料）→ data/power.json

本文件只保留纯工程/渲染常量（窗口、相机、物理、存档版本等）与无法归入
上述九类的少量数值（初始金钱、升级倍率等）。
"""

# ─── 日志 ──────────────────────────────────────────────────
# raylib 日志阈值。"warning"=过滤 INFO 噪声(VAO/Mesh/Texture/Shader 的上传卸载
# 行); "error"=仅保留错误; "none"=静默。默认 warning:保留真正的警告与错误。
LOG_LEVEL = "warning"

# ─── 窗口 ──────────────────────────────────────────────────
WINDOW_WIDTH = 1280
WINDOW_HEIGHT = 720
WINDOW_TITLE = "Seeded Tower Defense"
TARGET_FPS = 240
FPS_UPDATE_INTERVAL = 0.25    # FPS 统计/刷新窗口（秒）

# ─── 游戏倍速 ──────────────────────────────────────────────
# 可切换的游戏速度倍率（低档细步进 ±0.5，高档翻倍；循环：8x → 下一档回 1x）。
# 仅缩放游戏模拟（世界时间），不影响相机/UI（操作时间），见 game.Game.update。
GAME_SPEEDS = (1.0, 1.5, 2.0, 3.0, 4.0, 6.0, 8.0)

# ─── 世界 ──────────────────────────────────────────────────
WORLD_HEIGHT = 2048    # 地形最大高度（方块数）
BLOCK_SIZE = 1.0       # 每个方块的世界单位大小

# ─── 区块（无限地形） ────────────────────────────────────
CHUNK_SIZE = 16               # 区块边长（方块数）
RENDER_DISTANCE = 5           # 渲染距离（区块数，2D 模式用）
# 3D 雾：以默认相机距离为基准（距离42下雾=70/150，雾距拉远，视野更清晰）；
# 拉远时雾远近随相机距离等比放大，但以 CAMERA_VIEW_DISTANCE_MAX 为上限。
# CAMERA_VIEW_DISTANCE_MAX 同时封顶 3D 地形加载/剔除半径，避免拉远到 2000+ 时
# 一次性生成上万区块网格卡死帧率（超界被满雾盖住，无露边）。
FOG_NEAR = 70.0               # 基准雾起始距离（世界单位）
FOG_FAR = 150.0               # 基准雾完全遮挡距离（世界单位）
CAMERA_DISTANCE_DEFAULT = 42.0  # 相机初始/参考距离，雾缩放基准
CAMERA_VIEW_DISTANCE_MAX = 450.0  # 3D 地形加载/雾远上限（世界单位，防卡顿）
FOG_DENSITY = 0.018           # 全局雾密度（备用）
# 3D 地形朝向光影（v5.24）：固定世界方向主光，按面朝向把明暗直接烘进顶点色
# （见 renderer._face_color_lut / render/terrain3d.py 的 face_defs）。
# 顺序 = (+Y, -Y, +X, -X, +Z, -Z)；顶面最亮、底面最暗。
# 侧面刻意让 X 与 Z 一明一暗：任意 90° 视角至少能看到一亮一暗两个墙面，
# 相邻方块/台阶的朝向差异因此可辨；不再做逐格边缘 AO。
TERRAIN_FACE_SHADE = (1.00, 0.55, 0.88, 0.70, 0.68, 0.92)
MAX_LOADED_CHUNKS = 1440      # 3D 视锥加载需要覆盖相机到目标之间的区块
MAX_CHUNK_MESHES = 1024
MAX_PROP_MESHES = 1024
CACHE_VISIBLE_FACTOR = 3      # 缓存至少覆盖当前可见区旋转一周的工作集

# 3D 区块流式加载：每帧用于生成/建网格的时间预算（毫秒）。
# 缺口按距离由近到远逐帧补齐，避免一次卡死数百毫秒；首帧仍一次性建完。
CHUNK_BUILD_BUDGET_MS = 4.0

# ─── 大本营 ──────────────────────────────────────────────────
BASE_HEALTH = 100             # 大本营最大生命值
BASE_RADIUS = 3.0             # 大本营半径
# 海洋种子（base_center_height(0,0) < OCEAN_H，大本营原本落海）的"基地岛"半径：
# 把基地平整圆盘从 BASE_RADIUS+3 放大到该值并垫高成陆地，使大本营落海的种子
# 也能玩（N2-01）。下界依据：刷怪点粗格间距 SPAWNER_GRID=18，_spawner_roll 只
# 排除距基地 <18 的粗格，最近允许粗格中心 (±18,0)/(0,±18) 距基地 18、其对角
# (±18,±18) 距 ~25.5；各自 3×3 粗格邻域最远角到基地 18+18√2≈43.5 / 25.5+18√2
# ≈51 —— 半径须 ≥51 才能让这些粗格的 3×3 邻域整片落岛（多数陆地判定成立）。
# 实取 72（而非下界 51）：多包进一圈粗格，使深洋种子（半径数百格内无任何自然
# 陆地、刷怪点只能出在岛上，如 seed 49）有足够候选粗格通过 density 掷骰，避免
# 岛上 0 刷怪点。陆地种子不用此半径（保持 BASE_RADIUS+3 不变）。
BASE_ISLAND_RADIUS = 72.0
# 海洋种子基地岛垫高的归一化高度（陆地种子永不触发，故不影响其数值）。
# 取 0.06：> OCEAN_H(0.04) 判陆地、表面 y=int(0.06*2048)=122 高于恒定海平面
# sea_top=81（柱非海洋、不淹）；< 0.18 高地阈值 → 群系走 plains/forest 低地链
# （非 ocean、宝箱表非空）；< SNOW_SURFACE_RATIO 且 temp 不极低 → 不积雪。
BASE_ISLAND_HEIGHT = 0.06
# 敌人到达大本营的伤害见 data/enemies.json -> global.base_damage

# ─── 种子 ──────────────────────────────────────────────────
DEFAULT_SEED = 42      # 默认种子

# ─── 噪声（多级 FBM，每级参数自由定制） ──────────────────────
# 每级 = (频率倍率, 振幅权重, 种子偏移)，级数任意：
#   0 级 → 常数 0；1 级 → 等价单级值噪声；N 级 → N 级加权叠加。
# 频率倍率作用在"调用点传入的坐标"上：
#   height / moisture 调用点传原始世界坐标 → 此处频率即有效绝对频率（每世界格）；
#   ore 调用点传切平面坐标 (x*0.5, z*0.5 + y*0.3)、
#   path 传 (cx*0.06, cz*0.06 + path_index*10) → 频率 1.0 表示沿用该坐标本身。
# 种子偏移加在 base_seed 之上；振幅权重之和为 0 时该噪声退化为常数 0。
# 改动此表会改变同种子下的世界生成结果（预期行为）；存档不存地形，无需迁移。
#
# height 额外管线（chunk.natural_height* 按序执行，均可独立关闭）：
#   ① warp   域扭曲：两组噪声把采样坐标推离原位，让大陆边界/山脉走向
#            呈流动状。strength=0 或无此键 → 精确跳过（逐位还原旧公式）。
#   ② param  参数噪声：低频场 P ∈ [0,1) 逐点调制高度 levels 中
#            mod_levels 指定层级的振幅/频率——
#              amp_scale  = 1 + amp_depth  * (2P-1)
#              freq_scale = 1 + freq_depth * (2P-1)
#            P 低的区域细节振幅被压低 → 地形平缓；两个 depth 均为 0
#            或无此键 → 精确退化为普通 FBM。
#   ③ ridged 山脊变换：r = (1 - |2n-1|)^sharpness，与原高度 n 按下式混合——
#              P'     = clamp((P - param_lo)/(param_hi - param_lo), 0, 1)
#              blend  = strength * P'^param_pow * M^mask_pow
#              n      = n*(1-blend) + r*blend
#            其中 M 是独立噪声场（mask_levels）。P（平缓度）与 M（山脊
#            在哪）联合控制：P ≤ param_lo 处 blend 精确为 0，地形不会锐利。
#            smooth_onset=True 时 P' 再过一遍 smoothstep（山脊渐进出现，
#            防"平地撞墙"的阶跃）。
#   ④ gate   细节层门控：P 低谷区把 mod_levels 层细节乘
#            floor+(1-floor)·smoothstep(P, lo→hi) 近似归零 → 干净平原/
#            高原。floor=1.0 → 恒等 1.0（逐位关闭）；依赖 param 场 P
#            （与 param 配对使用）；hi==lo 退化为阶跃门。
#   ⑤ curve  高度曲线：h = (n*1.4 + offset) 的正部 ^ power；缺省值 =
#            历史 -0.28 / 0.7（逐位不变）。
#   ⑥ coast  海岸塑形（乘性）：h ×= floor + (1-floor)·C，C 为独立低频
#            场（原始坐标采样）。floor=1.0 → 恒等 1.0（逐位不变）。
#   warp/param/ridged/gate/coast 的种子偏移与 levels 内偏移(0/1000/2000)、
#   moisture(9999)、ore(777) 均不重叠。
NOISE_CFG = {
    # 高度：6 级 —— 大陆(0.00005) + 区域基底(0.0004，未门控，窗内海陆渐变)
    #   + 中频(0.00125) + 山地(0.005) + 微地形(0.02) + 细节(0.05)
    #   （第一批定稿 F，2026-11-22：门控层 = mod_levels 2..5）
    "height": {
        "levels": [
            (0.00005, 0.45, 0), (0.0004, 0.32, 3000),
            (0.00125, 0.10, 4000), (0.005, 0.040, 1000),
            (0.02, 0.006, 5000), (0.05, 0.002, 2000),
        ],
        # ① 域扭曲：最大位移 ≈ strength（世界格）。频率取大陆~区域之间，
        #    让扭曲成"大片流动"而非逐格抖动。
        "warp": {
            "strength": 900.0,
            "seed_off_x": 31000,
            "seed_off_z": 32000,
            "levels": [(0.0002, 1.0, 0), (0.001, 0.5, 1000)],
        },
        # ② 参数噪声：低频平缓度场 P。mod_levels=(2,3,4,5) 调制中频+细节
        #    （大陆与 2500格 基底恒稳，保证平原/海陆基准稳定）。
        "param": {
            "seed_off": 33000,
            "levels": [(0.00008, 1.0, 0), (0.0004, 0.45, 100),
                       (0.001, 0.5, 5000)],
            "mod_levels": (2, 3, 4, 5),
            "amp_depth": 1.4,
            "freq_depth": 0.3,
        },
        # ③ 山脊变换：r = (1 - |2n-1|)^sharpness，与原高度 n 按下式混合——
        #              P' = clamp((P - param_lo) / (param_hi - param_lo), 0, 1)
        #              blend   = strength * P'^param_pow * M^mask_pow
        #              n       = n*(1-blend) + r*blend
        #            其中 M 是独立噪声场（mask_levels）。P' 重映射把
        #            "平缓的地方不会锐利"变成硬保证：P ≤ param_lo 处
        #            blend 精确为 0（山脊完全关闭）；P ≥ param_hi 处由 M
        #            决定山脊实际长在哪。strength=0 或无此键 → 精确跳过。
        #            strength 建议 ≤ 1。smooth_onset=True 时 P' 再过一遍
        #            smoothstep（山脊渐进出现，防"平地撞墙"的阶跃）。
        "ridged": {
            "mask_seed_off": 34000,
            "mask_levels": [(0.00015, 1.0, 0)],
            "sharpness": 1.8,
            "strength": 0.40,
            "param_lo": 0.15,
            "param_hi": 0.55,
            "param_pow": 1.2,
            "mask_pow": 1.0,
            "smooth_onset": True,
        },
        # ④ 细节层门控（B-minus 原型 v3，第一批定稿 F）：P 低谷区把
        #    mod_levels 层细节乘 floor+(1-floor)·smoothstep(P, lo→hi) →
        #    干净平原/高原。floor=1.0 为"恒等关闭"（③ 步乘 1.0，逐位
        #    不变；早期能力分支默认值）。hi==lo 退化为阶跃门。
        "gate": {
            "lo": 0.28,
            "hi": 0.52,
            "floor": 0.12,
        },
        # ⑤ 高度曲线（offset/power 配置化；offset=-0.30 把整体基准略降，
        #    让低 n 区可触海——海陆形态的杠杆，勿与幂曲线脱钩）
        "curve": {"offset": -0.30, "power": 0.7},
        # ⑥ 海岸塑形：h ×= floor + (1-floor)·C（C 为独立低频场）。
        #    floor=0.15：低 C 区更深地压向海线，配合 OCEAN_H=0.04 出
        #    海洋世界类种子（第一批实测 4/50 种子 ≥5% 海，0 全海窗）。
        "coast": {
            "seed_off": 36000,
            "levels": [(0.00006, 1.0, 0), (0.0002, 0.5, 1000)],
            "floor": 0.15,
        },
        # ⑦ 各向异性条带（B5，2026-11-23）：θ 为 λ~20000 格慢变方位角，
        #    stretch 沿 θ 轴慢变、垂直方向各向异性拉伸 → 条带；
        #    band=detail_floor+(1-detail_floor)·smoothstep(D) **同时**乘 ③ 的
        #    amp_scale（带外细节 ×detail_floor）与 ④ 的 ridged blend（带外折叠
        #    关闭）——带内山体成条、带外平缓、成带边界（B12）。校准结果
        #    an6/wl2000/df0.12：成带度 3.05×、陆地种子 p50max 22.2°。
        #    海洋世界型种子岛坡（1506 型）由 base 结构决定，本键不干预。
        #    detail_floor=1.0 为"恒等关闭"（能力分支默认），测试可覆盖。
        "bands": {
            "azimuth_seed_off": 42000,
            "azimuth_levels": [(0.00005, 1.0, 0)],
            "stretch_seed_off": 43000,
            "stretch_levels": [(0.0005, 1.0, 0)],
            "anisotropy": 6.0,
            "lo": 0.45,
            "hi": 0.62,
            "detail_floor": 0.12,
        },
        # ⑧ 河谷地形（B6′, 2026-11-23）：**复用带结构**——各向异性拉伸场 D 的
        #    低值带 = 山带间峡谷走廊（谷带窗内分布稳定，避开"绝对阈值跨窗
        #    漂移"：单频/双场差分实测均不稳定）。θ 复用 bands 的方位角场。
        #    h -= depth·profile·smoothstep(h,0.1,0.3)。**只做形态、不放水**
        #    （等 B7 玩法决策）。depth=0.0 恒等（能力分支默认）。
        "valleys": {
            "azimuth_seed_off": 42000,
            "azimuth_levels": [(0.00005, 1.0, 0)],
            "stretch_seed_off": 45000,
            "stretch_levels": [(0.0005, 1.0, 0)],
            "anisotropy": 4.0,
            "lo": 0.30,
            "hi": 0.50,
            "depth": 0.0,
        },
        # ⑨ 河流（B6+B7 Stage 2→v2，2026-11-23）：河线 = 河源场 F 相对 0.5 的
        #    零交叉（邻格变号）——**结构相对量，跨窗稳定**（探针 λ1600+500+160
        #    在 8 种子全部窗口 0.5~4.8% 河线，绕开 §15.4 的窗级绝对阈值漂移）。
        #    河线格 = 浅水（涉水减速 + 沿流场漂移）；v2 加 ⑨b 沟槽刻挖（沿河线
        #    零交叉刻光滑槽，河线在槽底跑水）。carve_depth=0 → 恒等（v1）。
        "rivers": {
            "seed_off": 46000,
            "levels": [(0.0006, 1.0, 0), (0.002, 0.7, 1000),
                       (0.006, 0.45, 2000)],
            "flow_seed_off": 47000,
            "flow_levels": [(0.000125, 1.0, 0)],
            "line_pad": 1,
            "wet": True,
            "carve_depth": 0.0024,      # 沟槽深（归一化 ≈5 格，v2）
            "trough_radius": 3.0,       # 沟槽光滑半宽（格，v2）
        },
    },
    # 湿度：3 级细节（等价原 fbm_2d(octaves=3, persistence=0.4, base=0.04)）
    #   + 2500 格低频干湿带（C9，2026-11-22，amp 0.5 温和成片——世界尺度
    #   干湿分带；实测不恶化窗内群系数（中位 2.0 持平）。"椒盐 vs 成片"
    #   取舍：项目方向为成片（§13.7 批评过椒盐），窗内多群系不追求斑点。）
    "moisture": {
        "base_seed": 9999,
        "levels": [(0.0004, 0.5, 3000),
                   (0.04, 1.0, 0), (0.08, 0.4, 1000),
                   (0.16, 0.4 * 0.4, 2000)],
    },
    # 矿脉：细节 1 级（坐标切平面在 chunk._generate，×0.5 → ~2 格小团）+ 可选
    # "带"门控（15 号，2026-11-22）：band 独立 2000 格场，rich=smoothstep(lo→hi)
    # 作乘法门——带内产量正常、带外接近 0，矿成"带"状而非逐格随机；与地形
    # 形态零耦合。mountain_bias>0（25 号，2026-11-23）：再乘
    # (1−bias) + bias·B5band_profile → 矿沿山脉带富集（带内 ×1、带外 ×0.43，
    # 保留带外少量产出，不杀矿带基线）；0 → 关（逐位等旧）。缺 band 键 →
    # 逐位等旧。
    "ore": {
        "base_seed": 777,
        "levels": [(1.0, 1.0, 0)],
        "band": {
            "seed_off": 778,
            "levels": [(0.001, 1.0, 0)],
            "lo": 0.30,
            "hi": 0.55,
            "floor": 0.02,
            "mountain_bias": 0.65,
        },
    },
    # 路径偏移：单级（种子由调用点传入）
    "path": {
        "levels": [(1.0, 1.0, 0)],
    },
    # 温度空间场（C8 气候区，2026-11-22）：temp(x,z) = base_temperature ± amp°
    # 由低频场决定（λ 10000/3300 格），再减海拔递减；四路消费方
    # （chunk._generate / minimap / worldgen._biome_and_block_pure /
    # pathfinding._climate_fields）统一走 chunk.temperature_spatial*——
    # 群系掩码链与雪山回归（寒带 temp<−10/-3）由它驱动。
    "temperature": {
        "seed_off": 40000,
        "levels": [(0.0001, 1.0, 0), (0.0003, 0.6, 1000)],
        "amp": 18.0,
    },
    # 内陆湖（缺失清单 7 号，2026-11-23）：湖池 = 湿度高 ∧ 干地 ∧ 洼盆。
    # **洼盆 = h < ±sample 环最小（结构相对量，跨窗稳定）**——湖面随当地
    # 地表（water top = 地表 + fill 格），不依赖绝对水位（绝对 LAKE_TOP 会
    # 泛滥整窗湿低地，实测绝对 h<0.12 的"低地"仅岛海种子存在、湿森林内陆
    # 全在 h~0.2-0.5，不可行）。fill 格浅水 → 全部可涉（浅深分档同河）。
    # 纯 (x,z,seed) 函数 lake_mask_vec / 湖判定缓存（worldgen 标量侧）。
    "lakes": {
        "moist": 0.60,     # 湿度门槛（moisture > 此值为"湿"）
        "sample": 6,       # 洼盆判定环半径（格，四向采样）
        "fill": 2.0,       # 湖水柱深（格；水面 = 地表 + fill）
    },
}

# ─── 存档 ──────────────────────────────────────────────────
# 存档文件格式版本。反序列化按此做迁移；未知字段一律 .get() 兜底。
# v1→v2: 新增 per-spawner 运行时状态 + 侦察怪；旧全局波次映射到最近激活点。
# v2→v3: 粗格编码 spawner id + enemy_paths dict by spawner_id。
# v3→v4: 科技树 v2 数据（262 成果 + 776 突破点，5 时代——当前 tech.json 实测值，
# 与 TECH_TREE.md 计数对齐，history#R8-R7），旧 12 科技 ID 别名映射。
# v4→v5: 寻路系统——地形编辑覆盖层/变体路径/敌人攻击与挖掘状态/塔体 HP。
# v5→v6: 加工塔——processing 存物/在制任务/手动配方字段（旧档缺字段宽松兜底为空）。
# v6→v7: 传送带物流——belts 列表 + 仓储塔 belt_export 导出白名单（旧档缺省为空）。
# v7→v8: 电力系统——wires 列表（CableSegment）+ 电力塔（电站/电池）燃料桶/电池储能字段。
# v8→v9: 开采塔——mining 段（足迹/竖井前沿与进度）（旧档缺省回退默认）。
# v9→v10: 按塔研究——研究塔 research 段（current/timer/total/queue 队列）；
#         全局 tech.researching 迁入第一座研究塔，所有科技须在研究塔上研究。
# v10→v11: 基地手研——station=false 科技无需研究塔，走基地 base_research 通道；
#         旧档缺省为空（纯增量字段，无破坏性迁移）。
# v11→v12: 分段重组——player/research/waves/entities/sim/world/ui/camera 八段；
#         稳定 entity_id（跨实体引用只写 ID：source_tower_id/attack_target_id/
#         research.towers 键）；塔研究槽迁 EntityStore.research_slots（v12 起
#         research.towers 按 tower_id 键，Tower 属性经 slot 透明访问）。
# v12→v13: 物品单位物理化——材料连续 kg、武器/工具固定质量体积、塔容量 m³、
#         传送带货物 [name,mass,head] 与 1m³/格、燃料 kg；旧件数按参考件质量换算。
SAVE_VERSION = 13

# ─── 相机 ──────────────────────────────────────────────────
CAMERA_DISTANCE_MIN = 5.0     # 拉近下限：贴近地面/海面
CAMERA_DISTANCE_MAX = 2100.0  # 拉远上限：比 WORLD_HEIGHT=2048 略多，能框住最高地形
CAMERA_ALTITUDE_DEFAULT = 0.5   # 默认仰角（~29° 侧面视角，地形更立体）
CAMERA_ALTITUDE_MIN = -1.55   # 负值：相机可低于目标、斜向上看（≈ -89°；与 MAX 对称）
CAMERA_ALTITUDE_MAX = 1.55    # 接近正上方 (pi/2 ≈ 1.5708)
CAMERA_TERRAIN_CLEARANCE = 0.2
# 眼位与实心面之间的最小停靠间隙（H9-4）：眼位不允许"恰好贴在面上"——近裁剪面
# （raylib 默认 RL_CULL_DISTANCE_NEAR=0.05）会把贴面墙整面裁掉，撞墙时墙消失、
# 直接看穿到天空（屏幕泛蓝）。所有"滑停/回退到实心面边界"的求解最后都经
# _eye_surface_standoff 把眼位推到面外 ≥ 该距离，墙面完整渲染。
# 取值必须 > 近裁剪面（0.05）；0.1 = 2× near，留足余量又不可感知。
CAMERA_WALL_STANDOFF = 0.1
# 海洋/陆地分界阈值（归一化高度）：h < OCEAN_H 为海洋柱。全项目唯一事实来源
# —— chunk._generate / world._is_land_pure / pathfinding.CorridorGrid /
# ui.minimap.compute_surface_blocks 各处字面量全部收敛到此常量
# （群系掩码链内的引用在 biomes.biome_mask_chain）。
# 第一批定稿 F 从 0.005 抬到 0.04：配合 curve.offset=-0.30 与 coast.floor，
# 使低 n 区能实际触海（先前 0.005 下全窗口海陆双峰、无法产生海洋）。
# 代价：海平面 sea_top 由 10 升到 81 格（海洋柱水更厚），BASE_ISLAND_HEIGHT
# 0.06 仍高于它，基地岛与常规陆地不受影响。
OCEAN_H = 0.04

# ─── 水系（B6+B7，2026-11-23） ───────────────────────────────
# 浅深分档：水柱深度 = 水面顶 − 柱底（海洋：sea_top − 海床；河流：river_top
# − 沟底，Stage 2）。depth ≤ SHALLOW_MAX 为"浅水"（可涉水：减速 + 被冲走）；
# depth > SHALLOW_MAX 为"深水"（不可走，等同墙——寻路 land 掩码排除）。
SHALLOW_MAX = 3.0      # 浅水深上限（格）
WADE_MULT = 0.55       # 浅水涉水速度倍率（敌人 surface_affinity "water"）
SLIP_SPEED = 1.0       # 浅水漂流速度（米/秒；Stage 1 海洋无流 = 0 生效前）
# 海平面与相机眼位下限：海洋柱水顶锚定恒定海平面 sea_top = int(OCEAN_H*height)
# （=81，见 chunk._generate 的 history#BUG-007 恒定海平面），即当前世界唯一可定义的
# "海平面"。相机下潜（仰角 <0，见 camera._clear_eye_y）时放开地形避让，
# 眼位可降到基地地表之下俯瞰大本营平台，但不得低于海平面上方
# （CAMERA_EYE_MIN_Y），避免穿进海底/基岩。
# 缩放（滚轮）只改距离、不碰仰角/方位角：下潜与不下潜共用同一套相机行为，
# 缩放绝不使视线方向旋转；进入/退出下潜一律用右键拖仰角（altitude<0）。
SEA_LEVEL_Y = float(int(OCEAN_H * WORLD_HEIGHT))   # 恒定海平面 = sea_top = int(OCEAN_H*WORLD_HEIGHT)
CAMERA_EYE_MIN_Y = SEA_LEVEL_Y + 1.0   # 眼位硬下限（下潜时）＝ 海平面上方 1 格
# 相机焦点垂直平移（Z=上浮 / C=下潜，3D 模式）：与 WASD 移 XZ 同一套"平移"
# 语义，构成 Minecraft 式三维飞行——WASD 在水平面走到目标上方，再按 C 沉到
# 海面/海底。焦点 Y 自由升降，只受绝对上下限约束，不按所在列地表钳制
# （否则高地上按 C 会被顶回地表之上、下潜失效）；"不穿山体"由眼位避让
# （camera._clear_eye_y）负责。
CAMERA_TARGET_Y_MIN = 1.0
CAMERA_TARGET_Y_MAX = 2048.0
CAMERA_MOVE_SPEED = 15.0
CAMERA_ROT_SPEED = 2.5
CAMERA_ZOOM_SPEED = 0.002   # 3D 滚轮指数缩放系数：每格 ×exp(0.002*100)=×1.221
CAMERA_SPAWN_RAISE_MAX = 512.0   # 开局眼位相对基地地表的抬升上限（格），防御极端地形
                                 # （500 种子实测最大需 ~343，此处留余量）
CAMERA_SPAWN_KEEP = 1.0          # 眼位偏离开局位置 < 此值（格）时保持开局下限全额
CAMERA_SPAWN_RELEASE = 8.0       # 偏离至 ≥ 此值（格）时开局下限完全淡出（线性）
CAMERA_2D_ZOOM_MIN = 0.15
CAMERA_2D_ZOOM_MAX = 24.0   # 拉近上限抬到一格 24px（原 3.0 一格仅 3px，
                            # 2D 下看不清塔/放不准；拉远下限同步放宽以观全景）

# ─── 实体（升级曲线等通用参数） ─────────────────────────────
# 塔的基础属性见 data/towers.json；敌人基础属性见 data/enemies.json
TOWER_DAMAGE_MULT = 1.5      # 每级强化伤害倍率增量（1.0=不生效，升级形同虚设）
TOWER_RANGE_MULT = 1.1       # 每级强化射程倍率增量（1.0=不生效）
TOWER_COOLDOWN_MULT = 0.9    # 每级强化冷却倍率（越小越快）
MAX_TOWER_LEVEL = 3
UPGRADE_COST_MULT = 1.5      # 升级费用每级倍率
RESEARCH_ATTR_PER_LEVEL = 2  # 研究塔每升 1 级增加的学识属性
RESEARCH_QUEUE_MAX = 10      # 单座研究塔队列长度上限（防误点连锁扣钱）

# 初始金钱与生命
STARTING_MONEY = 200
STARTING_LIVES = 20

# ─── 玩家地形编辑（挖/放方块） ─────────────────────────────
PLAYER_DIG_COOLDOWN = 0.35   # 玩家挖完一格后的连挖冷却（秒；进度耗时见方块 hardness_s）

# ─── 挖掘硬度（物理尺度：三通道统一公式 耗时 = hardness_s ÷ 通道倍率） ──
# 玩家徒手 1.0（背包最优开采工具 ×2/×4/×8）；敌人 hardness_s × 0.5 ÷ dig_power
# （tank dig_power 3.0 挖石 10s < regular 25s < 徒手玩家 60s）；开采塔工业级
# hardness_s ÷ (tool_speed × 3)。
ENEMY_DIG_HARDNESS_MULT = 0.5      # 敌人挖掘耗时 = hardness_s × 本值 ÷ dig_power
ENEMY_DIG_DEFAULT_HARDNESS = 30.0  # 方块无硬度数据时的敌人挖掘回退耗时（秒）
ENEMY_DIG_AVG_HARDNESS = 30.0      # A* 估算挖掘边代价的平均单块硬度（执行层按实际方块）
MINING_TOWER_HARDNESS_DIV = 3.0    # 开采塔单块耗时 = hardness_s ÷ (tool_speed × 本值)
MAX_BLOCK_STACK = 6          # 放置方块的高度上限（该列自然地表 + N 格）

# ─── 传送带（物流） ────────────────────────────────────────
# 塔↔传送带接口速率（m/s/塔，所有相邻带共享一个塔的配额）：
# 按带面长度计，1 m³ 货物等价 1 m 带面长度；塔向带输出、带向塔输入都按此限速。
BELT_PORT_RATE = 2.0
# 批量散料包裹的最小体积（m³；带面 1m² → 0.02m 长度）。
# 库存足够时把端口配额攒到至少这么大再发，避免每件 3kg 矿石都生成一个实体；
# 库存本身不足最小体积时仍允许一次发完（保证尾料能清空）。
BELT_MIN_PARCEL_M3 = 0.02

# ─── 电力（发电/输电/储能） ─────────────────────────────────
# 电池充放电往返效率（0-1；充电时储能 ×eff，放电时交付 /eff 对应扣减）。
POWER_BATTERY_EFF = 0.92
# 电线电流超限跳闸后自动恢复时间（秒）；期间该段断路（暂态，不烧毁）。
POWER_TRIP_TIME = 3.0

# ─── 物理 ──────────────────────────────────────────────────
# 抛射体初速默认值(m/s)。攻击塔/武器在 data/*.json 各自带 projectile_speed
# (弓 60 / 金属塔 90 …)，缺省时回退本值。射程单位米，1 格 = 1 米。
PROJECTILE_SPEED = 40.0
PROJECTILE_LIFETIME = 4.0
# 空气阻力：每秒速度保留率（1=无阻力；实体代码按 `DRAG ** dt` 应用）。
# history#R9-history#T2：旧的 0.96 配旧的 `**(dt*60)` 公式等效"0.96/帧@60fps"——每秒仅剩
# 8.6% 速度，抛射体平地最大有效命中只有 ~5.4 格，而 towers/recipes 声明
# 射程到 9.9（longbow Lv2）——远程塔对够不着的目标索敌开火、弹丸半路坠
# 地持续空射，长射程优势大部作废。现改为每秒保留 0.94。
# history#R4(物理尺度)：弹速改为 per-source（见上），各弹速的平地可达上限由
# entities.projectile_reach_ceiling() 仿真计算并缓存，不再用单一全局常量。
PROJECTILE_DRAG = 0.94
PROJECTILE_GRAVITY = -9.8    # 重力加速度（Y轴，负值向下）
# 发射瞄准采用"弹道补偿"（history#R4）：vy = dy/t + 0.5·|g|·t（t = 距离/弹速），
# 抛物线恰好穿过目标点——替代旧的固定向上偏置（旧值配 40~90 m/s 弹速
# 会把弹抬过敌人头顶，20m 处直接打空）。
# 抛射体命中余量(米)：实际命中半径 = 敌人盒宽/2 + 本值（替代旧的全局 0.9
# ——它按 18 m/s 大弹速步长标定；改 per-enemy 半径后近距离扫掠判定用它作余量）。
PROJECTILE_HIT_RADIUS = 0.3
# 抛射体物理可达上限（格，平地）的"回退默认"：仅当数据源没有 projectile_speed
# 时按本弹速的仿真值兜底。实体代码经 entities.projectile_reach_ceiling() 取值。
PROJECTILE_REACH_CEILING = 28.0
PROJECTILE_COLLISION_STEP = 0.25   # 抛射体飞行段碰撞采样步长（世界单位）；
                                   # 从上一帧位置到新位置按此步长线性插值采样
                                   # is_solid 查询，命中即停止，避免丢帧时一步跨过
                                   # 薄墙导致的"穿进又传出"。典型帧 2 次采样，
                                   # 丢帧峰值 ≤8 次，get_block_safe 为 dict 查表。
PROJECTILE_PHYSICS_MAX_STEP = 1.0 / 60.0   # 抛射体物理单步时间上限（秒）：内部子步进。
                                   # 游戏倍速（GAME_SPEEDS，最高 8x）整体缩放 sim_dt——
                                   # 叠加 main.py 的 1/30 帧时间上限，单步 dt 可达
                                   # 0.267 秒；重力/空气阻力按欧拉法单步积分的离散
                                   # 误差随 dt 增大，高倍速下弹道整体下压变形——
                                   # 1x 能命中的近距离弹也插进地里（"子弹打地"），
                                   # 且大步长会穿过敌身漏判命中。Projectile.update
                                   # 内部把 dt 拆成不超过此值的子步逐段积分，弹道/
                                   # 命中判定与 1x 完全一致（倍速只影响每帧推进多远，
                                   # 不再影响轨迹形状）。1x@240fps 时 dt=1/240 小于
                                   # 此值 → n=1，行为逐位不变。

# 塔射击的高度差加成（高打低优势）：
# drop = 塔.y − 敌人.y，> 0 表示塔比敌人高（高地打低地）。
# 平地（drop = 0）与上坡（drop ≤ 0）行为完全不变。
TOWER_ELEV_MAX_DROP = 12.0        # 计入加成的高度差上限（格），封顶防山地失衡
TOWER_ELEV_RANGE_PER_BLOCK = 0.25  # 每下落 1 格，有效射程加成（格，线性累加）；
                                   # 12 格封顶 = +3.0 格射程
TOWER_ELEV_DMG_PER_BLOCK = 0.04   # 每下落 1 格，威力加成（乘性，1 + drop×此值）；
                                   # 12 格封顶 = +48% 伤害
                                   # 任一键设为 0 即关闭对应加成。

# ─── 寻路（工程常量；类型偏好数值在 data/enemies.json） ──────
PATH_ASTAR_NODE_BUDGET = 24000   # 单次 A* 展开节点上限（超限失败→放宽重试/兜底）
# 自适应预算（history#PERF）：固定预算在远距离走廊（起点距基地数百格，
# 半宽 cap 后走廊带仍达 16 万+ 格）必超限，且"超限"与"真无路"同为 None——
# 误判成无路触发升级阶梯逐级放宽（每级重建大网格+大预算 A*），seed42 最远
# 刷怪点首次构建实测 121s 全失败 paths=0，而 BFS 连通、200 万预算 2.9s 有路。
# 按走廊带格数缩放预算后同一网格一次 A* 即成功；小网格 max 后仍取固定值。
PATH_ASTAR_ADAPTIVE_FACTOR = 4      # 预算 = max(固定, 走廊带格数 × 系数)
PATH_ASTAR_ADAPTIVE_MAX = 5000000   # 自适应预算上限（防极端网格无限展开）
PATH_CORRIDOR_MAX_HALF = 48      # 搜索走廊最大半宽（格，限制离直线的绕行范围）
# 注：下行高差上限改由 data/enemies.json 各类型 personality.fall_limit 提供
# （CostProfile.fall_limit，A* 按 -dh > fall_limit 硬禁行），不再用全局常量。
# 敌人运行时下落重力（格/秒² = m/s²，负值向下）：_sync_y 用它做抛物线下落，
# 取代旧版固定 12 格/秒匀速"滑翔"。history#R4(物理尺度)：从街机化的 -24 统一为
# 真实重力 -9.8，与抛射体一致——下落更"飘"（4m 落差约 0.9s），坠落伤害
# （FALL_*）按滞空峰值高度结算。
GRAVITY = -9.8

# ─── 坠落伤害（重力势能） ───────────────────────────────────
# 滞空下落的安全高度（米/格）：超过部分按加速曲线扣血。
# 按"滞空峰值 y − 落地 ground_y"计（跨多帧积分，比用落地 vy 反推更稳）。
# history#R5.5 加速曲线（用户"掉血加快"）：d = 落差 − 安全高度，
#   dmg = (FALL_DMG_LINEAR×d + FALL_DMG_QUADRATIC×d²) × fall_damage_mult。
# 小落差轻、大落差急剧增重：6 格 3.2、10 格 17.6、13 格 40.5（regular 25
# 血 13 格摔死）、20 格 137——"摔成肉泥"阈值前轻怪已被摔死，tank(75 血)
# 20 格内摔不死、由 FALL_INSTAKILL_BLOCKS 兜底，即死阈值对所有类型有意义。
FALL_SAFE_BLOCKS = 4.0
FALL_DMG_LINEAR = 1.0
FALL_DMG_QUADRATIC = 0.4
FALL_INSTAKILL_BLOCKS = 20.0   # 坠落高度 ≥ 此值直接摔死（"摔成肉泥"，重甲不免除）

# ─── 敌人身体盒安全距离 ────────────────────────────────────
# 敌人是柱面点模型，盒宽可跨列界：下坑/贴高墙时盒会插进邻列实心块
# （穿模）。_sync_y 末尾水平去穿透，推出后保留本间隙（米）。
ENEMY_DEPENETRATE_MARGIN = 0.02

# ─── 天气渐变（表现与速度修正共用 intensity，缓动避免突变） ──
# 降水强度每秒最大变化量：0→1 全程约 8 秒淡入/淡出。60s 掷骰只改"目标值"，
# 当前值逐帧向目标缓动；雨/雪切换先淡出到 0 再翻旗帜（见 world._update_weather）。
WEATHER_INTENSITY_RATE = 0.12
# 风向（弧度/秒）与风力（每秒）缓动速率。
WEATHER_WIND_DIR_RATE = 0.35
WEATHER_WIND_STR_RATE = 0.15

# ─── 击退（动量守恒 + 质量碰撞） ────────────────────────────
# 命中冲量 J(N·s) → Δv = J/mass_kg → 瞬时位移 = Δv × KNOCKBACK_STAGGER_TIME。
KNOCKBACK_STAGGER_TIME = 0.35     # 击退位移折算时间（秒）：Δv×此值=位移米数
KNOCKBACK_HIGHGROUND_DROP = 1.0   # 射手比目标高出此值(米)算"高地打低地"
KNOCKBACK_HIGHGROUND_MULT = 2.0   # 高地打低地的击退倍率（重力势能加持）
KNOCKBACK_CRUSH_DMG_RATIO = 0.25  # 击退目标被方块卡死时追加的挤压伤害比例
ENEMY_STAGGER_TIME = 0.3          # 被击退后的硬直停走时间（秒）
# 击退位移落点非法时的回退比例序列（按顺序尝试缩小位移）。
KNOCKBACK_FALLBACK_STEPS = (0.5, 0.25, 0.1)
PATH_CLIMB_SOFT_COST = 0.30      # 每格爬升的额外时间代价（秒，×terrain_aware）
PATH_TOWER_CELL_COST_MIN = 1.5   # 塔格代价下限（秒；实际≈拆塔时间×(1-tower_hostility)）
PATH_WALL_CELL_COST = 1.0e9      # 防御塔(城墙)格代价：近乎不可通行，连续成墙即无法穿过
                                 # （只有完全无路可绕/预算耗尽时才会强攻拆墙）
PATH_CROWD_CELL_COST = 0.35      # 每个占用者的额外边代价（秒，×crowd_avoidance）
PATH_VARIANT_COUNT = 3           # 每刷怪点×类型缓存的路径变体数
PATH_VARIANT_DIVERSION = 1.2     # 变体间沿已有变体路径格的附加代价（秒）
PATH_SMOOTH_CORNER_ANGLE = 0.44  # 弦切圆角的转角阈值（弧度，≈25°）
PATH_SMOOTH_CORNER_CUT = 0.35    # 弦切比例（0-0.5，越大越圆）
PATH_MIN_POINT_DIST = 0.35       # 平滑后路径点最小间距（世界单位）
PATH_REPATH_CHECK_INTERVAL = 2.0 # 敌人检查 world_version 是否过期的周期（秒）
PATH_REPATH_BUDGET_PER_FRAME = 1 # 每帧重算 A* 的次数上限（摊帧防卡顿）
PATH_SIEGE_DEFAULT_RANGE = 1.5   # 攻击塔近战判定距离（格）
# 冷变体增量构建（侦察期预构建）：每帧时间预算 / 单次 A* 展开节点上限 /
# 出兵等待超时后同步兜底。原同步构建首次出兵实测 160–180ms 单帧卡顿。
PATH_BUILD_BUDGET_MS = 3.0       # 每帧最多用于预构建变体的墙钟时间（ms）
PATH_BUILD_NODE_CAP = 800        # 单次 pump 内 A* 连续展开节点上限
PATH_BUILD_FALLBACK_SECONDS = 3.0  # 出生前等待变体就绪的上限（秒），超时同步兜底
PATH_BUILD_INCREMENTAL = False   # 侦察期增量预构建。True=首次出兵不再卡 160ms，
                                 # 但变体按侦察期占位快照规划，首次路径/出兵时序与旧版
                                 # 不同（golden replay 会变化）；False=旧语义逐位一致。

# ─── 大本营平台挖掘守卫（history#D2 修复：防止敌人把平台边缘挖成回不去的深坑）───
# 平台 = 半径 BASE_RADIUS+3 的平整圆盘（见 chunk.base_center_height 的取样半径）。
# 敌人可以在平台边缘"削台阶"爬上来，但若削得比平台低 2 格以上，回环需要爬
# >climb_pass 且平台内 5×5 禁挖 → 永久卡死（实测 seed3091 `(-36,0) regular`
# 停在 (-3,-1)、seed79 悬崖 tank 停在 (0,3)）。
# 守卫语义：平台区内开挖产生的台阶高度 = 站位高度+1，最低不得低于 平台高度-1。
#   等价条件：仅当 站位 >= 平台高度-2 时才允许在平台区开挖。
# 玩家挖掘规则不受影响（dig_forbidden_at 仍只有 5×5 禁挖区）。
BASE_DIG_GUARD_RADIUS = 6.0      # 守卫半径（= BASE_RADIUS + 3，与平台平整半径一致）
BASE_DIG_GUARD_FLOOR = 1         # 平台区列顶最低 = 平台高度 - 本值

# ─── 寻路走廊升级阶梯（history#D1b 修复：避免"地形有路但 A* 报无解"）───
# 失败时按 (半宽, 节点预算) 对逐级放宽重试；实测 seed3091 有 23 个组合
# （反向 BFS 穷举可达）因半宽 48 的走廊限制被判无解。各级预算为实测所需
# （_probe_escalation_need.py）：half=160 需 9.6 万展开、224 需 15 万、
# 360 需 36 万（一条横向偏差 298 格的绕行路线），此处已留余量。
# 深层升级仅在该 (sid,类型,版本) 首次构建时发生一次，结果进缓存。
PATH_CORRIDOR_ESCALATION = ((48, 48000), (96, 96000), (160, 150000),
                            (224, 240000), (360, 400000))
PATH_GRID_CACHE_MAX = 24         # 走廊网格缓存上限（放宽搜索后防内存膨胀）

# ─── 敌人局部重规划（history#D3 修复：从"敌人当前格"而非"刷怪点"重新规划）───
PATH_LOCAL_CORRIDOR_MAX = 64     # 局部走廊半宽基准上限（当前格→大本营）
# 局部规划同样需要升级阶梯：实测 seed148 坑底基地的 tank 从 (54,20) 回基地
# 需 half=160（绕坑壁 353 格），基础半宽 42/预算 4.8 万无解。
PATH_LOCAL_ESCALATION = ((96, 96000), (160, 150000), (224, 240000))
PATH_LOCAL_GRID_CACHE_MAX = 16   # 局部走廊网格缓存上限
PATH_WAIT_STUCK_SECONDS = 20.0   # waiting_for_path 持续该时长触发看门狗重试
PATH_WAIT_MAX_ATTEMPTS = 3       # 同一 world_version 内最多重试次数
PATH_BLOCKED_RETRY_SECONDS = 10.0  # blocked 原地待援后的周期重试间隔（秒）：
                                   # 不等地形版本变化也给出路（击退进坑等场景）
ENEMY_COLLIDE_GAP = 0.2          # 敌人间分离间隙（米）：分离距离 = 盒宽均值 + 本值
ENEMY_COLLIDE_STRENGTH = 6.0     # 分离推挤强度（重叠深度的倍率/秒）

# ─── 天气 ──────────────────────────────────────────────────
# 递减率随 WORLD_HEIGHT 反向缩放：高度 16→2048（×128）取 1/128，
# 使"底部→顶部"的温度跨度与旧地形一致（基准温度 5~25°C 覆盖全部群系）。
TEMPERATURE_LAPSE_RATE = 0.0078125   # °C / 方块高度（= 1/128）
RAIN_PARTICLE_COUNT = 100
SNOW_PARTICLE_COUNT = 60

# ─── 昼夜循环（表现：渲染变暗 + 雾距收紧；玩法：光伏出力随昼夜） ──
DAY_LENGTH_S = 1800.0        # 一个昼夜 = 30 分钟现实时间（1× 速度；8× 下 3.75 分钟）
NIGHT_TINT_MIN = 0.28        # 深夜全局色调下限（乘在方块/实体/天空颜色上）
NIGHT_FOG_MULT = 0.55        # 深夜雾距倍率（能见度收紧）
RAIN_FOG_PER_INTENSITY = 0.35  # 雨天雾距衰减系数：×(1 - 0.35×强度)
SNOW_FOG_PER_INTENSITY = 0.30  # 雪天雾距衰减系数：×(1 - 0.30×强度)

# ─── 生物群系阈值 ───────────────────────────────────────────
# 海拔类阈值写成 WORLD_HEIGHT 的比例，随高度自适应。
# 比例取自旧地形（高度 16）的绝对值：12/16=0.75、10/16=0.625，
# 语义为"世界最高 25% / 37.5% 才算高山、雪盖"。
MOUNTAIN_ALT_RATIO = 0.60     # altitude > 0.60 * WORLD_HEIGHT → mountain
# 石山群系复测 2026-11-23：B5 后带内核 h 上限 ~0.67（30 种子×5 窗探针：
# max 0.672/4578，h≥0.75 处全 0）——0.75 下 mountain 群系死区。降到 0.60：
# 强带内山脊（h>0.60）在山地种子成片成 stone（4578 窗内 30%、80505 12%），
# 平原/森林种子仍无山（8888 0%）；0.55 会泛滥（8888 47%）。
SNOW_SURFACE_RATIO = 0.625    # surface_y > 0.625 * WORLD_HEIGHT 且 temp < 2°C → 雪盖
# 林线软边（C14 补，2026-11-23）：森林海拔上界 = MOUNTAIN_ALT_RATIO·H ± 抖动
# （20 格尺度噪声 seed_off 41200，±TREE_JITTER_BLOCKS 格）——与雪线同法打毛，
# 群系掩码链单源（biomes.biome_mask_chain 的 forest_jitter 参数，缺省 0 = 旧
# 硬切逐位不变）。
TREE_JITTER_BLOCKS = 16.0     # 林线抖动幅度（格）

# ─── 渲染 ──────────────────────────────────────────────────
TEXTURE_SIZE = 64            # 动态纹理分辨率
ATLAS_SIZE = 4               # 纹理图集尺寸 (ATLAS_SIZE x ATLAS_SIZE 方块)