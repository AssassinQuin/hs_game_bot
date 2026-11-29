# 自动对局执行层设计 —— 手 / 眼 / 自动驾驶外壳

> 状态:总纲 + 第一个子项目(E1 输入层)**已实施**(82 项测试绿,含独立评审两轮后的三轮修复),待实机验证(E1.5)与用户审阅;E2 起每个子项目开工前按本总纲另行细化。
> 决策记录:2026-11-27 用户明确真实目标为"自动化——根据照片抽帧、各种识图技术、模拟点击挂机上分",
> 并批准"闭环优先"的子项目排序与第一步 E0+E1("可以，依次执行")。
> 同日独立评审结论为"修完再合":1 项严重(点击不兜底松开)、5 项应修,已全部处理;
> 评审意见与逐条处置见实施计划末尾"评审后修复"一节。
> 尚未由用户确认的事项见 §9(感知路线 / 挂机卡组 / 账号与上限);确认前只在必要时采用工作默认,
> 且到对应子项目开工前必须复核。
> 上游文档:[EXECUTOR_RESEARCH.md](../../EXECUTOR_RESEARCH.md)(技术选型与封号结论,2026-09-13)、
> [ARCHITECTURE.md](../../ARCHITECTURE.md)(分层不变式)、[DESIGN.md](../../DESIGN.md)(目标与非目标,本次修订 N1)。

---

## 0. 问题:目标是"自动驾驶",现状是"副驾导航"(证据)

| # | 证据 | 位置 |
|---|---|---|
| 1 | 全仓无截图 / 模板匹配 / 输入注入代码;依赖仅 `hslog hearthstone pyyaml scikit-learn` | `requirements.txt`;全库检索 `SendInput/dxcam/mss/cv2/matchTemplate` 命中 0 |
| 2 | 执行层只有调研结论,无实现、无计划 | `docs/EXECUTOR_RESEARCH.md` |
| 3 | 立项非目标与真实目标相反 | `DESIGN.md` N1(本次已修订) |
| 4 | 决策产物不可执行:出牌线只有 `(card_id, cost)`,无目标、无手牌位置 | `planner/plan.py` |
| 5 | 出牌排序从不输出:模型目录不存在,且有 300 局门槛(现有约 118 局) | `hsbot/play_ai.py` `PLAY_N_GAMES_MIN` |
| 6 | 不跟踪游戏阶段;发现 / 抉择只有事后事件,没有"待选"事件 | `hsbot/store.py` |
| 7 | 环境事实:Python 进程**默认不感知 DPI**,屏幕与窗口坐标报 2048×1152(逻辑值);`SetProcessDpiAwarenessContext(PMv2)` 置位后为 2560×1440;`pyautogui` 导入会偷偷置为系统级感知(隐藏副作用,不依赖);`pywin32` DLL 加载失败;炉石未开,窗口类名未实测 | 2026-11-27 实测 |

日志侧已有的执行支撑(2026-11-27 实测语料与日志目录,E3 可直接消费):

- Power.log 带 `STEP` 阶段标签(`BEGIN_MULLIGAN / MAIN_READY / MAIN_ACTION / MAIN_END / FINAL_GAMEOVER`…)。
- Power.log 的 `Options` / `SendOption`:游戏下发的合法操作清单,带不可用原因(`REQ_ENOUGH_MANA`、
  `REQ_YOUR_TURN`…);`SendOption` 记录玩家实际选的选项、目标、站位。合法操作不必从卡牌文本反推。
- `LoadingScreen.log` 记录模式切换(`prevMode=LOGIN currMode=HUB`);`Hearthstone.log` 含
  `Loading Gameplay Scene`、`FindGameState`、`reconnecting`。界面切换有文本信号,覆盖是否完整待实测。

## 1. 目标与非目标

总目标(用户 2026-11-27 定):自动完成"排队 → 起手 → 对局 → 结算 → 再排队"并上分;感知以截帧识图为手段之一。

E1(输入层,本次实施范围)目标:

