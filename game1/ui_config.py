"""
ui_config.py - UI/渲染层常量
从 game.py 和 renderer.py 中提取的魔法数字
"""

# 科技树布局/缩放常量的单一来源是 tech_tree（布局与视口数学都在那儿消费）。
# 此前 ui_config 另存了一份 TECHTREE_MIN_ZOOM/MAX_ZOOM/LOD_THRESHOLD，与
# tech_tree.MIN_ZOOM/MAX_ZOOM/LOD_THRESHOLD 构成双真源（数值一致但各自维护，
# 改一处漏一处）。现改为引用 tech_tree 的活值，消除重复（tests/test_ui_config
# 只读 ui_config，故在此 re-export 保持其可读性）。
from tech_tree import (MIN_ZOOM as TECHTREE_MIN_ZOOM,
                       MAX_ZOOM as TECHTREE_MAX_ZOOM,
                       LOD_THRESHOLD as TECHTREE_LOD_THRESHOLD,
                       TECHTREE_CONTENT_TOP as _TT_CONTENT_TOP,
                       TECHTREE_CONTENT_BOTTOM as _TT_CONTENT_BOTTOM)

# ─── HUD 布局 ──────────────────────────────────────────────
HUD_TOP_HEIGHT = 40
HUD_MATERIAL_HEIGHT = 38   # 容纳两行：材料 / 武器
HUD_BAR_HEIGHT = 50
HUD_BAR_Y_OFFSET = 60  # 距底部

HUD_BASE_BAR_X = 260
HUD_BASE_BAR_W = 110
HUD_BASE_BAR_Y = 11
HUD_BASE_BAR_H = 18

# HUD 颜色
HUD_TOP_BG = (20, 20, 30, 200)
HUD_MATERIAL_BG = (25, 25, 35, 180)
HUD_BAR_BG = (30, 30, 40, 200)
HUD_TEXT_WHITE = (220, 220, 240)
HUD_TEXT_MONEY = (255, 215, 0)
HUD_TEXT_SCORE = (180, 255, 180)
HUD_TEXT_FPS = (150, 150, 175)
HUD_TEXT_DIM = (150, 150, 175)
HUD_TEXT_TOOL = (180, 180, 200)

# HUD 尺寸
HUD_TEXT_SIZE = 14
HUD_SMALL_TEXT_SIZE = 12
HUD_TINY_TEXT_SIZE = 11

# ─── 屏幕提示里的按键名（显示层唯一来源）─────────────────────
# 只用于玩家可见的提示文本；真实绑定在 systems/input.py（rl.KEY_*）。
# tests/test_ui_key_hints.py 按这些名字合成按键并验证"提示 == 实际行为"，
# 任一侧改动而另一侧没跟上都会红（history#R21-hints：E→Y/V→J/E→G 三次
# 改键后提示仍停在旧键，玩家照提示按无效）。
KEY_POWER_MODE = "Y"        # 电力模式开关（input._handle_mode_toggle_hotkeys）
KEY_STORAGE_CLOSE = "J"     # 仓储面板关闭（input._handle_storage_panel_input）
KEY_PROCESSING_CLOSE = "G"  # 加工面板关闭（input._handle_processing_panel_input）

# HUD 字体位置
HUD_WAVE_X = 10
HUD_MONEY_X = 395
HUD_SCORE_X = 570
HUD_FPS_X_OFFSET = 100  # 从右边偏移

# 塔悬停识别标签（鼠标指向世界里的塔时显示名字/类型，不改塔外观）
TOWER_HOVER_BG = (20, 20, 30, 215)
TOWER_HOVER_BORDER = (140, 150, 180, 255)
TOWER_HOVER_NAME = (235, 235, 250)
TOWER_HOVER_DETAIL = (170, 180, 210)
TOWER_HOVER_NAME_SIZE = 14
TOWER_HOVER_DETAIL_SIZE = 12
TOWER_HOVER_PAD = 6
TOWER_HOVER_OFFSET = (16, 18)   # 标签相对光标的偏移

