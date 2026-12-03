"""
main.py - 游戏入口

入口页（种子界面）为可见菜单：新游戏 / 载入存档 / 退出。
无参数时走种子输入；--load <path> 直接载入存档；传种子数字跳过种子界面。

命令行:
    python main.py            显示种子界面
    python main.py 12345      用种子 12345 直接开局
    python main.py --load f   直接载入存档 f
    python main.py --help     显示用法并退出
"""

import sys
import os

LIBS_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "libs")
if os.path.isdir(LIBS_DIR):
    sys.path.insert(0, LIBS_DIR)

import raylib as rl
from rl_utils import (begin_drawing, clear_background, color, draw_rect,
                      draw_rect_lines, draw_text, draw_text_centered,
                      end_drawing, measure_text, rect)

import config
import ui_config
import save.io as save_io
from save.errors import SaveWriteError
from app.loading import load_game, load_game_result
from sim.world import Universe, print_terrain_overview


# ─── 入口页（种子输入 + 可见菜单） ─────────────────────────

# raylib 6.x 绑定没有 IsMouseButtonDoublePressed，存档浏览器的双击自己判定。
DOUBLE_CLICK_INTERVAL = 0.35   # 秒：两次点击间隔小于该值视为双击
MAX_SEED_LEN = 64              # 种子文本长度上限
SEED_BOX_W = 320               # 种子输入框宽
SEED_BOX_H = 52                # 种子输入框高
SEED_FONT_SIZE = 22            # 种子文本字号
SEED_TEXT_PAD = 16             # 种子文本左右内边距
SAVE_ROW_H = 36                # 存档行高
SAVE_ROW_STEP = 42             # 存档行步距
SAVE_BASE_Y = 140              # 存档列表首行基准 Y
SAVE_ROW_W = 560               # 存档行宽


