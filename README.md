# fe-mcp：让 AI 玩 FE8（GBA 火焰纹章 圣魔之光石）

无界面模拟器（libmgba）读游戏内存，把战场打印成文本；AI 通过 MCP 工具移动、攻击、占领。只发按键，不改内存。

**ROM 需要自己准备**（不随包提供）：美版 `BE8E`，或日版底 `BE8J` 的汉化版。

## 1. 安装

### 用发布包（x86_64 Linux，不用编译、不用装系统库）

只需要 `python3`（3.8 以上）。解压后：

```bash
./install.sh /path/to/FE8.gba /path/to/data
```

`data` 目录放游戏进度和即时存档，容器会重装的话请指到能保留的盘上。装了 Claude Code 的话脚本会直接注册 MCP，否则打印配置。
发布包由 `tools/dist.sh` 生成。ROM 不在包里，需要自备。

### 从源码编译

支持 Linux 和 Windows 的 WSL。macOS 没试过。

```bash
sudo apt-get install -y gcc make python3 libmgba-dev
```

```bash
make
```

## 2. 接到 AI 上

下面的路径换成你自己的绝对路径。

**Claude Code**

```bash
claude mcp add fe --env FE_ROM=/path/to/FE8.gba -- python3 /path/to/fe-mcp/mcp_server.py
```

**Claude Desktop / Cursor 等**（配置文件里的 `mcpServers`）

```json
{
  "mcpServers": {
    "fe": {
      "command": "python3",
      "args": ["/path/to/fe-mcp/mcp_server.py"],
      "env": { "FE_ROM": "/path/to/FE8.gba" }
    }
  }
}
```

**客户端在 Windows、程序在 WSL**（环境变量写在参数里，路径是 WSL 里的路径）

```json
{
  "mcpServers": {
    "fe": {
      "command": "wsl",
      "args": ["env", "FE_ROM=/home/you/FE8.gba", "python3", "/home/you/fe-mcp/mcp_server.py"]
    }
  }
}
```

接好后直接对 AI 说，例如：

> 用 fe 工具开一个新游戏，打完第一章。每次动作后看返回的战场信息再决定下一步。

### 从自己的存档继续

有 `.sav`（游戏内存档，别的模拟器导出的也行）的话，让 AI 调 `load_sav`（给文件路径）。存档里有中断存档就直接继续那场战斗；否则读上次用的记录，
读完一定停在大地图、出击准备或我方回合之一（开场过场会自动跳过）。
在大地图上调 `next_chapter` 走到下一场剧情战斗；已通关的记录没有剧情战斗了，会直接说明（塔照样能进）。给 `slot`（1–3）则读指定的记录。原文件只读不写。

**威鲁尼之塔**（仅汉化版 / FE8J）：在大地图上调 `enter_tower` 走到塔下并进塔，停在第 1 层的出击准备，之后和章节战斗
一样用 `prep_*` 和地图指令。和章节战斗的区别：
- 开放层数随剧情进度增加，一开始只有第 1 层；出击准备里会显示已开放几层。过完一层，如果上面一层已开放，游戏会问“进入下一层吗？”，
  工具停下来让你用 `answer yes` / `answer no` 决定；没开放就直接回大地图。
- 地图菜单多一个“撤退”，对应 `retreat`。
- 过关或撤退后的记录提示会跳过，需要记录就在下一次出击准备里用 `prep_save`。
- 塔里阵亡的单位不会回来，领主阵亡照样游戏结束。想反悔用 `load_state`。

进度存在 `fe-mcp` 目录里（美版 `session.ss`，日版底 `session-BE8J.ss`），可用环境变量 `FE_SESSION` 换位置。
`new_game` 会覆盖它。

## 3. 返回内容和工具

AI 不需要另外查状态。返回内容分三档：

- 动作之后（同一回合内）：发生了什么，以及每个还能行动的单位能做什么；
- 新回合：另加地图和单位列表（含敌方回合的战斗记录 `fight: …`）；
- `look`、新章节：另加完整属性。