# 材料栏（第 1 行：材料；第 2 行：武器 + 工具）
HUD_MAT_X_START = 10
HUD_MAT_Y = 44
HUD_MAT_Y2 = 60   # 第 2 行，避免与材料行重叠

# 工具栏
HUD_TOOL_X_OFFSET = 250  # 从右边偏移

# HUD 研究通道逐条显示上限（超出折叠为“共 N 条”）
HUD_RESEARCH_MAX_LINES = 6

# 顶栏倍速分段控件（右对齐，位于 FPS 左侧）
HUD_SPEED_Y = 12          # 顶栏内 y
HUD_SPEED_H = 18          # 段高
HUD_SPEED_PAD = 6         # 段内左右内边距
HUD_SPEED_GAP = 3         # 段间距
HUD_SPEED_RIGHT_OFFSET = 300  # 控件右缘距屏幕右缘（给 FPS 留位）
HUD_SPEED_FONT = 12       # 段字号
HUD_SPEED_TITLE_FONT = 12
HUD_SPEED_TITLE_COLOR = (150, 150, 175)
HUD_SPEED_BG = (48, 52, 68, 200)
HUD_SPEED_SEL_BG = (72, 96, 130, 230)
HUD_SPEED_SEL_BORDER = (255, 220, 100)
HUD_SPEED_TEXT = (180, 180, 200)
HUD_SPEED_SEL_TEXT = (255, 255, 255)

# ─── 面板通用 ──────────────────────────────────────────────
PANEL_BG_ALPHA = 0.7
PANEL_OVERLAY_COLOR = (0, 0, 0)

# ─── 科技树面板 ──────────────────────────────────────────────
# （旧 TECH_PANEL_* 常量已随旧科技面板迁入 ui_tech_tree 一并删除，history#R4-K1）
TECHTREE_PANEL_BG = (28, 32, 45, 230)
TECHTREE_HEADER_H = 40
# 内容区上下预留：单一来源 tech_tree（命中测试 node_at 与绘制侧 scissor 必须
# 用同一对值，见 tech_tree.TECHTREE_CONTENT_TOP 注释）。此处只 re-export。
TECHTREE_CONTENT_TOP = _TT_CONTENT_TOP
TECHTREE_CONTENT_BOTTOM = _TT_CONTENT_BOTTOM
TECHTREE_DESC_SIZE = 12
TECHTREE_INFO_SIZE = 12
TECHTREE_BUTTON_SIZE = 14
# 缩放上下限 / LOD 阈值见文件头从 tech_tree 引入的 TECHTREE_MIN_ZOOM /
# TECHTREE_MAX_ZOOM / TECHTREE_LOD_THRESHOLD（单一来源 tech_tree，勿在此重复定义）。
# 拖拽判定阈值 tech_tree.DRAG_THRESHOLD_PX 在 ui/tech_tree/input.py 直接用 tt 引用，
# 本文件不再另存副本。

# 节点颜色（4 态）
TECHTREE_NODE_LOCKED = (60, 65, 80)
TECHTREE_NODE_AVAILABLE = (70, 90, 120)
TECHTREE_NODE_RESEARCHING = (120, 90, 50)
TECHTREE_NODE_UNLOCKED = (50, 120, 70)
TECHTREE_NODE_SELECTED_BORDER = (255, 220, 100)
TECHTREE_NODE_EDGES_COLOR = (80, 90, 110)

# 成果节点颜色（3 态）
TECHTREE_ACH_LOCKED = (55, 60, 75)
TECHTREE_ACH_PARTIAL = (80, 70, 50)
TECHTREE_ACH_UNLOCKED = (45, 110, 60)