class SeedScreen:
    """入口页：种子输入框 + 三个可见菜单行（新游戏/载入存档/退出）。

    键盘: ↑↓ 选行, Enter 激活选中行, Esc 退出。
    种子框直接接受可打印字符（ASCII 32-126）；纯数字按整数种子，
    其余文本按 crc32 散列为整数种子。
    鼠标: 点击菜单行选中并激活; 存档列表单击选中、双击载入。
    """

    MENU_ITEMS = [
        ("新游戏", "Enter"),
        ("载入存档", "Enter"),
        ("退出", "Esc"),
    ]

    def __init__(self):
        self.input_text = ""
        self.cursor_visible = True
        self.cursor_timer = 0.0
        self.menu_index = 0
        self.browse_saves = False
        self.saved_items = []
        self.save_sel = 0
        self.save_scroll = 0             # 存档列表滚动偏移（行）
        self.confirm_delete_path = None  # 待二次确认删除的存档路径
        self._last_click_time = -1.0     # 上次点击时间（双击判定用）
        self._last_click_row = -1        # 上次点击所在行（双击判定用）
        self._last_visible = None        # 上次存档列表可见行数（窗口尺寸变化时重新夹取）
        self.loaded_game = None    # 从存档浏览器载入的 Game
        self.starting = False
        self.exit_requested = False

    # ── 布局 ──

    def _menu_row_rect(self, i):
        sw = rl.GetScreenWidth()
        row_w = 420
        row_h = 44
        row_x = (sw - row_w) // 2
        row_y = 430 + i * 54
        return (row_x, row_y, row_w, row_h)

    def _save_browser_metrics(self):
        """存档列表几何参数（按窗口高度自适应，保证不越界、不与提示行重叠）。

        返回 (base_y, row_h, row_step, hint_y, visible)。
        """
        sh = rl.GetScreenHeight()
        row_h = SAVE_ROW_H
        row_step = SAVE_ROW_STEP
        hint_y = max(SAVE_BASE_Y + row_h + 10, sh - 80)
        visible = max(1, (hint_y - SAVE_BASE_Y - row_h) // row_step)
        return SAVE_BASE_Y, row_h, row_step, hint_y, visible

    def _save_row_rect(self, i):
        """存档行矩形（按绝对行号 i 定位，已扣除滚动偏移）。"""
        sw = rl.GetScreenWidth()
        base_y, row_h, row_step, _hint_y, _visible = self._save_browser_metrics()
        row_x = (sw - SAVE_ROW_W) // 2
        row_y = base_y + (i - self.save_scroll) * row_step
        return (row_x, row_y, SAVE_ROW_W, row_h)

    # ── 输入 ──

    def update(self, dt):
        self.cursor_timer += dt
        if self.cursor_timer > 0.5:
            self.cursor_timer = 0.0
            self.cursor_visible = not self.cursor_visible

        if self.browse_saves:
            self._update_save_browser()
            return

        # 可打印字符：GetCharPressed 返回实际字符（保留大小写/Shift/大小写锁），
        # 而 GetKeyPressed 对字母恒返回大写码点，chr() 会丢失小写，改变种子世界。
        # 仍限制 ASCII 可打印（与原 32-126 行为一致）。
        while (ch := rl.GetCharPressed()) > 0:
            if 32 <= ch <= 126 and len(self.input_text) < MAX_SEED_LEN:
                self.input_text += chr(ch)

        # 特殊键（可打印字符已由 GetCharPressed 处理，这里跳过）
        while (key := rl.GetKeyPressed()) > 0:
            if 32 <= key <= 126:
                continue
            if key == rl.KEY_ENTER or key == rl.KEY_KP_ENTER:
                self._activate_menu(self.menu_index)
                return
            elif key == rl.KEY_UP:
                self.menu_index = (self.menu_index - 1) % len(self.MENU_ITEMS)
                continue
            elif key == rl.KEY_DOWN:
                self.menu_index = (self.menu_index + 1) % len(self.MENU_ITEMS)
                continue
            elif key == rl.KEY_BACKSPACE:
                if self.input_text:
                    self.input_text = self.input_text[:-1]
                continue
            elif key == rl.KEY_ESCAPE:
                self.exit_requested = True
                return

        # 鼠标点击菜单行
        self._handle_menu_click()

    def _update_save_browser(self):
        """存档浏览器输入处理。↑↓/W/S 选择, Enter 载入, Del 删除(二次确认), Esc 返回。"""
        # 排空字符队列（history#BUG-010）：浏览存档时 update() 提前 return，不会走到
        # 主循环的 GetCharPressed 排空；W/S 等按键产生的字符会滞留队列，
        # Esc 返回种子界面后被一次性灌进种子框，污染种子改变世界。
        while rl.GetCharPressed() > 0:
            pass
        self._sync_visible_clamp()

        # 滚轮滚动
        wheel = rl.GetMouseWheelMove()
        if wheel and self.saved_items:
            visible = self._save_browser_metrics()[4]
            n = len(self.saved_items)
            max_scroll = max(0, n - visible)
            old_scroll = self.save_scroll
            self.save_scroll = max(0, min(max_scroll,
                                          self.save_scroll - int(wheel)))
            # 选中行跟随视口同向移动（修复 history#R1-A1）：原实现滚轮后无条件
            # _clamp_scroll()，选中行位于视口边缘（初始 0/0 即如此）时滚动
            # 被"保证选中行可见"立即弹回，纯滚轮浏览几乎失效。改为选中随
            # 视口走，天然满足 history#BUG-046 的"选中行始终可见"不变式。
            if self.save_scroll != old_scroll:
                self.save_sel = max(0, min(
                    n - 1, self.save_sel + (self.save_scroll - old_scroll)))

        while (key := rl.GetKeyPressed()) > 0:
            if key == rl.KEY_ESCAPE:
                if self.confirm_delete_path is not None:
                    self.confirm_delete_path = None   # 先取消删除确认
                    continue
                self.browse_saves = False
                return
            elif key in (rl.KEY_UP, rl.KEY_W):
                if self.saved_items:
                    self.save_sel = (self.save_sel - 1) % len(self.saved_items)
                    self.confirm_delete_path = None
                    self._clamp_scroll()
                continue
            elif key in (rl.KEY_DOWN, rl.KEY_S):
                if self.saved_items:
                    self.save_sel = (self.save_sel + 1) % len(self.saved_items)
                    self.confirm_delete_path = None
                    self._clamp_scroll()
                continue
            elif key == rl.KEY_ENTER or key == rl.KEY_KP_ENTER:
                self.confirm_delete_path = None
                self._load_selected_save()
                return
            elif key == rl.KEY_DELETE or key == rl.KEY_BACKSPACE:
                self._confirm_delete()
                continue

        # 鼠标：单击选中，双击载入
        self._handle_save_browser_click()

    def _activate_menu(self, index):
        """激活选中的菜单行。"""
        if index == 0:
            self.starting = True
        elif index == 1:
            self._open_save_browser()
        elif index == 2:
            self.exit_requested = True

    def _open_save_browser(self):
        # 存档目录不可用（磁盘满/只读/被占用）时 list_saves 抛 SaveWriteError：
        # 入口页没有主循环兜底，必须在开浏览器前挡住（history#R18-io-savefail）。
        try:
            self.saved_items = save_io.list_saves()
        except (SaveWriteError, OSError) as e:
            print(f"[错误] 无法读取存档目录: "
                  f"{getattr(e, 'user_message', e)}")
            return
        self.browse_saves = True
        self.save_sel = 0
        self.save_scroll = 0              # 重开总是从顶部开始（不残留上次的滚动）
        self.confirm_delete_path = None   # 清掉跨次残留的删除确认
        self._last_click_row = -1         # 清掉跨次残留的双击配对
        self._last_click_time = -1.0
        self._last_visible = None
        self._after_list_refresh()

    def _load_selected_save(self):
        if not self.saved_items or self.save_sel >= len(self.saved_items):
            return
        path = self.saved_items[self.save_sel]["path"]
        print(f"[入口] 加载存档: {os.path.basename(path)}")
        res = load_game_result(path)
        if res.game is not None:
            self.loaded_game = res.game
            self.starting = True
            if res.recovered_from_bak:
                print("[入口] 注意：已从备份恢复该存档")
        else:
            # 加载失败（文件缺失/损坏/反序列化异常）不能静默吞掉（history#BUG-047），
            # 明确报错并留在存档浏览器，让玩家知道这次加载没成功。
            print(f"[错误] 加载失败: "
                  f"{(res.error.user_message if res.error else '未知错误')}")

    def _confirm_delete(self):
        """删除选中存档（需二次确认，与游戏内 F8 存档菜单一致）。"""
        if not self.saved_items or self.save_sel >= len(self.saved_items):
            return
        if self.confirm_delete_path is not None:
            path = self.confirm_delete_path
            self.confirm_delete_path = None
            if save_io.delete_save(path):
                print(f"[入口] 已删除: {os.path.basename(path)}")
                # 目录在删除后不可读（外置盘拔出/权限变化）：保留旧列表并报错，
                # 不让入口页绘制崩溃（history#R18-io-savefail）。
                try:
                    self.saved_items = save_io.list_saves()
                except (SaveWriteError, OSError) as e:
                    print(f"[错误] 无法刷新存档列表: "
                          f"{getattr(e, 'user_message', e)}")
                self._after_list_refresh()
                # 删除后列表内容变化，旧行号可能指向另一存档，清掉双击配对（history#BUG-048）
                self._last_click_row = -1
                self._last_click_time = -1.0
        else:
            self.confirm_delete_path = self.saved_items[self.save_sel]["path"]

    def _sync_visible_clamp(self):
        """窗口尺寸变化导致可见行数变化时，重新夹取选中与滚动。

        visible 由当前窗口高度动态算出，只在键盘/滚轮/刷新时夹取滚动会漏掉
        "浏览中拖动窗口"这条路径，导致底部留白或选中行跑出可见区。
        """
        visible = self._save_browser_metrics()[4]
        if visible != self._last_visible:
            self._last_visible = visible
            self._after_list_refresh()

    def _after_list_refresh(self):
        """存档列表刷新后，夹取选中与滚动到合法范围。"""
        n = len(self.saved_items)
        if n == 0:
            self.save_sel = 0
            self.save_scroll = 0
            return
        self.save_sel = max(0, min(self.save_sel, n - 1))
        self._clamp_scroll()

    def _clamp_scroll(self):
        """滚动偏移夹取到合法范围，并保证选中行可见。"""
        visible = self._save_browser_metrics()[4]
        n = len(self.saved_items)
        max_scroll = max(0, n - visible)
        self.save_scroll = max(0, min(max_scroll, self.save_scroll))
        if self.save_sel < self.save_scroll:
            self.save_scroll = self.save_sel
        elif self.save_sel >= self.save_scroll + visible:
            self.save_scroll = self.save_sel - visible + 1

    def _handle_menu_click(self):
        mx, my = rl.GetMouseX(), rl.GetMouseY()
        for i in range(len(self.MENU_ITEMS)):
            rx, ry, rw, rh = self._menu_row_rect(i)
            if rx <= mx <= rx + rw and ry <= my <= ry + rh:
                if rl.IsMouseButtonPressed(rl.MOUSE_BUTTON_LEFT):
                    self.menu_index = i
                    self._activate_menu(i)
                    return

    def _handle_save_browser_click(self):
        """鼠标：单击选中，双击载入。

        raylib 绑定无 IsMouseButtonDoublePressed，用时间戳手动判定。
        """
        mx, my = rl.GetMouseX(), rl.GetMouseY()
        now = rl.GetTime()
        _base, _row_h, _row_step, _hint_y, visible = self._save_browser_metrics()
        # 只命中视窗内可见行（滚动窗口外的行不可见也不可点，
        # 否则点空白区会选中视窗外的行，与渲染路径不一致）
        for i in range(self.save_scroll,
                       min(len(self.saved_items), self.save_scroll + visible)):
            rx, ry, rw, rh = self._save_row_rect(i)
            if rx <= mx <= rx + rw and ry <= my <= ry + rh:
                if rl.IsMouseButtonPressed(rl.MOUSE_BUTTON_LEFT):
                    self.save_sel = i
                    self._clamp_scroll()      # 选中行随后一定在可见区内
                    if (i == self._last_click_row
                            and now - self._last_click_time < DOUBLE_CLICK_INTERVAL):
                        # 同行间隔内第二次点击 = 双击，载入
                        self.confirm_delete_path = None
                        self._load_selected_save()
                        self._last_click_row = -1
                    else:
                        self.confirm_delete_path = None
                        self._last_click_time = now
                        self._last_click_row = i
                return
        # 点击落在可见行之外（空白区）：清掉双击配对（history#BUG-049），
        # 否则"点行→点空白→再点同行"会被误判为双击而意外载入。
        if rl.IsMouseButtonPressed(rl.MOUSE_BUTTON_LEFT):
            self._last_click_row = -1
            self._last_click_time = -1.0

    # ── 绘制 ──

    def draw(self):
        begin_drawing()
        clear_background(color(20, 25, 40))

        if self.browse_saves:
            self._draw_save_browser()
            end_drawing()
            return

        # 标题
        draw_text_centered("SEED TOWER DEFENSE", 80, 40, color(220, 220, 240))
        draw_text_centered("Enter a seed to generate your universe", 130, 16, color(180, 185, 200))

        # 种子输入框
        box_x = rl.GetScreenWidth() // 2 - SEED_BOX_W // 2
        box_y = 190

        draw_rect(box_x, box_y, SEED_BOX_W, SEED_BOX_H, color(40, 45, 60))
        draw_rect_lines(rect(box_x, box_y, SEED_BOX_W, SEED_BOX_H), 2, color(100, 150, 200))

        draw_text(self._seed_display_text(), box_x + SEED_TEXT_PAD, box_y + 12,
                  SEED_FONT_SIZE, color(240, 240, 255))

        if not self.input_text:
            draw_text_centered(f"Leave empty for default seed: {config.DEFAULT_SEED}",
                               box_y + SEED_BOX_H + 8, 14, color(120, 125, 140))

        # 菜单行
        for i, (label, hotkey) in enumerate(self.MENU_ITEMS):
            rx, ry, rw, rh = self._menu_row_rect(i)
            selected = (i == self.menu_index)
            bg = color(60, 70, 100) if selected else color(35, 40, 55)
            draw_rect(rx, ry, rw, rh, bg)
            if selected:
                draw_rect_lines(rect(rx, ry, rw, rh), 2, color(100, 150, 200))

            prefix = "▶ " if selected else "  "
            text = f"{prefix}{label}"
            tw = measure_text(text, 20)
            draw_text(text, rx + (rw - tw) // 2, ry + 9, 20,
                      color(240, 240, 255) if selected else color(175, 180, 195))
            draw_text(f"[{hotkey}]", rx + rw - 56, ry + 9, 14, color(110, 115, 130))

        end_drawing()

    def _draw_save_browser(self):
        _base_y, _row_h, _row_step, hint_y, visible = self._save_browser_metrics()

        draw_text_centered("存档管理", 60, 36, color(220, 220, 240))
        draw_text_centered("Select a save to load", 105, 16, color(180, 185, 200))

        if not self.saved_items:
            draw_text_centered("暂无存档", SAVE_BASE_Y + 60, 22, color(160, 160, 180))
            draw_text_centered("游戏内按 F5 创建存档", SAVE_BASE_Y + 105, 16,
                               color(120, 125, 140))
        else:
            first = self.save_scroll
            last = min(first + visible, len(self.saved_items))
            for i in range(first, last):
                item = self.saved_items[i]
                rx, ry, rw, rh = self._save_row_rect(i)
                selected = (i == self.save_sel)
                bg = color(60, 70, 100) if selected else color(35, 40, 55)
                draw_rect(rx, ry, rw, rh, bg)
                if selected:
                    draw_rect_lines(rect(rx, ry, rw, rh), 1, color(100, 150, 200))

                time_str = save_io.format_time(item["created_at"])
                size_kb = item["size"] / 1024
                label = f"W{item['wave']}  |  种子 {item['seed']}  |  {time_str}  |  {size_kb:.1f}KB"
                draw_text(label, rx + 16, ry + 7, 16,
                          color(240, 240, 255) if selected else color(175, 180, 195))

            if len(self.saved_items) > visible:
                draw_text_centered(f"{self.save_scroll + 1}-{last} / {len(self.saved_items)}",
                                   hint_y - 24, 13, color(120, 125, 140))

        # 底部提示
        if self.confirm_delete_path is not None:
            draw_text_centered("再次按 Del 确认删除   Esc 取消", hint_y, 14,
                               color(255, 170, 120))
        else:
            draw_text_centered("↑↓ 选择   Enter 载入   Del 删除   Esc 返回",
                               hint_y, 14, color(150, 155, 175))

    # ── 输出 ──

    def _seed_display_text(self):
        """输入框内可见文本：超宽时只保留尾部窗口，保证光标始终可见。

        MAX_SEED_LEN=64 允许远超框宽的文本（64 字符 ≈ 798px > 框宽 320px），
        直接绘出会画出框外。这里只显示最右端能放下的部分（含光标），
        所以打字时光标永远可见；退格时更早的字符会滑回来。
        """
        caret = "|" if self.cursor_visible else ""
        max_w = SEED_BOX_W - 2 * SEED_TEXT_PAD
        s = self.input_text
        while s and measure_text(s + caret, SEED_FONT_SIZE) > max_w:
            s = s[1:]
        return s + caret

    def get_seed(self):
        if not self.input_text:
            return config.DEFAULT_SEED
        # 仅纯 ASCII 数字串作为数字种子；负数、带空白/符号/字母走 crc32，
        # 避免负种子直接传给 Universe，且 " 42 " 这类带空格输入被 int() 静默截断。
        if self.input_text.isascii() and self.input_text.isdigit():
            return int(self.input_text)
        import zlib
        return zlib.crc32(self.input_text.encode("utf-8")) & 0xFFFFFFFF

    def is_ready(self):
        return self.starting

    def get_loaded_game(self):
        return self.loaded_game


# ─── 新建游戏辅助 ────────────────────────────────────────────

def _create_new_game(seed):
    """根据种子创建新的 Game 对象（Universe + Camera + Renderer + Game）。"""
    print(f"\n[初始化] 种子: {seed}")
    print("[生成中] 正在生成宇宙...")
    universe = Universe(seed)
    print("[完成] 宇宙生成完毕")
    print_terrain_overview(universe)

    from camera import Camera
    from renderer import Renderer
    from game import Game

    print("[初始化] 初始化相机...")
    camera = Camera(universe)

    print("[初始化] 初始化渲染器...")
    renderer = Renderer()
    renderer.init_3d()

    print("[初始化] 初始化游戏...")
    return Game(universe, camera, renderer)


# ─── 命令行参数 ─────────────────────────────────────────────

CLI_USAGE = """用法: python main.py [种子数字 | --load <存档路径> | --help]

    python main.py            显示种子界面（可见菜单）
    python main.py 12345      用种子 12345 直接开局
    python main.py hello      文本种子按 crc32 散列为整数种子
    python main.py --load f   直接载入存档 f
    python main.py --help     显示本用法并退出
"""


def parse_cli_args(argv):
    """解析命令行参数，返回 ("load", path) | ("seed", int) | ("seed_screen", None)。

    非法参数抛 ValueError（带原因），由调用方打印用法并退出，避免 traceback。
    -h/--help 打印用法后以状态码 0 退出（手工解析，非 argparse，故自行处理，
    否则会被下方 crc32 分支当文本种子静默开局）。
    """
    if not argv:
        return ("seed_screen", None)
    if argv[0] in ("-h", "--help"):
        print(CLI_USAGE, end="" if CLI_USAGE.endswith("\n") else "\n")
        sys.exit(0)
    if argv[0] == "--load":
        if len(argv) < 2:
            raise ValueError("--load 需要指定存档路径")
        if len(argv) > 2:
            raise ValueError(f"--load 只接受一个存档路径，多余: {' '.join(argv[2:])}")
        return ("load", argv[1])
    # 未知长选项（--window/--foo …）不得静默当文本种子开局：用户以为在传参数，
    # 实际会以 crc32("--window") 的种子开一局（history#N2-C1 残余；带第二个
    # 参数时会被"多余参数"拦下，单独一个则静默开新世界）。单短横线（如 -42）
    # 仍按文本种子走 crc32，与种子框判定一致（history#BUG-050）。
    if argv[0].startswith("--"):
        raise ValueError(f"未知参数: {argv[0]}（载入存档请用 --load <路径>）")
    # CLI 种子与种子框 get_seed() 用同一判定（history#BUG-050）：仅纯 ASCII 数字串走
    # int()，其余（负号/空白/符号/字母）走 crc32。否则 "python main.py -42" 得到
    # int 种子 -42，而在种子框输入 "-42" 走 crc32 → 同串不同世界。
    arg = argv[0]
    # 空串种子 == 种子框空输入 == DEFAULT_SEED（history#BUG-121）：否则 '' 走 crc32
    # 得到 0，而种子框空输入返回 DEFAULT_SEED，同语义两种输入各生一个世界。
    if arg == "":
        seed = config.DEFAULT_SEED
    elif arg.isascii() and arg.isdigit():
        seed = int(arg)
    else:
        import zlib
        seed = zlib.crc32(arg.encode("utf-8")) & 0xFFFFFFFF
    if len(argv) > 1:
        raise ValueError(f"多余的参数: {' '.join(argv[1:])}"
                         "（载入存档请用 --load <路径>）")
    return ("seed", seed)


# ─── 主函数 ──────────────────────────────────────────────────

def _run_game_loop(game):
    """游戏主循环（7.2.5 固定步长三段式）。

    begin → advance → end，每渲染帧：
    1. begin：真实帧时间入 FixedStepClock 累加器（上限 1/30、倍速放大、
       伪暂停不累计）；
    2. advance：按累计结算 N 个 1/60 固定步长模拟步（单帧最多 MAX_STEPS，
       大本营被毁提前终止）；
    3. end：每渲染帧一次——相机/输入（在模拟之后，用户确认语义）/FPS/天气。
    无论正常退出还是中途抛异常，都保证卸载渲染器并关窗。
    """
    from fixed_step import FixedStepClock
    from app.frame import run_frame
    clock = FixedStepClock()
    try:
        while rl.WindowShouldClose() is False:
            # ── 1+2+3：时钟结算 → N×1/60 模拟步 → end_frame（输入在模拟之后，
            # 天气按实际模拟时长推进），与 Game.update 共用 app/frame.run_frame
            run_frame(game, clock, rl.GetFrameTime())
            game.render()

            # 存档加载替换（history#F8 菜单载入新存档时）
            pending = getattr(game, "_pending_replace", None)
            if pending:
                game.renderer.unload()
                # 旧 Game 的小地图持有 GPU 纹理，必须显式释放（否则泄漏）
                mm = getattr(game, "minimap", None)
                if mm is not None:
                    unload_fn = getattr(mm, "unload", None)
                    if callable(unload_fn):
                        unload_fn()
                game = pending
    finally:
        try:
            game.renderer.unload()
        except Exception as e:
            print(f"[退出] 渲染器卸载失败: {type(e).__name__}: {e}")
        try:
            mm = getattr(game, "minimap", None)
            if mm is not None:
                unload_fn = getattr(mm, "unload", None)
                if callable(unload_fn):
                    unload_fn()
        except Exception as e:
            print(f"[退出] 小地图卸载失败: {type(e).__name__}: {e}")
        rl.CloseWindow()
        print("\n[退出] 游戏已关闭。")


def main():
    from log import configure as _configure_logging
    _configure_logging()  # 应用日志（raylib trace 级别由下方 LOG_LEVEL 控制）
    # CLI 先解析（history#R8C-02）：--help/非法参数必须在 InitWindow 之前结束，
    # 否则先开窗——无显示环境下用法提示反而先失败，且会无谓闪窗。
    try:
        mode, value = parse_cli_args(sys.argv[1:])
    except ValueError as e:
        print(f"[错误] {e}")
        print("用法: python main.py [种子数字 | --load <存档路径>]")
        return
    rl.SetConfigFlags(rl.FLAG_VSYNC_HINT | rl.FLAG_WINDOW_RESIZABLE)
    rl.InitWindow(config.WINDOW_WIDTH, config.WINDOW_HEIGHT,
                  config.WINDOW_TITLE.encode("utf-8"))
    # 窗口可缩放，但入口页菜单块是固定布局（行 y=430/484/538，高 44，底边 582），
    # 缩到 ~640 以下菜单会被裁掉，所以给一个下限。
    rl.SetWindowMinSize(720, 640)
    # 关掉 raylib 的「Esc 自动关窗」：否则按 Esc 想关科技面板时窗口会跟着退掉。
    # 关闭游戏仍用窗口右上角的 X；各状态自己处理 Esc（关面板/取消操作/返回菜单）。
    rl.SetExitKey(0)
    _LOG_LEVELS = {"warning": rl.LOG_WARNING, "error": rl.LOG_ERROR, "none": rl.LOG_NONE}
    rl.SetTraceLogLevel(_LOG_LEVELS.get(config.LOG_LEVEL, rl.LOG_WARNING))
    rl.SetTargetFPS(config.TARGET_FPS)

    game = None
    window_closed = False  # M1: 创建段统一收口，异常路径兜底关窗（避免漏关）

    try:
        if mode == "load":
            # --load <path> 直接载入存档
            print(f"[初始化] 载入存档: {value}")
            game = load_game(value)
            if game is None:
                print("[错误] 无法加载存档")
                rl.CloseWindow()
                window_closed = True
                return
        elif mode == "seed":
            # 命令行传入种子，跳过种子界面
            game = _create_new_game(value)
        else:
            # 无参数：显示种子界面（可见菜单）
            seed_screen = SeedScreen()
            while rl.WindowShouldClose() is False and not seed_screen.exit_requested:
                seed_screen.update(rl.GetFrameTime())
                seed_screen.draw()
                if seed_screen.is_ready():
                    break
            # 种子界面期间点了窗口 X 或按了 Esc：直接退出，不再生成宇宙
            if rl.WindowShouldClose() or seed_screen.exit_requested:
                rl.CloseWindow()
                window_closed = True
                return

            loaded = seed_screen.get_loaded_game()
            if loaded:
                game = loaded
                print("[初始化] 已从存档载入")
            else:
                seed = seed_screen.get_seed()
                game = _create_new_game(seed)
    finally:
        # 创建阶段抛异常 → 此处兜底关窗（game 仍 None 且未显式关过窗）。
        # 成功路径 game 非 None，交给 _run_game_loop 的 finally 关窗，不二次关闭。
        if not window_closed and game is None:
            rl.CloseWindow()

    print("\n[提示] 游戏运行中。按 Esc 取消操作/关闭面板；关闭窗口请点右上角 X。")
    print(f"[提示] V: 2D/3D | T: 科技面板(再按T关闭) | B: 加工 | "
          f"{ui_config.KEY_POWER_MODE}: 电力 | X: 拆除 | R: 挖掘 | F: 放置方块 | K: 传送带")
    print("[提示] H: 武器库 | P: 刷怪点波次面板 | Z/C: 相机上浮/下潜 | F5: 快速存档 | F8: 存档管理")
    print("[提示] ;/,: 倍速档位(1x/1.5x/2x/3x/4x/6x/8x，顶栏可点) | F10: 设置（显示进攻路线/小地图/路线透明度，持久化）")

    # 小地图其余倍程后台预计算（磁盘缓存命中则近乎瞬时）：避免快速平移
    # 切倍程时 400–500ms 主线程烘焙卡顿。失败不影响游戏。
    try:
        game.minimap.start_background_precompute(game.universe)
    except Exception as exc:
        print(f"[警告] 小地图预计算启动失败（忽略）: {exc}")

    _run_game_loop(game)


if __name__ == "__main__":
    main()