工具只给信息，不替 AI 做分析：攻击项列出打谁、用什么武器、能站哪些格子、这些格子还有哪些敌人够得到，
不主动算伤害和命中。`look` 附带单位属性和场上武器的数值（威力、命中、必杀、重量、射程）供 AI 自己算；
要看游戏自己的战斗预测，调 `preview_attack`。
能交谈、开箱、开门时也会列出对象和可站的格子（以游戏菜单实际是否给出为准）；
地图下面列出村庄/民家的现状（`open` 未访问、`visited` 已访问、`destroyed` 被毁）和我方阵亡名单（`Fallen`）。
移动范围按行列出，`!` 表示下回合会被敌人够到；胜利条件带占领点和 Boss 位置。
骑兵/飞行单位用道具、救出、访问等之后还能走，加 `then=X,Y`（攻击和法杖之后不能走）。

工具：`new_game` `next_chapter` `look` `unit_options` `preview_attack` `attack` `move` `wait` `end_turn` `enter_tower` `answer` `retreat` `use_item`
`staff` `seize` `rescue` `drop` `talk` `trade` `visit` `chest` `door`，
读档与即时存档 `load_sav` `save_state` `load_state` `list_states`，出击准备 `prep_map` `prep_swap` `prep_deploy` `prep_items` `prep_shop` `prep_use` `prep_save` `prep_start`，
兜底用的 `screenshot` `press`（只在返回的 STATUS 说看不懂当前画面时用）。
命令行和 MCP 走同一套代码、同一个存档。

## 即时存档

libmgba 的即时存档：任何时刻都能记下、随时读回，读回后之后发生的一切作废。

```bash
./fe.py savestate "打Boss前"     # 记下当前这一刻；同名会覆盖
./fe.py states                   # 列出已有的
./fe.py loadstate "打Boss前"     # 读回；也可以给一个 .ss 文件路径
```

槽位按名字区分，数量不限。另外每个我方回合开始时会自动存一份（`auto-ch章节号-turn回合`），保留最近 8 个回合，
不用事先手动存就能退回去。

MCP 里对应 `save_state` `list_states` `load_state`。文件放在会话旁的 `states/<游戏代码>/`
（可用环境变量 `FE_STATES` 换位置），是带截图的 mGBA 状态文件，换了 ROM 版本不能混用。
不需要先存档才能继续玩：每个动作之后进度本来就会自动保存。

## 读游戏存档和出击准备

```bash
./fe.py tower                    # 大地图上进塔；过层时 ./fe.py answer yes|no，撤退 ./fe.py retreat
./fe.py loadsav my.sav           # 开机读档：有中断存档就继续它，否则读上次的记录；--slot 1/2/3 读指定记录
./fe.py next                     # 在大地图上走到下一场战斗；有出击准备画面就停在那里
./fe.py deploy --remove 科曼 --add 塞思          # 换人（先下后上）
./fe.py items 塞思 --store 特效药 --take 银枪     # 放进运输队 / 从运输队取出（先存后取）
./fe.py map                      # 看地图：敌人、己方起始格，谁当前位置会被打到
./fe.py swap 科曼 18,6           # 换起始格（原来在那儿的单位换过来）
./fe.py shop 罗斯 --sell 伤药 --buy 铁斧         # 武器店（先卖后买）；不带参数只看货单和价格
./fe.py prepuse 弗朗茨 骑士勋章 --to 圣骑士      # 用能力药 / 转职道具
./fe.py record --slot 1 --sav my-new.sav         # 记录到 1–3 号位；--sav 另外导出成新的 .sav 文件
./fe.py start                    # 开战，跑到第 1 回合
```

在出击准备画面，`look` 会列出出击和未出击单位的道具、运输队内容、金钱和人数上限。单位用名字指定。
同名道具可写 `铁剑(31)` 指定剩余次数。单位之间换东西就是一个存进运输队、另一个取出来。
主角等剧情固定位置的单位不能换位。武器店在开战前按标价的 1.5 倍收钱（游戏本身如此）；背包满时买的东西进运输队。
`record` 写的是本会话里的卡带存档，会覆盖那个槽位；不会改你传给 `loadsav` 的原文件，`--sav` 也不会覆盖已有文件。
支援对话、设定和“列表 / 全寄存”没有做。
**出击准备只支持日版底（汉化版）**，美版没有测试用的存档，还没定位画面地址。

## 动作命令

