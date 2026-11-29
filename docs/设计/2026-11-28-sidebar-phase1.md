# 侧栏 phase1 设计 —— 对手信息 / 疑似卡组 / 流派推荐(T-3)

> 日期: 2026-11-28 · 状态: 施工定稿(T-3 侧栏施工员执行) ·
> 上游: docs/superpowers/specs/2026-11-28-overlay-redesign-and-opponent-scout-design.md §2(侧栏终态)。
> 边界: 本任务**只加不改**; 角标层与场面识图明确 out of scope 绝不顺手做。

## 0. 终态与 phase1 的关系

终态(2026-11-28 已拍板): tkinter 侧栏 = 对手信息+疑似卡组+推荐打法; 砍掉 头部/信息六格/
我方卡组列表/日志流/场面行/已揭示手牌。phase1(本文)在**现有悬浮窗内新增**侧栏三区,
六格/推荐区/日志流行为零改动; "重写收敛"(删除旧区)另起任务。三区布局与消费契约按
终态定版设计, 迁移时原样搬走。

## 1. 三区布局(自上而下, 位于现推荐区之下、日志流之上)

```text
│ 对手                          │ ← 区1 对手信息
│ 牌库30·剩38                   │    主值(opp 色) + 数旁小字(见§3)
│ 30规模 · 含复制                │    小字(dim), 无内容不出
│ 场攻5                         │    对手 board_attack 总攻
│ 疑似卡组                       │ ← 区2
│ 快攻猎 72%                    │    主行(stat 色)
│ 还可能有: …                    │    remaining_hint(render 原文, dim)
│ 对手牌库含复制, 剩余推断…       │    inflated_hint(render 原文, dim)
│ 流派推荐                       │ ← 区3
│ 优先留解场                     │    advice_lines 首行(advice 色), 余行 dim, 封顶3
```

无数据的行整行隐藏(宁缺勿错); 区头三枚常驻(结构)。

## 2. 数据源与刷新时机

| 区 | 项 | 来源 | 刷新时机 |
|---|---|---|---|
| 1 | 牌库总数/剩余 | KIND_STAT 机读字段 `opp_deck_total`(开局捕获先验, store.py:110 发牌包捕获一次)/`opp_deck_left`(实时 deck_count 活数字) | 每条 stat 全量覆写 |
| 1 | 规模/含复制小字 | 面板状态机: sidebar_format.DeckState + advance_deck_state(纯函数), 由 stat 字段推进 | 随每条 stat 推进, 局终重置 |
| 1 | 场攻 | KIND_STAT `opp_board_attack` —— **契约提案键**(生产侧=store.board_attack(opp), render.stat_fields 现无此键, 2026-11-28 运行时探针实证); 缺键→行隐藏, 键到即显 | 每条 stat |
| 2/3 | 疑似卡组+流派推荐 | render 事件 `kind="matchup_advice"`, payload={archetype, similarity, remaining_hint, inflated_hint, advice_lines}(与识别施工员并行约定) | 每条事件全量覆写(随打出收敛), 局终清空 |

matchup 契约消费纪律: 本任务**不读不改** watcher/analysis/render/deckmatch/consts.py;
overlay 只按上述 payload 键名消费(缺键容错), 测试用 mock payload。

## 3. 霍格约束展示规则(上游: 战士 JAIL_384 霍格"对战开始复制套牌所有其他传说牌"→计数可超 30/40)

1. **原始活数字不封顶**: 总数/剩余照实显示(剩38、剩42 原样), 绝不 clamp 到 30/40。
2. **规模标注只用开局证据**: 首个非空 `enemy_total==40`(开局40血)或首个非空
   `opp_deck_total==40`(开局捕获先验 —— store 只在发牌包捕获一次, 必为开局值)
   → 小字"40规模"; 30 是默认规模不常驻, 仅在含复制需要解释计数来源时一并出示
   ("30规模 · 含复制"); 雷纳索尔王子卡牌证据现无机读通道, phase1 不做(留待生产侧加键)。
   已知限制: 悬浮窗中途加入时首拍非开局, 甲上 40 总血会误标"40规模"(低危, 小字是提示不是决策)。
3. **含复制**: 观测到 剩余跳增(新 left > 上次 left)或 剩余 > 开局捕获总数(left>total,
   兜住跳增发生在两次快照之间)→ 置位并局内常驻; 总数若跳增(未来生产侧重捕获)同样置位。
   依据: deck_count 只在"有牌被复制/洗入牌库"时上升, 霍格是开局唯一已知来源(中局洗入
   语义同为"含复制", 不误报)。

