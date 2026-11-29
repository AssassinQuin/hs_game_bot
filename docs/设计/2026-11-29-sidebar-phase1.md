# 侧栏 phase2 设计 —— 2026-11-29 四点定版改造(T-3)

> 日期: 2026-11-29 · 状态: 施工定稿(T-3 侧栏施工员执行) ·
> 上游: docs/设计/2026-11-28-sidebar-phase1.md(phase1 只加不改版, 本文在其产出上重构)。
> 边界: 只动本文 + hsbot/overlay.py + hsbot/sidebar_format.py + 对应测试;
> watcher/analysis/render/deckmatch/consts.py 不读不改(并行领地)。

## 0. 与 phase1 的关系与一处命名澄清

phase1(2026-11-28)在旧三区布局内"只加不改"新增了侧栏三区; 本文按用户
2026-11-29 四点定版对窗口重排: 侧栏区1(对手)上移为顶部第一行(①), 区2
改 tab 分页(②), 区3 收敛为流派行+折叠(④), 日志流移除(③)。中上部推荐区
(_AdvicePanel: 可斩线/出牌建议/留牌建议 top3)**不在四点范围内, 零改动**
—— ④ 的"推荐打法区"指侧栏流派区(2026-11-28 终态命名): 若折叠语义作用于
承载可斩/出牌的中上部区, 会隐藏对局关键事实, 与 2026-09-14"线行必须居首"
定版冲突。区头沿用 phase1 的"流派推荐"(避免与中上部"推荐打法"标题重复)。

## 1. 四点逐条落位

### ① 顶部信息区第一行: 血|甲 与 牌库|剩余
- _StatPanel 顶部新增整行: `血30|甲0 · 牌库40|剩31`(对手口径), 数据 =
  KIND_STAT stat_fields 的 enemy_hp/enemy_armor/opp_deck_total/
  opp_deck_left, 措辞 = sidebar_format.headline_text 纯函数, 敌色(opp)。
- 缺数据规则(2026-11-29 用户追加令修订): 首行**常驻占位**——分段两侧皆缺
  → "—"(空态 血—|甲— · 牌库—|剩— 恒可见, 纠偏"卡组数量这些也没有");
  单侧缺 → "?"。
- 原"敌"大格下线(总血由 血|甲 承载); 场攻行(opp_board_attack 提案键)
  一并下线 —— "场面行"属明确不做清单。**五格 理论伤害/法力/回费/减费/
  法术费 整体下线**(2026-11-29 用户追加令: 不再展示; 可斩线/出牌建议归
  中上部推荐区 _AdvicePanel 不受影响), 旧形态原文兜底行(set_raw)保留。

### ② 中间区 = 疑似卡组 tab(全程常驻)
- 数据源: render 事件 kind='matchup_advice', payload={candidates: [≤3,
  各含 archetype/similarity/deck_code/decklist/seen_ids], opponent_class,
  inflated_hint, advice_lines}(与识别施工员并行约定)。候选库
  data/knowledge/candidates.yaml 由识别施工员消费产出, 本侧只消费
  payload, 不读不改该文件。
- candidates 按 similarity 降序(数值 / "72%"字符串 / 缺失沉底)后截取前
  TAB_CANDIDATE_CAP=3; tab 标签 = "流派名 匹配度%"(similarity_text),
  选中 tab advice 金色, 未选中 dim; 点击切换, 选中序号夹取到合法范围。
- tab 体: deck_code 行(点击 → 剪贴板复制, dim 小字回执"已复制, 可粘贴")
  + 卡牌列表(tk.Text 可滚动, 可视 _DECK_LIST_LINES=12 行): 费用徽标[N]
  + 卡名 + ×数量, 传说附★, 已见牌(条目 id ∈ seen_ids)✓前缀+置灰(dim),
  sideboard 行附"· 备牌"(dim), 按费用升序(缺费用殿后)。
