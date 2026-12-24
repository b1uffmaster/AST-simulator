# Marron — 美股实时行情监控与模拟交易系统 (Paper Trading)

一个基于 **Python FastAPI + WebSocket + SQLite (WAL)** 后端与 **React + TypeScript + Vite + Lightweight Charts** 前端构建的美股实时行情监控与模拟交易终端。

## 功能概览
- **多数据源抽象 (`MarketDataProvider`)**：内置 `MockReplayProvider`（零 Key 开箱运行），完整实现 **Alpaca**（WebSocket `iex` / `sip` / `test` + REST 快照与历史 K 线），并预留 **Polygon.io** 与 **Finnhub** 适配器。
- **实时量化指标与告警**：增量 O(1) 计算 **VWAP**（按 ET 交易日重置）、**SMA(20)**、**EMA(12/26)**、**Wilder RSI(14)**、**MACD(12,26,9)** 及量比；支持价格突破、放量异动与盘前/盘后波动实时告警。
- **模拟撮合与订单状态机 (OMS)**：支持 **Market / Limit / Stop-Loss / Take-Profit**、**DAY / GTC / IOC / FOK**、部分成交（受 L1 Bid/Ask 深度约束）、滑点与冲击成本、佣金 / SEC / FINRA TAF 规费、盘前/盘后仅限限价单、Bracket/OCO 互斥撤单。
- **投资组合会计与风控**：预置 **现金账户 (T+1)** 与 **融资账户 (Reg T 2x)**（各 $100,000），实时计算 Cost Basis、未实现/已实现盈亏、NAV、历史最大回撤（Max Drawdown），支持单笔仓位上限与自动止损平仓。

## 快速启动（Windows 启动器）
直接双击项目根目录的 **[start.bat](start.bat)** 即可一键启动前后端、等待就绪并自动打开浏览器：
- 快捷键：`[O]` 打开前端、`[B]` 打开 API 文档、`[E]` 编辑 `.env`、`[L]` 打开日志目录、`[R]` 刷新状态、`[Q]` 停止并退出
- 如需手动强制停止后台服务，双击 **[stop.bat](stop.bat)**
- 查看状态：`.\launcher.ps1 -Action status`

## 1. 配置 Alpaca API Key（可选）
```powershell
Copy-Item .env.example .env
```
编辑 `.env`：
```env
MARKET_DATA_PROVIDER=alpaca
ALPACA_API_KEY=你的_KEY_ID
ALPACA_API_SECRET=你的_SECRET_KEY
# 免费层用 iex，付费 SIP 用 sip，非交易时段链路测试可用 test (FAKEPACA)
ALPACA_FEED=iex
```
> 若留空或 `MARKET_DATA_PROVIDER=auto` 未检测到 Key，系统会自动降级为内置 Mock 模拟器，并在界面顶部提示。

## 2. 启动后端 (FastAPI + WebSocket)
```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```
API 文档：`http://localhost:8000/docs`

## 3. 启动前端 (React + TypeScript + Vite)
> 若本机尚未安装 Node.js，可运行 `winget install OpenJS.NodeJS.LTS` 安装后重开终端。
```powershell
cd frontend
npm install
npm run dev
```
访问终端：`http://localhost:5173`

## 4. 运行测试
```powershell
cd backend
pytest -v
```
