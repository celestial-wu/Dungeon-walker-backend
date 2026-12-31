# 地城行者后端开发设计

版本：1.0  
审计对象：`Dungeon-walker-backend`、`Dungeon-walker-frontend` 与网页 MUD《无尽冒险》  
目的：为后续 AI 分步骤实现冒险后端提供可执行的边界、数据契约、实施次序和验收标准。

## 1. 执行摘要

当前 Flask 后端已经能注册登录、创建和读取角色，并在服务端计算角色规则数据。冒险页面的大部分功能仍是浏览器演示逻辑。`static/game.js` 从 `localStorage` 读取并直接改写 HP、伤势、经验、钱币、背包、银行、位置、任务、邮件和日志。刷新或换浏览器无法保证状态一致，客户端也能自行决定奖励和结算。

建议先把服务端单人冒险闭环做可靠，再逐步补充物品经济、任务内容、战斗、多人与社交。服务端保存权威状态，客户端只发送动作意图。每个有状态变化的动作在单个 SQLite 事务中完成校验、结算、状态版本递增、日志写入和幂等结果记录。

## 2. 审计范围与当前结构

### 2.1 后端现状

当前主要模块包括 `app_factory.py`、`auth.py`、`character_routes.py`、`character_rules.py`、`config.py`、`db.py`、`effects.py`、`progression_service.py`、`progression.py`、`serializers.py` 和 `pages.py`。

已具备的能力：

- Flask 应用工厂、账号会话和登录保护。
- SQLite 数据库，当前主要表为 `users` 与 `characters`。
- 角色创建、预览、读取和删除，以及按账号限制角色数。
- 服务端验证建角请求并计算属性、HP 最大值、AC、技能、豁免、熟练、施法等派生数据。
- `recalculate_stats()` 能根据角色和受信任的装备状态重算派生值。
- `progression_service.award_experience()` 提供服务端经验结算基础。
- 角色创建接口已有 `Idempotency-Key` 模式，可借鉴到游戏动作。
- 当前单元测试 50 项通过，覆盖角色创建、规则和经验，不覆盖冒险状态和玩法结算。

角色表保存规则版本、身份、等级、经验、选择、派生数据、规则快照、创建幂等信息。HP 最大值和当前值目前都在 `derived_stats_json` 内。冒险状态尚无独立表和接口。

### 2.2 前端现状

冒险页由 `game.html` 注入选中角色的 bootstrap 数据，再加载 `game-data.js` 和 `game.js`。静态演示定义包括 4 个地点、5 个物品、简单店铺、1 个配方、1 个任务、7 种探索结果、传闻和邮件。

`game.js` 的状态含位置、时间、视图、HP、伤势、等级、经验、战术、货币、背包、银行、装备、任务、邮件、日志和探索进度，并以 `dungeon-walker-game-demo-v1-<characterId>` 为键写入 `localStorage`。探索奖励、战斗伤害、购买、制作、训练、任务奖励、休息和旅行都在浏览器计算。多个按钮只是展示模拟行为，尤其竞技场、组队、训练、组织和邮件不代表已存在真实规则。

建议保留在前端的状态仅限界面偏好，例如当前打开面板、日志筛选、机制明细开关和滚动位置。任何影响角色成长、货币、物品或世界状态的值都由服务端保存。

### 2.3 网页 MUD 功能观察

独立内置浏览器中查看的《无尽冒险》页面版本标记为 `0.52 · 星石岛危机`。可见功能包括角色、战术、探索、休息、收入、银行、店铺、工坊、组织、竞技场、训练场、任务、公告板、组队、旅行、邮箱和背包。页面使用 `ajax.php` 命令式 POST、CSRF token 和 JSON 响应。观察到的命令包括 `init`、`check`、`start_quest`、`quest_continue`、`quest_choice`、`start_rest`、`start_earning`、`market_buy`、`inv_move_multi`、`party_join`、`arena_report` 等。

原页面还展示了地点探索度、角色受伤次数、装备耐久、背包容量和负重、银行容量、任务物品触发、异步组织资料、竞技场赛程和下注、队伍决策与奖励分配等概念。它的命令清单和流程只能作为功能参考。项目目前没有相同的数据目录、规则说明或服务端协议，不能据此推断具体数值、经济汇率、战斗公式或付费规则。

## 3. 缺口矩阵

| 子系统 | 当前项目 | 需要补齐 | 优先级 |
|---|---|---|---|
| 身份与角色归属 | 已有账号和角色归属 | 游戏接口必须始终校验当前用户拥有角色 | P0 |
| 冒险状态 | 浏览器 localStorage | 持久化位置、HP、伤势、时间、状态版本 | P0 |
| 探索 | 浏览器选择随机结果并发奖励 | 服务端内容表、结果抽取、进度、奖励、日志 | P0 |
| 休息与旅行 | 浏览器直接恢复或改位置 | 资格、成本、时间推进、恢复和事务校验 | P0 |
| 日志 | 浏览器本地数组 | 服务端事件日志、游标读取和分类 | P0 |
| 物品和货币 | 浏览器直接增减 | 物品定义、角色持有实例、堆叠、转移和账本 | P1 |
| 银行与装备 | 本地数组和空对象 | 容量、存取、装备合法性和属性重算 | P1 |
| 商店、收入、工坊 | 本地静态数据和结算 | 服务端目录、价格、配方、技能检定和原子扣款 | P1 |
| 任务 | 本地对象，进度和领奖由客户端决定 | 任务定义、实例、目标进度、唯一领奖 | P2 |
| 邮件、公告板、组织 | 大多是静态或空壳 UI | 有所有权、状态和审计的数据模型 | P2/P4 |
| 战斗和战术 | 仅展示或模拟 | 战斗会话、回合、掷骰、行动、状态和战报 | P3 |
| 竞技场和组队 | 简单模拟 | 竞争状态、队伍成员、并发和奖励分配 | P4 |
| 数据迁移 | `init_db()` 内联建表和少量兼容改表 | 可编号、可重复验证、可回滚的迁移系统 | P0 |

## 4. 目标、非目标与架构原则

### 4.1 目标

1. 为一个已登录账号拥有的角色建立可持久化、可恢复的冒险状态。
2. 将会影响游戏资产和成长的结算移到服务端。
3. 为后续 AI 按阶段实现提供稳定的数据和 API 契约。
4. 保障请求重试、并发操作和重复领奖不会重复改变状态。
5. 兼容当前 Flask、SQLite、模板和原生 JavaScript 技术栈。

### 4.2 非目标

- 本文不要求立即实现任何新功能。
- 第一阶段不实现实时多人、世界服分布式协调或复杂 PvP。
- 不复制原版 MUD 的未公开公式、内容文本和资产。
- 不因前端存在演示字段就认定它们已经成为正式游戏规则。
- 暂不引入大型 ORM、消息队列或微服务。若规模或部署需求变化，再另行评估。

### 4.3 原则

- 服务端是所有游戏状态的唯一权威。
- 请求提交“做什么”，由服务端决定“发生什么”。禁止接收客户端最终奖励、骰点、伤害、余额和升级结果。
- 一个经济或战斗动作在单事务内完成所有相关写入。
- 规则内容与运行状态分离。内容定义使用有版本的 JSON 或 Python 模块，玩家状态入库。
- 失败动作不产生部分扣款或部分奖励。明确的失败日志是否保存由各动作定义，默认只记录成功结算和安全审计事件。
- API 返回可以直接渲染的标准化状态片段和新日志，避免前端复制结算规则。

## 5. 建议模块划分

保持单体 Flask 应用，按职责新增模块：

- `game_routes.py`：状态查询和动作入口，仅处理 HTTP、认证、输入形状。
- `game_service.py`：事务边界、加载角色、动作路由、状态版本、幂等封装。
- `game_state.py`：状态读取、初始化、序列化和不变量检查。
- `game_actions/`：`exploration.py`、`rest.py`、`travel.py`、`inventory.py`、`economy.py`、`quests.py` 等纯结算服务。
- `game_catalog.py` 或 `content/`：地点、物品、配方、商店、探索表、任务定义和内容版本。
- `game_serializers.py`：状态 DTO，避免将 SQLite row 或内部列直接暴露。
- `migrations/`：编号迁移脚本和迁移记录。

路由不要包含游戏公式。动作服务不要读 Flask 全局请求。随机数要可注入，以便测试固定结果。业务服务接收数据库连接和显式输入。

## 6. 数据模型

先采用易理解的规范化表。SQLite JSON 字段可用于规则快照和扩展元数据，核心可约束字段单独成列。所有表使用 UTF-8 文本 ID，时间统一 UTC ISO-8601。

### 6.1 核心表

#### `game_states`

- `character_id TEXT PRIMARY KEY REFERENCES characters(id) ON DELETE CASCADE`
- `state_version INTEGER NOT NULL DEFAULT 1`
- `current_location_id TEXT NOT NULL`
- `time_of_day TEXT NOT NULL`
- `hp_current INTEGER NOT NULL`
- `hp_temporary INTEGER NOT NULL DEFAULT 0`
- `injuries INTEGER NOT NULL DEFAULT 0`
- `tactic_id TEXT NOT NULL DEFAULT 'balanced'`
- `created_at TEXT NOT NULL`, `updated_at TEXT NOT NULL`
- 可选 `content_version TEXT NOT NULL`

初始 HP 从已保存角色 `derived_stats_json.hit_points` 取得。HP 上限继续由角色派生规则提供，不能独立接受客户端值。状态行缺失时由受控的 `ensure_game_state()` 创建一次。

#### `character_wallets`

- `character_id` 主键外键
- `copper_total INTEGER NOT NULL CHECK(copper_total >= 0)`
- `updated_at`

内部用最小货币单位整数存储。界面展示的金币、银币、铜币通过明确配置的兑换比率换算。前端演示数据的价格写法不能直接当正式经济设定。

#### `inventory_stacks`

- `id TEXT PRIMARY KEY`
- `character_id`、`container_id TEXT NOT NULL DEFAULT 'inventory'`
- `item_id TEXT NOT NULL`
- `quantity INTEGER NOT NULL CHECK(quantity > 0)`
- `slot_index INTEGER NOT NULL DEFAULT 0`
- `metadata_json TEXT NOT NULL DEFAULT '{}'`
- `created_at`, `updated_at`
- 唯一约束 `(character_id, container_id, item_id, metadata_json)` 仅适用于可堆叠且同质物品。如物品耐久、绑定、附魔不同，须拆成实例或使 metadata 参与堆叠策略。

物品定义中的名称、重量、价值、堆叠限制、绑定规则和效果来自服务端目录。客户端仅传 item ID、数量和目标容器。

#### `character_equipment`

- `character_id TEXT NOT NULL`
- `slot_id TEXT NOT NULL`
- `inventory_stack_id TEXT`，或后续切换为物品实例 ID
- `updated_at`
- 主键 `(character_id, slot_id)`