- G1 找到炉石窗口,以物理像素给出客户区矩形。
- G2 把设计坐标(1920×1080 基准)或归一化坐标换算成屏幕物理像素。
- G3 提供移动 / 点击 / 拖拽三个动作,轨迹与时序可配置、可复现。
- G4 默认不注入;真实注入须显式开启,且绑定到游戏窗口;每个注入原语前都过安全闸;急停键可中断。
- G5 全部逻辑可脱离游戏、用假后端测试;测试零注入。

E1 非目标:不截屏不识图(E2);不做场景状态机与出牌策略(E3);不订阅 store 事件(E3);
不做键盘注入(炉石对局只需鼠标);不做后台点击(调研已证伪:Unity 读 Raw Input)。

## 2. 子项目拆解与顺序

| 子项目 | 内容 | 状态 |
|---|---|---|
| E0 契约修订 | 修订 `DESIGN.md` N1;本文档 | 已完成 |
| **E1 手** | `hsbot/executor/`:窗口定位 / 坐标换算 / 输入后端 / 移动点击拖拽 / 只读诊断命令 | 已完成(82 项测试绿);未提交 |
| E1.5 实机验证 | 用户开游戏在场:定位窗口、点一次、拖一次,确认炉石接受模拟输入与拖拽语义;清单见 §9 | 待排期 |
| E2 眼 | 截屏、模板匹配、场景识别、标定工具;范围取决于 §9 感知路线 | 未开工 |
| E3 自动驾驶外壳 | 场景状态机、订阅 store 事件、可执行动作协议、规则策略第一版、异常停手、`auto_play` 开关 | 未开工 |
| E4 决策升级 | 可执行动作接入斩杀线与留牌建议;按 §9 卡组写策略 | 未开工 |
| E5 风控 | 每日局数 / 时段上限、留档 | 未开工 |

排序依据:离"能自己打完一局"最近的是手、眼、外壳(纯新增,不依赖任何现有待办);
E1 与感知路线、卡组都无关,且最早回答"炉石是否接受模拟输入"这个最大未知数。

## 3. 包结构与依赖

```text
hsbot/executor/
├─ __init__.py      包说明与对外导出
├─ coords.py        纯函数:归一化 ↔ 物理像素、设计坐标缩放(零依赖)
├─ motion.py        纯函数:轨迹生成、时序参数(零依赖)
├─ win.py           ctypes 封装:窗口枚举 / 前台 / DPI / 光标 / SendInput(全包唯一碰 user32/kernel32/shcore)
├─ backend.py       InputBackend 协议 + NullBackend + SendInputBackend(含安全闸)
├─ mouse.py         Mouse 门面:move_to / click / drag
└─ __main__.py      python -m hsbot.executor probe(只读诊断,不发任何输入)
```

- 依赖方向单向:`mouse → backend → win → coords`;`coords`、`motion` 只依赖标准库。
- 执行层**不 import `hsbot` 其他模块**(有自动检查的测试)。E1 对既有文件的改动只有两处:
  `tests/conftest.py`(加"测试禁止真实注入"的安全网)与 `docs/` 回填;工作区里他人未提交的
  store / render / overlay 改动未被触碰。
- E3 接入时遵守 `ARCHITECTURE.md` 不变式 1:执行器是 store 的订阅者,只读事实,不改 store。
- 选型:`ctypes` 直写系统 API,零新增依赖。`pywin32` 本机不可用(证据 7),`pydirectinput` 未装;
  与调研 §1.1 结论一致("ctypes/pywin32 直写 SendInput,首选,零依赖")。

## 4. 数据模型与接口

