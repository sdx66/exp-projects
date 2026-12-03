"""renderer.py - 主渲染器（3.5 拆分后保留编排层；7.6.7 去一行 facade）。

Renderer 仅保留：__init__/init_3d/render/unload/mark_chunks_dirty、
_render_3d/_render_2d 编排与 7 个惰性挂载 @property（terrain3d/entities3d/
props/paths/terrain2d/entities2d/effects）；各管线实现位于 render/ 子模块，
管线类显式持有 self（self._entity，7.4.2 去动态代理），调用一律直连管线。
"""

import math
from collections import OrderedDict
import numpy as np
import raylib as rl
import config
from blocks import get_block
from sim.world.biomes import BIOMES
from rl_utils import (begin_camera2d, begin_camera3d, clear_background, color,
                      end_camera2d, end_camera3d)
from log import get_logger

log = get_logger("renderer")

FOG_VS = b"""
#version 330
in vec3 vertexPosition;
in vec4 vertexColor;
out vec4 vColor;
out vec3 vWorld;
uniform mat4 mvp;
uniform mat4 matModel;
void main() {
    vec4 w = matModel * vec4(vertexPosition, 1.0);
    vWorld = w.xyz;
    vColor = vertexColor;
    gl_Position = mvp * vec4(vertexPosition, 1.0);
}
"""

# history#BUG-139：雾色同样乘昼夜色调（白天 tint=(1,1,1) 逐位不变）。
# 原实现只有地形本色乘 tint、雾色仍用白天亮蓝天色——夜晚天空/方块/实体
# 都变暗，唯独远距离雾保持亮蓝：近绿-中浅蓝-远深蓝的分带观感。
# fogColor*dayTint 使远处地形淡入与暗天空同色的夜雾（mix 到同一终色）。
# history#v5.24：地形朝向光影。明暗按面朝向在网格构建时烘进顶点色
# （renderer._face_color_lut，固定世界方向主光），着色器只负责昼夜色调与雾，
# 不再做逐格边缘 AO——用户反馈"有交界变暗、没有朝向光影"，已整体替换。
FOG_FS = b"""
#version 330
in vec4 vColor;
in vec3 vWorld;
out vec4 fragColor;
uniform vec3 cameraPos;
uniform vec3 fogColor;
uniform float fogNear;
uniform float fogFar;
uniform vec3 dayTint;

void main() {
    float dist = distance(vWorld, cameraPos);
    float t = clamp((dist - fogNear) / (fogFar - fogNear), 0.0, 1.0);
    float f = t * t * (3.0 - 2.0 * t);
    fragColor = vec4(mix(vColor.rgb * dayTint, fogColor * dayTint, f), vColor.a);
}
"""