装备变更后服务端检查物品所有权、槽位、熟练与限制，再调用既有 `recalculate_stats()`。不要接受客户端提供的 AC 或加值。若某物品仅能有一个装备位置，使用唯一约束确保。

#### `game_logs`

- `id INTEGER PRIMARY KEY AUTOINCREMENT`
- `character_id TEXT NOT NULL`
- `event_id TEXT NOT NULL UNIQUE`
- `event_type TEXT NOT NULL`
- `message TEXT NOT NULL`
- `detail_json TEXT NOT NULL DEFAULT '{}'`
- `location_id TEXT`
- `created_at TEXT NOT NULL`
- `visibility TEXT NOT NULL DEFAULT 'character'`
- 按 `(character_id, id)` 建游标索引

写日志与对应状态变化必须在同一事务中。浏览器本地只记录未读展示偏好，不拥有日志事实。

### 6.2 幂等和审计表

#### `game_action_requests`

- `character_id TEXT NOT NULL`
- `idempotency_key TEXT NOT NULL`
- `request_hash TEXT NOT NULL`
- `response_json TEXT NOT NULL`
- `created_at TEXT NOT NULL`
- 主键 `(character_id, idempotency_key)`

相同 key 与相同 body 重放时返回保存的原结果。key 相同但 body 不同返回 `IDEMPOTENCY_KEY_REUSED`。建议保留至少 7 天，实际清理周期可配置。业务事件（例如领奖）还必须有自己的唯一约束，不能只靠客户端 key 防重复。

#### `inventory_grant_events`

- `action_event_id TEXT PRIMARY KEY`
- `character_id TEXT NOT NULL`
- `item_id TEXT NOT NULL`
- `quantity INTEGER NOT NULL CHECK (quantity > 0)`
- `metadata_json TEXT NOT NULL`
- `result_json TEXT NOT NULL`
- `created_at TEXT NOT NULL`

该表记录可信服务端物品入包事件。发放服务要求调用方持有写事务，按角色、物品和规范化 metadata 合并现有背包堆叠；相同事件重放返回首次结果，不同内容复用事件 ID 会冲突。此服务原语不代表正式物品目录、来源奖励或玩家可调用接口已经启用。

#### `currency_ledger`（阶段 1 可不启用写入，阶段 2 必须启用）

- `id TEXT PRIMARY KEY`
- `character_id TEXT NOT NULL`
- `action_event_id TEXT NOT NULL UNIQUE`
- `delta_copper INTEGER NOT NULL`
- `balance_after INTEGER NOT NULL`
- `reason_code TEXT NOT NULL`
- `created_at TEXT NOT NULL`

余额为快速读取值，账本用于审计与对账。存取必须通过服务函数写账本，禁止散落地直接改余额。

### 6.3 后续表

- `character_exploration`：角色与地点的进度、访问时间、解锁状态，唯一 `(character_id, location_id)`。
- `quest_instances` 由迁移 009 创建，保存角色接取时的任务版本、标题、描述、奖励、状态、各阶段时间及领取事件 ID。
- `quest_objectives` 保存每个任务目标的稳定 ID、目标地点、所需次数和实际进度。
- `quest_progress_events` 以角色、任务、目标和探索事件 ID 的组合为主键，记录各次有效推进。
- `rest_sessions`、`earning_sessions`、`craft_sessions`：仅在玩法需要异步计时、跨请求进行时建立。纯即时动作不必预建 session 表。
- `mail_messages` 由迁移 010 创建，保存收件角色、投递编号、标题、正文、铜币、投递时间、阅读与领取时间、领取事件编号和软删除时间。
- `mail_items` 保存每封邮件投递时的物品 ID、名称和数量。同一封邮件内每种物品一条记录。
- 迁移 `011_battles` 新增 `battle_sessions`、`battle_participants`、`battle_events`，并为 `game_states` 增加 `active_battle_id`。战斗事件按会话版本唯一保存，参战者属性在开战时冻结。
- 只读系统公告由 `game_catalog.BOARD_NOTICES` 提供，不保存个人阅读状态，无需新增表或迁移。玩家发帖所需的 `board_posts` 仍待后续设计。
- `faction_reputation`、`board_posts`、`parties`、`party_members`、`battles`、`arena_matches`：按阶段添加，不在 P0 一次性建空壳。

## 7. 迁移方案

当前 `init_db()` 直接执行建表与兼容迁移。新增功能前先建立最小编号迁移系统：

1. 新增 `schema_migrations(version TEXT PRIMARY KEY, applied_at TEXT NOT NULL)`。
2. 每个迁移按固定顺序执行，事务成功后登记版本。
3. 应用启动只执行未运行迁移，禁止用运行时猜列状态来承载所有后续版本。
4. 保留现有旧库升级路径，第一项迁移要在现有数据库副本上验证。
5. 迁移前备份 SQLite 文件。破坏性变更采用新列/新表、回填、双读验证、切换、后续清理的方式。
6. 对开发环境旧 localStorage 数据，不把客户端上报的资产当可信数据导入。初期只初始化服务端演示状态，并让 UI 明确切换到新权威数据。若产品决定保留历史进度，需要单独设计可信导入/人工补偿流程。

## 8. API 契约

### 8.1 身份和 CSRF

所有游戏 API 要求已登录，并校验角色属于当前账号。当前 character GET 路由存在未登录时按 ID 读取角色的分支，游戏 API 不可复用该宽松分支。使用 Cookie 会话时，所有 POST/DELETE 游戏动作须使用与现有认证策略一致的 CSRF 防护。SameSite、Origin/Referer 检查和 token 策略应在实施阶段明确落实。

### 8.2 状态读取

`GET /api/v1/game/<character_id>/state?log_after=<id>&log_limit=100`

返回当前角色摘要、权威游戏状态、背包/货币摘要、当前位置和新日志。首次读若无 `game_states`，可通过原子化 `ensure_game_state()` 初始化。只允许读者是角色主人。日志用单调递增 ID 做游标，前端保存 `lastLogId`。

示例：

```json
{
  "state": {
    "version": 3,
    "character": {"id": "...", "name": "艾拉", "level": 1, "experience_points": 0},
    "hp": {"current": 12, "maximum": 12, "temporary": 0},
    "injuries": 0,
    "currency": {"copper_total": 430, "gold": 4, "silver": 3, "copper": 0},
    "location": {"id": "camp", "name": "冒险者营地"},
    "time_of_day": "night",
    "inventory": []
  },
  "logs": [],
  "next_log_cursor": 0
}
```

#### 物品展示目录

`GET /api/v1/game/<character_id>/item-catalog`

- 仅角色主人可读，不接受查询参数。返回 `catalog_version` 和按物品 ID 索引的 `items`，每项只公开 `name` 与 `type`。读取目录不会初始化冒险状态或钱包。
- `/state` 和 `/inventory` 对已收录物品返回堆叠的 `display.name` 和 `display.type`。未收录时省略 `display`，界面显示原 `item_id`。堆叠的 `metadata` 不参与名称和类别判断。
- `game_catalog.py` 的 `preview-1` 仅提供 5 种物品的展示文案。正式物品定义、获取方式、价格和效果仍待确认。

#### 背包分页

`GET /api/v1/game/<character_id>/inventory?limit=20`

- 仅允许角色主人读取。角色尚未初始化时，返回初始版本 1 和已有资产，缺少钱包时按 0 铜币展示。查询不创建记录。
- 在同一读事务内核对归属、版本和游标，按 `(slot_index, id)` 升序读取 `inventory` 容器。返回 `inventory`、`total_stacks`、`currency`、`state_version`、`has_more` 和 `next_cursor`。堆叠字段与 `/state` 一致。
- `limit` 默认为 50，范围为 1 至 100。下一页用 `after` 传回完整的 `next_cursor`。末页游标为 `null`。无效游标、其他角色或其他容器的堆叠返回 422。角色状态版本变化后，旧游标返回 409 `STATE_VERSION_CONFLICT`，客户端应重新读取第一页。
- `/state` 默认仍返回全部背包堆叠。冒险页同步状态时使用 `include_inventory=0` 省略 `state.inventory`，在打开背包时单独加载。两种接口均保留整数金额和数量。超过 JavaScript 安全整数上限的值另附 `currency.copper_total_text` 或堆叠的 `quantity_text`，供页面精确显示。

#### 背包使用物品

- `ITEM_USE_RULES` 默认留空。首版支持对当前角色恢复生命值。只有目录内且配置有效的背包堆叠才在 `/state` 和 `/inventory` 返回 `use.heal_hp`，表示单件最多恢复的点数。银行和只读物品展示目录不返回使用信息。
- `inventory.use` 的 `payload` 只接受 `stack_id` 与整数 `quantity: 1`。服务端从角色背包读取物品 ID，忽略堆叠 metadata 中的效果信息。服务端配置只接受一个正整数 `heal_hp`，上限为 JavaScript 最大安全整数。未配置或已满血时返回 409 `ACTION_NOT_ALLOWED`，不消耗物品。
- 当前沿用休息的生命值边界，生命值为 0 时也可恢复，最多恢复到角色的生命上限。倒地规则留待战斗阶段确认。临时生命、伤势、时间和钱包不变。消耗最后一件时删除该堆叠。动作结果和日志明细包含 `stack_id`、`item_id`、`quantity_used`、`quantity_remaining`、`stack_removed`、`hp_before`、`hp_after` 和实际恢复量 `hp_restored`。剩余数量超过 JavaScript 安全整数时附带 `quantity_remaining_text`。

#### 银行存取

`GET /api/v1/game/<character_id>/bank`

- 仅角色主人可读，并且当前地点必须在 `BANK_RULES.access_location_ids` 中。返回 `state_version`、`container_id`、`total_stacks` 和银行堆叠。查询不会创建游戏状态或钱包。
- `bank.deposit` 从 `inventory` 容器移动数量到 `bank` 容器。`bank.withdraw` 执行相反移动。服务端校验来源堆叠所有权、正整数数量、同物品和 metadata 的合并，以及 `BANK_RULES.max_stacks` 堆叠数量上限。
- 存取成功后递增状态版本并写入日志，动作幂等表保证重放不重复移动。现有 `inventory_stacks.container_id` 已支持银行容器，无需新增迁移。
- `BANK_RULES` 默认没有访问地点且容量未配置，因此银行功能默认关闭。物品重量、绑定、容量换算和正式银行地点待产品确认。

#### 旅行路线

`GET /api/v1/game/<character_id>/travel`

- 仅角色主人可读，不接受查询参数。返回 `state_version` 和当前起点有直达路线的 `routes`，不包含起点自身。查询不创建冒险状态、钱包或发放初始资产。
- 每条路线包含 `from_location_id`、`destination_id`、`destination_name`、`region`、`minimum_level`、`travel_minutes`、`cost_copper`、`arrival_time_of_day` 和 `travel_version`。等级或余额不足的路线仍可查看。旅费超出 JavaScript 安全整数范围时，路线、结算结果和日志明细另附 `cost_copper_text`。