## 4. 与现有 overlay 窗口的关系(只加不改)

- 新增 `_SidebarPanel`(三区一个 Frame, pack 于 `_AdvicePanel` 之后、日志 frame 之前,
  side="top"); `_StatPanel`/`_AdvicePanel`/日志流 pack 顺序与行为零改动。
- poll(): KIND_STAT 有 data 分支尾部**追加一行** `sidebar.update_opp(data)`; 新增常量
  `KIND_MATCHUP="matchup_advice"`(Msg 协议常量归 overlay.py 现有"取值唯一在此"块)与
  分支 `update_matchup(data)`(沿 KIND_ADVICE 不 continue 先例, 行照进日志流);
  KIND_GAME_END 分支追加 `sidebar.reset()`。
- 沿用现有模式: 状态原子写(每事件全量覆写, 无残留)/poll 单条坏消息隔离+整轮防护/
  位置记忆不动(本面板无新增持久状态)。
- 措辞边界(分层): sidebar_format.py 只做数值格式化与行组装; remaining_hint/inflated_hint/
  advice_lines 是 render 原文**逐字透传**(结论词归 render); 牌库/场攻/规模小字是纯数值
  标注无判断词。

## 5. 模块与测试

- `hsbot/sidebar_format.py`(新, 全纯函数 tk 无关): `DeckState` / `advance_deck_state`
  / `deck_main`(总数·剩剩余, 不封顶) / `deck_note`(规模+含复制) / `attack_text`
  / `similarity_text`(0..1→整数%, 字符串原样) / `suspect_rows`(区2 行) /
  `matchup_advice_rows`(区3 行, 封顶3)。
- `tests/test_sidebar_phase1.py`(新): 纯函数(霍格膨胀 38/42 不截断; 规模证据窗口;
  含复制置位与常驻; 空载荷宁缺勿错) + 面板(withdraw 纪律, 不弹 UI 不抢前台):
  update_opp/update_matchup/reset 全量覆写与重置 + poll 路由 matchup_advice 冒烟。

## 6. 不做什么(本任务清单)

- 不删六格/日志流/头部; 不做角标层/场面识图; 不做我方卡组列表/已揭示手牌;
- 不做对手手牌数/职业行(现无机读键, 留待生产侧加键后再上);
- 不改 watcher/analysis/render/deckmatch/consts.py; 不读 render.py 源码(契约只按
  2026-11-28 运行时探针结果与本文登记的键名消费);
- 不做生产侧接线: `opp_board_attack` 键与 `matchup_advice` 事件由后续任务在对方领地落地;
- 不新增持久化状态(不碰 overlay_state.json 结构); 绝不顺手做 out of scope 项。

## 7. 第1轮审计补注(2026-11-29, 生产侧接线落地后的契约对齐)

- **接缝已缝合**: 生产侧接线已由后续任务落地(`watcher._maybe_matchup_advice`
  批尾派发 → `analysis.enrich` 挂五字段 payload); 审计发现接缝断裂 ——
  watcher 曾把 matchup_advice 压成 `chain` 色 Msg, overlay 区2/3 的
  `KIND_MATCHUP` 分支永不命中(生产链路下整环死功能)。已修:
  `watcher._msg_kind_for` 映射 `matchup_advice → KIND_MATCHUP`,
  "金色 advice 专属我方"的 actor 门改为只约束 KIND_ADVICE。
- **inflated_hint 契约定型为 bool**(产地 deckmatch 五字段; 本文 §1/§2 的
  "render 原文"表述系设计期假设, 以此为准): True 不在区2 出行 —— 膨胀
  散文("已见N张>原M张: 牌库疑膨胀…")由生产方并入 remaining_hint,
  字面量 True/False 绝不上屏。§1 示意行的 prose 形态作废。
- **区1 注记措辞定版**: "疑似含复制(破链灾星霍格)" —— 复制张数 K 未知、
  只能由计数跳变推断, 恒带『疑似』限定并随『(破链灾星霍格)』出处,
  断言式"含复制"表述作废。
- **remaining_hint 纳入 watcher 去重签名**(识别名, 策略行, 膨胀标注,
  剩余提示): 区2 按 §2"每条事件全量覆写"消费, 签名漏它则已见牌数增长后
  名义剩余滞留旧值。
- **措辞产地澄清**: 契约字段的散文产地是推理层 deckmatch(经 render
  matchup 环随事件透传), 非 render 措辞 —— render 只措辞链路行
  ("疑似<流派>: <策略>"/"vs<职业>: <策略>")。