```python
# coords.py
Rect(left, top, width, height)              # 屏幕坐标系,一律物理像素;contains() 左闭右开
to_normalized(x, y, vscreen) -> (nx, ny)    # 物理像素 → SendInput 0..65535;nx = round((x-left)·65535/(width-1))
unit_to_physical(u, v, client) -> (x, y)    # 0..1 → 客户区物理像素;(1,1) = 右下角最后一个像素
design_to_physical(dx, dy, client) -> (x, y)  # 1920×1080 基准;s = 客户区高/1080;结果夹在客户区内

# win.py
WindowInfo(hwnd, title, cls, pid, proc_name, client, is_foreground, is_minimized)
GameWindowCriteria(proc_name="Hearthstone.exe", cls_prefix="Unity")
select_game_window(windows, criteria) -> WindowInfo | None   # 纯函数;跳过最小化窗口;进程名为主,
                                                            # 进程名拿不到才看窗口类前缀
ExecutorUnavailable(RuntimeError)            # 非 Windows / DPI 未置位 / 游戏窗口不可用
class WinApi:                                # 每个 Win32 调用一个方法;测试用 FakeApi 顶替
    virtual_screen() -> Rect
    monitor_count() -> int
    dpi_awareness() -> int                   # 0 不感知 / 1 系统级 / 2 每显示器 / -1 查不到
    enable_dpi_awareness() -> bool
    client_rect(hwnd) -> Rect | None         # 窗口不存在时 None
    windows() -> list[WindowInfo]            # 进程不感知 DPI 时抛 ExecutorUnavailable
    foreground() -> int                      # 前台 HWND
    cursor_pos() -> (int, int) | None
    key_pressed(vk) -> bool                  # 正被按住,或自上次查询以来被按过
    send_mouse(nx, ny, flags) -> bool        # 全包唯一真正调用 SendInput 的地方

# backend.py
NotSafeToAct(RuntimeError)                   # 安全闸未通过,原语没有发送
├─ PanicStop                                 # 急停键按下
└─ InjectionRejected                         # 系统拒绝了一条输入事件

class InputBackend(Protocol):
    position() -> (int, int) | None
    bounds() -> Rect | None                  # 允许落点的范围;未知为 None
    move_to(x, y) / button_down()            # 受安全闸约束
    release_now() -> bool                    # 不受安全闸约束
    sleep(seconds)

class NullBackend(bounds=None)               # 只记录、不注入、不真睡;calls = [("move",x,y)|("down",)|("up",)]
class SendInputBackend(api, *, panic_vk=PANIC_VK):
    armed: bool                              # 只读;构造后恒为 False
    hwnd: int | None                         # 安全闸绑定的游戏窗口
    left_down: bool                          # 是否仍有"按下后没松开"的左键
    arm(hwnd) -> None                        # 开启真实注入并绑定游戏窗口;任何一步不满足都保持未开启
    disarm() -> None                         # 先松开自己按下的键,再关闭并解除绑定
    (以及 InputBackend 的全部方法)

# mouse.py
class Mouse(backend, *, timing=None, rng=None, humanize=True):
    move_to(x, y); click(x, y); drag(x1, y1, x2, y2)   # 坐标为物理像素
```

## 5. 关键流程

- **点击** = 轨迹移动到目标 → 停顿 → 按下 → 保持 → 松开。
- **拖拽** = 移动到起点 → 停顿 → 按下 → 停顿(让游戏拾取)→ 沿路径走一小段(触发瞄准箭头)
  → 走到终点 → 停顿 → 松开。瞬移式拖拽会丢失拖拽语义(调研 §1.1),所以起点后必须分步。
- **按下与松开成对**(`Mouse._press_then`):按下 → 执行动作体 → **无论成败**都调 `release_now()`。
  动作体正常结束而松不开:抛 `NotSafeToAct("松开左键失败")`。动作体已抛错而松不开:记警告,
  保留原异常——原异常才说明为什么中断。松开自己按下的键**不过安全闸**。
- **开启真实注入**(`arm(hwnd)`)依次确认,任何一步不满足都抛异常并保持未开启:
  ① 进程已是 DPI 感知(证据 7);② 多显示器时必须是每显示器级感知(只有系统级时混合 DPI 的屏幕会错位);
  ③ 游戏窗口此刻可用(没关闭、没最小化),客户区矩形在 DPI 置位**之后**才读;
  ④ 急停键没被按住。
- **安全闸**(每个受约束的原语前依次检查):已开启 → 前台窗口就是绑定的 `hwnd` → 急停键未按下
  → 目标点此刻在游戏客户区内。任一不满足抛 `NotSafeToAct`,该原语不发送。前台判定由后端自己做;
  落点判断**每次现读窗口矩形**,不用开启时的缓存——窗口被移动、缩放、关闭后判断立即跟着变。