# 信息面板
TECHTREE_INFO_BG = (35, 40, 55, 220)
TECHTREE_INFO_BORDER = (100, 150, 200)
TECHTREE_INFO_W = 320
# history#R33-info-wrap：244 → 320，容纳"需:/塔:/产出:"长文本折行（原单行
# 不换行，实测最长超右缘 251px；折行后需更多纵向空间）
TECHTREE_INFO_H = 320
TECHTREE_INFO_X = 12
TECHTREE_INFO_Y = 52

# 时代/分类标签
TECHTREE_CAT_LABEL_SIZE = 11

# 研究按钮
TECHTREE_BTN_BG = (60, 120, 80)
TECHTREE_BTN_HOVER = (80, 160, 100)
TECHTREE_BTN_DISABLED = (80, 80, 90)
TECHTREE_BTN_TEXT = (240, 240, 240)

# 底部提示
TECHTREE_FOOTER_H = 30
TECHTREE_FOOTER_SIZE = 11

# 研究通道条（多研究塔队列；底栏之上逐行展示每塔在研/排队状态）
TECHTREE_LANE_H = 26               # 每行高
TECHTREE_LANE_MAX_ROWS = 5         # 最多显示行数（多余折叠为 +N）
TECHTREE_LANE_BG = (38, 42, 58, 225)
TECHTREE_LANE_BG_SEL = (58, 66, 92, 235)
TECHTREE_LANE_BORDER = (90, 110, 150)
TECHTREE_LANE_TEXT = (200, 205, 225)
TECHTREE_LANE_QLEN = (160, 200, 160)
TECHTREE_LANE_BLOCKED = (235, 140, 120)
TECHTREE_LANE_PROGRESS_BG = (45, 50, 65)
TECHTREE_LANE_PROGRESS_FG = (120, 200, 255)
TECHTREE_LANE_CANCEL = (155, 70, 70)

# ─── 合成/工艺面板 ──────────────────────────────────────────
CRAFT_PANEL_W = 720
CRAFT_PANEL_H = 480
CRAFT_PANEL_BG = (35, 40, 55)
CRAFT_PANEL_BORDER = (100, 180, 200)
CRAFT_PANEL_TITLE_COLOR = (220, 220, 240)
CRAFT_PANEL_TITLE_SIZE = 24
CRAFT_PANEL_FOOTER_SIZE = 12
CRAFT_PANEL_FOOTER_COLOR = (160, 160, 180)
CRAFT_PANEL_ITEM_SIZE = 12
CRAFT_PANEL_HEADER_SIZE = 14
CRAFT_PANEL_HEADER_COLOR = (200, 200, 220)
CRAFT_PANEL_HAND_OK_COLOR = (255, 240, 160)
CRAFT_PANEL_HAND_NA_COLOR = (90, 90, 110)
CRAFT_PANEL_TOOL_OK_COLOR = (180, 255, 180)
CRAFT_PANEL_TOOL_NEED_COLOR = (150, 120, 80)
CRAFT_PANEL_DISABLED_COLOR = (90, 90, 110)
CRAFT_PANEL_DIVIDER_COLOR = (55, 65, 85)

# ─── 仓储面板 ──────────────────────────────────────────────
STORAGE_PANEL_W = 640
STORAGE_PANEL_H = 420
STORAGE_PANEL_BG = (55, 48, 38)
STORAGE_PANEL_BORDER = (190, 150, 95)
STORAGE_PANEL_TITLE_COLOR = (235, 220, 190)
STORAGE_PANEL_TITLE_SIZE = 24
STORAGE_PANEL_HEADER_SIZE = 14
STORAGE_PANEL_HEADER_COLOR = (220, 205, 175)
STORAGE_PANEL_ITEM_SIZE = 13
STORAGE_PANEL_FOOTER_SIZE = 12
STORAGE_PANEL_FOOTER_COLOR = (150, 150, 175)
STORAGE_PANEL_DIVIDER_COLOR = (90, 80, 60)
STORAGE_ROW_BG = (70, 62, 48, 160)        # 可点击物品行底色
STORAGE_PANEL_OK_COLOR = (180, 255, 180)       # 可操作行
STORAGE_PANEL_NA_COLOR = (95, 95, 110)         # 不可操作行（背包无货/塔内无货）
STORAGE_CAP_BG = (60, 60, 75)                  # 容量条
STORAGE_CAP_FG_OK = (120, 220, 120)            # 容量条 <75%
STORAGE_CAP_FG_WARN = (255, 200, 100)          # 75%~99%
STORAGE_CAP_FG_FULL = (255, 120, 100)          # 已满

