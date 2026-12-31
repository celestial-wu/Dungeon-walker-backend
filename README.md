# 地城行者后端

角色创建页位于 `../Dungeon-walker-frontend/`，由 Flask 提供页面和 JSON API。玩家先注册或登录账号，再通过四步向导创建 1 级 D&D 5e 2024 角色：基础、属性、技能与语言、职业特性。账号和角色都写入 SQLite；每个账号最多保存 3 个角色，创建接口会把角色绑定到当前登录账号。

## 启动

在 `Dungeon-walker-backend` 目录运行：

~~~powershell
.\venv\Scripts\Activate.ps1
python main.py
~~~

服务默认监听 http://127.0.0.1:5000。SQLite 默认文件为 D:\devtools\data\dungeon_walker.sqlite3，也可通过 DUNGEON_DB_PATH 指定其他文件：

~~~powershell
$env:DUNGEON_DB_PATH = 'D:\devtools\data\test.sqlite3'
~~~

## 代码结构

- main.py：兼容入口，只负责创建应用并重新导出旧测试需要的符号。
- app_factory.py：创建 Flask 应用、注册蓝图并初始化数据库。
- config.py：路径、常量和规则目录。
- db.py：SQLite 连接与表结构初始化。
- game_routes.py：登录保护下的冒险状态与动作 API。
- currency_service.py：事务内钱包初始化、货币变动与账本幂等记录。
- inventory_service.py：事务内可信物品发放、堆叠合并与业务事件幂等，不提供玩家直接发放接口。
- character_rules.py：角色校验、属性计算和服务端规则。
- auth.py：登录会话、注册登录接口和登录保护装饰器。
- security_audit.py：生产密钥、调试开关和会话 Cookie 配置审计。
- pages.py：登录页、角色栏位页、创建页和冒险界面。
- character_routes.py：角色创建、读取、删除和健康检查接口。
- serializers.py：数据库行到 API / 模板数据的转换。

## 页面与接口

- GET / 或 GET /login：登录页面。
- GET /characters：当前账号的三个角色栏位。
- GET /characters/new：角色创建页面（需要登录）。
- `GET /game/<character_id>`：进入指定角色的冒险界面（需要登录且只能访问自己的角色）。
- GET /health：服务健康状态和当前规则版本。
- `POST /api/v1/characters/preview` 接受未填完整的建角选项，仅返回 `derived`，不写入数据库。正式创建仍会执行完整校验和重算。
- POST /api/v1/auth/register、POST /api/v1/auth/login、POST /api/v1/auth/logout：账号会话。
- GET /api/v1/me：读取当前账号及其角色。
- POST /api/v1/characters：校验并创建角色。请求使用 application/json；前端会发送 Idempotency-Key，以便安全重试。
- GET /api/v1/characters/<id>：读取已创建角色。
- `DELETE /api/v1/characters/<id>` 仅允许已登录用户永久删除自己的角色。成功返回 204 并释放栏位，未登录返回 401，角色不存在或不属于当前用户时返回 404。
- `GET /api/v1/game/<character_id>/state` 默认返回冒险状态、完整背包和日志。传入 `include_inventory=0` 可跳过背包查询并省略 `state.inventory`，保留铜币余额等其他字段。
- `GET /api/v1/game/<character_id>/item-catalog` 供角色主人只读查询物品展示目录。返回目录版本 `catalog_version` 和按物品 ID 索引的 `items`，即使背包为空也可查看。
- `GET /api/v1/game/<character_id>/inventory` 只读查询自己的背包和随身铜币。每页默认 50 组，`limit` 可设为 1 到 100。将上一页的 `next_cursor` 作为 `after` 传入即可继续读取。
- `GET /api/v1/game/<character_id>/bank` 读取当前可访问地点的银行堆叠。银行访问地点和容量由服务端配置，默认关闭。
- `GET /api/v1/game/<character_id>/currency-ledger` 读取角色自己的货币流水，使用 `limit`（默认 50，最大 100）和 `before` 游标向更早记录翻页。流水使用数据库事务序号稳定排序。
- `POST /api/v1/game/<character_id>/actions` 接受带 CSRF token 和 `Idempotency-Key` 的冒险动作。