- **轨迹不越界**:弧线的每个点都必须落在后端给的范围内(游戏客户区)。越出就换到另一侧鼓,
  两侧都放不下就走直线——起终点都在范围内时,取整后的直线点必然也在范围内。
  起点在范围外(标题栏、别的屏幕)时轨迹无从谈起,直达目标——否则每个中间点都会被闸拒绝且无法自愈。
- **`humanize=False`**:直线等分 3 步、零等待、无随机,供测试与回放得到确定序列。当前位置未知时(首次移动)只能直达。

## 6. 安全不变式(改本包代码前必读)

1. **默认不注入**:`SendInputBackend` 构造后恒为未开启;任何受约束的原语在未开启时都抛 `NotSafeToAct`。
2. **前台校验逐原语执行**,且由后端绑定窗口句柄自己做,不依赖调用方传入回调:拖拽途中失焦也会在下一步停下。
3. **落点只在游戏客户区内**:不是"在虚拟屏幕内"就行(多显示器时别的屏幕也算虚拟屏幕);
   判断用现读的矩形,窗口被移动、缩放、关闭后立即生效。`bounds()` 给轨迹用的矩形是开启时的快照,只影响"越界规避"的准确度。
4. **只松不按**:`release_now()` 绕过安全闸,但只在本后端自己按下过左键且尚未松开时发送"松开"。
   执行层里**不存在**带安全闸的"松开"——`InputBackend` 没有 `button_up`。
5. **按下的键必松开**:`Mouse` 的点击与拖拽都经 `_press_then`:失焦、急停都会先松开再抛错。
   唯一的例外是"松开被系统拒绝且重试仍失败":后端保持按下状态(`left_down` 为真),`Mouse` 报错或告警,
   上层应停手、继续重试 `release_now()` 并等用户确认。
6. **测试零注入、零副作用**:`tests/conftest.py` 在导入时(早于任何测试模块)就把真实的
   `WinApi.send_mouse` 与 `WinApi.enable_dpi_awareness` 替换成直接失败(后者防止测试进程的坐标系被改变);
   测试一律用 `NullBackend` 或 `FakeApi`;有用例做结构性自检,且"只有 `_send`/`release_now`
   调 `send_mouse`、只有 `send_mouse` 调 `SendInput`"由 AST 测试约束。
7. **坐标一律物理像素**:`arm()` 先置位 DPI 感知再读客户区;`WinApi.windows()` 在进程不感知 DPI 时
   直接拒绝返回。进程 DPI 感知只在 `arm()` 与 `probe` 里置位,import 时不置位。
   **已知影响**:同进程的 tkinter 悬浮窗会因此按物理像素渲染,视觉上缩小;E2 截屏同样受益
   (不感知的进程截到的是被缩放过的 2048×1152 画面)。E3 接入时在"执行器独立进程"与
   "开启自动对局时按比例放大悬浮窗"之间二选一。
8. **安全闸是通往 `SendInput` 的唯一路径**:全包只有 `SendInputBackend._send` 与 `release_now`
   调用 `WinApi.send_mouse`。
9. **执行层不 import `hsbot` 其他模块**(有 AST 检查的测试)。
10. **线程约定**(E3 必须保证;`Mouse` 用一把非重入锁把第 ① 条变成报错):
    ① 受约束的调用(`move_to` / `button_down`,即 `Mouse` 的动作)必须串行——同一 `Mouse` 上
    并发的第二个动作直接抛错,而不是交错执行(交错会把拖拽落到错误终点而不报任何错);
    ② 其他线程只允许调 `release_now()` / `disarm()`;③ 动作进行中不在别的线程重新 `arm()`;
    ④ 任何动作抛错后,若 `backend.left_down` 为真就停手、继续 `release_now()` 并等用户确认;
    ⑤ 与 tkinter 悬浮窗同进程时,`arm()` 会改变该进程的 DPI 感知(见第 7 条)。
11. 回放 / 干跑强制用 `NullBackend`(E3 接入开关时落实,照 `overlay_topmost` 先例)。

## 7. 参数与依据

手写常量必须给得出依据。"经验值"均出自调研 §1.1 原文("经验值,无权威来源")或本次实现时的判断,
E1.5 实机后按表现调整。