class Renderer:
    @property
    def terrain3d(self):
        """render/terrain3d 行为（惰性挂载）。"""
        b = self.__dict__.get("terrain3d")
        if b is None:
            from render.terrain3d import Terrain3D
            b = Terrain3D(self)
            self.__dict__["terrain3d"] = b
        return b

    @property
    def entities3d(self):
        """render/entities3d 行为（惰性挂载）。"""
        b = self.__dict__.get("entities3d")
        if b is None:
            from render.entities3d import Entities3D
            b = Entities3D(self)
            self.__dict__["entities3d"] = b
        return b

    @property
    def props(self):
        """render/props 行为（惰性挂载）。"""
        b = self.__dict__.get("props")
        if b is None:
            from render.props import PropsRender
            b = PropsRender(self)
            self.__dict__["props"] = b
        return b

    @property
    def paths(self):
        """render/paths 行为（惰性挂载）。"""
        b = self.__dict__.get("paths")
        if b is None:
            from render.paths import PathsRender
            b = PathsRender(self)
            self.__dict__["paths"] = b
        return b

    @property
    def terrain2d(self):
        """render/terrain2d 行为（惰性挂载）。"""
        b = self.__dict__.get("terrain2d")
        if b is None:
            from render.terrain2d import Terrain2D
            b = Terrain2D(self)
            self.__dict__["terrain2d"] = b
        return b

    @property
    def entities2d(self):
        """render/entities2d 行为（惰性挂载）。"""
        b = self.__dict__.get("entities2d")
        if b is None:
            from render.entities2d import Entities2D
            b = Entities2D(self)
            self.__dict__["entities2d"] = b
        return b

    @property
    def effects(self):
        """render/effects 行为（惰性挂载）。"""
        b = self.__dict__.get("effects")
        if b is None:
            from render.effects import EffectsRender
            b = EffectsRender(self)
            self.__dict__["effects"] = b
        return b


    def __init__(self):
        self.frame_count = 0
        self._chunk_meshes: OrderedDict = OrderedDict()
        self._index_sentinel = None
        self._shared_material = None
        self._shared_image = None
        self._shared_texture = None
        self._built_key = None
        self._last_biome = None
        self._path_meshes: dict = {}   # (sid, type_name, idx) -> (mesh_arr, bounds, PathData)
        self._dirty_chunks: set = set()  # 挖掘后需重建的区块网格
        # 已确认需重建、排队等预算的区块（旧网格保留渲染，见 _collect_terrain_3d）
        self._stale_pending: set = set()
        # 地形编辑（挖掘/放置）待重建的区块（旧网格保留渲染）
        self._dirty_pending: set = set()
        self._last_visible = None
        self._force_sync_builds = False  # 调试/像素校验：忽略流式预算
        self._prop_meshes: OrderedDict = OrderedDict()
        self._cull_view = None
        self._cull_m = None
        self._cull_tan_x = 0.0
        self._cull_tan_y = 0.0
        self._visible_cache_key = None
        self._visible_cache = ()
        # 3D 静态相机绘制列表缓存：相机/剔除参数不变（_visible_cache_key 相同）
        # 时复用上次的 AABB 过滤与字典查询结果，只发送 DrawMesh。区块网格
        # 重建/卸载递增对应 revision 使缓存失效；相机移动时每帧重建，行为与
        # 逐帧剔除完全相同。纯粹是绘制侧记忆化，不进 sim/存档。
        self._terrain_draw_key = None
        self._terrain_draw_list = ()
        self._terrain_draw_rev = 0
        self._prop_draw_key = None
        self._prop_draw_list = ()
        self._prop_draw_rev = 0
        # 静态相机 LRU touch 门控：相机/网格集合/区块装载都没变的帧跳过
        # 1124 次 OrderedDict move_to_end（纯缓存新鲜度维护）。
        self._lru_touch_key = None
        self._prop_material = None
        self._prop_image = None
        self._prop_texture = None
        # 2D 地形顶面色：按区块缓存（(cx,cz) -> 256 个颜色/None），
        # 相机跨格时不再整屏重算；LRU 上限防止长时间漫游无限增长。
        self._2d_chunk_colors = OrderedDict()
        self._2d_chunk_color_cache_max = 512
        self._2d_terrain_rev = 0
        # 2D 道具绘制数据：按区块缓存，避免每帧重复读属性/拼颜色。
        self._2d_prop_cache = OrderedDict()
        self._2d_prop_cache_max = 512
        self._2d_path_cache = []        # 2D 路径叠加缓存：色块列表（键为 _2d_path_key）
        self._2d_path_key = None        # 2D 路径缓存键：路径版本/类型色
        self._2d_layer_tex = None
        self._2d_layer_key = None
        self._2d_last_key = None
        self._2d_settle = 0
        self._IDENTITY_MATRIX = (
            1.0, 0.0, 0.0, 0.0,
            0.0, 1.0, 0.0, 0.0,
            0.0, 0.0, 1.0, 0.0,
            0.0, 0.0, 0.0, 1.0,
        )
        self._entity_color_cache = {}
        self._pickup_color_cache = {}
        # history#R4 昼夜全局色调（每帧 _render_3d/_render_2d 更新；白天恒 (1,1,1)）。
        # 实体（立即模式 DrawCube/2D 图元）颜色经 _tint_rgb 统一乘此色调。
        self._day_tint = (1.0, 1.0, 1.0)
        self._solid_lut = np.zeros(256, dtype=bool)
        # 3D 地形面颜色：[方块][朝向][RGBA]，朝向顺序 = config.TERRAIN_FACE_SHADE
        # (+Y, -Y, +X, -X, +Z, -Z)。顶/底用方块本色，四个侧面共用 side_color，
        # 再乘固定世界方向主光的亮度系数——面朝向明暗在这里烘焙，着色器不再算。
        self._face_color_lut = np.zeros((256, 6, 4), dtype=np.uint8)
        self._top_color_lut = np.zeros((256, 4), dtype=np.uint8)
        face_shade = np.asarray(config.TERRAIN_FACE_SHADE, dtype=np.float32)
        for block_id in range(256):
            block_def = get_block(block_id)
            self._solid_lut[block_id] = block_def.solid
            alpha = 179 if block_def.transparent else 255
            base = np.asarray((block_def.top_color, block_def.bottom_color,
                               block_def.side_color, block_def.side_color,
                               block_def.side_color, block_def.side_color),
                              dtype=np.float32)
            rgb = np.clip(np.rint(base * face_shade[:, None]), 0, 255)
            self._face_color_lut[block_id, :, :3] = rgb.astype(np.uint8)
            self._face_color_lut[block_id, :, 3] = alpha
            # 2D 地形层始终不透明（与原 (*top_color, 255) 一致）
            self._top_color_lut[block_id, :3] = block_def.top_color
            self._top_color_lut[block_id, 3] = 255
        self._top_color_tuples = [
            tuple(int(v) for v in self._top_color_lut[i]) for i in range(256)]
        self._fog_color = (130, 180, 230)
        self._fog_shader = None
        self._fog_loc_color = self._fog_loc_near = self._fog_loc_far = -1
        self._fog_loc_cam = self._fog_loc_tint = -1
        # 当前帧实际生效的雾距（随相机距离缩放），_update_frustum 也用它封顶剔除半径
        self._fog_near_cur = config.FOG_NEAR
        self._fog_far_cur = config.FOG_FAR

    def init_3d(self):
        self.terrain3d._unload_terrain_mesh()
        if self._fog_shader is not None:
            rl.UnloadShader(self._fog_shader)
            self._fog_shader = None
        self._IDENTITY_MATRIX = (
            1.0, 0.0, 0.0, 0.0,
            0.0, 1.0, 0.0, 0.0,
            0.0, 0.0, 1.0, 0.0,
            0.0, 0.0, 0.0, 1.0,
        )
        self._fog_shader = rl.LoadShaderFromMemory(FOG_VS, FOG_FS)
        self._fog_loc_color = rl.GetShaderLocation(self._fog_shader, b"fogColor")
        self._fog_loc_near = rl.GetShaderLocation(self._fog_shader, b"fogNear")
        self._fog_loc_far = rl.GetShaderLocation(self._fog_shader, b"fogFar")
        self._fog_loc_cam = rl.GetShaderLocation(self._fog_shader, b"cameraPos")
        self._fog_loc_tint = rl.GetShaderLocation(self._fog_shader, b"dayTint")

    def render(self, camera, universe, entities=None, camera_extra=None):
        self.frame_count += 1
        if camera.is_3d():
            self._render_3d(camera, universe, entities, camera_extra)
        else:
            self._render_2d(camera, universe, entities, camera_extra)

    # ─── 昼夜全局色调（history#R4，纯表现） ──────────────────────────

    



    def _render_3d(self, camera, universe, entities, camera_extra=None):
        biome = universe.get_biome(math.floor(camera.target[0]), math.floor(camera.target[2]))
        biome_def = BIOMES.get(biome, BIOMES["plains"])
        self._fog_color = biome_def.sky_color
        # history#R4 昼夜（纯表现）：全局亮度 → dayTint（方块/实体/天空/雾统一乘，
        # 雾色相乘见 FOG_FS history#BUG-139）。
        # 白天亮度恒 1.0 → tint=(1,1,1)，渲染逐位不变；夜间乘暗+微蓝（月光感）。
        b = universe.day_brightness()
        tint = (b, b, min(1.0, b + 0.06))
        self._day_tint = tint
        # 雾距随相机距离每帧更新（拉远时可见范围随之扩大），再乘昼夜/天气能见度
        fog_near, fog_far = self.effects._fog_range(camera)
        fog_mult = universe.visibility_fog_mult()
        fog_near *= fog_mult
        fog_far *= fog_mult
        self._fog_near_cur = fog_near
        self._fog_far_cur = fog_far
        if biome != self._last_biome:
            self._last_biome = biome
            fr, fg, fb = self._fog_color
            rl.SetShaderValue(self._fog_shader, self._fog_loc_color, rl.ffi.new("float[]", [fr/255.0, fg/255.0, fb/255.0]), rl.SHADER_UNIFORM_VEC3)
        rl.SetShaderValue(self._fog_shader, self._fog_loc_near, rl.ffi.new("float[]", [fog_near]), rl.SHADER_UNIFORM_FLOAT)
        rl.SetShaderValue(self._fog_shader, self._fog_loc_far, rl.ffi.new("float[]", [fog_far]), rl.SHADER_UNIFORM_FLOAT)
        rl.SetShaderValue(self._fog_shader, self._fog_loc_tint, rl.ffi.new("float[]", [tint[0], tint[1], tint[2]]), rl.SHADER_UNIFORM_VEC3)
        cam3d = camera.get_camera3d()
        eye_x, eye_y, eye_z = cam3d[0]
        rl.SetShaderValue(self._fog_shader, self._fog_loc_cam, rl.ffi.new("float[]", [eye_x, eye_y, eye_z]), rl.SHADER_UNIFORM_VEC3)
        self.terrain3d._update_frustum(camera)
        sky = biome_def.sky_color
        clear_background(color(int(sky[0] * tint[0]), int(sky[1] * tint[1]),
                               int(sky[2] * tint[2])))
        begin_camera3d(cam3d)
        terrain_key = self.terrain3d._collect_terrain_3d(universe, camera)
        self.terrain3d._draw_terrain_blocks_3d(terrain_key)
        self.props._render_props_3d(universe, camera)
        self.entities3d._render_base_3d(universe, camera)
        if entities:
            self.entities3d._render_entities_3d(entities)
            self.entities3d._render_spawners_3d(universe, entities)
            # 掉落物批量网格（逐件 DrawCube → 按空间格批量 DrawMesh）
            self.entities3d._render_pickups_3d(entities)
        self.paths._render_path_3d(universe, entities)
        self.effects._render_weather(camera, universe)
        if camera_extra:
            camera_extra()
        end_camera3d()











    def mark_chunks_dirty(self, keys):
        """挖掘等地形编辑后标脏区块网格（下一帧重建）。"""
        self._dirty_chunks.update(keys)
        # 2D 顶面色缓存失效：推进地形版本并丢弃受影响区块的颜色。
        self._2d_terrain_rev += 1
        for key in keys:
            self._2d_chunk_colors.pop(key, None)



























    def _render_2d(self, camera, universe, entities, camera_extra=None):
        biome = universe.get_biome(math.floor(camera.pos_2d[0]), math.floor(camera.pos_2d[2]))
        biome_def = BIOMES.get(biome, BIOMES["plains"])
        sky = color(*biome_def.sky_color)
        screen_w = rl.GetScreenWidth()
        screen_h = rl.GetScreenHeight()
        layer_key = (camera.pos_2d[0], camera.pos_2d[2], camera.zoom_2d,
                     screen_w, screen_h, len(universe.props),
                     self._2d_terrain_rev)
        # 相机静止若干帧后才烘焙整屏图层；移动期间直接画地形/道具，
        # 避免每帧 LoadImageFromScreen + 上传纹理（原先约 5ms/帧）。
        if layer_key == self._2d_last_key:
            self._2d_settle += 1
        else:
            self._2d_last_key = layer_key
            self._2d_settle = 0
        cache_hit = (self._2d_layer_tex is not None
                     and layer_key == self._2d_layer_key)
        clear_background(sky)
        if cache_hit:
            rl.SetTextureFilter(self._2d_layer_tex,
                                rl.TEXTURE_FILTER_POINT)
            rl.DrawTexture(self._2d_layer_tex, 0, 0,
                           (255, 255, 255, 255))
        else:
            begin_camera2d(camera.get_camera2d())
            self.terrain2d._render_terrain_2d(camera, universe)
            self.props._render_props_2d(universe, camera)
            end_camera2d()
            if self._2d_settle >= 2:
                rl.rlDrawRenderBatchActive()
                image = rl.LoadImageFromScreen()
                pixels = np.frombuffer(
                    rl.ffi.buffer(image.data, image.width * image.height * 4),
                    dtype=np.uint8)
                pixels[3::4] = 255
                if self._2d_layer_tex is not None:
                    rl.UnloadTexture(self._2d_layer_tex)
                self._2d_layer_tex = rl.LoadTextureFromImage(image)
                rl.UnloadImage(image)
                rl.SetTextureFilter(self._2d_layer_tex,
                                    rl.TEXTURE_FILTER_POINT)
                self._2d_layer_key = layer_key
        begin_camera2d(camera.get_camera2d())
        self.entities2d._render_base_2d(universe, camera)
        self.paths._render_path_2d(universe, entities)
        if entities:
            # 掉落物不在 Camera2D 批次里逐件画：结束后用正交 pass 一次画完
            self.entities2d._render_entities_2d(entities, skip_pickups=True)
        end_camera2d()
        if entities:
            self.entities2d._render_pickups_batch_2d(camera, entities)
        begin_camera2d(camera.get_camera2d())
        if entities:
            self.entities2d._render_spawners_2d(universe, entities)
        if camera_extra:
            camera_extra()
        end_camera2d()
        # history#R4 昼夜（纯表现）：2D 用整屏半透明夜色罩统一压暗（地形缓存纹理/
        # 实体图元一并覆盖，白天 alpha=0 逐位不变）；雨/雪加灰蓝罩表现能见度。
        b = universe.day_brightness()
        if b < 0.999:
            alpha = int((1.0 - b) * 210)
            rl.DrawRectangle(0, 0, screen_w, screen_h, (8, 10, 26, alpha))
        w = universe.weather
        if w.is_raining and w.intensity > 0:
            rl.DrawRectangle(0, 0, screen_w, screen_h,
                             (88, 96, 118, int(64 * w.intensity)))
        elif w.is_snowing and w.intensity > 0:
            rl.DrawRectangle(0, 0, screen_w, screen_h,
                             (150, 160, 180, int(48 * w.intensity)))
        # 雨雪粒子用屏幕坐标，必须画在 2D 相机变换之外（否则被当作世界坐标，
        # 只覆盖画面一角且不随镜头）。
        self.effects._render_weather(camera, universe)
























    def unload(self):
        # 只释放已实例化的管线，不因卸载而惰性创建它们
        for key in ("entities3d", "entities2d"):
            pipe = self.__dict__.get(key)
            if pipe is not None:
                pipe.unload_pickup_batch()
        self.terrain3d._unload_terrain_mesh()
        if self._2d_layer_tex is not None:
            rl.UnloadTexture(self._2d_layer_tex)
            self._2d_layer_tex = None
            self._2d_layer_key = None
        self._2d_chunk_colors.clear()
        self._2d_prop_cache.clear()
        self._2d_last_key = None
        self._2d_settle = 0
        self._2d_terrain_rev = 0