背包动作包括 `inventory.sort`、`inventory.use` 和 `inventory.drop`。`inventory.use` 只接受当前角色背包中的 `payload.stack_id` 和整数 `payload.quantity = 1`，恢复量由服务端决定。`inventory.drop` 使用 `payload.stack_id` 和正整数 `payload.quantity`，部分丢弃会保留剩余数量，整堆丢弃会删除堆叠。

银行动作包括 `bank.deposit` 和 `bank.withdraw`。两者都只接受 `payload.stack_id` 与正整数 `payload.quantity`，服务端会校验当前地点、角色所有权、来源容器、数量和银行堆叠容量。同物品且 metadata 相同的目标堆叠会合并，存取、状态版本和日志在同一事务中完成，重复请求只返回首次结果。

银行默认关闭。页面或集成测试需要临时启用时，在 `game_catalog.py` 使用测试配置：

~~~python
BANK_RULES = {
    "access_location_ids": {"camp"},
    "max_stacks": 20,
}
~~~

`max_stacks` 是当前实现的堆叠数量上限。物品重量、绑定、容量换算和正式银行地点仍待产品规则确认。

货币钱包目前以 0 铜币惰性初始化。`currency_service.py` 提供要求调用方处于写事务内的余额变更和账本幂等记录，探索货币奖励可以通过服务端配置接入，商店消费等动作仍未接入；初始资产与经济规则确认后再开放正式奖励。

可使用 `.\venv\Scripts\python.exe currency_audit.py` 只读检查全部钱包和流水的余额一致性。检查在一致的只读事务快照中进行。发现问题时命令以退出码 1 结束，并输出可定位的角色和流水序号。

可使用 `.\venv\Scripts\python.exe database_audit.py` 以只读方式检查 SQLite 完整性、外键、已保存 JSON 和货币账本。命令要求目标数据库已存在，发现数据问题时退出码为 1，无法读取数据库时退出码为 2。

可使用以下命令创建经过完整性检查的在线 SQLite 备份。默认读取 `DUNGEON_DB_PATH` 指定的数据库，也可传入 `--source`。

```powershell
.\venv\Scripts\python.exe -B database_backup.py create --output D:\backups\dungeon-walker.sqlite3
```

恢复时指定一个尚不存在的目标路径。恢复完成后工具会再次运行完整性检查。目标路径若已存在，命令会拒绝覆盖。恢复后的数据库可通过 `DUNGEON_DB_PATH` 指向该路径供应用使用。

```powershell
.\venv\Scripts\python.exe -B database_backup.py restore D:\backups\dungeon-walker.sqlite3 --target D:\restore\dungeon-walker.sqlite3
```

可在部署前运行 `python -B security_audit.py` 检查安全配置。生产环境设置 `DUNGEON_ENV=production`，并从部署密钥管理设施注入至少 32 字节、包含足够字符变化且不带空白的 `DUNGEON_SECRET_KEY`。生产环境检测到密钥缺失或 `FLASK_DEBUG` 开启时，审计命令失败，应用也会拒绝创建。生产会话 Cookie 启用 `Secure`、`HttpOnly` 和 `SameSite=Lax`。审计结果只显示检查状态和错误码，不显示密钥。该命令检查运行配置，不替代部署设施、依赖漏洞或渗透测试审查。

SQLite 连接启用外键约束，并设置 5 秒写锁等待时间。首次读取冒险状态会在写事务中幂等创建状态和钱包。

## 验证探索物品奖励

在后端目录运行 `.\venv\Scripts\python.exe -m unittest discover -s tests -k exploration_item -v`。测试使用临时数据，不需要启动 Flask 服务。测试中，角色在营地两次发现线索，每次取得 2 份残页线索。重放第一次请求后，背包仍为 4 份，日志仍为 2 条。

正式掉落表 `game_catalog.py` 中的 `EXPLORATION_ITEM_REWARDS` 默认留空。需要用页面验证时，可在本地开发库使用下方测试配置，重启后端后在营地探索。抽到“你发现了新的线索”时，日志会显示“获得残页线索 × 2”，打开背包即可核对。恢复空配置只会停止后续发放，已入包的物品仍会保留。

