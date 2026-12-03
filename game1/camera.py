"""
camera.py - 相机控制
支持 3D 视角相机（右键以相机自身为轴旋转）和 2D 正交相机，V 键切换。
raylib 6.x: 结构体通过 tuple 传入
"""

import math
import raylib as rl
import config
from rl_utils import vec2, vec3, camera2d, camera3d


class Camera:
    @property
    def geom(self):
        """几何/碰撞逻辑（惰性挂载）。"""
        b = self.__dict__.get("geom")
        if b is None:
            from camera_math import CameraMath
            b = CameraMath(self)
            self.__dict__["geom"] = b
        return b


    """
    游戏相机，支持 2D/3D 模式切换。
    3D 模式：视角相机（azimuth, altitude, distance）。右键拖动 / Q·E
             以相机自身为轴旋转——眼位保持不动、视线方向绕相机旋转，
             target 随视线方向被重新放置；WASD 前后左右平移、Z/C 上下
             平移、滚轮沿视线方向推拉距离。
    2D 模式：正交俯视图（position, zoom）
    """

    def __init__(self, universe=None):
        self.mode = "3d"
        self.universe = universe

        # 3D 相机参数
        # 看向大本营位置（世界原点）
        tx = 0
        tz = 0
        if universe:
            tx = universe.base_x
            tz = universe.base_z
            tx_i, tz_i = int(tx), int(tz)
            ty = universe.get_surface_height(tx_i, tz_i) + 1
        else:
            ty = 8
        self.target = vec3(tx, ty, tz)
        self.distance = config.CAMERA_DISTANCE_DEFAULT
        self.altitude = config.CAMERA_ALTITUDE_DEFAULT   # ~29° 侧面视角，地形更立体
        self.azimuth = 0.6   # 从前方偏侧观察
        self.distance_target = self.distance
        self.altitude_target = self.altitude
        self.azimuth_target = self.azimuth

        # 2D 相机参数
        self.pos_2d = vec3(0, 0, 0)  # 大本营位置
        self.zoom_2d = 1.0
        self.zoom_2d_target = 1.0

        # 输入状态
        self._rotating = False

        # 3D 相机地形避让缓存（Minecraft 式实体推挤后的眼位点）。
        # 缓存键含 terrain 版本（见 get_camera3d）：地形变更后即使相机静止
        # 也会强制重算，防止陈旧钳制把眼位封进新放置的实心格（穿模）。
        # 键还含 target 三分量（round 2 位）——快速缩放帧的"连续运动"判定
        # 依赖它（见 get_camera3d 的 trust_prev：公式眼位位移可单帧跨数十格，
        # 但 target 不动即连续，上一帧渲染眼位仍可作穿墙二分锚点）。
        self._eye_clamp_key = None
        self._eye_clamp_pos = None
        # 上一帧"公式眼位"（未求解的 target+offset 点）。_slide_stop 只在
        # 连续平移帧可用上一帧眼位作起点；读档首帧/测试直设姿态/切模式等
        # 状态跳变时公式眼位骤变，距离超过 2 格或缓存链被重置即不信任，
        # 退回"最近空气格"回收（见 get_camera3d 的 trust 判定）。
        self._prev_formula_eye = None

        # 下潜状态：按住 C 键时为真（下一帧 get_camera3d 进入实体推挤分支）。
        self._diving_input = False

        # 开局眼位下限：一次性的视线走廊扫描（防开局相机埋进山体/被山脊挡视线）。
        # 玩家一动（眼位偏离初始位置）即失效，回到交互式足迹 clamp；
        # 出生点地形被挖掘/放置修改（world_version bump）后同样失效（见
        # get_camera3d 的版本门控），避免在出生点挖坑后眼位被抬在原地面之上。
        self._startup_eye_floor = None
        self._startup_eye_xz = None
        self._startup_world_version = None
        if universe is not None:
            self._compute_startup_eye_floor()

    def update(self, dt: float):
        """每帧更新相机"""
        self._handle_input(dt)

        smooth = 1.0 - math.exp(-8.0 * dt)

        if self.mode == "3d":
            # CM5-1：azimuth 经长时间旋转（_rotate_in_place / Q·E / 右键拖拽）
            # 会无界增长，导致 sin/cos 的浮点精度缓慢下降。这里在每帧平滑前
            # 把 azimuth 与 azimuth_target 一并归一到 [0, 2π)：mod 2π 对
            # sin/cos 完全无影响（不改变任何方位语义/旋转方向），仅约束数值
            # 落在主区间内以保持三角精度。二者同步归一化使平滑差值
            # (azimuth_target - azimuth) 保持一致——正常游玩中 _rotate_in_place
            # 每次旋转都令 azimuth == azimuth_target，两者恒等、差值为 0，
            # 不存在跨界回绕的平滑跳变；读取前的归一化使增量逻辑（按差值
            # 收敛）保持原样。
            self.azimuth %= math.tau
            self.azimuth_target %= math.tau
            self.distance += (self.distance_target - self.distance) * smooth
            self.altitude += (self.altitude_target - self.altitude) * smooth
            self.azimuth += (self.azimuth_target - self.azimuth) * smooth

            self.distance = max(config.CAMERA_DISTANCE_MIN,
                                min(config.CAMERA_DISTANCE_MAX, self.distance))
            self.altitude = max(config.CAMERA_ALTITUDE_MIN,
                                 min(config.CAMERA_ALTITUDE_MAX, self.altitude))
        else:
            self.zoom_2d += (self.zoom_2d_target - self.zoom_2d) * smooth
            self.zoom_2d = max(config.CAMERA_2D_ZOOM_MIN,
                                min(config.CAMERA_2D_ZOOM_MAX, self.zoom_2d))

    def _move_target_y(self, dy: float):
        """垂直平移相机焦点（Z=上浮 / C=下潜 共用，3D 模式）。

        与 WASD 移 XZ 同一套"平移"语义：焦点 Y 自由升降，仅受绝对下限
        CAMERA_TARGET_Y_MIN 与上限 CAMERA_TARGET_Y_MAX 约束——不按所在列
        地表钳制（否则在高地上按 C 会把焦点顶到地表之上，下潜被高度卡死）。
        眼位随焦点自动跟随；"不穿山体"由 _solve_eye 负责（俯视保留地形
        避让、下潜放开但保海平面下限）。焦点钻入地表只会让视线朝下，眼位
        本身不会嵌进实心地形。
        """
        self.target = (self.target[0],
                       max(config.CAMERA_TARGET_Y_MIN,
                           min(config.CAMERA_TARGET_Y_MAX,
                               self.target[1] + dy)),
                       self.target[2])

    def _invalidate_startup_floor(self):
        """显式上下平移（Z/C）后，开局防埋山下限不再适用。

        开局眼位下限只在"玩家还没动相机"时生效；按 Z/C 主动上浮/下潜是
        明确的相机操作，继续保留它会把出生点附近的眼位抬回平台之上（按 C
        无反应）。玩家一动即永久失效（与 WASD 平移同理）。
        """
        self._startup_eye_floor = None
        self._startup_eye_xz = None

    # ─── 几何/碰撞（3.6：逻辑迁至 camera_math.py）──
    def _compute_startup_eye_floor(self, *a, **kw): return self.geom._compute_startup_eye_floor(*a, **kw)
    def _nearest_air(self, *a, **kw): return self.geom._nearest_air(*a, **kw)
    def _nearest_air_column(self, *a, **kw): return self.geom._nearest_air_column(*a, **kw)
    def _path_crosses_solid(self, *a, **kw): return self.geom._path_crosses_solid(*a, **kw)
    def _clip_eye_through_walls(self, *a, **kw): return self.geom._clip_eye_through_walls(*a, **kw)
    def _floor_below_eye(self, *a, **kw): return self.geom._floor_below_eye(*a, **kw)
    def _solve_eye(self, *a, **kw): return self.geom._solve_eye(*a, **kw)
    def _slide_stop(self, *a, **kw): return self.geom._slide_stop(*a, **kw)
    def _clip_eye(self, *a, **kw): return self.geom._clip_eye(*a, **kw)
    def _eye_cell_solid(self, *a, **kw): return self.geom._eye_cell_solid(*a, **kw)
    def _ray_terrain_crossing(self, *a, **kw): return self.geom._ray_terrain_crossing(*a, **kw)
    def _rotate_in_place(self, *a, **kw): return self.geom._rotate_in_place(*a, **kw)

    def get_camera3d(self):
        """获取 Camera3D tuple。

        眼位由 _solve_eye 约束（Minecraft 式）：
        俯视/平视（非下潜）：不低于目标到眼位连线下的地形（防平移插进山体）；
        下潜（按住 C 或仰角<0）：沿视线做实体推挤 —— 穿过水/空气、实心块
        沿面滑行、从不出现在实心方块内部，最低到 CAMERA_EYE_MIN_Y（海平面上方）。
        """
        x = self.target[0] + self.distance * math.cos(self.altitude) * math.sin(self.azimuth)
        y = self.target[1] + self.distance * math.sin(self.altitude)
        z = self.target[2] + self.distance * math.cos(self.altitude) * math.cos(self.azimuth)

        diving = self._diving_input or y < self.target[1]
        # 缓存键附加地形版本（world_version）：挖掘/放置会话获批后统一 bump，
        # 即使眼位/目标/下潜状态全都不变也会失效重算——否则静止相机沿用陈旧
        # 钳制：脚下被挖低只是悬空不跟地，但放置方块封住眼位格时会把眼位留在
        # 实心块内（穿模）。universe 为 None（纯构造调试）时用 None 常量键。
        terrain = self.universe.world_version if self.universe is not None else None
        # 上一帧的已求解眼位（顶盖压制用）：必须在本帧赋值 _eye_clamp_pos 之前取，
        # 否则被新解覆盖后就拿不到"上帧被顶盖压住"的证据了。
        prev_clamp = self._eye_clamp_pos
        prev_key = self._eye_clamp_key
        key = (round(x, 2), round(y, 2), round(z, 2),
               round(self.target[0], 2), round(self.target[1], 2),
               round(self.target[2], 2), diving, terrain)
        if key != prev_key:
            had_prev_key = prev_key is not None
            prev_formula = self._prev_formula_eye
            self._prev_formula_eye = (x, y, z)
            self._eye_clamp_key = key
            # _slide_stop 需要"上一帧眼位"作连续平移起点——只有连续帧才可信。
            # 连续判定取二者之一：
            # ① 上一帧公式眼位与当前公式眼位距离 ≤ 2 格（平移/慢缩放的常态）；
            # ② 上一帧 target 与当前 target 距离 ≤ 2 格（快速拉远/拉近：公式
            #    眼位单帧可跨数十格，但 target 不动即同一连续会话——上一帧
            #    渲染眼位仍可信，可作穿墙二分锚点）。
            # 缓存链被重置（读档首帧 _eye_clamp_key=None / 测试直设姿态 /
            # 切模式瞬移 target 骤变）时两条都不满足 → prev=None，由
            # _solve_eye 落回最近空气回收（瞬移自由放行、不被旧锚钉在墙上）。
            # 上一帧钳制眼位若已嵌入实心（放置方块把眼位格封死等地形变更）也
            # 不可信：以实心点为锚做 _clip_eye_through_walls 二分，谓词从实心
            # 起点出发恒真，会收敛回 prev 把眼位钉死在块内（穿模）。
            if (had_prev_key and prev_formula is not None
                    and prev_clamp is not None
                    and not self._eye_cell_solid(prev_clamp[0],
                                                 prev_clamp[1],
                                                 prev_clamp[2])):
                formula_disp = math.hypot(prev_formula[0] - x,
                                          prev_formula[1] - y,
                                          prev_formula[2] - z)
                target_disp = math.hypot(prev_key[3] - key[3],
                                         prev_key[4] - key[4],
                                         prev_key[5] - key[5])
                trust_prev = formula_disp <= 2.0 or target_disp <= 2.0
            else:
                trust_prev = False
            self._eye_clamp_pos = self._solve_eye(
                x, y, z, diving, prev_clamp if trust_prev else None)
        px, py, pz = self._eye_clamp_pos

        # 顶盖压制 & 洞内锁（下潜/非下潜统一）
        # ① 顶盖压制：上一帧眼位被实心顶盖压住（洞顶/檐下），本帧不许越过
        #    顶盖竖直升起（否则 target 升过洞顶/山顶时公式眼位跳进顶盖上方
        #    的空气，整帧穿出到山外面）——钉在上一帧高度。
        # ② 洞内锁：上一帧相机在实心顶盖之下（洞里/檐下），本帧求解位置
        #    若沿直线穿墙/穿山离开（滚轮拉远、公式眼位越出洞壁），被洞壁
        #    挡住并保持原位；路径畅通（洞内移动、走向洞口、开阔地拉远/飞高）
        #    则自由放行——不会"弹射出山"，也不挡正常移动。
        if (prev_clamp is not None
                and not self._eye_cell_solid(prev_clamp[0], prev_clamp[1],
                                             prev_clamp[2])
                and self._eye_cell_solid(prev_clamp[0], prev_clamp[1] + 1.0,
                                         prev_clamp[2])):
            if py > prev_clamp[1]:
                py = prev_clamp[1]
                self._eye_clamp_pos = (px, py, pz)
            if (math.hypot(px - prev_clamp[0], py - prev_clamp[1],
                           pz - prev_clamp[2]) > 2.0
                    and self._path_crosses_solid(prev_clamp, (px, py, pz))):
                px, py, pz = prev_clamp
                self._eye_clamp_pos = prev_clamp

        # 开局眼位下限：眼位尚未偏离开局位置时，把眼位平滑抬到开局扫描
        # 高度（保证开局视野在山体之上且看得到基地）。随眼位偏离线性淡出
        # （CAMERA_SPAWN_KEEP→CAMERA_SPAWN_RELEASE），避免切换时竖直跳变。
        # 玩家按 Z/C 显式上浮/下潜后永久失效（见 _invalidate_startup_floor）；
        # 出生点地形被挖掘/放置修改后同样失效——扫描是一次性的出生地形
        # 结果，地形变了仍生效会把眼位抬在原地面之上（出生点挖坑后坑里
        # 移动眼位被瞬间拉出坑）。
        if self._startup_eye_floor is not None:
            if (self.universe is not None
                    and self.universe.world_version != self._startup_world_version):
                self._invalidate_startup_floor()
            else:
                d = math.hypot(px - self._startup_eye_xz[0],
                               pz - self._startup_eye_xz[1])
                keep = config.CAMERA_SPAWN_KEEP
                release = config.CAMERA_SPAWN_RELEASE
                if d < keep:
                    factor = 1.0
                elif d < release:
                    factor = (release - d) / (release - keep)
                else:
                    factor = 0.0
                if factor > 0.0:
                    blended = py + (self._startup_eye_floor - py) * factor
                    raised = max(py, blended)
                    if raised > py:
                        py = raised
                        # CM5-2：开局防埋抬升眼位后回写钳制缓存，使下一帧的
                        # prev_clamp 与本帧实际渲染眼位一致（否则下帧"顶盖压制/
                        # 洞内锁"会按未抬升的旧高度处理，二者短暂不一致）。
                        # 仅在 py 真被抬升时回写，不影响穿掏回退分支（下方
                        # :215-216 的 prev_clamp 回写保持原样）。
                        self._eye_clamp_pos = (px, py, pz)

        return camera3d(
            px=px, py=py, pz=pz,
            tx=self.target[0], ty=self.target[1], tz=self.target[2],
            ux=0, uy=1, uz=0,
            fovy=60.0, proj=0  # CAMERA_PERSPECTIVE
        )










    def get_camera2d(self):
        """获取 Camera2D tuple"""
        return camera2d(
            ox=rl.GetScreenWidth() / 2,
            oy=rl.GetScreenHeight() / 2,
            tx=self.pos_2d[0],
            ty=self.pos_2d[2],
            rotation=0.0,
            zoom=self.zoom_2d
        )

    def _handle_input(self, dt: float):
        """处理输入"""
        if rl.IsKeyPressed(rl.KEY_V):
            self.toggle_mode()
            return

        if self.mode == "3d":
            self._handle_input_3d(dt)
        else:
            self._handle_input_2d(dt)

    def _apply_zoom_step(self, scroll: float):
        """滚轮缩放一步（指数比例），只改距离、不改仰角/方位角。

        供 _handle_input_3d 与诊断脚本（check_camera_depth._dolly）共用，
        避免测试复制公式而与实现漂移。
        """
        self.distance_target *= math.exp(scroll * config.CAMERA_ZOOM_SPEED * 100)
        self.distance_target = max(config.CAMERA_DISTANCE_MIN,
                                   min(config.CAMERA_DISTANCE_MAX, self.distance_target))

    def _handle_input_3d(self, dt: float):
        """3D 模式输入"""
        pan_speed = config.CAMERA_MOVE_SPEED * dt
        # 前方向 = 从相机指向目标（取反）
        fx = -math.sin(self.azimuth)
        fz = -math.cos(self.azimuth)
        t_before = self.target

        if rl.IsKeyDown(rl.KEY_W) or rl.IsKeyDown(rl.KEY_UP):
            self.target = (self.target[0] + fx * pan_speed,
                           self.target[1],
                           self.target[2] + fz * pan_speed)
        if rl.IsKeyDown(rl.KEY_S) or rl.IsKeyDown(rl.KEY_DOWN):
            self.target = (self.target[0] - fx * pan_speed,
                           self.target[1],
                           self.target[2] - fz * pan_speed)
        if rl.IsKeyDown(rl.KEY_A) or rl.IsKeyDown(rl.KEY_LEFT):
            self.target = (self.target[0] + fz * pan_speed,
                           self.target[1],
                           self.target[2] - fx * pan_speed)
        if rl.IsKeyDown(rl.KEY_D) or rl.IsKeyDown(rl.KEY_RIGHT):
            self.target = (self.target[0] - fz * pan_speed,
                           self.target[1],
                           self.target[2] + fx * pan_speed)

        # Z/C：相机焦点垂直平移（3D 模式，2D 俯视图无高度概念不参与）。
        # 与 WASD 移 XZ 同一套"平移"语义，构成 Minecraft 式三维飞行——
        # 水平走到海面上方后按 C 沉到海面/海底，按 Z 上浮。
        # 焦点 Y 自由升降（只受绝对下限约束）；开局防埋山下限在显式
        # 上浮/下潜后失效，避免出生点附近按 C 被抬回平台之上。
        # 按住 C 同时进入"下潜"眼位分支（实体推挤，见 get_camera3d/_solve_eye）。
        self._diving_input = rl.IsKeyDown(rl.KEY_C)
        if rl.IsKeyDown(rl.KEY_Z) or rl.IsKeyDown(rl.KEY_C):
            self._invalidate_startup_floor()
        if rl.IsKeyDown(rl.KEY_Z):
            self._move_target_y(pan_speed)
        if rl.IsKeyDown(rl.KEY_C):
            self._move_target_y(-pan_speed)

        # 无限地形：不再限制相机移动范围
        # （移除旧的 margin 限制）

        scroll = rl.GetMouseWheelMove()
        if scroll != 0:
            # 指数（比例）缩放：距离越大单格增量越大，可覆盖 5→2100 的 400 倍范围
            # （原线性 0.2/格需上万格才能拉到顶，范围拉大后不可用）。
            # 满范围约 ln(2100/5)/(CAMERA_ZOOM_SPEED*100) ≈ 30 格滚轮。
            # 纯缩放：只改距离、不改仰角/方位角——下潜与不下潜共用同一套
            # 行为，缩放绝不使视线方向旋转；进入/退出下潜用右键拖仰角。
            self._apply_zoom_step(scroll)

        if rl.IsMouseButtonDown(rl.MOUSE_BUTTON_RIGHT):
            if not self._rotating:
                self._rotating = True

        # M2-01 自愈：闩锁为 True 但右键此刻并未按住 → 释放沿已被错过
        # （面板锁相机期间 camera.update 被整体跳过，见 app/frame.py，松开
        # 右键的 IsMouseButtonReleased 沿检测不到，_rotating 冻结 True）。
        # 直接以"右键未按住"为准复位，否则关面板后本分支会无条件随裸鼠标
        # 位移持续旋转。正常路径下释放沿（见下 IsMouseButtonReleased）会先
        # 把 _rotating 置 False，故此处对正常操作是空操作，不改变手感。
        if self._rotating and not rl.IsMouseButtonDown(rl.MOUSE_BUTTON_RIGHT):
            self._rotating = False

        if self._rotating:
            # 用未钳制的鼠标增量（GetMouseDelta）而非绝对坐标差：光标顶到
            # 窗口边缘时旋转不中断、不从陈旧位置回弹；否则"拖到边上一帧停、
            # 回来一帧猛甩"会被误认为角度限制/跳变。
            m = rl.GetMouseDelta()
            self._rotate_in_place(m.x * 0.01 * config.CAMERA_ROT_SPEED,
                                  m.y * 0.005 * config.CAMERA_ROT_SPEED)

        if rl.IsMouseButtonReleased(rl.MOUSE_BUTTON_RIGHT):
            self._rotating = False

        # Q/E：与右键同一套"以相机为轴"旋转（Q 视线右转 / E 视线左转）
        if rl.IsKeyDown(rl.KEY_Q):
            self._rotate_in_place(config.CAMERA_ROT_SPEED * dt, 0.0)
        if rl.IsKeyDown(rl.KEY_E):
            self._rotate_in_place(-config.CAMERA_ROT_SPEED * dt, 0.0)

        # 平移后视口校正：眼位被地形钳制时 target 会被拉回，保证镜头只平动
        # 不转动（见 _reconcile_target_to_eye 的说明，history#BUG-105）。
        # 只在"本帧 target 确实被按键移动"时校正——空闲帧（无平移输入）
        # 不跑，避免下潜推挤/地形编辑等微小眼位偏差被反复写进 target 造
        # 成相机缓慢漂移（check_camera_depth 下潜拉远到底 600 帧回归）。
        if self.target != t_before:
            self._reconcile_target_to_eye()

    def _reconcile_target_to_eye(self):
        """平移后把 target 拉回，使"公式眼位 == 渲染眼位"（XZ 水平分量）。

        平移语义是"移动 target（焦点）"，眼位 = target + 视线偏移随后由
        get_camera3d 求解，并受地形钳制：眼位嵌入实心时被 _solve_eye 回弹到
        最近空气格、洞穴里被"洞内锁"钉住上一帧位置、顶盖压制时不许抬升。
        这些钳制只约束**眼位**、不约束 target——若 target 照常前进而眼位
        钉在原地，视线方向（target−眼位）会被拧转，画面上世界就朝按键的
        反方向滑动（按上往下、按左往右，即"方向键偶尔反了"；在隧道/洞穴/
        贴墙时出现，开阔地正常）。

        本方法沿用 _rotate_in_place 的同一个恒等式：眼位 = target + offset
        ⇔ target = 眼位 − offset。平移后重解一次眼位，并在 renderer 调用
        get_camera3d 之前把 target 的水平分量对齐到"渲染眼位 − offset"，使
        公式眼位与渲染眼位重合：此后每次 get_camera3d 的求解都退化为恒等
        （缓存键命中/求解无位移），视线方向保持恒定——相机会被地形"挡住"
        停在墙边/洞壁，而不再拧转视口造成反向平移观感。
        - 只校正 XZ：target.y 不受影响（Y 由 Z/C 显式控制；地形避让/开局
          下限只抬升眼位 Y，不动 XZ，属既有行为，不在此处对齐）。
        - 开阔地渲染眼位 XZ == 公式眼位 XZ，本方法为恒等空操作，不改变
          任何正常平移手感；2D 模式无眼位钳制、不参与。
        """
        cos_a = math.cos(self.altitude)
        ox = self.distance * cos_a * math.sin(self.azimuth)
        oz = self.distance * cos_a * math.cos(self.azimuth)
        fx = self.target[0] + ox
        fz = self.target[2] + oz
        ex, _ey, ez = self.get_camera3d()[0]
        if abs(fx - ex) > 1e-4 or abs(fz - ez) > 1e-4:
            self.target = (ex - ox, self.target[1], ez - oz)


    def _handle_input_2d(self, dt: float):
        """2D 模式输入"""
        pan_speed = config.CAMERA_MOVE_SPEED * dt / self.zoom_2d
        if rl.IsKeyDown(rl.KEY_W) or rl.IsKeyDown(rl.KEY_UP):
            self.pos_2d = (self.pos_2d[0], self.pos_2d[1], self.pos_2d[2] - pan_speed)
        if rl.IsKeyDown(rl.KEY_S) or rl.IsKeyDown(rl.KEY_DOWN):
            self.pos_2d = (self.pos_2d[0], self.pos_2d[1], self.pos_2d[2] + pan_speed)
        if rl.IsKeyDown(rl.KEY_A) or rl.IsKeyDown(rl.KEY_LEFT):
            self.pos_2d = (self.pos_2d[0] - pan_speed, self.pos_2d[1], self.pos_2d[2])
        if rl.IsKeyDown(rl.KEY_D) or rl.IsKeyDown(rl.KEY_RIGHT):
            self.pos_2d = (self.pos_2d[0] + pan_speed, self.pos_2d[1], self.pos_2d[2])

        # 无限地形：不再限制 2D 相机移动范围

        scroll = rl.GetMouseWheelMove()
        if scroll != 0:
            # 2D 缩放用与 3D 一致的指数形式（原线性 1-scroll*0.01 每格仅 ±1%，
            # 走完 0.3~3.0 需约 230 格，缩放形同失效，history#BUG-018）。
            # 与 3D _apply_zoom_step 同向：滚轮上（scroll>0）→ 拉远。
            # （history#BUG-018 改 exp 时误用 +号使 2D 与 3D 反向，history#H9-1 翻回 -号。）
            self.zoom_2d_target *= math.exp(-scroll * config.CAMERA_ZOOM_SPEED * 100)
            self.zoom_2d_target = max(config.CAMERA_2D_ZOOM_MIN,
                                        min(config.CAMERA_2D_ZOOM_MAX, self.zoom_2d_target))

    def toggle_mode(self):
        """切换 2D/3D 模式"""
        if self.mode == "3d":
            self.mode = "2d"
            self.pos_2d = (self.target[0], 0, self.target[2])
        else:
            self.mode = "3d"
            self.target = (self.pos_2d[0], self.target[1], self.pos_2d[2])
        # 切换模式时复位输入闩锁：3D 按住右键 → V 切 2D → 松开右键 → V 切回 3D，
        # 若 _rotating 残留 True，相机将随裸鼠标位移持续旋转；_diving_input 同理，
        # 避免切回 3D 首帧误走潜水分支造成眼位跳变。
        self._rotating = False
        self._diving_input = False

    def is_3d(self) -> bool:
        return self.mode == "3d"

    def is_2d(self) -> bool:
        return self.mode == "2d"


    def screen_to_world(self, screen_x: float, screen_y: float) -> tuple:
        """屏幕坐标转世界坐标 — 用射线步进搜索地形表面"""
        if self.is_3d():
            cam = self.get_camera3d()
            ray = rl.GetScreenToWorldRay(vec2(screen_x, screen_y), cam)
            ox, oy, oz = ray.position.x, ray.position.y, ray.position.z
            dx, dy, dz = ray.direction.x, ray.direction.y, ray.direction.z

            hit = self._ray_terrain_crossing(ox, oy, oz, dx, dy, dz)
            if hit is not None:
                _, rx, ry, rz, _cell = hit
                return rx, ry, rz

            # 回退：射线在预算内未命中任何方块（朝天 / 雾外地平线附近的
            # 近水平射线）。原实现 dy≈0 时直接返回 target——轨道相机静止时
            # target 即大本营格，幽灵跳回基地误报"太靠近大本营"；dy>0 时
            # t 为负落到相机身后。改为：下视射线用前方平面交点，其余沿
            # 射线向前外推 2 倍相机距离，幽灵停在瞄准方向上。
            ground_y = self.target[1]
            if dy < -1e-6:
                t = (ground_y - oy) / dy
                if t > 0:
                    return ox + dx * t, ground_y, oz + dz * t
            t = 2.0 * self.distance
            return ox + dx * t, oy + dy * t, oz + dz * t
        else:
            screen_w = rl.GetScreenWidth()
            screen_h = rl.GetScreenHeight()
            scale = self.zoom_2d
            world_x = self.pos_2d[0] + (screen_x - screen_w / 2) / scale
            world_z = self.pos_2d[2] + (screen_y - screen_h / 2) / scale
            return world_x, 0, world_z

    def screen_to_block(self, screen_x: float, screen_y: float):
        """屏幕坐标 → 射线命中的首个实心体素 (bx, by, bz)。

        与 screen_to_world 共用同一条射线与首个命中语义，但保留实际采样到
        的方块坐标；玩家挖掘/挖掘预览用它做到"所见即所挖"。2D、射线未
        命中或仅靠未加载区块列顶兜底时返回 None。
        """
        if not self.is_3d():
            return None
        cam = self.get_camera3d()
        ray = rl.GetScreenToWorldRay(vec2(screen_x, screen_y), cam)
        hit = self._ray_terrain_crossing(
            ray.position.x, ray.position.y, ray.position.z,
            ray.direction.x, ray.direction.y, ray.direction.z)
        if hit is None:
            return None
        return hit[4]