| 常量 | 值 | 依据 |
|---|---|---|
| `ABS_MAX` | 65535 | `SendInput` 绝对坐标归一化到 0..65535(MSDN) |
| `DESIGN_H` | 1080 | 调研 §1.3 标定基准;按客户区高等比缩放,"是否严格等比"待实测 |
| `MOVE_BASE_S` / `MOVE_PER_PX_S` / `MOVE_MAX_S` | 0.20 s + 0.25 s / 千像素,上限 0.70 s | 调研 §1.1"移动时长 200–700ms 与距离正相关"(经验值) |
| `MIN_STEPS` / `MAX_STEPS` | 2 / 120 | 少于 2 步等于瞬移;最长移动 0.70 s / 12 ms ≈ 58 步,上限只防采样间隔被误设成极小值 |
| `STEP_S` | 12 ms | 经验值:高于常规模拟鼠标 125Hz 回报间隔(8 ms),再密会被系统合并 |
| `STRAIGHT_STEPS` | 3 | 经验值:`humanize=False` 时直线等分的步数 |
| `CLICK_HOLD_MIN_S` / `_MAX_S` | 60–150 ms | 调研 §1.1"down→up 60–150ms"(经验值) |
| `GAP_MIN_S` / `_MAX_S` | 50–200 ms | 调研 §1.1"点击间隔抖动 50–200ms"(经验值) |
| `SETTLE_S` | 80 ms | 经验值:拖拽到位后、松开前的停顿 |
| `PICKUP_S` / `PICKUP_STEPS` / `PICKUP_FRAC` | 120 ms / 3 步 / 起终点距离的 4% | 调研 §1.1"按下→分步渐近移动→释放";数值需实机调 |
| `ARC_MIN` / `ARC_MAX` | 弦长的 5% / 20% | 经验值:控制点离弦中点的法向偏移;弧顶离弦的距离是它的一半(2.5%–10%)。终点不抖动 |
| `PANIC_VK` | 0x7B(F12) | 经验值:键盘边缘不易误触;炉石是否占用待实测,可配置;0 非法(会静默关掉急停) |
| `RELEASE_ATTEMPTS` / `RELEASE_RETRY_S` | 3 次 / 10 ms | `SendInput` 返回 0 表示事件被别的线程阻塞(MSDN);若因前台窗口权限更高则重试不会自愈,所以次数很少。次数与间隔为经验值 |
| `SENT_LOG_MAX` | 1024 条 | 经验值:`sent` 只用于诊断最近一段动作,防止长局里无限增长 |

## 8. 测试矩阵(82 项)

| 层 | 测试 | 断言 |
|---|---|---|
| coords | 归一化往返;虚拟屏幕原点为负;单位坐标;设计坐标 | 2560×1440 下逐值正确;设计坐标被夹在客户区内 |
| motion | 时长、步数、轨迹 | 终点恰为目标;同种子逐点一致;沿弦不走回头路;弧度在配置带内;`sign` 决定鼓向;步数有上下限;边界(n_steps≤0 / 距离 0 / 1 步) |
| win | 结构体与判据 | `sizeof(INPUT)` 与平台一致;进程名为主、类名只在进程未知时兜底、跳过最小化窗口 |
| win | 只读实测(win32) | 虚拟屏幕、显示器数、前台句柄、光标位置、客户区查询不崩;不感知 DPI 时 `windows()` 拒绝;不发送任何输入 |
| win | 结构性约束 | 真实发送与 DPI 置位已被替换(结构性断言);执行层不 import `hsbot` 其他模块;`send_mouse` 的调用方只有 `_send`/`release_now`、`SendInput` 只在 `send_mouse` 里(AST) |
| win | 枚举回调 | 回调里的 `BaseException`(含 `KeyboardInterrupt`)带给调用者 |
| backend | 开启 | 未开启拒绝;DPI 不感知拒绝;多屏 + 仅系统级感知拒绝;窗口关闭 / 最小化拒绝;急停键按住时拒绝;句柄参数非法不碰系统;重新 arm 失败即回到未开启 |
| backend | 安全闸 | 前台不符拒绝;急停按下停止;落点在游戏窗口外拒绝(即使在虚拟屏幕内)、在窗口内但屏幕外也拒绝;窗口被缩小 / 移走 / 关闭后按新位置判断;每个原语都重查;`bounds()` 现读 |
| backend | 松开 | 没按过不发;闸不通也松;被系统拒绝时重试并返回 False;`disarm` 先松键、松不开留警告;按下先记账(事件送达后被打断仍能松开);按下被系统拒绝不留"待松开";`sent` 封顶 |
| mouse | 点击 / 拖拽序列 | `NullBackend` 录得的调用序列精确匹配;拖拽按下后先走小步;松开是最后一个调用 |
| mouse | 按下的键必松开 | 松开必被拒时仍松开;松不开时报 `InjectionRejected`;松开自身抛错不盖住原异常;真实安全闸下按住期间失焦同理(点击与拖拽);按住期间位置未知仍能完成拖拽 |
| mouse | 轨迹与并发 | 弧线不越出允许范围(换侧 / 退直线,且断言退过);起点在范围外直达;同一 Mouse 并发第二个动作报错不交错 |
| mouse | 拟人化 | 按下与松开之间有 60–150ms 停顿;按下后先停顿再移动 |
| cli | `probe` | 无窗口 → 退出码 3;有游戏窗口 → 0 并打印客户区;真实 API 不可用 → 1;用法说明;全程不调用发送;实跑于独立子进程 |