~~~python
EXPLORATION_ITEM_REWARDS = {
    ("camp", "useful_clue"): {"item_id": "field-notes", "quantity": 2},
}
~~~

`exploration.start` 的 `payload` 只接受 `location_id`。有掉落时，响应的 `result.item_reward` 与日志的 `detail.item_reward` 包含物品 ID、名称、堆叠 ID、发放数量和发放后的堆叠数量。未配置的地点或结果保持原有结算，不返回该字段。

## 验证探索货币奖励

探索货币奖励使用 `game_catalog.py` 中的 `EXPLORATION_CURRENCY_REWARDS` 配置，默认留空。配置键是 `(location_id, result_id)`，值必须是正整数 `delta_copper`。奖励与探索经验、HP、伤势、日志和状态版本在同一事务中提交，动作重放不会再次写入账本。

~~~python
EXPLORATION_CURRENCY_REWARDS = {
    ("camp", "useful_clue"): {"delta_copper": 25},
}
~~~

有奖励时，响应的 `result.currency_reward` 和日志的 `detail.currency_reward` 返回 `delta_copper` 与发放后的 `balance_after`。超出 JavaScript 安全整数范围时附带对应的文本字段。正式铜币数值仍待产品规则确认。

## 验证背包查询

登录后进入角色的冒险页面，点击“背包”。面板显示随身铜币、已加载组数和总组数，按服务器保存的顺序每次加载 20 组。已收录的物品显示名称、类别和数量，其他物品仍显示原 ID 和数量。新角色可能显示空背包。

登录后可将冒险页地址中的 `/game/<角色ID>` 改为 `/api/v1/game/<角色ID>/item-catalog`。预览版 `preview-1` 收录 5 种物品，其中 `items["trail-ration"]` 的名称为“旅途口粮”，类别为“消耗品”。目录仅用于展示，查询不会发放物品、创建钱包或改变角色状态。可运行 `.\venv\Scripts\python.exe -m unittest tests.test_game_actions -k item_catalog -v` 验证。

接口返回 `inventory`、`total_stacks`、`currency`、`state_version`、`has_more` 和 `next_cursor`。仅查询背包不会初始化冒险状态或钱包。若翻页时收到 409 `STATE_VERSION_CONFLICT`，应丢弃旧游标并从第一页重新读取。面板会自动处理这一情况。

在后端目录运行 `.\venv\Scripts\python.exe -m unittest tests.test_game_actions -k inventory -v` 可验证跨账号隔离、翻页、排序和丢弃等行为。

## 验证背包使用物品

正式物品效果尚未确定，`game_catalog.py` 的 `ITEM_USE_RULES` 默认留空。背包只为已配置的物品显示使用按钮。运行 `.\venv\Scripts\python.exe -B -m unittest discover -s tests -k inventory_use -v` 可直接验证接口，无需修改配置。

页面验收时，可在本地开发环境的 `game_catalog.py` **末尾**临时追加下方三行，重启后端。该示例会让营地探索固定触发小陷阱，请使用满血、空背包的 1 级测试角色。

~~~python
ITEM_USE_RULES["healing-potion"] = {"heal_hp": 3}
EXPLORATION_ITEM_REWARDS[("camp", "minor_hazard")] = {"item_id": "healing-potion", "quantity": 2}
EXPLORATION_RULES["camp"]["results"] = [r for r in EXPLORATION_RULES["camp"]["results"] if r["id"] == "minor_hazard"]
~~~

1. 在冒险者营地探索一次，确认损失 2 点生命值并获得 2 瓶治疗药水。
2. 打开“背包”，点击“使用 · 恢复 2 点生命”。弹窗应显示预计恢复至上限且本组剩余 1 件。取消或按 Esc 后，生命值和数量不变。
3. 再次打开并点击“确认使用”。核对生命值已满、药水剩 1 瓶、伤势未变。此时按钮显示“生命值已满”且不可点击。刷新后结果应保留，冒险日志只增加一条使用记录。
4. 验收后删除临时追加的三行并重启后端。恢复配置不会撤销测试角色已获得的物品、经验和伤势。

## 验证背包整理