```bash
./fe.py range P2                      # 能走到哪些格子、能打到哪些敌人
./fe.py attack P2 E2 --preview        # 只看游戏算出的战斗预测，不改进度
./fe.py attack P2 E2                  # 攻击；可加 --from 8,5 和 --weapon Rapier
./fe.py move P1 5,5                   # 移动后待机
./fe.py wait P1                       # 原地待机
./fe.py use P2 Vulnerary              # 用道具，可加 --at 8,5 先移动
./fe.py seize P2                      # 主角移动到城门/王座并占领
./fe.py visit P1                      # 访问村庄/民家（chest、door 同理）
./fe.py talk P2 N1                    # 走到旁边对话
./fe.py staff P6 P5                   # 用法杖（见下）
./fe.py rescue P5 P2                  # 救出（背起）相邻单位
./fe.py drop P5 10,5                  # 把背着的单位放到某一格
./fe.py trade P1 P2 --give "Silver Lance" --take Vulnerary   # 交换后该单位待机
./fe.py end                           # 结束回合，跑完敌方回合
```

法杖：`staff 单位 [目标] [--staff 名字] [--from X,Y]`，不给 `--from` 时自动选站位（远程杖按魔力算射程）。

| 法杖 | 写法 |
|---|---|
| 回复、治疗、痊愈、治愈、复原、魔防、援救、沉默、睡眠、狂乱 | `staff P6 目标` |
| 生命之杖 | `staff P6`（不用目标） |
| 传送杖 | `staff P6 目标 --to X,Y` |
| 松明之杖 | `staff P6 --to X,Y` |
| 修理之杖 | `staff P6 目标 --item 道具名` |
| 开锁杖 | `staff P6 X,Y`（门的位置；没测过） |

异常状态（中毒、睡眠、沉默、狂乱）会显示在 `state` 里。对话和剧情自动跳过，不输出内容。

单位可以写编号（`P2`）或不重名的名字（`Eirika`）。执行后会列出发生的变化（移动、HP、阵亡、经验、回合）。
所有单位行动完时游戏会自动结束回合，命令会一直跑到下一个我方回合。

- 全部通过按键完成，不写游戏内存；每一步读内存确认。
- 命令报 `error: ... (nothing changed)` 时进度没有保存，可以直接重试别的走法。
- 不指定 `--from` 时，优先选敌人无法反击的格子，其次是有地形加成的格子；不考虑其他敌人的威胁。
- `range` 还会标出哪些落点下回合会被哪些敌人打到。这是上限估计：守门 Boss 这类原地不动的敌人也按会移动算。
  射程按单位带的武器计算，不含增援。
- 骑兵等用完道具后的“再移动”会原地结束，不能利用剩下的移动力。

其他命令：`press A B UP ...`（按键）、`run 600`（让游戏跑若干帧）、`shot screen.png`（截图）。

命令行也要指定 ROM：环境变量 `FE_ROM` 或 `--rom 路径`。

```bash
export FE_ROM=/path/to/FE8_chinese.gba
./fe.py new
./fe.py skip
./fe.py state
```

支持美版 `BE8E`，以及日版底 `BE8J` 的汉化版（汉字用 `tbl/zh_tbl/FE8.tbl` 解码；
没有翻译过的日版原版没测过）。版本差异集中在 `versions.py`。命令里的道具名、单位名用游戏里显示的文字。

进度按版本分开存（美版 `session.ss`，日版底 `session-BE8J.ss`，`--session` 可改）。`new` 会覆盖已有进度。

## state 输出

- `P/E/N` + 数字：我方/敌方/友军，数字是游戏内单位序号，阵亡后不会重排。
- 其他字符是地形，含义见输出里的 `Terrain:` 行。
- 迷雾章节只列出看得见的敌人和友军。

## 现状

汉化版第 1–4 章用这套工具打通过；美版序章和第 1 章打通过。

没做或没验证：战斗中的商店和竞技场、战斗中的运输队操作、盗取、舞蹈/演奏、升职、对话选项、大地图练级、
开锁杖、迷雾章节、FE8 以外的作品和改了系统的改版。遇到这些弹窗只能靠 `screenshot` / `press`。

## 许可

GPL-3.0（见 `LICENSE`）。`fegba.py` 的文本解码逻辑和 `tbl/` 码表来自 FEBuilderGBA（GPL-3.0）。
libmgba 是系统依赖，不包含在包里。
