# bmnreth 中文版 · BMNR 股价、ETH 国库净值与实时 mNAV 看板

参考 `bmnreth.com/app` 极简白底薄荷绿风格打造的**全中文、去期权精简版**网站，**100% 零成本托管在 GitHub Pages + GitHub Actions**，无需服务器、无需登录、无需验证码！

## 核心功能
- **顶部实时行情栏**：BMNR（1D/1W/1M、IV/HV）、ETH（浏览器每 5 秒直连 Binance 实时跳动 + Deribit DVOL）、实时 NAV 折溢价与每股 NAV。
- **ETH 国库与 mNAV 核心估值卡**：实时重算 `NAV / 股`、`mNAV`、`总 NAV`、`总市值`、ETH 持仓市值、每股含 ETH、1 ETH 等效股数与全网占比。
- **BMNR / ETH 双轴 K 线与 mNAV 走势图**：集成 TradingView Lightweight Charts，支持 `1H / 4H / 1D` 周期切换与十字线悬停。
- **双波动率指针仪表盘**：BMNR 30日 IV Rank/百分位 + Deribit ETH DVOL Rank/百分位（支持 `1年 / 3月` 切换）。
- **BMNR 30日 IV vs HV 对比曲线** + **BitMine 数字资产国库全明细**（ETH、质押年化产出、BTC、Beast、Eightco、现金）。
- **交互式 mNAV 目标价计算器**：自由拖动 ETH 价格与 mNAV 倍数，即时测算 BMNR 理论股价与涨跌空间。

## 如何更新 BitMine 最新周度 ETH 持仓公告
当 BitMine 每周发布新公告增持 ETH 或回购股票时，只需直接在 GitHub 网页编辑 [`data/treasury.json`](data/treasury.json) 中的 `eth_held`、`shares_outstanding` 或 `cash_and_securities_usd` 并提交，网站将在下一次自动刷新时立即生效。