#### 探索任务

`GET /api/v1/game/<character_id>/quests`

- 仅角色主人可读，不接受查询参数。返回 `state_version` 和 `quests`。查询使用同一读事务，不创建冒险状态或钱包。任务页按需查询，避免每次同步冒险状态都传输任务历史。
- 每项包含 `quest_id`、`definition_version`、`title`、`description`、`status`、`objectives` 和 `reward_copper`。每个目标包含 `objective_id`、`location_id`、`location_name`、`required` 和 `progress`。大额铜币另附精确的 `reward_copper_text`。
- 当前地点和等级满足条件的可接任务额外返回 `location_id`、`minimum_level` 和 `quest_version`。已接任务跨地点可见，按接取时的内容显示。
- `quest.accept` 只接受 `quest_id` 和 `quest_version`。服务端检查当前地点和等级，并核对目录内容。条件变化返回 409 `QUEST_CHANGED`，页面刷新后需重新确认。已下架任务不能新接取。
- `quest.claim` 只接受 `quest_id`。服务端从角色自己的已完成实例读取奖励。未完成、未接取或已经领取时返回 409 `ACTION_NOT_ALLOWED`。

#### 角色邮箱

`GET /api/v1/game/<character_id>/mail?limit=20&before=<游标>`

- 仅角色主人可读。在同一读事务中返回 `state_version`、整个收件箱的 `unread_count`、当前页 `messages` 和 `next_cursor`。查询不会初始化角色或标记已读。
- 按邮件编号从新到旧排列。首页省略 `before`，后续页传上一页的 `next_cursor`，末页返回 `null`。每页默认 20 封，允许 1 至 100 封。无效游标、其他角色的游标或重复参数返回 422。已删除邮件不参与查询、阅读或领取。
- 每封邮件包含字符串 `mail_id`、`title`、`body`、`created_at`、`read_at`、`claimed_at`、`copper` 和 `items`。物品包含 `item_id`、`name` 和 `quantity`。超出 JavaScript 安全整数范围的金额和数量另附同名 `_text` 字段。
- `mail.read` 和 `mail.claim` 的 `payload` 只接受字符串 `mail_id`。首次阅读记录时间，重新展开已读邮件无需提交动作。页面在领取前展示全部附件并要求确认。服务端直接领取未读邮件的附件时同步标记已读。收件角色不匹配返回 404，重复阅读、无附件或已领取时的新领取请求返回 409。相同幂等键和请求体重试返回原结果。

#### 系统公告板

`GET /api/v1/game/<character_id>/board?limit=20&before=<游标>`

- 仅角色主人可读。单次查询同时校验归属并读取当前位置和状态版本。尚未初始化的角色按营地、版本 1 查询，不创建冒险状态或钱包。
- 返回 `state_version`、`notices` 和 `next_cursor`。每条包含 `notice_id`、`title`、`body`、`location_id`、`published_at`、`expires_at`。服务端先按地点和有效期筛选，再按发布时间和公告 ID 降序排列。
- 每页默认 20 条，允许 1 至 100 条。首页省略 `before`，后续页传上页的 `next_cursor`，末页返回 `null`。重复、未知参数及当前不可见的游标均返回 422。公告下架或到期导致游标失效时，页面自动重新读取首页。
- 只读接口不接受客户端指定地点、当前时间或公告内容。展开和收起正文无需请求，不写入游戏日志、幂等记录或浏览器存档。

#### 单人 NPC 战斗

`GET /api/v1/game/<character_id>/battle`

- 仅角色主人可读，不接受查询参数。返回 `state_version`、当前最近战斗 `battle` 和当前位置可发起的 `encounters`。查询不会初始化冒险状态。
- 未开始战斗的对手从 `game_catalog.BATTLE_ENCOUNTERS` 生成，返回 `encounter_id`、`encounter_version`、名称、生命值、护甲和基础伤害骰。正式目录默认留空。
- `battle.start` 只接受 `encounter_id` 和 `encounter_version`。开战时保存对手版本、双方生命、护甲、攻击加值、伤害骰和抗性，后续不再读取目录中的战斗数值。
- `battle.attack` 只接受 `battle_id` 和 `battle_version`。服务端检查角色归属、地点、状态版本、战斗版本和玩家回合，生成 d20 与伤害骰，随后在同一动作中结算 NPC 反击。自然 1 未命中，自然 20 命中，抗性将对应伤害减半并向下取整。
- 战斗每次请求递增角色状态版本和战斗版本，结果写入 `battle_events` 与冒险日志。胜负时原子更新结束状态并清除 `active_battle_id`。当前首个子功能不发放战利品、经验或货币，也不开放法术、移动和多人战斗。

### 8.3 动作入口

`POST /api/v1/game/<character_id>/actions`

Header：`Idempotency-Key: <随机 UUID>`。Body：

```json
{
  "action": "exploration.start",
  "expected_state_version": 3,
  "payload": {"location_id": "river"}
}
```

建议初期动作名：

- `exploration.start`
- `rest.start`，payload 含 `kind: short|long` 和可选休息地点 ID
- `travel.move`，页面提交 `destination_id` 和所选路线的 `travel_version`
- 阶段 2 增加 `inventory.move`、`inventory.use`、`inventory.drop`、`inventory.sort`、`equipment.equip`、`equipment.unequip`、`shop.buy`、`bank.deposit`、`bank.withdraw`、`income.start`、`craft.start`、`currency.exchange`
- 阶段 3 已接入 `quest.accept`、`quest.claim`、`mail.read`、`mail.claim`。
- 阶段 4 已接入 `battle.start`、`battle.attack`。

成功响应返回动作结果、最新状态版本、必要的状态变化和日志。错误响应返回稳定错误码。不要要求客户端发送一份完整状态对象回写。

### 8.4 统一响应格式

成功：

```json
{"ok": true, "result": {}, "state_version": 4, "logs": []}
```

失败：

```json
{"ok": false, "error": {"code": "INSUFFICIENT_FUNDS", "message": "钱币不足", "fields": []}}
```

保持现有 API 兼容性。可以逐步统一新 API，不要求同一提交改写全部旧角色接口。

### 8.5 并发、事务和重试

动作处理顺序：

1. 验证 JSON、字段类型、动作白名单和 key 长度。
2. 计算规范化请求 hash。
3. 以 `BEGIN IMMEDIATE` 开启 SQLite 写事务。
4. 查询幂等记录。有匹配记录立即回放，有冲突返回 409。
5. 查询角色所有权和 `game_states`。
6. 比较 `expected_state_version`。不一致返回 `STATE_VERSION_CONFLICT` 409，并让客户端重新取状态。
7. 在服务端校验前置条件和目录 ID，运行结算。
8. 写所有资产、状态、经验、日志和账本记录，递增版本。
9. 保存幂等响应并提交。

所有修改型动作要求 `expected_state_version`。对于轻量的纯读操作不要求。不要在事务外先扣款再单独写奖励。随机结果应在事务中生成并将结果写入幂等响应，重放时不得重新抽取。

## 9. 状态与领域规则

### 9.1 初始化和权威状态

首次状态初始化采用当前角色保存的等级、经验和派生 HP。初始位置、启动物品、初始货币、受伤和时段必须由明确的服务端配置定义。现在浏览器脚本有 4 金 12 银 30 铜等演示值，设计文档不将其认定为正式发放规则。建议在 P0 用清晰标记的演示配置提供固定初始状态，避免直接上线随机/任意赠送。`ensure_game_state()` 应幂等且并发安全。

### 9.2 探索

定义地点访问条件、风险、探索动作耗时、内容表和奖励范围。客户端只传地点或探索区域 ID。服务端验证当前地点、解锁条件、角色状态和冷却，再进行技能检定或受控随机抽取。

每次探索动作应在单事务内产生：

- 结果类型及安全的展示文本/模板参数。
- HP 或状态变化（如适用）。
- 物品/钱币/经验奖励。
- 对任务目标的进度事件。
- 探索度与世界解锁变化。
- 日志和状态版本。

返回值不得允许客户端重放奖励。随机数源应能在单测中注入固定 seed/结果。探索概率属于游戏平衡配置，需内容方确定后才能固定，不要照抄演示数组的均匀概率。

#### 阶段 2 的探索物品奖励

- `EXPLORATION_ITEM_REWARDS` 按 `(location_id, result_id)` 匹配已抽取的结果，无需额外抽取。每个匹配项配置一个目录内的 `item_id` 和正整数 `quantity`。默认空表，未匹配时保留原有响应。
- 服务端为本次结算生成事件 ID。物品发放记录的 `action_event_id` 与冒险日志的 `event_id` 相同。背包、发放记录、经验、HP、伤势、状态版本、日志和幂等响应在同一事务内提交，任一环节失败时全部回滚。
- 有掉落时，`result.item_reward` 和 `logs[].detail.item_reward` 返回 `item_id`、`name`、`stack_id`、`quantity_granted` 和 `quantity_after`。超出 JavaScript 安全整数范围的数量另带对应的 `_text` 字段。消息包含物品名称及本次发放数量。

#### 阶段 2 的探索货币奖励

- `EXPLORATION_CURRENCY_REWARDS` 按 `(location_id, result_id)` 匹配已抽取的结果。每个匹配项只配置正整数 `delta_copper`，默认空表，未匹配时保留原有响应。
- 服务端使用探索动作的事件 ID 写入货币账本。钱包、账本、经验、HP、伤势、状态版本、日志和幂等响应在同一事务内提交，任一环节失败时全部回滚。
- 有奖励时，`result.currency_reward` 和 `logs[].detail.currency_reward` 返回 `delta_copper` 与 `balance_after`。超出 JavaScript 安全整数范围的值另带对应的 `_text` 字段。客户端不能提交金额或账本原因。

### 9.3 休息

前端当前规则为短休恢复最大 HP 的 25%、长休恢复全 HP 并减少 1 伤势。此为演示行为，需要明确是否保留。实施时将正式规则放入服务端配置并测试边界。服务端负责位置资格、时间、费用、是否可休息、HP 上限和伤势上限。长休过程若立即完成，单请求原子结算即可。若需要跨时间等待，再引入 session 与完成任务机制。

### 9.4 旅行

服务端验证起点到目的地存在路线、地点解锁、最低等级、货币/物资和当前活动状态。成功后更新位置、消耗成本、推进时间和写日志。前端保留确认对话框，但确认后发动作请求。旅行中的探索进度按具体规则保留或清除，不能让前端决定。

当前页面按角色版本读取路线，与结算共用服务端配置。路线版本绑定起点、目的地、名称、地区、最低等级、旅费、耗时和出发及抵达时段。确认前条件变化时，服务端返回 409 `TRAVEL_ROUTE_CHANGED`，页面刷新路线并等待重新确认。路线已撤销或目的地已移除时同样拒绝出发。角色版本冲突时重新同步状态。旧客户端可仅传 `destination_id`，此时按提交时的配置结算，不校验预览版本。客户端不能指定费用或抵达时段。