- decklist 条目契约(2026-11-29 第1轮修复: 生产端 deckmatch._candidate_view
  恒投影 {id, cost, name, count, sideboard}, id 供"已现身✓"判定 ——
  原投影缺 id, 本节 id ∈ seen_ids 的标注在生产链路永不触发; 消费端仍
  容错): dict{name 必有; cost/count/legendary 或
  rarity=="LEGENDARY"/sideboard/id 或 card_id 可缺}; 缺 name 跳过,
  字符串条目跳过, count 缺省 1 —— 未知形态宁缺勿错。
- opponent_class/inflated_hint 不消费(inflated_hint 沿第1轮审计口径
  bool 不出行); 每事件全量覆写; 载荷无 candidates → 区清空(诚实)。

### ③ 日志展示区移除
- 底部日志 Frame/Text/Scrollbar 删除, poll 不再 insert, _classify 与
  _MAX_LINES 随之删除; KIND_*/TAG_* 协议常量保留(watcher/render 共用,
  "取值唯一在此"块)。控制台输出不受影响(OutputHub.console 未动)。
- game_end 仍重置各区; 不再清日志(无日志面)。窗口底色
  root.configure(bg=stat_panel) 补原日志占位; _apply_opacity/位置记忆/
  poll 异常防护(单条坏消息隔离+整轮防护)不动。

### ④ 推荐打法区(侧栏流派推荐区): advice_lines + 流派阶段折叠
- 仅保留 advice_lines 行(matchup_advice_rows 沿 phase1: 首行 advice 色
  余 dim, 封顶 ADVICE_LINE_CAP=3)。
- "流派阶段" = 我方留牌窗口 + 前3回合。观测: 每条 poll 行喂
  sidebar_format.parse_turn 纯文本解析(链路行 "[Tn·我/对面/?]" 前缀 +
  回合开始标题 "(Tn)", 实测形态见 test_overlay_smoke/test_watcher_
  integration 的会话行); 回合号只增不减, 观测到 T4(>STYLE_PHASE_TURNS=3)
  起折叠成一行标题"流派推荐 ▸", 点击展开/收起("▾"=展开)。
  阈值常量 STYLE_PHASE_TURNS=3 写在格式化模块顶部(任务书④: 不动
  consts.py); 留牌窗口无独立机读信号, 回合号未出现(T1 前)恒展开,
  语义等价"留牌窗口+前3回合"。
- 手动展开覆盖: 用户点击展开后不再被后续回合自动收起; 新折叠触发点
  (越过关卡瞬间)清除手动覆盖再折叠; 疑似卡组区全程常驻不折叠。

## 2. 数据源与刷新时机

| 区 | 项 | 来源 | 刷新时机 |
|---|---|---|---|
| 顶部 | 血\|甲 · 牌库\|剩 | KIND_STAT 机读字段 enemy_hp/enemy_armor/opp_deck_total/opp_deck_left | 每条 stat 全量覆写 |
| 顶部 | 规模/含复制注记 | sidebar_format.DeckState + advance_deck_state(纯函数, 沿 phase1 规则) | 随每条 stat 推进, 局终重置 |
| 疑似卡组 | 候选 tab/卡牌列表 | matchup_advice payload.candidates | 每条事件全量覆写, 局终清空 |
| 流派推荐 | advice_lines/折叠 | payload.advice_lines + parse_turn 回合观测 | 每事件覆写行; 折叠随回合推进 |

## 3. 霍格展示规则(上游: 战士 JAIL_384 霍格"对战开始复制套牌所有其他
传说牌" → 对手牌库计数可超 30/40)

1. 原始活数字不封顶: 第一行 牌库N|剩M 照实显示(剩42、45|44 原样),
   绝不 clamp; 卡牌列表数量同样原样。
2. 规模/含复制注记规则沿 phase1 §3 原文(advance_deck_state/deck_note
   零改动): 40规模开局证据; "疑似含复制(破链灾星霍格)"跳增置位局内
   常驻; 注记 = 第一行下 dim 小字(挂顶部信息区)。

## 4. 模块与测试
- hsbot/sidebar_format.py(重写): 保留 DeckState/advance_deck_state/
  deck_note/similarity_text/matchup_advice_rows; 新增 headline_text/
  similarity_sort_key/candidates_rows/card_rows/candidate_tab_label/
  parse_turn/StylePhase/advance_style_phase/style_collapsed; 删除
  deck_main/attack_text/suspect_rows(随区1 下线与 tab 化)。
