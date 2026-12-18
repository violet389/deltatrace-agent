# DeltaTrace · 电商指标异动分析 Agent

**净销售额涨了 3,246 元，还是跌了 6,709 元？** 两条 SQL 都能执行。第一条把同一笔订单的每次退款都关联到订单原价上，重复计算了支付金额。DeltaTrace 先检查数据粒度，再计算、核对和拆解差额。

[界面截图](preview.png) · [下载离线演示，保存后用浏览器打开](https://raw.githubusercontent.com/violet389/deltatrace-agent/main/demo.html) · [逐案评测](results.json) · [上游复现](reproduction/README.md)

![DeltaTrace 真实本地页面，使用合成订单](preview.png)

## 2.1 私有部署与验收

[运行手册](OPERATIONS.md) · [持续集成与演练记录](https://github.com/violet389/deltatrace-agent/actions/workflows/checks.yml) · [双端协作测试](test_council.py) · [业务验收样例](example/controls.json)

- **接入业务表**　[字段映射](warehouse.py)将 PostgreSQL 或 SQLite 的两张受控表、视图转换为订单与退款。在同一只读事务中提取，校验类型、重复项、退款关系和业务枚举。仅运维进程接触源库。
- **先验收再发布**　[验收脚本](acceptance.py)用独立提供的两期订单量、支付、退款和净额逐项核对分析报告。示例还检查直播间。发布与回滚使用版本号，追问遇到版本变化返回 409。成功会话和审计同时提交或撤销。
- **双端协作**　[规划与审查](council.py)并行读取合成问题。审查端独立选择指标和方向，双方一致才执行 SQL。独立重算通过后再检查数字，复核拒绝或不可用时不返回结论。仅限本机 CLI，提供模拟测试。
- **故障演练**　[CI](exercise.py)用 12 个测试身份对私有 HTTP 服务执行 360 次请求，按预期差额逐次检查。停止主 API 后在备用实例继续追问，随后将备份恢复到新库，核对四张表并重算业务结果。单机共享依赖仍有单点故障。

## 交互演示

[部署与权限手册](OPERATIONS.md) · [交互与真实交易评测](validation.json) · [独立复核对照](ablation.json) · [工作流](.github/workflows/checks.yml)

**先试三个问题。** “哪个渠道净销售额增长最多？”会定位到平台店增加 160 元。“哪个渠道净销售额下降最大？”会定位到直播间减少 6,417 元。输入“11 月净销售额比 10 月下降了多少？”后追问“那只看耳机呢？”将继承指标和月份。点击示例会开始新会话。下载的离线网页提供预生成的结果，新问题和记忆需本地服务。

- **规划与上下文**　[中文意图](planner.py) 区分最大增量、最大降量与总体贡献，支持显式年月、跨年环比和筛选继承。默认本地规则，按需接入 [DeepSeek 工具规划](reasoner.py)。不支持的口径返回澄清，模型建议不能直接执行。
- **元数据检索与查询**　[指标卡](semantic.py) 以词项和中文双字检索指标定义、示例及列依赖，PRAGMA 核验字段。只读编译器按实际数据结构选择订单表、预聚合退款、分组和参数。只有四个批准指标，这是有限领域的语义查询，未开放通用 SQL 生成。
- **职责分离**　监督流程由 LangGraph 编排。模型模式可查指标卡、纠正工具选择、根据对账后观察结果选维度、复核数字或弃权。[独立复核器](reviewer.py) 直接从订单行重算分组，不复用 SQL 聚合。最终数字和图表由程序生成。离线模式没有多个大模型自治执行。
- **工程服务**　[私有 API](service.py) 使用 PostgreSQL、Redis、身份与渠道范围、版本冲突检测、SSE、审计和健康检查。部署前阅读 [运行边界与上线检查](OPERATIONS.md)。[MCP stdio](mcp_server.py) 只提供合成数据的 compare_shop、metric_dictionary 两个工具。使用虚拟环境内的 Python 和脚本绝对路径启动。

## 从一个数字追到一组订单

演示数据覆盖 2026 年 10 月与 11 月。按订单所属月份统计每批订单的累计退款，净销售额等于支付金额减退款。每单对应一个品类，允许分次退款。金额使用整数分。

1. 用户问“净销售额为什么下降？” 先检查订单与退款的关系，发现 45 笔订单各有多条退款。按订单汇总退款后再关联，避免重复计算订单原价。
2. 另一条查询路径分别加总订单和退款。对账后两期净销售额为 64,501 元和 57,792 元，差额为 −6,709 元。
3. 比较渠道和品类中与总体变动同向的最大差额。先选择直播间（−6,417 元），再在直播间内按品类下钻，耳机差额为 −4,350 元。两层属于包含关系，不能相加。
4. 复核直播间耳机订单。支付少了 4,210 元，退款多了 140 元。只能解释账面差额，无法凭这些数据推断营销、定价等因果关系。

## 运行

无需密钥。直接打开下载的 [demo.html](demo.html) 可切换 9 份已生成的报告，检查 SQL、参数与中间结果。要执行新问题，请在本地启动服务。已验证 Python 3.12。

```bash
git clone https://github.com/violet389/deltatrace-agent.git
cd deltatrace-agent
python -m venv .venv
# Windows PowerShell 使用 .venv\Scripts\Activate.ps1
# macOS / Linux 使用 source .venv/bin/activate
python -m pip install -r requirements.txt
python app.py
```

访问 [本地页面](http://127.0.0.1:8717) 或 [接口文档](http://127.0.0.1:8717/docs)。网页默认运行本地策略，输入“直播间订单量怎么变化？”“耳机支付金额按渠道分析”或“销售额怎么样？”观察不同分支。也可直接运行命令。

```bash
python app.py --ask "净销售额为什么下降？"
python app.py --ask "按品类拆解退款金额"
python app.py --ask "净销售额" --data example
python -m pytest -q
python evaluate.py
python app.py --export
```

**本地数据。** 按 [订单](example/orders.csv) 和 [退款](example/refunds.csv) 的 UTF-8 表头准备文件，放在已忽略的 local 目录，传入 `--data local`。支持多个 YYYY-MM 月份，默认比较最近两期、自营站/平台店/直播间和耳机/键盘/音箱。每表最多两万行、5 MB。拒绝重复 ID、孤立退款与超额退款。缺少对比期时不输出趋势。导出网页只取内置样例。原始查询参数及结果会出现在 CLI 输出中，请勿提交私有数据。

## 决策路径

```mermaid
flowchart LR
  A[问题] --> B{指标与范围}
  B -->|含糊或不支持| C[请求澄清]
  B -->|通过| D[检查一对多关系]
  D --> E[编译并执行只读 SQL]
  E --> F{独立对账}
  F -->|直接关联不一致| G[改用预聚合]
  G --> E
  F -->|再次失败或缺数| H[停止并给出状态]
  F -->|一致| I[比较候选维度]
  I -->|还有可拆维度| I
  I --> J[核算分组差额与报告]
```

- [规划器](planner.py) 将单指标问题映射为结构化计划。规则覆盖净销售额、支付金额、订单量和退款金额，无法确定范围时请求澄清。默认不会调用大模型。
- [状态图](agent.py) 根据工具结果选择关联方式、重试或停止，最多两层下钻。相同维度下各分组合计须等于父级，两期都要对上。若总量不变则不继续寻找相互抵消的分组。
- [数据工具](ledger.py) 限制表名、维度与指标表达式，绑定参数，在单次请求的内存 SQLite 中启用 query_only 和执行步数限制，不提供任意 SQL 接口。
- [Web / CLI](app.py) 返回分组、执行轨迹及查询证据。四个指标均支持按渠道和品类分析。规则只覆盖有限中文表达，不能代替通用自然语言问数。

### 可选 DeepSeek 工具规划

默认不外发数据。只在明确授权的公开演示环境配置 DEEPSEEK_API_KEY，使用 `python app.py --ask "净销售额为什么下降？" --deepseek`。不要把密钥提交到仓库。可选调用可能计费。默认本地规则仅识别有限中文表达。

[官方接口](https://api-docs.deepseek.com/quick_start/pricing/) 固定 HTTPS 主机、deepseek-flash 和非思考模式。每次分析最多 4 个请求，每次最多生成 400 token。按 UTF-8 大小预留预算，并根据提供方回传计量调整。预算是客户端保护，不能代替账户账单上限。仅发送公开问题、指标卡和必要的合成汇总。私有服务禁用外部模型。一般用户应保持 DELTA_DEMO_MODEL 未配置。

模拟 HTTP 测试覆盖查口径、计划修正、动态下钻、独立复核、超时、429 和弃权。本次未调用真实模型。通用兼容接口仍可通过 --model 使用，配置 DELTA_ENDPOINT、DELTA_MODEL 和 DELTA_KEY，仅用于可信提供方。

## 2.0 验证记录

| 实验 | 已验证结果 | 范围 |
|---|---|---|
| 中文问法 | 18/18 符合预期 | 自建回归集，含拒答、时间和方向 |
| 公开正向交易 | 20/20 首问与 40/40 地区追问通过 | 10 个月份对 × 2 个指标。每次从首问分出英国、海外两个追问，核对月份、指标、范围与两期数值 |
| 交换渠道标签、保持总数 | SQL 一致性拦截 7/10，增加独立复核后 10/10 | 另有 10 组无扰动对照均通过，不代表模型胜率 |
| 进程内并发 | 4 个客户端、40 次请求均通过 | 环回之外不计网络、模型或生产负载，耗时见 validation.json |

**公开数据来源。** D. Chen (2015), [Online Retail](https://doi.org/10.24432/C5BW33), UCI, [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)。将 [原始压缩包](https://archive.ics.uci.edu/static/public/352/online+retail.zip) 保存为 local/retail.zip，运行 `python retail.py`、`python bench.py --retail`。筛选发票号为纯数字、单价与数量为正的交易行，金额逐行舍入到便士，按月、发票、英国/海外归并为 17,581 组。独立按行累计金额、按分组键计数，和查询结果核对。原始数据与客户信息不入库发布。这项评测没有验证退款、通用 Text-to-SQL 或模型理解能力。

无数据下载时可运行 `python bench.py`、`python ablation.py` 和 `python -m pytest -q`。后者包含 MCP 子进程、FastAPI、并发版本控制和模型协议测试。可在专用空白测试库设置 DELTA_TEST_DB 与 DELTA_TEST_REDIS。测试会写入示例数据，禁止指向业务库。

## 评测该怎么读

固定同一个问题，使用 30 组合成账本。按每组的原始订单和退款分别用 Python 计算两个月的净销售额，两个整数结果均相同才算通过。对照组直接 LEFT JOIN 后求和。脚本和数据生成器都在仓库里，运行 [evaluate.py](evaluate.py) 重建 [results.json](results.json)。

| 每组 10 个种子 | 直接关联 | DeltaTrace 本地策略 |
|---|---:|---:|
| 无退款 | 10/10 | 10/10 |
| 每单至多一笔退款 | 10/10 | 10/10 |
| 允许分次退款 | 0/10 | 10/10 |
| 合计 | 20/30 | 30/30 |

直接关联在其中 2 组把变动方向算反。这里刻意放入了一对多关联问题，用于检验金额计算与对账逻辑。正确的固定预聚合 SQL 也能解决这个特定问题。该对照不衡量自然语言理解、线上准确率或模型胜率，也未将手写基线算作上游项目的表现。

## 技术来源

先复现 [LangChain Text-to-SQL Agent](https://github.com/langchain-ai/text-to-sql-agent/tree/c9149bd37bd59d422b68940e3050ac033fc4ca7f) 的工具链。使用脚本替代模型决策，真实执行查表、结构检查、查询和报错重试。[回放结果](reproduction/replay.json) 可单独复查。

DeltaTrace 的数据、决策图、查询编译、复核逻辑和交互报告在此仓库独立实现。它借鉴了检查、执行、观察和重试的思路，将问题收窄到两期经营指标，增加对会静默算错的关联、金额和分组口径的验证。