### 9.5 物品、背包、银行和装备

物品操作传物品实例/堆叠 ID 和数量，必须校验归属、数量、可堆叠性、绑定、容量与负重。操作以整数正数为限，拒绝 0、负数和超量。

- 使用物品：验证效果、目标和可用性，再原子消耗和应用效果。
- 存取银行：同一事务移动数量，检查双方容量及禁止存放类别。
- 丢弃/出售：需与客户端确认语义，服务端计算货币。
- 装备：验证装备槽、职业熟练和冲突，更新装备后重算角色派生值。HP 最大值变化按项目规则保持当前生命值，不得静默给满血。
- 排序：排序影响展示，不必改变资产事实。可以返回排序视图或持久化 slot index。

原版页面展示背包容量、重量、绑定和耐久，本项目演示尚无这些字段。按阶段引入，首版至少支持数量、容器和物品定义。耐久、绑定、堆叠限制需先定义内容模型。

### 9.6 货币、店铺、收入和工坊

货币以最小单位整型保存，不用浮点。商品 ID、价格、限购、地点、库存和折扣由服务端目录/规则决定。购买必须校验地点、库存、容量和余额，扣款与发物同事务。制作先校验配方、材料、职业/工坊条件、耗时和费用，再原子消耗材料并发放产物。收入活动由服务端进行技能检定，不能让客户端提交 DC 成败或报酬。训练若改变规则属性或熟练状态，应定义成长点数、资格和费用，再进入正式阶段。

任何余额变化都写货币账本。每个业务 event ID 唯一，避免重放重复扣款/发放。建立定期对账测试，保证余额等于初始/流水累计。

### 9.7 经验与升级

继续使用 `progression_service.award_experience()`，只由可信服务端动作调用。任务、探索、战斗结算都不可接收客户端给出的 XP 数值。奖励事件增加唯一 ID，防止同一个事件发奖两次。

目前规则上限默认 3 级，经验封顶和 1–12 级门槛已有代码。升级涉及职业选项、HP、专长或子职业时，应在任务阶段定义用户选择流程和服务端校验。初期不得在 XP 增加后只改 `characters.level` 而不补齐升级选择。每次 XP 结算事务中同步更新角色表、派生数据和游戏版本。

### 9.8 任务与目标

任务定义包含稳定 ID、内容版本、接取条件、目标列表、奖励定义、失败/过期规则。实例状态建议为 `available`、`active`、`complete`、`claimed`、`failed`。探索、战斗和物品动作发出领域事件，任务服务订阅/处理这些事件并递增目标进度。领奖条件在服务器判定，奖励与 `claimed` 状态同事务，唯一约束 `(character_id, quest_id, reward_version)`。

任务物品触发可作为后续扩展。需定义物品是消耗、保留还是仅要求持有。

首版支持指定地点的探索次数目标和一次性铜币奖励。状态依次为 `available → active → complete → claimed`。可接取状态由目录与角色条件计算。接取时保存任务定义版本、文案、目标和奖励，后续任务目录改版或下架不改变这些内容。每个角色对同一任务 ID 只保留一份实例，目录升级不会产生新的领奖资格。

仅接取后在目标地点成功结算的 `exploration.start` 推进进度。同次探索可推进多个匹配目标，每个目标最多增加一次，达到所需次数后停止。全部目标达标才可领取。进度与探索结算共用一次状态版本更新，日志明细在有进展时附带 `quest_progress`。领取动作将实例更新、钱包入账、账本、日志及幂等响应放在同一事务中，`claim_event_id` 对应账本和日志事件。接取和领奖均不推进时段。

### 9.9 日志、邮件、公告板和组织

日志服务端保存游戏事实和结果。支持分页/游标，避免每次拉取全部历史。消息正文不要由客户端提交。邮件阅读状态可作为角色私有状态保存，奖励附件采用单独领取字段并具备幂等性。

首版只支持服务端投递的系统邮件。可信业务在写事务内调用 `mail_service.deliver_mail()`，按角色和投递编号去重。同一投递重复执行返回原邮件编号，内容不同则拒绝。首次初始化冒险状态按 `INITIAL_MAIL` 配置投递，已初始化角色不会补发。浏览器中的旧演示邮件不导入。

附件以整封邮件为单位领取。服务端在同一事务内更新领取状态、写入钱包及账本、发放各组物品、递增角色状态版本并保存日志和幂等响应。领取事件编号与账本、日志一致，物品发放事件在编号后附加序号。背包容量不足、超重、余额或堆叠溢出、日志写入失败时整笔回滚。阅读和领取不推进时段。

系统公告板只展示服务端目录中已审核的纯文本。正式目录默认留空。公告 ID 为 1 至 128 个英文字母、数字、下划线或连字符。标题和正文分别最多 128、4000 个字符。每条必须显式指定 `location_id`，填 `None` 表示全境，填已配置的地点 ID 表示仅当地可见。缺少范围、地点无效或其他配置错误的条目会被跳过，并在服务端记录错误。

发布时间和截止时间使用 UTC 格式 `YYYY-MM-DDTHH:MM:SSZ`。从 `published_at` 起可见，到 `expires_at` 时隐藏。截止时间可填 `None` 表示长期有效。移除目录条目即可下架。每次打开、刷新或翻页时由服务端重新判断，已打开的页面不会实时推送。页面按本地时区显示时间。

玩家发帖、回复、删除和相关费用尚未开放。开放前需确认公开范围、发帖成本、过期、审核、删除权限和内容安全规则。组织系统需明确声望来源、等级和商店奖励。

### 9.10 战斗和战术

作为阶段 4 独立子系统设计。建议 `battle_sessions` 保存状态、地点、回合、轮到谁和版本，`battle_participants` 保存角色/敌人生命与状态，`battle_events` 保存不可变行动事件。客户端提交攻击、施法、移动等意图，服务端验证行动经济、射程、资源、目标和回合，生成骰点并记录机制明细。

战术页保存玩家配置（优先级、触发条件和允许动作），由战斗服务解释。不得将客户端的战术结果视为可信结算。先实现单人对 NPC 战斗，再考虑多人同步。战报从 battle events 派生。

战报通过 `GET /api/v1/game/{character_id}/battle/{battle_id}/report?limit=20&before={version}` 只读读取。服务端先校验角色所有权和战斗归属，再按事件版本倒序分页。`before` 必须指向该战斗中已存在的事件版本，后续只读更早版本，因此新事件追加不会改变已经取得的翻页锚点。每条记录返回动作类型、服务端结算明细和创建时间，不返回幂等请求编号。默认每页 20 条，允许 1 至 100 条，不需要新增迁移。

### 9.11 竞技场和组队

队伍最多 4 人（含队长），角色同一时间只能加入一支活动队伍。队长可以邀请角色，角色也可凭队伍 ID 申请加入。邀请和申请由接收方或队长处理。队员可离队，队长离队时解散队伍。组队任务由队长凭背包中的任务道具开始，开始时锁定全体队员名单，任务进行期间不能加入。任务完成前离队的角色保留在任务历史名单中，但之后的探索不计入共享进度，且没有奖励资格；其他未离队队员继续任务。任务已完成后再离队不会撤销已获得的领奖资格。没有任何留队参与者时任务自动取消。

组队 API 使用 `GET /api/v1/game/{character_id}/party` 读取当前队伍、本人可处理的待办请求、可开始的组队任务及本人有资格处理的进行中或待领奖任务。`GET /api/v1/game/{character_id}/party/lookup/{party_id}` 仅返回队长名、队伍人数、队伍版本和是否已锁定加入，用于提交申请前预览，不公开完整成员列表。`POST /api/v1/game/{character_id}/party/actions` 支持 `party.create`、`party.invite`、`party.apply`、`party.request.accept`、`party.request.reject`、`party.leave`、`party.quest.start` 和 `party.quest.cancel`。普通动作校验角色所有权、CSRF、幂等键和 `expected_party_version`。个人领奖使用游戏动作 `party.quest.claim`，继续沿用角色状态版本与游戏动作幂等。所有跨角色写入在 SQLite 写事务中串行处理，队伍版本冲突时要求客户端刷新。成员表唯一约束确保角色不能同时在多队，数据库触发器和事务校验共同限制人数不超过 4。

当前没有公开角色目录或好友系统，邀请暂以角色 ID 定位，角色页组队入口会显示本角色 ID 供玩家分享。待处理请求本身不预留队伍席位，接受时重新检查容量。角色创建队伍或成功加入其他队伍后，会取消该角色其他未处理的邀请或申请。队长解散队伍时会取消该队全部待处理请求。任务配置集中在 `PARTY_QUEST_DEFINITIONS`，必须绑定目录中类型为“任务物品”的道具、地点目标、奖励和内容版本。任务开始时复制任务条款及成员名单到任务实例。每个未离队成员的一次成功服务端探索为每个匹配目标贡献一次共享进度，事件 ID 在任务内去重。完成后每个仍有奖励资格的角色可单独领取固定配置奖励，个人领奖写入唯一货币事件并与角色钱包原子结算。失败、取消和无人留队取消均不可领奖。任务道具目前只作为开始资格，不消耗，这一选择需要在正式物品规则确认时复核。正式任务目录为空，不启用演示掉落或奖励。竞技场仍未开放。

## 10. 安全与可靠性

- 所有游戏端点需要登录、角色所有权检查和 CSRF 防护。
- 参数使用严格 schema 校验，数量、字符串长度、枚举和对象深度设上限。
- 目录 ID 白名单校验，不能用客户端价格、效果、结果文本或实体数据。
- SQL 全部参数化。渲染文本经过 HTML escape，日志正文不得插入不可信 HTML。
- 防重放使用幂等键和业务唯一约束两层保护。
- 状态版本控制避免并行标签页互相覆盖。
- 设置 SQLite busy timeout，适当启用 WAL。避免长事务和事务内网络访问。
- 日志记录 request ID、用户 ID、角色 ID、action、结果码和耗时，不记录密码、session cookie、CSRF token。
- 资源写入留审计记录。管理/测试重置接口不得在生产暴露给普通用户。
- 错误对外简洁，对内记录异常堆栈。内部错误不返回 SQL 或绝对路径。
- 设计最大日志保留/归档策略，不能在早期以频繁全表加载拖慢状态请求。

## 11. 错误码建议