# ─── 加工面板 ──────────────────────────────────────────────
# 布局与仓储面板同构（_processing_rows 单一生成器供渲染/命中共用），
# 多出工具架自动线与手动配方两段，故更高。
PROCESSING_PANEL_W = 640
PROCESSING_PANEL_H = 560
PROCESSING_PANEL_BG = (52, 44, 40)
PROCESSING_PANEL_BORDER = (205, 130, 70)
PROCESSING_PANEL_TITLE_COLOR = (240, 215, 190)
PROCESSING_PANEL_TITLE_SIZE = 24
PROCESSING_PANEL_HEADER_SIZE = 14
PROCESSING_PANEL_HEADER_COLOR = (225, 200, 175)
PROCESSING_PANEL_ITEM_SIZE = 13
PROCESSING_PANEL_FOOTER_SIZE = 12
PROCESSING_PANEL_FOOTER_COLOR = (150, 150, 175)
PROCESSING_PANEL_DIVIDER_COLOR = (95, 75, 60)
PROCESSING_ROW_BG = (78, 64, 52, 160)        # 可点击行底色（物品/配方/工具）
PROCESSING_ROW_BG_ACTIVE = (110, 82, 52, 220)  # 选中配方/在制任务行
PROCESSING_PANEL_OK_COLOR = (190, 255, 190)  # 可操作行
PROCESSING_PANEL_NA_COLOR = (100, 95, 110)   # 不可操作行（背包无货/塔内无货/科技未解锁）
PROCESSING_CAP_BG = (60, 60, 75)             # 容量条
PROCESSING_CAP_FG_OK = (120, 220, 120)       # 容量条 <75%
PROCESSING_CAP_FG_WARN = (255, 200, 100)     # 75%~99%
PROCESSING_CAP_FG_FULL = (255, 120, 100)     # 已满
PROCESSING_PROGRESS_BG = (55, 55, 70)        # 在制进度条
PROCESSING_PROGRESS_FG = (255, 190, 90)      # 在制进度条填充
PROCESSING_STATUS_IDLE_COLOR = (150, 150, 175)   # 空闲/停机
PROCESSING_STATUS_RUN_COLOR = (255, 210, 120)    # 加工中
PROCESSING_STATUS_BLOCK_COLOR = (255, 130, 110)  # 缺原料/缺工具/空间不足

# ─── 游戏结束 ──────────────────────────────────────────────
GAMEOVER_ALPHA = 0.8
GAMEOVER_TITLE_COLOR = (255, 80, 80)
GAMEOVER_TITLE_SIZE = 40
GAMEOVER_SUBTITLE_COLOR = (200, 200, 200)
GAMEOVER_SUBTITLE_SIZE = 20
GAMEOVER_SCORE_COLOR = (220, 220, 240)
GAMEOVER_SCORE_SIZE = 24
GAMEOVER_WAVE_COLOR = (180, 180, 200)
GAMEOVER_WAVE_SIZE = 16
GAMEOVER_HINT_COLOR = (150, 150, 175)
GAMEOVER_HINT_SIZE = 14

# ─── 波次公告 ──────────────────────────────────────────────
WAVE_ANNOUNCE_TITLE_SIZE = 36
WAVE_ANNOUNCE_DETAIL_SIZE = 16