- tests/test_sidebar_phase1.py(重写): 纯函数(第一行管线格式/霍格膨胀
  不截断/候选降序+≤3 截断/卡牌列表 seen 标注/折叠状态) + 面板
  (withdraw 纪律): tab 切换/复制/折叠流/reset + poll 路由冒烟。
- tests/test_overlay_layout.py、tests/test_overlay_smoke.py(随行为
  更新): 删除日志面断言, 敌格断言改第一行, _classify 测试删除。

## 5. 与现有 overlay 窗口的关系
- pack 顺序: _StatPanel(①) → _AdvicePanel(不动) → _SidebarPanel
  (②④, 重写) → (日志区已无)。root 底色实底。
- 沿用既有模式: 状态原子写(每事件全量覆写)/poll 异常防护/位置记忆
  (本面板无新增持久状态)/tk 逻辑与格式化分离(纯函数归 sidebar_format)。

## 6. 不做什么
- 不动 watcher/analysis/render/consts.py(不读 render.py 源码,
  契约按本文登记键名消费); 不读不改 data/knowledge/candidates.yaml。
  (例外登记: 2026-11-29 第1轮修复在 deckmatch._candidate_view 生产端
  补投影条目 id, 见 §1② 契约勘误 —— 侧栏消费侧零改动。)
- 不做: 头部/我方卡组列表/场面行(场攻行下线)/已揭示手牌/角标层/
  场面识图; 不做 candidates.yaml 本地解析兜底(payload 缺 candidates →
  区清空, 诚实); 不新增持久化状态; 不改 _AdvicePanel/_apply_opacity/
  OutputHub/Msg 协议常量。
- 已知取舍: 日志移除后镂空点击穿透区消失(整窗实底); 霍格散文注记随
  顶部第一行而非侧栏; decklist 未知条目形态跳过(容错宁缺勿错)。

## 5. 视觉返工 v3 —— 方案A 紧凑火石式(2026-11-29 用户定稿)

用户对 v2 视觉反馈"丑/不简洁/不像火石", 三方案(紧凑火石/宽松卡片/双栏)
评审选定**方案A**。本节覆盖 §1①② 的呈现层, 数据契约不变:

- **顶栏改图标+数值部件行**: hp/armor/deck 三部件, PNG 图标资产
  `hsbot/assets/icons/*.png` 由 `scripts/gen_ui_icons.py`(PIL 矢量绘制,
  4x 超采样 LANCZOS)生成入库; 缺资产=图标格留空数值照显(优雅降级,
  PhotoImage 异常被降级 except 吞掉 —— pyflakes 是唯一能抓到这层静默的
  工具, 教训: 资产加载失败不可静默到只有静态检查看得见)。部件文本 =
  `top_parts` 纯函数(替代 headline_text/top_bar_text 两代); 血/甲/牌库
  分段到了才显示, 无占位符; 空态 = "等待对局开始…"小灰字。
- **疑似卡组空态塌缩**: 无候选 → tab/代码/卡表整体 pack_forget(区头
  保留), 不再留 _DECK_LIST_LINES 空白; 有候选恢复。
- **tab 芯片化**: 选中=cost_badge 蓝底白字, 未选=stat_sep 暗底灰字。
- **卡牌行 v2 分段配色**: 每行=分段列表[(text,tag)] —— cost=蓝底白字
  费用芯片, name=正文, legend=金★, count/seen/sb=灰; 渲染端 Text 按
  tag 上色(card_rows 返回分段, 旧整行 (text, tone) 契约作废);
  末行不补 \n(tk 自带结尾符, end-1c 对拍)。卡名段恒带前导空格,
  已见=" ✓"前缀。
- 测试: 顶栏断言改部件级(_cells[key][2]/_idle/_top 可见性), 火石文本
  断言用 get("1.0","end-1c"); deckmatch 接缝钉子同步分段契约。