| HTTP | 错误码 | 用途 |
|---|---|---|
| 400 | `INVALID_JSON` | JSON 无效或结构错误 |
| 401 | `AUTH_REQUIRED` | 未登录 |
| 403 | `CSRF_FAILED` | CSRF 校验失败 |
| 404 | `CHARACTER_NOT_FOUND` | 角色不存在或不属于当前用户 |
| 404 | `CONTENT_NOT_FOUND` | 地点/物品/配方等目录 ID 无效 |
| 409 | `STATE_VERSION_CONFLICT` | 状态版本已变化 |
| 409 | `IDEMPOTENCY_KEY_REUSED` | 同 key 不同请求体 |
| 409 | `ACTION_NOT_ALLOWED` | 当前状态不允许动作 |
| 422 | `VALIDATION_FAILED` | 字段校验失败 |
| 422 | `INSUFFICIENT_FUNDS` | 钱币不足 |
| 422 | `INSUFFICIENT_ITEMS` | 材料或物品不足 |
| 422 | `CAPACITY_EXCEEDED` | 容量/负重限制 |
| 429 | `RATE_LIMITED` | 频率限制（部署环境支持时） |
| 500 | `INTERNAL_ERROR` | 未预期服务端错误 |

## 12. 前端改造策略

1. 先封装 `apiRequest()`、错误解析、CSRF header、超时与重试策略。仅网络失败且带同一 idempotency key 时可安全重试。
2. 游戏初始化时请求 state API，使用返回状态替换本地经济和冒险事实。渲染函数继续使用统一前端 view model。
3. 每个动作生成 UUID，携带当前 `state_version`。提交期间禁用对应按钮，成功后应用服务器返回的状态片段/日志。
4. 收到 `STATE_VERSION_CONFLICT` 时重新拉取完整状态并向用户提示数据已同步，不自动重发有状态动作。
5. `localStorage` 仅保留 UI 偏好。停止读取或写入旧演示存档。提供一次性清理旧 key 的兼容逻辑，但不得把旧值上传覆盖服务端状态。
6. 按 P0、P1、P2 页面分批切换。每个已接服务端动作删除原有本地结算函数，避免双写。
7. 游戏数据从 `game-data.js` 迁移到服务端内容目录。前端可缓存只读目录，但动作校验和结算始终在服务器。
8. 处理中间态、空态、服务错误、重试、过期页面和退出登录。

## 13. 测试策略

### 13.1 单元测试

- 状态初始化幂等、HP 边界、伤势边界、货币换算。
- 探索随机结果注入、掉落概率边界、奖励一次性发放。
- 休息和旅行的前置条件及状态变化。
- 物品堆叠、数量转移、容量、装备校验与派生重算。
- 店铺、工坊、收入的费用和原子结算。
- 任务目标事件、状态迁移、奖励唯一性。
- 错误码与 field errors。

### 13.2 API 集成测试

- 未登录、非 owner、CSRF 错误不可操作。
- 正确请求、错误输入、未知 action、未知内容 ID。
- 幂等重放返回相同结果且不重复改变数据库。
- 同 key 不同 body 返回 409。
- 旧 state version 返回 409。
- 多个请求竞争购买/领奖/存取时不会超扣或重复发奖。
- 每次失败后检查没有半完成写入。
- 数据库迁移从旧 schema 升级，数据与角色栏位保持完整。

### 13.3 前端与端到端

- 所有冒险按钮在服务端错误时保留可信视图，不出现假成功。
- 刷新页面和跨浏览器重新登录后状态一致。
- 多标签并行操作触发版本冲突并恢复。
- localStorage 被篡改不影响服务端数值。
- 日志游标分页、筛选和重复响应行为正确。

继续运行现有 `python -m unittest discover -s tests -v`，避免冒险 API 改坏建角规则。建议新增测试文件按领域拆分。

## 14. 分阶段实施与验收

### 阶段 0：基础设施与权威状态

交付进度：进行中。

- [x] `game_states` 表与首次状态初始化。
- [x] 状态查询 API：`GET /api/v1/game/<character_id>/state`。
- [x] 查询要求登录并校验角色 owner。
- [x] 编号迁移记录机制。
- [x] 游戏动作 API、CSRF 防护、统一错误响应、幂等表与写操作版本递增。

验收进度：

- [x] 现有 67 项测试通过。
- [x] 首次读取创建状态，重复读取返回相同状态。
- [x] 并发初始化及未登录、非 owner 的接口拒绝行为已有自动化测试；SQLite 写锁等待时间显式设为 5 秒。
- [x] 动作幂等重放、冲突 key 与状态版本写入验收。

### 阶段 1：单人核心闭环

交付：探索、短休/长休、旅行、日志、HP、伤势、地点、时间、经验服务端结算。前端切换这几项，不再从演示 localStorage 读取事实数据。

当前进度：

- [x] 短休和长休服务端结算。
- [x] 旅行服务端结算。
- [x] HP、伤势、地点、时间和日志随动作事务持久化。
- [x] 探索服务端结算，结果抽取、经验、伤势、HP、日志和版本更新在同一事务内完成。
- [x] 前端切换到服务端冒险状态和动作接口；探索、休息、旅行和战术设置通过动作 API 提交，浏览器本地仅保存界面偏好。

前端验收记录（2026-12-24）：`node --check static/game.js` 通过，后端完整测试集 64 项通过。已检查本地服务可访问，但当前只显示登录页，因此尚未在浏览器登录真实角色执行端到端动作；该步骤留给用户在自己的角色上验证。

探索动作使用 `exploration.start`，客户端只提交当前地点 ID。阶段 2 已接入可配置的物品和货币奖励，正式掉落表待确认。经验、伤害、伤势和结果权重目前是 `game_catalog.py` 中的临时配置，待产品规则确认后调整。随机源可在测试中注入，生产环境使用安全随机源。

验收：

- 不可通过请求体伪造奖励、HP 上限或目的地解锁。
- 每个动作成功后刷新页面仍一致。
- 探索结果、日志、奖励和任务事件（即使任务尚未启用）事务一致。
- 休息和旅行的非法条件返回明确错误，未产生部分写入。
- 网络重试只结算一次。

### 阶段 2：资产与经济

交付：物品/容器、银行、货币账本、装备、商店、收入、工坊和兑换。

当前进度：

- [x] 背包堆叠表与状态读取，数量必须为正数。
- [x] 背包查询支持只读游标分页。冒险页按需加载背包和铜币，支持刷新、失败重试及状态版本变化后重新读取。
- [x] 背包排序由服务端校验完整堆叠集合后持久化，并纳入幂等动作、状态版本和日志事务。
- [x] 背包面板支持按类别和名称、按数量降序整理。页面读取同一版本的剩余分页后向 `inventory.sort` 提交完整的 `payload.stack_ids`。顺序未变化时不提交，版本冲突时刷新背包。排序请求沿用应用的 128 KiB 请求体上限，超限时保留原顺序并提示用户。
- [x] 钱包与货币账本迁移，冒险状态返回铜币整数余额。
- [x] 事务内货币变更服务支持正负整数、资金不足校验和事件幂等。探索奖励与商店扣款等动作复用同一账本。
- [x] 货币流水按角色所有权提供只读游标分页接口，使用事务序号保证同时间戳记录的顺序稳定。
- [x] 增加只读货币对账工具，在一致事务快照中校验流水余额链、钱包最终余额和孤立流水。
- [x] 增加只读数据库审计命令，检查 SQLite 完整性、外键引用、JSON 可解析性和货币一致性。
- [x] 可信物品发放事务服务支持堆叠合并、metadata 区分和业务事件幂等。
- [x] `inventory.drop` 支持服务端校验的部分丢弃和整堆删除，写入状态版本与日志并支持幂等重放。
- [x] 背包面板支持按数量或整组丢弃。确认前显示剩余数量和不可撤销提示，状态版本变化时取消旧确认。服务端在日志中记录物品名称或原 ID 和实际丢弃数量，丢弃不发放货币。
- [x] 背包支持预览并确认使用一件恢复生命的物品。服务端在同一事务中扣减物品、更新生命值和版本、记录日志与幂等结果。版本变化需重新确认，正式物品效果待定。
- [x] 只读物品展示目录提供版本、名称和类别，背包显示服务端文案并兼容未收录的物品 ID。
- [x] 探索可按地点及结果配置物品奖励，支持入包、日志追溯、并发版本校验、重试和事务回滚。默认未启用正式掉落。
- [x] 探索可按地点及结果配置货币奖励，支持钱包、账本、日志追溯、并发版本校验、重试和事务回滚。默认未启用正式奖励。
- [x] 银行存取复用容器堆叠，支持地点和堆叠容量配置、同质堆叠合并、状态版本、日志和幂等重放。正式银行地点、重量和容量规则待确认。
- [x] 冒险页“银行”按需读取银行和分页背包，支持按数量或整组存取、刷新和失败重试。两个容器版本一致后才显示可操作列表，版本冲突时重新同步，不自动重发存取动作。
- [x] **护甲和盾牌的穿戴与卸下**。背包支持 `equipment.equip` 和 `equipment.unequip`。服务端校验角色归属、槽位和训练，重算护甲等级，保留当前与临时生命值。升级后装备继续生效。已装备的一件不能丢弃、存入银行、使用或用于制作。
- [x] **商店购买确认**。店铺显示单价、数量、合计和预计余额，余额不足时提示差额。商品或成交单价变化后拒绝旧确认，刷新目录并等待玩家重新确认。结算时再次校验库存、限购、背包容量与余额。
- [x] **工坊制作确认**。确认框显示材料、产出、费用、预计余额和时段变化。配方变化后拒绝旧确认并刷新目录。服务端校验制作资格、背包可用材料、余额和产物容量，原子结算并支持幂等重放。
- [x] **收入活动确认**。工作列表和确认框展示所需技能、当前角色的成功率、成功报酬和耗时。条件变化后拒绝旧确认并刷新列表。服务端负责掷骰，成功才入账，按活动配置推进时段，重试不会重复检定或发放报酬。
- [x] **货币兑换确认**。店铺实时预览可换数量和兑换后的金、银、铜币数量。汇率变化后拒绝旧确认并刷新面额。服务端只允许整枚兑换，钱包总额和时段保持不变，重试只结算一次。
- [x] **初始资产一次性发放与核对**。首次创建冒险状态时按配置发放铜币和物品。背包可展开查看发放记录，花费、堆叠合并或丢弃不改变原始发放数量。已初始化角色不会因配置变化补发。
- [x] **背包和银行的容量与负重显示**。两个容器分别显示已用组数、负重和对应上限，满额或超限时提示。背包负重包含尚未加载的分页，存取后同步更新两边的数值。
- [x] **旅行费用确认**。旅行列表按当前地点显示直达路线、等级要求、旅费、预计余额、耗时和抵达时段。余额不足时显示差额。条件变化后需重新确认，同一次旅行重试不会重复扣款。
- [ ] 正式初始资产的种类和数量、物品来源、银行访问地点和正式物品目录待确认，暂不从旧浏览器演示数据导入。

#### 装备穿戴和卸下

2026-12-28 已通过逻辑测试，等待用户验证。迁移 `008_equipment_and_economy` 新增装备、购买记录和钱包面额表。已在临时库验证从 007 升级和重复初始化，未操作实际存档。

在后端目录运行下面的单项测试，无需启动服务。

```powershell
.\venv\Scripts\python.exe -B -m unittest tests.test_equipment_economy.EquipmentEconomyTest.test_equipment_training_current_hp_level_up_and_removal -v
```

