# 基于同花顺 Financial-API 构建商品期货 Gamma Scalping 策略：可行性评估

**日期**：2026-12-22（周二，北京时间）　**工作区**：`/Volumes/Extend1T/WorkBuddy/OptionQuant`
**参照案例**：`example.md`（大商所豆粕期权，BAW + Black-76 + 三叉树，动态期货 Delta 对冲）
**评估基准**：`Financial-API` 仓库 `main` 分支 `README.md`、`docs/api/*`、`docs/mcp.md`、`docs/mcp/*`（2026-12-22 取）；交易所制度来自大商所合约文本与〔2026〕30 号通知（2026-01-26）

> **验证状态说明**：本机未配置 `HITHINK_FINANCE_API_KEY`，因此**所有接口判断来自公开文档契约的静态核对，未经授权请求实测**。
> 文档明示"实际权限、频率和时间范围以账号授权和接口文档为准"。豆粕期权合约是否在实时目录中，必须由一次真实调用确认；
> 下文凡属"待实测"的结论均已单独标注，不作为既成事实。

---

## 一、结论先行

**能建，但要分层建。** 用这套 API 可以完整搭起"定价引擎 + Greeks 引擎 + 组合风控/信号层"，并跑通当日分钟级的实时对冲信号；
**不能**用它完成 `example.md` 最后一步所要求的"接入历史行情开展 Gamma Scalping 回测"——历史分钟 K、tick、Level-2 被明确列为公开接入范围之外。

| 策略环节 | 判定 | 决定性依据 |
| --- | --- | --- |
| 合约要素、行权方式、到期日、乘数 | ✅ 可用 | `options/contracts/detail` 提供 `exercise_style`(american/european/bermudan)、`strike_price`、`last_trade_date`、`trade_amount`；`options/varieties/list` 提供 `contract_multiplier`、`tick_size`、`trade_sessions` |
| 期货价格 F（历史日频） | ✅ 可用 | `futures/prices/daily`，端外固定 `day_1`，默认最近 100 根，可传 `start`/`end` 毫秒窗口 |
| 期货价格 F（当日分钟级） | ✅ 可用 | `futures/prices/intraday`，分时点含 `timestamp`/`price`/`volume`/`turnover`，示例时间戳间隔 60 秒 |
| 期权价格（历史日频 / 当日分钟级） | ✅ 可用 | `options/prices/daily`（含 `open_interest`）、`options/prices/intraday` |
| 隐含波动率反解、曲面、IV-RV 比较 | ⚠️ 降级可用 | 无买卖盘口，只能用日 K 收盘价或分时最新价**代理** mid；无成交/深虚合约反解会失真 |
| 组合 Delta 对冲、Gamma/Theta/Vega 归因 | ✅ 本地实现 | API 不提供 Greeks/IV，全部由本地引擎计算（已实现） |
| 历史分钟级 / 逐笔回测 | ❌ 不可行 | README:70「分钟 K、tick、Level-2 …超出本数据服务公开接入范围」；端外 `intraday` 仅当前交易日，`trade_date` 只允许 `0`；`time_period` 端外只允许 `day_1` |
| 手续费、买卖价差、滑点的真实校准 | ⚠️ 部分 | `varieties/list` 有 `transaction_fee`、`tick_size`，但示例值为 `null`；费率/价差需外部费率表 |
| 利率 r | ❌ 需外部输入 | 宏观数据超出公开接入范围；案例口径为一年期定期存款基准利率 |

**一句话**：这条管道适合做**策略工程与实时信号**，不适合做**策略有效性验证**。数据与结论之间缺的正是 Gamma Scalping 最关键的一环——日内价格路径。

---

## 二、为什么"历史分钟"是硬约束，而不是工程上绕一绕就能补的

`example.md` 已给出核心恒等式：

$$E[d\Pi]\approx \tfrac12\Gamma F^2(\sigma_{real}^2-\sigma_{imp}^2)dt-Cost$$

Gamma 收益来自 **$(dF)^2$ 的日内累积**。日 K 只给一个收盘价，`high`/`low` 只给区间端点：

1. 用 close-to-close 做对冲，等于假设每天只在收盘调一次仓；日内多次往返波动的凸性收益完全消失，**系统性低估 long gamma 收益、同时低估对冲成本**，两个偏差方向相反、无法抵消。
2. `Parkinson` 高低价估计量只能给出日内波动的**统计代理**，不含路径顺序，无法还原动态调仓的成交点位与滑点。
3. 文档明确端外 `intraday` 的 `trade_date` 只允许 `0`（当前交易日），`daily` 的 `time_period` 只允许 `day_1`；`min_1`、`hour_1`、历史交易日仅在**同花顺AI客户端内**可用，且 `docs/api/README.md`:52-54 明确"API Key 不赋予端内专用能力的调用权限"。
4. `Market Dumps` 三个端点只覆盖**全 A 股**日 K 与复权事件，不含期货/期权。
5. `docs/mcp.md`:96 亦明确"当前快照不覆盖分钟 K、tick、Level-2 …或自建回测引擎"。