打开冒险页的“背包”，选择整理方式并点击“整理背包”。至少需要两组物品。整理会自动读取剩余分页，不需要手动点“加载更多”。背包顺序保存在服务端，物品数量、分组、银行物品和铜币余额保持不变。

- “按类别和名称”先按中文类别、再按名称排列。未收录的物品放在末尾，按物品 ID 排列。
- “按数量从多到少”按每组的实际数量降序排列。两种方式都会保留排序条件相同的物品组之间的原有顺序。
- 顺序改变后刷新页面，核对顺序与冒险日志。再次按相同方式整理时，页面会提示顺序已符合要求，不会重复写日志。

若测试角色缺少物品，可在本地开发环境临时将 `game_catalog.py` 的 `EXPLORATION_ITEM_REWARDS` 设为下方配置。重启后端，使用空背包的测试角色在营地探索一次，前往河谷再探索一次。按类别整理后旧铜币在前，按数量整理后残页线索在前。验收后恢复原配置。

~~~python
EXPLORATION_ITEM_REWARDS = {
    (location, result["id"]): {"item_id": item_id, "quantity": quantity}
    for location, item_id, quantity in (("camp", "field-notes", 3), ("river", "old-coin", 1))
    for result in EXPLORATION_RULES[location]["results"]
}
~~~

接口测试无需手动配置物品。在后端目录运行 `.\venv\Scripts\python.exe -B -m unittest discover -s tests -k inventory_sort -v` 即可验证。

## 验证背包丢弃

丢弃会永久移除物品，不会返还铜币。请使用测试角色和可消耗的物品。背包为空时，可按“验证探索物品奖励”准备两份残页线索。丢弃不需要开启银行。

1. 打开冒险页的“背包”，找到两份残页线索所在的组，点击“丢弃”。默认数量为 1，弹窗应显示剩余 1 件。点击“取消”或按 Esc，物品和日志都应保持不变。
2. 再次打开弹窗，输入 0、小数或超过本组数量的值，“确认丢弃”应不可用。输入 1 并确认后，背包应剩 1 份，日志中应出现“你丢弃了残页线索 × 1。”，刷新页面后数量不变。
3. 点击“全部”只会填入本组数量。核对整组丢弃提示后再点“确认丢弃”，该组应从背包中消失。

若另一标签页更改了角色状态，需重新核对后操作。服务端拒绝过期请求，页面不会自动用新版本重发丢弃动作。在后端目录运行 `.\venv\Scripts\python.exe -B -m unittest discover -s tests -k inventory_drop -v` 可用临时数据验证接口。

## 验证银行存取

银行默认关闭。打开冒险页的“银行”时，应看到“当前地点无法访问银行”，页面不会提供存取按钮。要验证存取，可按上文示例在本地的 `game_catalog.py` 中把 `BANK_RULES` 的访问地点设为 `{"camp"}`、堆叠上限设为 `20`，重启后端后使用营地中的测试角色。背包为空时，可按“验证探索物品奖励”准备两份残页线索。

1. 进入“银行”，在“背包物品”中存入 1 份。两边应各有 1 份。点击“刷新”或重载页面后，数量应保持不变。
2. 将剩下的 1 份存入同一组。银行应显示 2 份。点击该组的“全部”填入数量，再点“取出”，确认背包中恢复为 2 份，银行中该组消失。背包每次读取 20 组，可点“加载更多”查看后面的物品。
3. 输入 0、小数或超过本组剩余数量的值，页面应提示修正。切换到其他未开放银行的地点后，不能存取。返回主页可核对成功操作的日志。

在后端目录运行 `.\venv\Scripts\python.exe -B -m unittest discover -s tests -k bank -v` 可验证接口，无需手动启用银行。手动验收后可恢复原配置，关闭银行不会删除已存物品。

## 创建角色请求

下面是可创建的战士示例。士兵背景自动提供运动和威吓，所以职业技能从战士的其他选项中选择。角色开始时没有护甲或盾牌，不需要发送 equipment 字段。