正式装备目录默认关闭，普通角色不会自动收到测试装备。如需页面验证，请使用独立测试库，在 `game_catalog.py` 末尾临时加入以下配置。选择尚未初始化冒险状态、敏捷 14 且选择防御战斗风格的战士。验证后移除这段配置。

```python
from tests import economy_fixture as fixture
ITEM_CATALOG.update(fixture.ITEM_CATALOG)
EQUIPMENT_RULES.update(fixture.EQUIPMENT_RULES)
INITIAL_ASSETS["items"] = fixture.INITIAL_ASSETS["items"]
```

在背包依次穿戴测试链甲和盾牌，护甲等级应从 12 变为 17，再变为 19。刷新后装备仍在。全部卸下后护甲等级回到 12。穿脱本身不会恢复生命值。

全量 `python -B -m unittest discover -s tests -v` 通过 153 项。离线页面已通过模拟点击检查，未启动网络服务。

#### 本次验证 · 商店购买确认

2026-12-28 逻辑测试通过，等待用户验证。本次无需数据库迁移。正式商品仍默认关闭，收入、制作和兑换另待逐项验收。

`GET /api/v1/game/<character_id>/economy` 在每个商品上返回 `offer_version`，对应商品 ID、物品 ID、名称和折后单价。冒险页向 `shop.buy` 提交 `offer_id`、`quantity` 和 `offer_version`。服务端自行定价，版本不符返回 409 `SHOP_OFFER_CHANGED`，不扣款、不发货。旧客户端仍可只传商品 ID 和数量，按结算时的服务端价格成交。

在后端目录可单独验证改价、换货、库存变化、重复提交和大额整数精度。

```powershell
.\venv\Scripts\python.exe -B -m unittest tests.test_equipment_economy -k shop_confirmation -v
```

页面验证可在独立测试库的 `game_catalog.py` 末尾临时加入以下配置，验证后移除。

```python
from tests import economy_fixture as fixture
SHOP_OFFERS.update(fixture.SHOP_OFFERS)
INITIAL_ASSETS["copper"] = fixture.INITIAL_ASSETS["copper"]
```

用尚未初始化冒险状态的角色进入营地店铺。初始余额为 125 铜币，选择 2 件银质碎片，确认框应显示单价 5、合计 10、预计剩余 115 铜币。取消后余额不变。确认后背包增加 2 件，余额为 115 铜币，还可买 1 件。

全量 `python -B -m unittest discover -s tests -v` 通过 156 项。离线页面模拟了取消、确认前改价、拒绝旧确认、刷新目录及按新价购买，未启动服务。

#### 本次验证 · 工坊制作确认

2026-12-28 逻辑测试通过，等待用户验证。无需数据库迁移，正式配方仍默认关闭。

工坊目录为每个配方返回 `recipe_version`，对应材料、产出、费用和是否推进时段。冒险页向 `craft.start` 提交 `recipe_id` 和 `recipe_version`。配方条款变化时返回 409 `CRAFT_RECIPE_CHANGED`，保持材料、余额和时段不变。页面刷新目录后，由玩家重新确认。旧客户端仍可只传 `recipe_id`，按提交时的服务端配方结算。

在后端目录运行专项测试，无需启动服务。

```powershell
.\venv\Scripts\python.exe -B -m unittest tests.test_equipment_economy -k craft_confirmation -v
```

页面验收可在独立测试库中使用测试配置。临时在 `game_catalog.py` 末尾加入以下内容，验收后移除。

```python
from tests import economy_fixture as fixture
CRAFT_RECIPES.update(fixture.CRAFT_RECIPES)
INITIAL_ASSETS.update(copper=125, items={"silver-scrap": 2})
```

用尚未初始化冒险状态的 1 级战士进入营地工坊。确认框应显示消耗 2 枚银质碎片和 3 铜币，制作 1 瓶治疗药水，预计剩余 122 铜币，并推进一个时段。取消后材料、余额和时段均不变。确认后检查背包、余额、时段和制作日志，再次制作应提示材料不足。

全量逻辑测试通过 158 项。离线页面验证了取消、拒绝旧配方、刷新、按新配方确认和余额不足提示。测试使用临时数据库，未启动服务。

#### 本次验证 · 收入活动确认

2026-12-29 逻辑测试通过，等待用户验证。无需数据库迁移，正式收入活动仍默认关闭。

`GET /api/v1/game/<character_id>/economy` 的每项工作新增 `success_percent` 和 `activity_version`。服务端按 d20 点数加角色技能加值大于等于难度的规则计算成功率。读取目录不掷骰。页面向 `income.start` 只提交 `activity_id` 和 `activity_version` 作为动作参数。

工作名称、技能、角色技能加值、难度、报酬或耗时发生变化时，旧确认返回 409 `INCOME_ACTIVITY_CHANGED`。本次不掷骰、不推进时段、不写日志或账本。页面刷新工作列表，等待玩家重新确认。旧客户端仍可只传 `activity_id`，按提交时的服务端规则结算。

在后端目录运行 5 项专项测试，无需启动服务。

```powershell
.\venv\Scripts\python.exe -B -m unittest tests.test_equipment_economy -k income_confirmation -v
```

页面验收可使用独立测试库。在 `game_catalog.py` 末尾临时加入以下测试配置，验收后移除。

```python
from tests import economy_fixture as fixture
INCOME_ACTIVITIES.update(fixture.INCOME_ACTIVITIES)
INITIAL_ASSETS["copper"] = fixture.INITIAL_ASSETS["copper"]
```

1. 用尚未初始化冒险状态、察觉加值为 +2 的角色进入营地，打开“赚取收入”。“营地值守”应显示察觉检定、成功率 55%、成功报酬 8 铜币和耗时 1 个时段。
2. 点击“开始工作”后取消，余额应保持 125 铜币，时段和日志不变。
3. 重新确认一次。打开冒险日志的“机制明细”，核对骰点和难度 12。掷出 10 至 20 点时余额应为 133 铜币，掷出 1 至 9 点时余额应为 125 铜币。两种结果都应推进一个时段，新增一条日志。

全量逻辑测试通过 163 项，覆盖全部 20 种骰点、规则变更、并发确认、幂等重放和事务回滚。离线页面验证了取消、拒绝旧确认、重新确认、成败结算、响应丢失后重试、角色版本冲突和移动端大额报酬显示。测试使用临时数据库，未启动服务。

#### 本次验证 · 货币兑换确认

2026-12-29 逻辑测试通过，等待用户验证。沿用店铺的“兑换钱币”入口，无需数据库迁移。正式汇率仍默认关闭。

配置有效汇率后，`GET /api/v1/game/<character_id>/economy` 返回 `rates`、`exchange_version` 和按同一汇率计算的 `exchange_wallet`。页面只向 `currency.exchange` 提交 `from_unit`、`to_unit`、`quantity` 和 `exchange_version` 作为动作参数。旧客户端可以省略版本，按提交时的服务端汇率结算。

汇率变化时，旧确认返回 409 `EXCHANGE_RATES_CHANGED`。本次不写面额、日志或动作记录。页面刷新当前汇率和各币种数量，等待重新确认。成功兑换只改变面额，角色版本加一，新增一条冒险日志。总额不变，不新增货币收支流水。

在后端目录运行 6 项兑换专项测试，无需启动服务。

```powershell
.\venv\Scripts\python.exe -B -m unittest tests.test_equipment_economy -k exchange -v
```

页面验收请使用独立测试库。在 `game_catalog.py` 末尾临时加入以下配置，验收后移除。无需配置商品。

```python
from tests import economy_fixture as fixture
EXCHANGE_RATES.update(fixture.EXCHANGE_RATES)
INITIAL_ASSETS["copper"] = fixture.INITIAL_ASSETS["copper"]
```

1. 用尚未初始化冒险状态的角色打开“店铺 → 兑换钱币”。初始持有 1 金币、2 银币、5 铜币，合计 125 铜币。
2. 选择将 1 枚金币换成银币。预览和确认框都应显示可换 10 枚银币，兑换后持有 0 金币、12 银币、5 铜币。取消后持有数量和日志不变。
3. 重新确认并刷新页面，核对各币种数量与预览一致，总额仍为 125 铜币，时段不变，新增一条兑换日志。
4. 选择将 1 枚银币换成金币。页面提示输入 10 的整数倍，兑换按钮不可用。改为 10 枚银币并确认，持有数量恢复到第 1 步。

全量逻辑测试通过 168 项，覆盖六种兑换方向、汇率变更、并发确认、幂等重放、事务回滚和 64 位整数边界。离线页面验证了取消、非法数量拦截、重新确认、响应丢失后重试、角色版本冲突和移动端大额兑换。测试使用临时数据库，未启动服务。

#### 本次验证 · 初始资产一次性发放与核对

2026-12-29 逻辑测试通过，等待用户验证。无需数据库迁移。正式 `INITIAL_ASSETS` 仍为空，未配置时不发放。

首次读取冒险状态或首次成功执行游戏动作时，服务端在创建 `game_states` 的同一事务内发放初始资产。配置无效、容量不足或首次动作失败时一并回滚，修复后可重新初始化。刷新、重试和并发请求不会重复发放。

角色主人读取 `GET /api/v1/game/<character_id>/inventory` 第一页时，如有初始发放记录，响应包含 `initial_assets.copper` 和 `initial_assets.items`。每项提供 `item_id`、`name` 和 `quantity`，超出 JavaScript 安全整数范围的数值另附 `copper_text` 或 `quantity_text`。金额和数量来自实际入账流水与物品发放事件。名称使用当前目录，已移除的物品显示原 ID。未发放或读取后续分页时省略此字段。读取背包本身不会触发发放。

在后端目录运行 8 项专项测试，无需启动服务。

```powershell
.\venv\Scripts\python.exe -B -m unittest tests.test_equipment_economy -k initial -v
```

页面验收请使用独立测试库。在 `game_catalog.py` 末尾临时加入以下测试配置，验收后移除。

```python
INITIAL_ASSETS.update(copper=125, items={"silver-scrap": 2, "trail-ration": 1})
```

1. 用尚未初始化冒险状态的角色进入冒险并打开背包。展开“初始资产发放记录”，应显示 125 铜币、银质碎片 × 2、旅途口粮 × 1。
2. 刷新背包和页面，核对余额和物品数量保持不变，记录只显示一份。
3. 用测试角色丢弃全部银质碎片，确认背包只剩旅途口粮，发放记录仍显示最初的两种物品和数量。
4. 移除测试配置后，原角色仍可核对发放记录。再用未初始化的角色进入冒险，背包应无发放记录。

全量逻辑测试通过 174 项，覆盖并发初始化、事务回滚、归属校验、历史记录、分页和大整数精度。离线页面验证了刷新、整组丢弃、空背包、翻页、读取失败后重试和移动端显示。测试使用临时数据库，未启动服务。