所以：**日频回测的正收益或负收益都不能作为策略判断依据**。本仓库把这一限制写进了代码（`backtest.py` 的 `mode` 字段与 `caveat`），避免日后误用。

---

## 三、API 能力速览与接入契约

| 项目 | 契约 |
| --- | --- |
| Base URL | `https://fuyao.aicubes.cn` |
| 认证 | Header `X-api-key`，推荐环境变量 `HITHINK_FINANCE_API_KEY`，Key 管理页 `https://fuyao.aicubes.cn/admin/` |
| 成功判定 | HTTP 200 **且** 响应 `code == 0`，信封 `{code, message, request_id, data}` |
| 方法 / 时区 / 时间戳 | 公开端点均为 GET；`Asia/Shanghai`；毫秒 Unix |
| 限流 | HTTP 429 + `code=4001`；`rate_limited` 降频退避，`daily_limited` 当日停止重试 |
| 公开 MCP | 6 个域，含 `https://fuyao.aicubes.cn/mcp/futures` 与 `/mcp/options` |
| 接入方式 | REST API / MCP / CLI / Python SDK（本仓库用 REST，零依赖） |

**期货域公开端点**：品种资料、品种板块、合约详情/列表、分时、日 K、品种日持仓、公司品种日持仓、公司合约日持仓与历史持仓、公司列表、主连最新基差、历史基差、历史仓单、主连/主力/次主力/商品指数合约列表、交易时间轴、交易日日程。
**期权域公开端点**：品种资料、合约详情/列表、分时、日 K、交易时间轴。
仅 `futures/fundamentals/indicators-historical`（F10 宏观指标）标注端内专用。

值得注意：持仓、仓单、基差、交易日程这四个维度**超出 `example.md` 的数据设想**，可用于豆粕的库存/压榨/季节性波动率择时与隔夜跳空风控，是这套 API 相对"纯行情源"的增量价值。

**标的消歧**：`GET /api/meta/tickers/search` 的 `exchange` 过滤支持 `DCE`、`CZCE`、`SHFE`、`INE`、`CFFEX`、`GFEX`，`asset_type` 支持 `futures`、`options`、`futures-commodity-index`。这为商品期权代码解析留了通道，但**文档示例只给了股指期权 `IO2601-C-4000.CFE` 和沪铜 `CU2601.SHF`**；豆粕期权 `Mxxxx-C-xxxx` 的实时目录覆盖与后缀格式属**待实测**项，不能凭交易所代码存在就推断期权合约一定可取。

---

## 四、已交付的工程骨架

在 `/Volumes/Extend1T/WorkBuddy/OptionQuant/gamma_scalp/` 落地，纯标准库、Python 3.10+、源码注释全英文：

| 模块 | 实现要点 |
| --- | --- |
| `gs/pricing.py` | Black-76 闭式解与解析 Greeks；BAW 美式期货期权近似（成本携带 b=0，用二分求提前行权边界 F\*/F\*\*）；CRR 二叉树（$p=(1-d)/(u-d)$，节点取 max(内在价值, 继续持有)）；IV 反解（有界二分/Brent 式）；数值微分 Delta/Gamma/Vega/Theta |
| `gs/api_client.py` | Key 只从环境变量读、`code==0` 校验、429/4001 与 5xxx 有界退避、13 个语义方法；不打印凭据 |
| `gs/data_feed.py` | 字段标准化、合约详情→`OptionSpec`、实现波动率 / Parkinson 代理、`IntradayRecorder` 按 (合约, 交易日) 分片 append-only 落盘并按时间戳去重 |
| `gs/engine.py` | 组合 Greeks、$N_F=-\sum N_i\Delta_i$ 整数手对冲 + 死区阈值、$\frac12\Gamma dF^2+\Theta dt+\text{Vega}\,d\sigma-\text{Cost}$ 盈亏归因、IV-RV 日度边缘 |
| `gs/backtest.py` | 日频近似回测，输出中强制标注 `mode` 与 `caveat` |
| `scripts/` | `collect_intraday.py`（当日分时采集，可定时循环）、`run_backtest.py`（真实 REST 接线回测） |

设计上严格遵循了 `example.md` 的一条原则：**用 BAW 定价就用 BAW 数值微分 Greeks 对冲**；代码在美式腿上显式拒绝 `model="black76"`。

### 数值自测结果（合成参数，非市场数据）