# ─── 放置预览 ──────────────────────────────────────────────
# 幽灵立方体几何（塔类）取自 TowerType.body_dims，与实塔渲染共用一份来源；
# CUBE_SIZE 仅用于武器塔幽灵与方块编辑预览。
PLACE_PREVIEW_CUBE_SIZE = (0.6, 1.0, 0.6)
# 挖掘预览：略大于方块，保证高亮面从地形表面探出（方块嵌在实心体内时
# 与方块同尺寸会被深度遮挡；侧脸/洞顶/洞底都能看到光标所在格）
BLOCK_EDIT_PREVIEW_CUBE_SIZE = (1.04, 1.04, 1.04)
PLACE_PREVIEW_VALID_COLOR = (100, 255, 100)
PLACE_PREVIEW_INVALID_COLOR = (255, 100, 100)
PLACE_PREVIEW_RANGE_COLOR = (100, 200, 100)
PLACE_PREVIEW_ALPHA_VALID = 0.5
PLACE_PREVIEW_ALPHA_INVALID = 0.3
PLACE_PREVIEW_RANGE_ALPHA = 0.2

# ─── 拆除高亮 ──────────────────────────────────────────────
DISMANTLE_HIGHLIGHT_COLOR = (255, 60, 60, 80)

# ─── 塔选择栏 ──────────────────────────────────────────────
TOWER_BAR_KEYS = ["stone_thrower", "water_cannon", "sand_trap", "metal_tower",
                  "palisade_wall", "city_wall", "star_fort", "storage_tower",
                  "processing_tower", "research_tower", "mining_tower"]
TOWER_BAR_LABELS = ["Stone", "Water", "Sand", "Metal", "Wall", "City", "Fort",
                    "Store", "Proc", "Lab", "Mine"]
# 热键须避开相机 WASD（W/A/S/D 移动、Q/E 偏航、Z/C 升降、V 2D/3D）：
# 研究塔用 L（Lab）、开采塔用 N、仓储塔用 J（原 V 与相机 2D/3D 冲突，history#R6-003），
# 星堡用 .（句点，原仅鼠标点选无热键，history#R9-004），电力模式用 Y（原 E 与相机
# 左偏航冲突，history#R9-history#T1），均未与相机及其它 PLAYING 热键冲突。
TOWER_BAR_NUMS = ["1", "2", "3", "4", "9", "0", ".", "J", "G", "L", "N"]
# 塔栏分段按钮样式
TOWER_BAR_SEG_BG = (48, 52, 68, 200)
TOWER_BAR_SELECTED_BG = (72, 96, 130, 230)
TOWER_BAR_LOCK_BG = (44, 44, 54, 200)
TOWER_BAR_SELECTED_BORDER = (255, 220, 100)
TOWER_BAR_LOCK_TEXT = (120, 120, 140)

# ─── 小地图 ────────────────────────────────────────────────
MINIMAP_ENABLED_DEFAULT = True
MINIMAP_LEVELS = (128, 256, 512, 1024)  # 倍程序列（半边长，格），基地居中
MINIMAP_ZOOM_MARGIN = 1.15  # 缩放迟滞比：升档即时、降档需 1/MARGIN 余量
MINIMAP_TEX_PX = 256       # 烘焙纹理边长（1 像素 = step×step 格）
MINIMAP_SIZE = 200         # 屏幕显示尺寸（正方形像素）
MINIMAP_MARGIN = 12        # 距屏幕右缘
MINIMAP_Y = 86             # 顶栏 40 + 材料栏 38 + 间距 8
MINIMAP_HINT_SIZE = 11     # 底部提示字号