~~~json
{
  "owner_id": "user-001",
  "name": "艾拉",
  "rule_set": "2024",
  "level": 1,
  "species_id": "human",
  "lineage_id": null,
  "class_id": "fighter",
  "subclass_id": null,
  "background_id": "soldier",
  "ability_generation": {
    "method": "standard_array",
    "scores": {"str": 15, "dex": 14, "con": 13, "int": 12, "wis": 10, "cha": 8}
  },
  "background_boosts": {"str": 2, "dex": 0, "con": 1, "int": 0, "wis": 0, "cha": 0},
  "choices": {
    "species": {"size": "medium", "skill_id": "nature", "origin_feat_id": "lucky"},
    "class_skill_ids": ["acrobatics", "perception"],
    "languages": ["common", "dwarvish", "elvish"],
    "origin_feat_id": "savage_attacker",
    "class_feature_selections": {"fighting_style": "defense"}
  }
}
~~~

background_boosts 必须符合所选背景允许的属性，并采用 +2/+1 或三个 +1 的分配。后端根据背景自动确认起源专长；客户端提供的 AC、HP 等派生数值不会被信任。没有显式提供装备时，角色以无护甲且没有盾牌的状态创建。提交起始护甲或盾牌会被拒绝。

## 族裔选择

族裔按《玩家手册 2024》第四章排序。变更 catalog.json 后需重新启动 Flask 才会载入新目录。

- 根字段 `lineage_id` 用于龙裔、精灵、侏儒、歌利亚和提夫林，取值来自相应族裔的 `lineages[].id`。其他族裔留空（null）。
- `choices.species` 只传适用字段。阿斯莫、人类和提夫林选择 `size`（medium 或 small）。精灵、侏儒和提夫林选择 `spellcasting_ability`（int、wis 或 cha）。
- 人类和精灵选择 `skill_id`。人类还需选择 `origin_feat_id`，与背景的 `choices.origin_feat_id` 分开保存。旧版人类请求省略整个 `choices.species` 时保留原有行为，不代选技能或专长。
- 例如小型阿斯莫传 `"species": {"size": "small"}`。石巨人先祖的歌利亚传 `"lineage_id": "stone"` 和 `"choices": {"species": {}, …}`。派生结果位于 `derived.species`。

## 特性效果

建角预览和保存共用 `character_rules.calculate_derived`。规则目录中的 `effects` 由 [effects.py](effects.py) 按条件和来源合并。可展开角色卡的“计算明细”核对数值。新增规则、装备和法术重算的示例见[特性效果说明](../docs/character-effects.md)。

在 `Dungeon-walker-backend` 目录运行 `.\venv\Scripts\python.exe -m unittest discover -s tests -v`。测试使用临时数据库。

## 当前规则范围

规则目录在 rules/2024/catalog.json，目前含 12 个职业、10 个族裔和完整的 16 种 2024 玩家手册背景。向导使用 27 点购点分配属性，初始六项属性均为 8，玩家自行分配并正好花费 27 点；背景提升、背景技能与工具熟练、职业技能、两门额外标准语言，以及目录中定义的 1 级职业选择也由向导处理。职业技能不能与背景技能重复；德鲁伊自动获得德鲁伊语；游荡者自动获得盗贼黑话、另选一门未重复语言，专精技能使用双倍熟练加值；魔契师必须选择一项有效的 1 级魔能祈唤。矮人刚毅会计入 1 级生命值。

后端重新校验输入并保存属性、调整值、生命值、无装备 AC、先攻、熟练加值、技能、豁免、被动察觉、施法 DC、选择结果和规则快照。职业目录仍记录护甲与盾牌熟练，供后续游戏功能使用；开卡界面不提供装备选择。

经验值使用《玩家手册 2024》的累计门槛，当前最高 3 级。300 XP 升至 2 级，900 XP 升至 3 级。达到 3 级后，经验仍可累计至 2699 XP，再获得经验时不再增加。等级 1 到 12 的门槛表已保留，便于以后提高上限。角色栏显示经验和升级进度。探索经验由服务端结算，客户端不能指定经验值。战斗结算尚未接入。

职业、族裔、专长及施法效果的详细规则尚不完整。完整法术选择、职业资源、探索与战斗玩法和服务端草稿存储属于后续工作。details 仍可作为可选 API 数据保存，但当前向导不收集外观、性格或背景故事。