#### 本次验证 · 背包和银行的容量与负重显示

2026-12-29 逻辑测试通过，等待用户验证。无需数据库迁移。正式背包容量、重量和银行访问规则保持原配置，未设上限的项目不显示。

`GET /api/v1/game/<character_id>/inventory` 首页和 `GET /api/v1/game/<character_id>/bank` 在读取物品的同一事务中按配置返回 `capacity`。已用组数取自 `total_stacks`，上限为 `capacity.max_stacks`。配置负重上限后，`capacity.weight` 是整个容器内各物品单重乘以数量之和，`capacity.max_weight` 是上限。已装备物品仍在背包内，只计一次。大整数另附同名 `_text` 字段。

背包后续分页沿用首页的汇总。重量缺失或无效时，`weight` 为 `null`，页面提示“负重未知”，保留已有物品列表。服务端在物品进入容器前重新校验。组数已满时仍可合并同类、同属性的堆叠，合并后不得超重。

在后端目录运行 5 项专项测试，无需启动服务。

```powershell
.\venv\Scripts\python.exe -B -m unittest tests.test_equipment_economy -k capacity_summary -v
```

页面验收请使用独立测试库。在 `game_catalog.py` 末尾临时加入以下测试配置，验收后移除。

```python
INITIAL_ASSETS.update(items={"silver-scrap": 3, "trail-ration": 1})
ITEM_WEIGHTS.update({"silver-scrap": 2, "trail-ration": 2})
INVENTORY_RULES.update(max_stacks=2, max_weight=8)
BANK_RULES.update(access_location_ids={"camp"}, max_stacks=1, max_weight=4)
```

1. 用尚未初始化冒险状态的角色进入营地，打开背包。应显示容量 2 / 2 组、负重 8 / 8，两项均已满。
2. 打开银行，存入 1 枚银质碎片。背包负重降至 6 / 8，银行容量为 1 / 1 组、负重为 2 / 4。尝试存入旅途口粮应提示银行容量不足。
3. 再存入 1 枚银质碎片，应合并到已有堆叠，银行负重达到 4 / 4。尝试存入第 3 枚应提示超重，两边的数量和负重均不变。
4. 取出银行中的 2 枚银质碎片。背包恢复到第 1 步，银行容量为 0 / 1 组、负重为 0 / 4。刷新后数值保持一致。

全量逻辑测试通过 179 项。离线页面验证了存取、满格合并、超重拒绝、24 组物品分页和失败重试、缺失重量提示及移动端大整数显示。测试使用临时数据库，未启动服务。

#### 本次验证 · 旅行费用确认

2026-12-29 逻辑测试通过，等待用户验证。无需数据库迁移。默认旅费仍为 0 铜币，抵达后推进一个时段。正式路线、等级、旅费及时间规则待确认。

在后端目录运行 9 项旅行相关测试，其中 6 项为新增的确认测试。全量逻辑测试共 185 项，全部通过。测试使用临时数据库，未启动服务。

```powershell
.\venv\Scripts\python.exe -B -m unittest tests.test_equipment_economy tests.test_game_actions -k travel -v
```

页面验收请使用独立测试库。在 `game_catalog.py` 末尾临时加入以下配置，验收后移除。

```python
INITIAL_ASSETS.update(copper=12)
TRAVEL_RULES.update(cost_copper=7, advance_time=True)
```

1. 用尚未初始化冒险状态的 1 级角色进入营地，打开“旅行”。山脊断塔显示等级不足。寇托斯河谷显示旅费 7 铜币、预计剩余 5 铜币、耗时 30 分钟、预计入夜抵达。
2. 选择河谷并取消。余额仍为 12 铜币，角色仍在营地，时段和日志不变。
3. 再次选择河谷并确认。应返回冒险页，地点变为寇托斯河谷，时段为入夜，余额为 5 铜币。打开机制明细可核对旅费，刷新后只有一条旅行记录。
4. 再次打开“旅行”。列表不包含河谷，返回营地还差 2 铜币，无法提交。

离线页面另验证了改价后重新确认、角色版本变化、响应丢失后重试、路线查询失败后刷新、空列表、免费旅行和 320 像素宽度下的大额旅费显示。并发请求只扣款一次，模拟日志写入失败后扣款、位置与时段全部回滚。

验收：

- 任意数量不能为负，不能从其他角色或不存在的堆叠转移物品。
- 购买、制作、存取原子化且幂等。
- 账本余额对账一致。
- 装备变化后派生 AC 等数值服务端重算。
- 价格与效果无法通过客户端篡改。

### 阶段 3：任务和内容

交付：有版本的任务定义、实例、目标进度事件、奖励领取、邮件、公告板或组织中经确认的一个首批子模块。建议优先任务，再邮件。

- [x] **指定地点探索任务**。支持按地点和等级接取、累计探索进度、查看已完成任务、一次性领取铜币奖励。接取后沿用原版本的任务条件。
- [x] **邮件读取和附件领取**。角色私有收件箱支持分页、未读统计及阅读状态保存。铜币和物品附件一次性领取，失败时全部保留。
- [x] **只读系统公告板**。按角色所在地和服务端时间展示全境及当地公告，支持展开正文、刷新和分页。
- [ ] 首批正式任务内容、失败与过期、放弃与重接、物品目标及其他奖励规则待确认。

#### 本次验证 · 指定地点探索任务

2026-12-29 逻辑测试通过，等待用户验证。迁移 `009_exploration_quests` 仅新增任务相关表与索引。升级前备份 SQLite 文件，应用下次初始化时由 `init_db()` 自动迁移。已用临时库验证从 008 升级和重复初始化，原角色、钱包、日志和幂等记录保持一致。未启动服务，未改动实际存档。

在后端目录运行任务测试。专项测试自行隔离数据库，包含任务条件、同一角色并发领奖、事件去重、跨角色隔离、目录变更、余额溢出及事务回滚。

```powershell
.\venv\Scripts\python.exe -B -m unittest tests.test_quests -v
```

正式目录 `QUEST_DEFINITIONS` 默认留空。页面验收请使用独立测试库，在 `game_catalog.py` 末尾临时加入以下两行，验收后移除。

```python
from tests import quest_fixture
QUEST_DEFINITIONS.update(quest_fixture.QUEST_DEFINITIONS)
```

1. 使用在冒险者营地的 1 级新角色打开“任务”。“河谷勘察”要求在寇托斯河谷探索 2 次，奖励 15 铜币。取消接取后任务仍在“可接取”组。
2. 确认接取。任务移入“进行中”，进度为 0 / 2。在营地探索不会计数。点击“查看路线”，前往寇托斯河谷。仅抵达也不会增加进度。
3. 从任务页点击“去探索”，再点击“开始探索”。第一次结算后进度为 1 / 2，刷新或重新登录后保留。第二次结算后任务移入“待领奖”，此时奖励还未入账。
4. 取消领取并核对余额，再确认领取。余额应增加 15 铜币，任务移入“已领取”。刷新后不再显示领取按钮，日志仅有一次领奖记录。

后端全量 196 项测试通过，其中任务专项 10 项、迁移 4 项。离线页面另验证了任务下架后继续结算、旧确认失效、查询失败后刷新、领奖响应丢失后重试，以及 320 像素宽度下的大额奖励显示。

#### 本次验证 · 邮件读取和附件领取

逻辑测试通过，等待用户验证。迁移 `010_mail` 新增邮件和物品附件两张表及索引。升级前备份 SQLite 文件，下次应用初始化时由 `init_db()` 自动迁移。已用临时库验证从 009 升级及重复初始化，已接任务和原有角色状态保持不变。未启动服务，未改动实际存档。

在后端目录运行邮件专项测试，测试自行隔离数据库。

```powershell
.\venv\Scripts\python.exe -B -m unittest tests.test_mail -v
```

正式初始邮件目录默认留空。请使用独立测试库，在 `game_catalog.py` 末尾临时加入以下两行，验收后移除。

```python
from tests import mail_fixture
INITIAL_MAIL.update(mail_fixture.INITIAL_MAIL)
```

1. 使用尚未初始化冒险状态的新角色打开“邮箱”。应有 2 封未读邮件。刷新列表不改变未读数。
2. 阅读“营地简报”，未读数降为 1。该邮件没有领取按钮。收起并再次打开，未读数不变。
3. 阅读“旅途补给”，确认附件为 12 铜币、1 枚银质碎片和 2 份旅途口粮。点击“领取附件”后取消，余额与背包不变，附件仍待领取。
4. 再次确认领取。钱包增加 12 铜币，背包增加上述物品。刷新或重新登录，未读数仍为 0，邮件显示“附件已领取”，领取按钮消失。

后端全量 207 项测试通过，包含 10 项邮件测试和 5 项迁移测试。离线页面验证了上述流程、22 封邮件翻页、容量不足后重试、状态冲突、领取响应丢失后重试及 320 像素宽度下的大整数显示。正式邮件内容和投递时机待确认，暂未开放玩家发信和删除操作。

#### 本次验证 · 只读系统公告板

逻辑测试通过，等待用户验证。无需迁移，数据库版本仍为 `010_mail`。本轮仅使用临时数据库及 Flask 测试客户端，未启动服务，未改动实际存档。

在后端目录运行公告专项测试。测试会自行隔离数据库并固定时间，覆盖角色归属、有效期边界、配置校验、旅行后的可见范围、分页及只读约束。

```powershell
.\venv\Scripts\python.exe -B -m unittest tests.test_board -v
```

未配置公告时打开“公告板”应显示“暂无公告”。如需验证示例，请在独立测试环境的 `game_catalog.py` 末尾临时加入以下两行，验收后移除。

```python
from tests import board_fixture
BOARD_NOTICES.update(board_fixture.BOARD_NOTICES)
```

1. 使用位于冒险者营地的角色打开“公告板”。应依次显示本地的“营地夜巡”和全境的“旅途指南”。只有前者显示截止时间。
2. 展开“旅途指南”，确认正文分成两行。收起、刷新后检查角色余额、时段和冒险日志，均应保持不变。
3. 通过“旅行”前往寇托斯河谷，再打开公告板。应显示“渡口水情”和“旅途指南”，“营地夜巡”不再可见。
4. 将测试配置中“渡口水情”的 `expires_at` 设为 `2026-01-04T00:00:00Z`，重新加载配置并刷新。河谷应只剩“旅途指南”。

后端全量 215 项测试通过，其中公告板专项 8 项。离线页面验证了空列表、查询失败后重试、跨地点切换、22 条公告翻页、游标到期后自动回首页、跨标签页旅行后的状态同步、纯文本转义和 320 像素窄屏显示。复测了共用分页控件的邮箱阅读与附件领取。

验收：

- 同事件不会推进目标两次。
- 任务状态只按允许的状态机变化。
- 同一任务奖励不可领取两次。
- 目录升级后已进行任务可按定义版本继续结算。
- 邮件附件的领取与物品/货币入账在同一事务。
- 公告只展示当前角色所在地可见且处于有效期内的内容，查询不改变角色状态。