MINIMAP_BORDER_COLOR = (210, 210, 230, 255)
MINIMAP_BORDER_H = 16      # 底部提示条高度
MINIMAP_HINT_BG = (20, 20, 30, 170)
MINIMAP_HINT_COLOR = (190, 190, 210)
MINIMAP_BASE_COLOR = (255, 255, 255, 255)
MINIMAP_BASE_SIZE = 4
MINIMAP_TOWER_SIZE = 2
MINIMAP_ENEMY_SIZE = 2
MINIMAP_SPAWNER_SIZE = 3
MINIMAP_EDGE_DOT_ACTIVE = (255, 95, 95, 230)      # 出界唤醒点：真方向边缘点
MINIMAP_EDGE_DOT_SCOUTING = (255, 225, 95, 230)
MINIMAP_ARROW_COLOR = (255, 235, 140, 235)        # 相机出界方向箭头 + 距离
# 路径叠加透明度（history#R1-A4：路径着色已移入 ui.minimap._overlay_paths，
# 与 renderer._path_color_for 同为 tan×类型色 50% 混合；此处只留 alpha）
MINIMAP_PATH_ALPHA = 80
MINIMAP_CAMERA_COLOR = (255, 255, 255, 210)       # 2D 视野框
MINIMAP_CAMERA_3D_COLOR = (130, 255, 130, 230)    # 3D target 十字/示意框
MINIMAP_CONTOUR_STEP = 1 / 32    # 等高线间隔（归一化高度；×2048 = 64 方块一根）
MINIMAP_CONTOUR_MAJOR_EVERY = 2  # 隔一根一条主线（128 格）：细线恰在两主线
                                 # 正中，读数 = 邻主线 ±64 两向同值，无追踪歧义
MINIMAP_CONTOUR_COLOR = (35, 25, 15, 80)          # 细线：深褐半透明
MINIMAP_CONTOUR_MAJOR_COLOR = (35, 25, 15, 130)   # 主线加重
MINIMAP_CONTOUR_LABEL_SERVE = 48  # 标签服务半径（纹理像素）：线上候选点
                                  # 落在任一同线标签半径内即视为已覆盖，
                                  # 同高程的每条线段各自获得标签。取值
                                  # 需小于典型独立线段的间距，否则邻近
                                  # 线段会被误覆盖（有线无字）。
MINIMAP_CONTOUR_LABEL_CAP_RANGE = (2, 20)  # 每条线标签数硬上限（保险丝：
                                           # 正常密度由服务半径决定）
MINIMAP_CONTOUR_LABEL_COLOR = (35, 25, 15, 255)   # 标签墨色（不透明）
MINIMAP_CONTOUR_LABEL_HALO = 0.55   # 标签底向白混合比例（地形图留白）

# ─── 设置面板（history#F10；持久化到 settings.json） ────────────────
SETTINGS_PANEL_W = 520
SETTINGS_PANEL_ROW_H = 46
SETTINGS_PANEL_ROW_GAP = 8
SETTINGS_PANEL_TITLE_SIZE = 24
SETTINGS_PANEL_ITEM_SIZE = 15
SETTINGS_PANEL_FOOTER_SIZE = 12
SETTINGS_PANEL_BG = (30, 34, 48)
SETTINGS_PANEL_BORDER = (120, 150, 200)
SETTINGS_PANEL_TITLE_COLOR = (220, 220, 240)
SETTINGS_PANEL_LABEL_COLOR = (150, 155, 175)   # 行标签（HINT 系灰蓝，区别于标题）
SETTINGS_PANEL_HINT_COLOR = (150, 155, 175)
SETTINGS_PANEL_FOOTER_COLOR = (150, 150, 175)
SETTINGS_PANEL_ROW_BG = (44, 50, 68)
SETTINGS_PANEL_ROW_SELECTED_BG = (66, 80, 112)
SETTINGS_PANEL_ROW_BORDER = (100, 150, 200)
SETTINGS_PANEL_VALUE_ON = (120, 230, 140)     # 开启
SETTINGS_PANEL_VALUE_OFF = (235, 120, 110)    # 关闭
SETTINGS_PANEL_SLIDER_TRACK = (55, 60, 78)
SETTINGS_PANEL_SLIDER_FILL = (120, 200, 255)
SETTINGS_PANEL_SLIDER_KNOB = (240, 240, 255)