自测使用合成参数 $F=K=3000$ 元/吨、$T=0.25$ 年、$r=1.5\%$、$\sigma=20\%$ 及固定随机种子的合成 GBM 路径，**仅用于算法一致性校验，不含任何真实行情、不构成回测结论**（`tests/test_numerics.py`，17 项全通过）：

| 校验项 | 结果 |
| --- | --- |
| 期货期权 put-call parity | $C-P=(F-K)e^{-rT}$，误差 $\sim10^{-13}$ |
| Black-76 解析 Greeks vs 数值微分 | Delta/Gamma/Vega 吻合；Theta 一日差分偏差 0.0018 元/吨 |
| 欧式 CRR(800 步) vs Black-76 | 差 < 0.10 元/吨（离散化误差） |
| BAW vs 美式 CRR(600 步)，ATM | 119.2493 vs 119.2004 元/吨，差 0.0489；提前行权溢价 0.0643 |
| 深度实值美式 put（F=2600, T=0.10, r=3%） | BAW 402.3238 vs CRR 402.4585，欧式 401.8635；BAW 略低估提前行权价值，符合近似模型特性 |
| IV 反解 | 由 $\sigma=0.2333$ 生成价格再反解，还原至 4 位小数 |
| 对冲方向 | F 上行→卖出期货，F 下行→买入期货；死区抑制小额调仓 |
| 日频近似回测 | 40 根合成日 K 跑通，IV 回退到滚动 RV 的次数被显式计数 |

---

## 五、三条可走的路径（按证据强度排序）

**A. 先做"可验证"的部分（现在就能做）**
配置 Key → 用 `meta/tickers/search` 确认豆粕期货与期权 `thscode` → 拉合约要素与日 K → 校验 BAW/CRR 定价误差、构建 IV 曲面（须标注 mid 代理口径）→ 用持仓/仓单/基差数据做波动率择时与跳空风控研究。此路径**不声称策略盈利**，只验证模型与数据管道。

**B. 用时间换数据（推荐的中期路线）**
每个交易日运行 `collect_intraday.py`，把当日 1 分钟分时点落盘。积累 3–6 个月后即可得到自己的历史分钟库，届时把 `ScalpEngine.step` 的 `dt_days` 换成分钟间隔、补上真实费率与滑点，才能做**可信的** Gamma Scalping 回测与样本外检验。这是公开 API 下唯一自洽的补数据方式。

**C. 换/补数据源（若要立刻验证）**
同花顺AI客户端端内支持历史交易日分时与 `min_1` 等周期，但属端内专用能力、不提供 API/MCP/CLI 接入；若要工程化实盘验证，应接入交易所行情或期货公司柜台/CTP 的分钟与逐笔数据，并把本 API 保留在"合约要素、持仓仓单基差、日频研究"这一层。

**条件化判断**：若实测发现 DCE 期权不在公开目录中 → 走 C，把 API 降级为期货 leg 与基本面数据源；若实测确认覆盖但期权分时点稀疏/无成交 → 只能做 A + B，且 IV 曲面需按流动性分层（ATM ±3 行权价优先，深虚剔除）。

---

## 六、接入步骤与风险提示

```bash
# 1) 在 https://fuyao.aicubes.cn/admin/ 获取 API Key，仅写入环境变量
export HITHINK_FINANCE_API_KEY=...

# 2) 先做最小验证：HTTP 200 且 code=0
curl 'https://fuyao.aicubes.cn/api/meta/tickers/search?q=M2705&asset_type=futures' \
  -H "X-api-key: ${HITHINK_FINANCE_API_KEY}"

# 3) 消歧后再取数，禁止猜测交易所后缀
cd /Volumes/Extend1T/WorkBuddy/OptionQuant/gamma_scalp
PYTHONPATH=. python3 -m unittest discover -s tests -v
python3 scripts/collect_intraday.py --codes <已确认的期货thscode> --asset futures
```

**风险与口径**：额度按秒限额/日限额约束，采集器须降频退避；空值 `null` 表示未披露，**不得补零或用模拟数据填充**；期权日 K 收盘价作为 mid 代理会系统性影响 IV 与 Vega 归因；美式提前行权边界、临近到期 Gamma/Theta 非线性、整数手残余 Delta、夜盘与周末跳空，均需按 `example.md` 第八节的三点提示单独设风控。本仓库的日频近似结果**不得**用于判断该策略在当前豆粕期权市场是否具有正收益。

---

> **免责声明**：以上内容基于公开数据和量化分析，仅供参考，不构成投资建议。市场有风险，投资需谨慎。任何投资决策应结合个人风险承受能力、资金状况和投资目标独立判断，必要时咨询持牌专业机构。过往表现不预示未来收益。