### 阶段 4：战斗和战术

交付：单人 PvE 战斗会话、NPC、掷骰、回合和动作校验、资源消耗、战斗日志、战术设置和战报。

- [x] **单人 NPC 基础攻击战斗**。支持服务端开战、普通攻击、NPC 反击、回合版本、胜负状态和战斗日志。正式对手目录默认关闭。
- [x] **战斗战报读取和分页**。按需从不可变战斗事件派生战报，校验角色和战斗归属，支持稳定的版本游标分页，并在战术页展示骰点、命中、伤害和反击。

验收：

- 客户端不能提交最终命中、伤害和战利品数值。
- 仅当前回合有效动作成功。
- 战斗结束奖励和结束状态原子化。
- 回合请求并发/重复提交不产生双行动。
- 规则测试覆盖骰点边界、抗性、死亡/倒地和资源消耗。

#### 本次验证 · 单人 NPC 基础攻击战斗

逻辑测试通过，等待用户验证。迁移 `011_battles` 新增三张战斗表，并给 `game_states` 增加 `active_battle_id`。已验证从 010 升级、重复初始化、旧邮件状态和动作幂等记录保持不变。未启动服务，未改动实际存档。

在后端目录运行战斗专项测试。

~~~powershell
.\venv\Scripts\python.exe -B -m unittest tests.test_battles -v
~~~

正式战斗目录 `BATTLE_ENCOUNTERS` 默认留空。页面验收请使用独立测试库，在 `game_catalog.py` 末尾临时加入以下两行，验收后移除。

~~~python
from tests import battle_fixture
BATTLE_ENCOUNTERS.update(battle_fixture.BATTLE_ENCOUNTERS)
~~~

1. 使用生命值正常的营地角色打开“战术”。初始应显示“当前地点暂无可发起的战斗”。启用测试目录后刷新，应看到“营地陪练”。
2. 点击“开始战斗”并确认。页面显示第 1 回合、双方生命值和“普通攻击”。刷新页面后战斗仍在进行。
3. 点击一次“普通攻击”。服务端生成攻击和 NPC 反击，页面显示对手生命值变化。客户端请求只能包含对手/战斗 ID 和版本，不能提交命中、伤害或目标生命。
4. 再次攻击直到“战斗胜利”。刷新后显示胜利状态，普通攻击按钮消失，角色生命和日志保持服务端结果。当前版本不发放战利品、经验或货币。

后端全量 225 项测试通过，其中战斗专项 9 项、迁移测试 6 项。离线页面验证了空目录、开战、两回合攻击、刷新恢复、胜利、意图字段、localStorage 只保留界面偏好及 320 像素窄屏显示。正式敌人、伤害、抗性和奖励目录仍为测试 fixture，尚未开放正式玩法。

#### 本次验证 · 战斗战报读取和分页

战报 API 不写入角色状态、事件或日志，没有新增迁移。未启动服务，也未改动实际存档。战报只返回当前角色所属战斗的事件，游标须引用同一战斗内存在的事件版本，响应设置为禁止缓存。

后端全量 228 项测试通过，其中战斗专项 12 项、迁移测试 6 项。新增测试覆盖归属校验、无效战斗编号和查询参数、失效游标、只读性，以及翻页期间追加新事件。离线浏览器验证覆盖 21 条事件的两页战报、攻击和 NPC 反击明细、胜利记录、意图字段和 320 像素窄屏显示。

手动验收可在独立测试库启用上方 `battle_fixture` 对手目录。在“战术”页完成一场陪练后点击“读取战报”，核对战斗开始、攻击与反击记录。事件超过 20 条时点击“加载更早战报”，确认记录按版本由新到旧连续显示。正式敌人、伤害、抗性和奖励目录仍为测试 fixture，尚未开放正式玩法。

### 阶段 5：多人和社交扩展

交付：先选一个完整子系统实现，再继续竞技场、组队大厅、市场、组织。推荐先组队基础生命周期，再组队任务结算。实时协作如需要再评估 WebSocket。

验收：

- [x] 队长和成员权限明确，角色所有权、CSRF、幂等键和队伍版本有自动化测试。
- [x] 队伍最多 4 人（含队长），入队申请和邀请都可接受或拒绝。
- [x] 成员离队和队长离队解散队伍有自动化测试。
- [x] 并发接受请求串行处理，过期版本不能重复加入。
- [x] 队伍编号迁移 `012_parties` 在临时旧库升级测试中通过，重启迁移不重复执行。
- [x] 队长使用任务道具开始组队任务，开始后拒绝新邀请和入队，成员快照与任务目标在同一事务锁定。
- [x] 活跃成员探索共同推进目标。离队成员不再推进、不领奖且可创建其他队伍；有其他成员留队时任务继续。全部参与者离队时任务取消。
- [x] 每位合格角色可独立、幂等领取固定奖励。失败、取消和重复领奖不发放第二份奖励。
- [x] 组队任务迁移 `013_party_quests` 在临时 012 旧库升级测试中通过，重启迁移不重复执行。
- 下注资金先锁定，取消与结算不会同时返还和发奖。

#### 本次交付 · 组队基础生命周期

新增队伍、成员、邀请/申请、生命周期事件和组队幂等表。队伍只能有一名队长，角色只能加入一支活动队伍。申请和邀请均在处理时校验当前队伍容量和角色状态。队伍查询、队伍预览和所有变更接口都校验当前账号拥有操作角色。队长离队会解散队伍并取消待处理请求。

前端“组队”入口已接入服务端，可创建队伍、查看成员与队伍 ID、分享角色 ID、邀请角色、申请加入、接受/拒绝请求、退出或解散队伍。队伍 ID 预览不公开成员明细。邀请目标和队伍申请当前要求玩家分享角色 ID 或队伍 ID，好友目录和公开队伍大厅不在本次范围内。

后端完整测试集 **237 项通过**，组队专项 **8 项通过**，迁移专项 **7 项通过**。覆盖四人上限、数据库触发器、队长/成员权限、申请和邀请接受/拒绝、重复键、并发过期版本、离队解散、预览只读与归属、旧库迁移。前端 `node --check static/game.js` 通过。本轮使用临时测试数据库，没有启动服务或读写实际存档。组队任务锁定、跨角色奖励结算、竞技场和社交目录仍待后续实现。

#### 本次交付 · 组队任务与个人奖励

2026-12-30 按已确认的产品规则实现。新增迁移 `013_party_quests`，保存任务实例、开始时的成员快照、共享目标进度、探索事件去重和每名角色的独立领奖事件。队长需要在背包中持有配置的任务道具才能开始。任务期间队伍拒绝新邀请和申请。完成前离队的角色不会继续贡献探索进度，也不能领奖。完成后再离队不撤销已经获得的资格。其余队员可继续推进；全部参与者在完成前离队时任务自动取消。队长离队会解散社交队伍，但仍在任务快照中的其他队员可继续探索和分别领取奖励。

单人探索事务会同时推进该角色可参与的组队任务目标。服务端根据配置判定完成，不读取客户端进度或奖励。每个符合条件的角色通过 `party.quest.claim` 独立领取同一固定奖励，并写唯一货币账本事件。队长可取消进行中的任务，失败状态由可信服务端规则设置；失败或取消后所有领奖请求均拒绝。任务目录仍为空，测试使用隔离的 `field-notes` 任务道具 fixture。任务道具目前不消耗，因为产品规则没有说明消耗方式。

后端完整测试集 **245 项全部通过**，其中组队任务专项 **7 项通过**。测试覆盖队长权限、版本和目录校验、队伍锁定、共享探索进度、离队后开始其他队伍、未离队成员继续完成、离队资格、各成员个人领取和幂等重放、同角色并发领取、取消与失败、无人留队自动取消，以及从 012 升级和重复初始化。前端 `node --check static/game.js` 和前后端 `git diff --check` 通过。使用隔离测试数据库，没有启动服务、读写实际存档或提交 Git。组队任务内容和失败条件尚无正式配置，因此当前目录关闭；失败由可信服务端规则调用结算。

### 阶段 6：强化与上线准备

交付：备份恢复演练、安全审计、性能检查、日志保留策略、数据校验脚本、部署配置说明。

当前进度

- [x] SQLite 在线备份与恢复到新路径。备份和恢复产物均通过完整性、外键、JSON、货币及全部阶段表检查。临时数据库往返测试通过。目标文件已存在时拒绝覆盖。命令和参数见 `README.md`。
- [x] 生产配置安全审计。要求配置稳定密钥并关闭调试，生产 Cookie 使用 `Secure`、`HttpOnly` 和 `SameSite=Lax`。审计结果不包含密钥值。检查范围和运行方式见 `README.md`。
- [ ] 性能检查、日志保留策略、部署配置说明。

验收：

- [x] 可从备份恢复并通过完整性检查。
- 迁移在生产库副本上演练成功，升级和回滚路径记录齐全。
- 并发和重放测试通过。
- [x] 生产配置审计拒绝调试模式和不合格密钥，审计结果不泄漏密钥值。
- 关键状态不变量有可运行的检查脚本。

## 15. AI 分步实施提示

后续要求 AI 实施时建议一次只交付一个阶段，并要求它：

1. 开始前读取本设计文档和当前相关代码，不假设路径外的行为。
2. 先列出本次将新增/修改的文件和数据库变更，再直接实现该阶段。
3. 不顺手扩展到后续阶段，不为尚未实现的系统堆空接口。
4. 每个动作的规则和内容缺项要明确写成可配置值或待定项，不能凭空编造正式经济/概率规则。若阻断阶段验收，再针对该项询问产品决策。
5. 编写单元和集成测试，运行完整现有测试集并修复回归。
6. 检查事务、所有权、幂等、状态版本和错误回滚。
7. 前端切换完成后删除对应本地结算路径，确认 localStorage 仅保留 UI 偏好。
8. 最终报告变更文件、迁移方式、测试命令与结果、已知未决规则。

## 16. 待确认的产品规则

以下内容在代码和浏览器观察中没有足够依据，应在对应阶段由项目规则确定：

- 新角色初始位置、钱币、物品和伤势。
- 地点路线、等级门槛、旅行成本和时间推进。
- 探索频率、检定方式、事件权重、风险和奖励表。
- 短休/长休恢复量、时长、费用、地点限制与伤势规则。
- 货币兑换率、定价、库存、装备和物品重量/容量。
- 训练是否产生永久能力变化，以及训练进度模型。
- 任务超时、失败、放弃、重接和物品目标规则。
- 正式系统公告内容，以及玩家发帖、回复、过期、审核和删除规则。
- 角色超过当前 3 级上限时如何处理升级选择。
- 组织声望、竞技场下注、组队奖励与市场交易规则。

没有确定的规则应以配置占位并阻止相关正式动作上线，测试数据可以单独使用 fixture。本文没有把前端演示数值或原版 MUD 行为认定为本项目规则。