## 9. 待用户确认与知识空白

待确认(确认前不进入对应子项目):

1. **感知路线**(E2 前必须确认)。我的推荐:日志定局面 + 识图定位置与界面。备选:纯视觉;日志为主 + 识图交叉校验。
2. **挂机卡组**(E4 前确认)。2026-11-27 分析结论:铺场瞎最方便自动化;奇迹德现成基础最多但策略最难写。
3. **账号与上限**(E1.5 前确认):小号还是主号;每日局数上限。我的建议:小号。
4. **更新卡表**(E4 前需要):现卡表无随从攻血,且缺 2 张牌;更新需联网下载。

E1.5 实机验证清单(每条都是现在无法在不开游戏、不注入的前提下回答的):

- 炉石是否接受 `SendInput` 注入;拖拽时序参数(`PICKUP_*` 等)是否合适。
- 窗口类名 / 标题 / 进程名的真实值;拿到后决定是否保留"进程名未知时按窗口类回退"。
- 炉石界面是否严格等比缩放。
- 系统侧的绝对坐标映射是否有 1 像素偏差——单元测试只能验证代码自身的往返,验证不了系统的那一侧。
- 游戏被最小化或切到后台时的行为,以及执行器该如何处理。
- 游戏窗口小于桌面(或双屏)时,光标在窗口外的第一次移动能否直达目标。
- F12 在游戏内是否已被占用。
- DPI 感知对同进程悬浮窗的实际影响(决定 E3 用独立进程还是放大悬浮窗)。

## 10. E2–E5 概要(开工前各自细化)

- **E2 眼**:截屏用已装的 `mss`(ROI 5–20 ms 足够;`DXcam` 未装,暂不引入);模板匹配用已装 `opencv`。
  截屏前必须先置位进程 DPI 感知,否则截到的是被缩放过的画面。产出:场景识别(主菜单 / 排队 / 起手 / 对局 / 结算 / 弹窗)、按钮与卡牌位置、标定工具。
- **E3 自动驾驶外壳**:场景状态机 = 日志信号(`STEP`、模式切换)为主 + 识图确认为辅;
  合法操作直接读 `Options`;动作协议 = 出牌(手牌位、目标、站位)/ 攻击 / 选选项 / 结束回合;
  规则策略第一版;异常界面、断线、失焦一律停手;`auto_play` 默认关,干跑可回放。
- **E4 决策升级**:动作协议接入斩杀线与留牌建议;按所选卡组细化策略;用回放对账"策略选择 vs 用户实际选择"。
- **E5 风控**:每日局数 / 时段上限;每局日志留档。

红线(沿调研 §4,不随子项目变化):不上主账号(除非用户明确决定)、每日限量、异常即停、代码与产出不公开。
