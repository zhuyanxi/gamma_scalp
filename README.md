# gamma_scalp

商品期货期权 Gamma Scalping 研究骨架，数据层对接
[Hithink-Tech-Org/Financial-API](https://github.com/Hithink-Tech-Org/Financial-API)（同花顺金融数据服务）。
零第三方依赖，Python 3.10+，源码注释一律英文。

**先读 [FEASIBILITY-2026-12-22.md](FEASIBILITY-2026-12-22.md)**：公开 API 不提供历史分钟 K、
逐笔、买卖盘口，所以本仓库的日频回测只是接线与成本敏感性工具，**不能证明策略盈利**。

## 目录

| 路径 | 作用 |
| --- | --- |
| `gs/pricing.py` | Black-76 闭式解与解析 Greeks；BAW 美式期货期权近似（b=0）；CRR 二叉树校验；IV 反解；数值微分 Greeks |
| `gs/api_client.py` | REST 适配：`X-api-key`、`code==0` 校验、429/4001 退避、业务域方法 |
| `gs/data_feed.py` | 字段标准化、合约要素→`OptionSpec`、实现波动率、当日分时 append-only 落盘 |
| `gs/engine.py` | 组合 Greeks、整数手 Delta 中性对冲（带死区）、Gamma/Theta/Vega/Cost 归因、IV-RV 边缘 |
| `gs/backtest.py` | 日频近似回测（明确标注局限） |
| `scripts/collect_intraday.py` | 每交易日采集当日分时点，逐步积累本地分钟库 |
| `scripts/run_backtest.py` | 走真实 REST 接口跑日频近似回测 |
| `tests/test_numerics.py` | 17 项数值自测，全部使用合成参数，非市场数据 |

## 快速开始

```bash
cd /Volumes/Extend1T/WorkBuddy/OptionQuant/gamma_scalp
PYTHONPATH=. python3 -m unittest discover -s tests -v

# 需要 API Key 时（https://fuyao.aicubes.cn/admin/）
export HITHINK_FINANCE_API_KEY=...
python3 scripts/collect_intraday.py --codes M2705.DCE --asset futures --root ./data/intraday
python3 scripts/run_backtest.py --futures-code M2705.DCE \
  --option-codes M2705-C-3000.DCE,M2705-P-3000.DCE --as-of 2026-12-22 \
  --out ./out.json
```

`--futures-code` / `--option-codes` 必须是完整 `thscode`。示例中的代码只是格式示意，
实际合约是否存在、后缀是否正确，需先经 `/api/meta/tickers/search` 消歧确认。

## 关键口径

- 1 手豆粕期权 = 1 手豆粕期货 = 10 吨；组合 Delta 直接以"期货手数"计：`N_F = -Σ N_i Δ_i`。
- BAW 定价与 BAW 数值微分 Greeks 必须配套使用（美式腿禁止用 Black-76 Greeks 对冲，代码已强制）。
- 期权日 K 收盘价是缺失的买卖中间价的**代理**，不是真实 mid；反解出的 IV 需标注该口径。
- 费率、滑点、无风险利率均为外部输入，默认占位值 0，不得从数据里"推"出来。
- 所有时间戳为毫秒 Unix，日期按 `Asia/Shanghai` 解释。
