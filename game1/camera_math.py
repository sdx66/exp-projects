"""camera_math.py - 相机几何/碰撞纯逻辑（3.6）。

把 camera.py 的 Camera 几何/碰撞方法原样搬入本模块；经
显式持有 cam（self.cam.X 即 camera.X，7.4.2 去动态代理）。
Camera 保留一行委托（temporary_wrappers.md，Stage 6 删）。
"""

import math
import config
from rl_utils import vec3


class CameraMath:
    """Camera 几何/碰撞。"""
    def __init__(self, cam):
        self.cam = cam

    def _compute_startup_eye_floor(self):
        """开局眼位下限：足迹 clamp + 眼→基地视线走廊扫描（一次性）。

        在 __init__ 时调用（distance/altitude/azimuth 均等于 *_target，
        无平滑偏移），用与 get_camera3d 相同的表达式求初始眼位，再沿
        眼→target 连线每 0.5 格采样地形顶：任何采样点要求连线高度高于
        地形（含 clearance），把需要的眼位抬升按比例折算回起点。
        仅对"未移动"的相机生效（get_camera3d 位置门控），玩家一动即失效。
        """
        if self.cam.universe is None:
            return
        self.cam._startup_world_version = self.cam.universe.world_version
        ty = self.cam.target[1]
        ex = self.cam.target[0] + self.cam.distance * math.cos(self.cam.altitude) * math.sin(self.cam.azimuth)
        ez = self.cam.target[2] + self.cam.distance * math.cos(self.cam.altitude) * math.cos(self.cam.azimuth)
        ey0 = self.cam.target[1] + self.cam.distance * math.sin(self.cam.altitude)

        # 1) 眼位足迹 clamp（与 _solve_eye 的地形避让口径一致）
        fp_top = self.cam.universe.get_surface_top_over_footprint_pure(ex, ez, 1.0)
        floor = max(ey0, fp_top + 1.0 + config.CAMERA_TERRAIN_CLEARANCE)

        # 2) 视线走廊扫描（t ∈ (0, 0.9)；基地半径 6 内已填平，跳过近端避免 (1-t)→0）
        tx, tz = self.cam.target[0], self.cam.target[2]
        step = 0.5
        span = math.hypot(tx - ex, tz - ez)
        if span > 1e-6:
            steps = max(2, int(span / step))
            for i in range(1, steps):
                t = i / steps
                if t >= 0.9:
                    break
                px = ex + (tx - ex) * t
                pz = ez + (tz - ez) * t
                th = self.cam.universe.get_surface_top_over_footprint_pure(px, pz, 0.5)
                req = ty + (th + 1.0 + config.CAMERA_TERRAIN_CLEARANCE - ty) / (1.0 - t)
                if req > floor:
                    floor = req

        # 3) 封顶：相对基地地表不超上限（防御极端地形）
        cap = ty + config.CAMERA_SPAWN_RAISE_MAX
        if floor > cap:
            floor = cap
        self.cam._startup_eye_floor = floor
        self.cam._startup_eye_xz = (ex, ez)

    def _nearest_air(self, x, y, z, radius=5):
        """以眼位为中心的 3D 邻域内找最近的空气格中心（欧氏距离优先）。

        眼位嵌入实心时（撞洞壁/洞底/洞顶）就近退回空气——而不是沿某条
        射线或抬到列顶（后者会从洞里穿出山顶）：撞侧壁→横向回洞、
        撞洞底→向上回洞、撞洞顶→向下回洞。返回空气格中心
        (fx+0.5, fy+0.5, fz+0.5)，radius 内全实心返回 None，由调用方
        走"抬升列顶"兜底（防卡死）。
        """
        fx, fy, fz = math.floor(x), math.floor(y), math.floor(z)
        best = None
        best_d2 = None
        for dy in range(-radius, radius + 1):
            for dx in range(-radius, radius + 1):
                for dz in range(-radius, radius + 1):
                    if dx == 0 and dy == 0 and dz == 0:
                        continue
                    if self._eye_cell_solid(fx + dx, fy + dy, fz + dz):
                        continue
                    d2 = dx * dx + dy * dy + dz * dz
                    if best_d2 is None or d2 < best_d2:
                        best_d2 = d2
                        best = (fx + dx + 0.5, fy + dy + 0.5, fz + dz + 0.5)
        return best

    def _nearest_air_column(self, x, y, z, cap=256):
        """沿眼位所在列向上/向下找最近的空气格中心（兜底回退）。

        洞内按住 C 下潜时，公式眼位会沉到洞底之下；一旦离洞超过
        `_nearest_air` 的半径（5 格），水平气泡找不到空气——此时不能抬到
        列顶（洞穴列的列顶=山顶，等于穿出洞顶），而是沿所在列找最近的
        空气：洞就在正上/正下方时回到洞里，真被埋死才轮到抬列顶兜底。
        返回空气格中心或 None（cap 内全实心）。
        """
        fx, fy, fz = math.floor(x), math.floor(y), math.floor(z)
        for d in range(1, cap + 1):
            if not self._eye_cell_solid(fx, fy + d, fz):
                return fx + 0.5, fy + d + 0.5, fz + 0.5
            if not self._eye_cell_solid(fx, fy - d, fz):
                return fx + 0.5, fy - d + 0.5, fz + 0.5
        return None

    def _path_crosses_solid(self, a, b, max_len=32.0, step=0.6):
        """a→b 直线路径上是否有实心格（用于"洞内锁"判定穿墙/穿山）。

        只采样 a→b 之间的点（不含终点 b）；b 距 a 超过 max_len 时按
        max_len 截断（超长跃迁只看近端路径——近端就被洞壁挡住即可判穿墙）。
        """
        dx = b[0] - a[0]
        dy = b[1] - a[1]
        dz = b[2] - a[2]
        length = math.hypot(dx, dy, dz)
        if length <= 1e-9:
            return False
        n = int(min(length, max_len) / step)
        for i in range(1, n + 1):
            t = i * step / length   # 归一化（截断后 t<1，但只判近端实心即可）
            px = a[0] + dx * t
            py = a[1] + dy * t
            pz = a[2] + dz * t
            if self._eye_cell_solid(px, py, pz):
                return True
        return False

    def _clip_eye_through_walls(self, prev, end):
        """单帧跨格穿墙防护（H9-2 非下潜 / H9-2b 下潜共用）。

        prev 可信（连续帧眼位，见 get_camera3d 的 trust 判定）且 end 距
        prev > 1 格时，若 prev→end 直线穿实心，沿 prev→end 二分（12 次）
        回退到最后一个不穿墙的位置：单调谓词 `_path_crosses_solid(prev,p)
        or _eye_cell_solid(*p)` 保证回退点非实心且回退路径不穿墙；prev 恰在
        墙面时结果==prev（眼位钉在原处，不振荡）。≤1 格小位移不检查（贴墙
        正常移动不误触）；prev 缺失/不可信时原样返回 end。返回回退后的位置
        或原样 end（返回契约不变）。

        近窗二分只对 prev 起 32 格内的墙单调可靠（谓词含"路径穿实心"，
        窗口外段不可判定）；快速拉远/平移单帧可跨数百格、墙可能在中段——
        近窗检查通过后，对剩余段做 0.5 格步进线扫，命中第一个实心格即停在
        该格前（不再依赖长段二分的单调性）。
        """
        if prev is None:
            return end
        # prev 本身已嵌入实心（例如放置方块把上一帧眼位封进块内）：不能以
        # prev 为锚做穿墙二分——谓词从实心起点出发恒真，会收敛回 prev 把
        # 眼位钉死在块内。直接接受 end（_clip_eye/_nearest_air/_solve_eye
        # 已保证其为非实心出口），交由下一帧连续钳制接续。
        if self._eye_cell_solid(prev[0], prev[1], prev[2]):
            return end
        length = math.hypot(end[0] - prev[0], end[1] - prev[1],
                            end[2] - prev[2])
        if length <= 1.0:
            return end
        if not self._path_crosses_solid(prev, end, step=0.2):
            if length > 32.0:
                # 近窗（32 格）无墙但长位移：0.5 格线扫剩余段，避开长段
                # 二分谓词的非单调窗口（墙在中段时窗口外不可判定）。
                d = (end[0] - prev[0]) / length, (end[1] - prev[1]) / length, \
                    (end[2] - prev[2]) / length
                s = 32.5
                while s < length:
                    px = prev[0] + d[0] * s
                    py = prev[1] + d[1] * s
                    pz = prev[2] + d[2] * s
                    if self._eye_cell_solid(px, py, pz):
                        # 落在实心格内：退回上一个 0.5 步的清晰点
                        s0 = s - 0.5
                        return (prev[0] + d[0] * s0,
                                prev[1] + d[1] * s0,
                                prev[2] + d[2] * s0)
                    s += 0.5
            return end
        lo_t, hi_t = 0.0, 1.0
        for _ in range(12):
            mid = (lo_t + hi_t) * 0.5
            px = prev[0] + (end[0] - prev[0]) * mid
            py = prev[1] + (end[1] - prev[1]) * mid
            pz = prev[2] + (end[2] - prev[2]) * mid
            if (self._path_crosses_solid(prev, (px, py, pz), step=0.2)
                    or self._eye_cell_solid(px, py, pz)):
                hi_t = mid
            else:
                lo_t = mid
        return (prev[0] + (end[0] - prev[0]) * lo_t,
                prev[1] + (end[1] - prev[1]) * lo_t,
                prev[2] + (end[2] - prev[2]) * lo_t)

    def _floor_below_eye(self, x, y, z):
        """眼位所在列、位于眼位下方的最近实心支撑格 y（`< floor(y)`）。

        区分"洞穴/隧道"与"地表"：洞穴里眼位下方最近实心是洞底，地表上
        是地面列顶——两者对"眼位不低于支撑+1.2"都成立，不会按整列最高点
        （洞顶上方山顶）把洞里的眼位抬出洞顶。已加载区块逐格查询；
        未加载或 16 格内无实心退回 surface_height_at（纯噪声+覆盖层列顶，
        与旧行为一致）。
        """
        u = self.cam.universe
        fx, fy, fz = math.floor(x), math.floor(y), math.floor(z)
        cs = config.CHUNK_SIZE
        if u.chunks.get((fx // cs, fz // cs)) is not None:
            lo = max(fy - 16, 2)
            for yy in range(fy - 1, lo - 1, -1):
                if u.ray_block_solid(fx, yy, fz) is True:
                    return yy
        return u.surface_height_at(fx, fz)

    def _solve_eye(self, x, y, z, diving, prev=None):
        """眼位求解（Minecraft 式）。

        非下潜：原地形避让——眼位不低于"眼位下方最近实心支撑" + 1.0 +
        clearance（眼位所在列/洞穴洞底/贴坡同一语义），防止平移把相机插进
        山体，同时洞穴里不会按整列最高点（洞顶上方山顶）被抬出洞顶。
        眼位嵌入实心时（撞洞壁/洞底/洞顶）：连续平移撞墙（上一帧眼位 prev
        非实心）先走 _slide_stop 沿移动方向停在实心面边界——连续、无格心
        量化，按住方向键贴墙时眼位稳定钉在墙面（不振荡、不反向）；prev
        缺失/不可用（读档/切模式/测试直设姿态等状态跳变）才就近退回最近
        空气格（撞侧壁→横向回洞、撞底→向上回洞、撞顶→向下回洞），退无可
        退（周围全是实心）才抬升到列顶之上（防卡死）。

        下潜（按住 C 或仰角<0）：实体推挤——眼位穿过水/空气自由下沉，
        落到实心方块时沿"眼→目标"射线被推到最近的非实心位置（贴面滑行），
        硬下限 CAMERA_EYE_MIN_Y（海平面上方），避免穿进海底/基岩。
        用纯噪声查询（get_surface_top_over_footprint_pure）而非默认 5 的
        安全查询：开局时眼位所处区块常未生成，默认 5 会把避让高度算成
        平地 → 相机埋进山体。纯查询不加载区块、始终精确。
        """
        if self.cam.universe is None:
            return x, y, z
        if not diving:
            if self._eye_cell_solid(x, y, z):
                # 连续平移撞墙优先：从上一帧眼位沿本帧位移方向滑停到实心面
                # 边界（_slide_stop 连续二分，无格心量化）。prev 非空且非实心
                # 时总有效——贴着墙面时返回 prev 本身，眼位钉在面上不振荡；
                # prev 缺失/实心（状态跳变）才落回"最近空气格"回收。
                if prev is not None:
                    r = self._slide_stop(prev, (x, y, z))
                    if r is not None:
                        return self._eye_surface_standoff(*r)
                # 眼位已嵌入实心且无可靠上一帧：就近退回空气（洞壁→回洞）；
                # 气泡搜不到再沿所在列找（洞底之下→回洞），都失败才抬升列顶
                # 兜底（防卡死）。"顶盖压制/洞内锁"由 get_camera3d 统一处理。
                r = self._nearest_air(x, y, z)
                if r is not None:
                    return self._eye_surface_standoff(*r)
                r = self._nearest_air_column(x, y, z)
                if r is not None:
                    return self._eye_surface_standoff(*r)
                fp = self.cam.universe.get_surface_top_over_footprint_pure(x, z, 0.0)
                return self._eye_surface_standoff(
                    x, max(y, fp + 1.0 + config.CAMERA_TERRAIN_CLEARANCE), z)
            # history#H9-2/history#H9-2b：单帧跨格位移（prev 可信且位移 > 1 格）终点虽为
            # 空气，但 prev→end 路径穿过实心墙（1 格厚薄侧墙在相机后方 +
            # 低仰角滚轮拉远可单帧从墙东跨到墙西；下潜分支同型）。终点空气
            # 直接接受会穿墙——由 _clip_eye_through_walls 沿 prev→end 二分
            # 回退到最后不穿墙的位置（点态+段态单调谓词，保证回退点非实心；
            # prev 在墙面时即钉在原处，不振荡）。≤1 格小位移不检查，避免
            # 贴墙正常移动误触；保留既有洞内锁/顶盖压制（get_camera3d 统一
            # 处理）。
            x, y, z = self._clip_eye_through_walls(prev, (x, y, z))
            floor = self._floor_below_eye(x, y, z)
            return self._eye_surface_standoff(
                x, max(y, floor + 1.0 + config.CAMERA_TERRAIN_CLEARANCE), z)
        px, py, pz = self._clip_eye(x, y, z)
        # history#H9-2b：下潜分支同款单帧跨格穿墙防护（prev 可信且位移 > 1 格且
        # prev→end 路径穿实心 → 二分回退）。_clip_eye 已保证终点非实心，
        # 这里对最终接受位置补路径检查；≤1 格小位移不检查（下潜正常推挤/
        # 下沉不误触）。
        px, py, pz = self._clip_eye_through_walls(prev, (px, py, pz))
        # 顶盖压制已统一到 get_camera3d（下潜/非下潜一致），这里不再重复。
        return self._eye_surface_standoff(px, max(py, config.CAMERA_EYE_MIN_Y), pz)

    def _slide_stop(self, a, b):
        """从上一帧非实心眼位 a 沿直线滑向新公式眼位 b，停在首个实心面。

        连续平移撞墙的标准解：与 _clip_eye 同构的二分逼近，取最后一个非实心
        点（浮点连续，不落格心）。贴着墙面时（lo_t→0）返回 a 本身——眼位钉
        在面上，按住方向键既不穿透也不倒退/振荡。b 非实心 → 原样返回 b
        （正常平移恒等）；a 实心、ab 无空隙、或 a→b 是长距离跳变（读档/切
        模式/直设姿态，> 2 格）→ 返回 None，由调用方落回"最近空气格"回收。
        """
        if (self._eye_cell_solid(a[0], a[1], a[2])
                or math.hypot(b[0] - a[0], b[1] - a[1], b[2] - a[2]) > 2.0):
            return None
        if not self._eye_cell_solid(b[0], b[1], b[2]):
            return b
        lo_t, hi_t = 0.0, 1.0
        for _ in range(12):
            mid = (lo_t + hi_t) * 0.5
            px = a[0] + (b[0] - a[0]) * mid
            py = a[1] + (b[1] - a[1]) * mid
            pz = a[2] + (b[2] - a[2]) * mid
            if self._eye_cell_solid(px, py, pz):
                hi_t = mid
            else:
                lo_t = mid
        return (a[0] + (b[0] - a[0]) * lo_t,
                a[1] + (b[1] - a[1]) * lo_t,
                a[2] + (b[2] - a[2]) * lo_t)

    def _clip_eye(self, x, y, z):
        """Minecraft 式实体推挤：把眼位沿"眼→目标"射线推到最近的非实心格。

        眼位本就在非实心空间（空气/水/岩浆）→ 原样返回（自由穿越及下沉）；
        眼位落在实心块内 → 二分逼近射线与实心的入口面，取最后一个非实心点
        作为眼位（相机贴地表/墙沿滑行，从不出现在方块内部）。
        退化：射线全程实心且极近处仍实心（眼位被完全困住）→ 就近退回最近
        空气格（撞侧壁→横向回洞、撞底→向上回洞、撞顶→向下回洞），
        退无可退才抬升到列顶之上 + clearance（防卡死）。
        """
        if self.cam.universe is None:
            return x, y, z
        if not self._eye_cell_solid(x, y, z):
            return x, y, z
        tx, tyy, tz = self.cam.target
        lo_t, hi_t = 0.0, 1.0
        for _ in range(16):
            mid = (lo_t + hi_t) * 0.5
            px = x + (tx - x) * mid
            py = y + (tyy - y) * mid
            pz = z + (tz - z) * mid
            if self._eye_cell_solid(px, py, pz):
                hi_t = mid
            else:
                lo_t = mid
        if lo_t <= 0.02:
            # 眼位与 target 之间全实心（例如撞进洞壁且 target 也扎进墙里，
            # 或顶着洞顶按 Z 上移）：就近退回空气格（撞侧壁→横向回洞、
            # 撞底→向上回洞、撞顶→向下回洞），气泡搜不到再沿所在列找
            # （洞里下潜压过洞底→回到洞内），都失败才抬升列顶（防卡死）。
            r = self._nearest_air(x, y, z)
            if r is not None:
                return r
            r = self._nearest_air_column(x, y, z)
            if r is not None:
                return r
            # 不在此处用上一帧眼位兜底（缓存可能因状态跳变而过期，见
            # _solve_eye 的注释）；"顶盖压制/洞内锁"由 get_camera3d 统一处理。
            fp = self.cam.universe.get_surface_top_over_footprint_pure(x, z, 0.0)
            return x, max(y, fp + 1.0 + config.CAMERA_TERRAIN_CLEARANCE), z
        return (x + (tx - x) * lo_t,
                y + (tyy - y) * lo_t,
                z + (tz - z) * lo_t)

    def _eye_cell_solid(self, x, y, z):
        """眼位所在格是否实心（只查眼位自己所在的格）。

        用 ray_block_solid（已加载区块查真实方块，未加载返回 None → 非实心），
        与射线拾取同一套实心语义（空气/水/岩浆不实心）——水可穿，海底/山体
        不可穿。眼位是点：自己所在格非实心即不穿模；四邻格实心（例如坑里
        贴着坑壁、隧道里贴着洞壁）是合法姿态——若把邻格也算实心，下潜时
        靠近任何一面墙眼位都会被沿视线推走（坑里移动被瞬间推出坑外）。
        """
        u = self.cam.universe
        if u is None:
            return False
        return u.ray_block_solid(math.floor(x), math.floor(y), math.floor(z)) is True

    def _eye_surface_standoff(self, x, y, z):
        """H9-4：眼位距任何实心面至少 CAMERA_WALL_STANDOFF（> 近裁剪面 0.05）。

        滑停/二分/推挤把眼位停在"实心面边界"（间距 ≈ 0），此时近裁剪面在墙面
        之内、贴面墙整面被裁掉——撞墙时墙消失、直接看到墙后天空（屏幕泛蓝）。
        这里对眼位所在格六个邻逐一检查：邻格实心且眼位距该面 < standoff 时，
        把眼位推到面外 standoff 处。只推一步即可：standoff(0.1) 远小于格宽
        (1.0)，1 格宽的空气走廊里眼位不可能同时贴住对面两壁（两邻同格实心
        时眼位距两面各 ≥ 0.5）。眼位自身格实心（异常，调用方已保证非实心）
        时不推挤，原样返回。
        """
        s = config.CAMERA_WALL_STANDOFF
        if self._eye_cell_solid(x, y, z):
            return x, y, z
        fx, fy, fz = math.floor(x), math.floor(y), math.floor(z)
        if self._eye_cell_solid(fx + 1, fy, fz) and x > (fx + 1) - s:
            x = (fx + 1) - s
        if self._eye_cell_solid(fx - 1, fy, fz) and x < fx + s:
            x = fx + s
        if self._eye_cell_solid(fx, fy + 1, fz) and y > (fy + 1) - s:
            y = (fy + 1) - s
        if self._eye_cell_solid(fx, fy - 1, fz) and y < fy + s:
            y = fy + s
        if self._eye_cell_solid(fx, fy, fz + 1) and z > (fz + 1) - s:
            z = (fz + 1) - s
        if self._eye_cell_solid(fx, fy, fz - 1) and z < fz + s:
            z = fz + s
        return x, y, z

    def _ray_terrain_crossing(self, ox, oy, oz, dx, dy, dz):
        """射线与地形的首个实体方块命中点 — 粗步进定位后二分求精。

        拾取必须跟随"指针射线最先遇到的地面"：世界存在拱洞/隧道——敌人
        开洞后实体方块悬在通道上方（dig_front_block"内部掏洞不改列顶"，
        mark_passage 只把通行列顶降到洞底），同一列有上下两个地面。只用
        列顶高度场判定会把射向洞内的射线在洞口沿提前判为入地，塔位偏前
        （屏幕上偏上）到洞口上方的崖顶，因此逐采样查真实方块实心。

        未加载区块（可见区块按帧预算补建期间）退化为列顶判定：
        surface_height_at 不依赖区块生成，既不会引入假平面，也不会飞过
        未建区命中更远地形。

        二分 10 次残差 < 0.001；取首个穿透侧 t_hi（而非中值）：洞口/断崖
        边界处落在先遇到的实体格，而不是回退到空气侧末格。

        返回 (t, x, y, z, cell)，y 为命中点坐标（非列顶）；cell 为首个实心
        体素 (bx, by, bz)，供挖掘/预览精确取格（不能用 floor(y) 反推：顶面
        或负方向侧面恰落在整数平面时 floor 会落到相邻空气格）。区块未加载
        走列顶兜底时 cell 为 None；射线未命中返回 None。
        """
        step = 0.8
        # 距离上限提到 2100 后，默认 150 步（120 格）不够；按当前距离缩放，
        # 默认距离 42 下仍为 150 步（保持原行为）。
        max_steps = max(150, int(self.cam.distance / step) + 60)
        height_at = self.cam.universe.surface_height_at
        solid_at = self.cam.universe.ray_block_solid

        def probe(fx, fy, fz, ry):
            """返回 (是否命中, 实心体素)；未加载区块兜底命中时体素为 None。"""
            s = solid_at(fx, fy, fz)
            if s is None:
                # 区块未加载：列顶判定兜底（int 键，传 float 会 miss）
                return ry < height_at(fx, fz) + 1.0, None
            if s:
                return True, (fx, fy, fz)
            return False, None

        # 无限地形：不再检查世界边界
        ok, cell = probe(math.floor(ox), math.floor(oy), math.floor(oz), oy)
        if ok:
            # 起点已在实体内（异常视角）：直接返回起点
            return 0.0, ox, oy, oz, cell
        hit_cell = None
        t_lo, t_hi = 0.0, 0.0
        for i in range(1, max_steps + 1):
            t_hi = i * step
            rx = ox + dx * t_hi
            ry = oy + dy * t_hi
            rz = oz + dz * t_hi
            ok, cell = probe(math.floor(rx), math.floor(ry), math.floor(rz), ry)
            if ok:
                hit_cell = cell
                break
            t_lo = t_hi
        else:
            return None
        # 二分求精：t_lo 在空气侧、t_hi 在实体侧
        for _ in range(10):
            t_mid = (t_lo + t_hi) * 0.5
            ry = oy + dy * t_mid
            rx = ox + dx * t_mid
            rz = oz + dz * t_mid
            ok, cell = probe(math.floor(rx), math.floor(ry), math.floor(rz), ry)
            if ok:
                t_hi = t_mid
                hit_cell = cell
            else:
                t_lo = t_mid
        t = t_hi
        return t, ox + dx * t, oy + dy * t, oz + dz * t, hit_cell

    def _rotate_in_place(self, d_azimuth: float, d_altitude: float):
        """以相机自身为轴旋转（右键拖动 / Q·E）：眼位固定，仅改变视线方向。

        与轨道旋转（眼位绕 target 公转）不同：旋转基准取"实际渲染眼位"
        （get_camera3d 的最终结果，含地形避让/下潜推挤/开局下限），再把
        target 沿新视线方向重新放置，使公式眼位 == 渲染眼位，因此地形/下潜
        求解器在旋转期间恒为恒等——无论下潜、贴山、开局抬升，渲染眼位都
        分毫不动，视角严格跟随拖动量（转角 == 拖动量，无范围回弹/跳变）。
        altitude 钳制在 [CAMERA_ALTITUDE_MIN, MAX]。
        """
        az = self.cam.azimuth + d_azimuth
        alt = max(config.CAMERA_ALTITUDE_MIN,
                  min(config.CAMERA_ALTITUDE_MAX, self.cam.altitude + d_altitude))
        d = self.cam.distance

        # 实际渲染眼位（旋转期间保持不动）
        px, py, pz = self.cam.get_camera3d()[0]

        # 新 target：眼位 + 新视线方向（-offset）的 distance 点。
        # 眼位 = target + d*offset，要让它不动 ⇒ target = 眼位 - d*offset_new。
        cos_a = math.cos(alt)
        self.cam.target = vec3(
            px - d * cos_a * math.sin(az),
            py - d * math.sin(alt),
            pz - d * cos_a * math.cos(az),
        )
        self.cam.azimuth = az
        self.cam.altitude = alt
        self.cam.azimuth_target = az  # 直接对齐，平滑在旋转时为恒等
        self.cam.altitude_target = alt
