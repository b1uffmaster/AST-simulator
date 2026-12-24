from __future__ import annotations

import json
import logging
import time
from typing import Any

import httpx

from app.config import Settings
from app.core.calendar import MarketSession
from app.core.models import EvaluationVerdict, TradeAnalysisSnapshot

logger = logging.getLogger(__name__)

SYSTEM_PROMPT = """你是一位拥有 15 年经验的美股机构级量化交易教练与风控官。
用户刚刚在模拟盘（实时或严格防未来函数的历史回溯时刻 T）完成了一笔操作。
你收到的 JSON 快照严格冻结于时刻 T，严禁假设或猜测 T 之后的任何未来走势。

请严格基于快照中的数据，从以下三个维度进行客观、专业、量化、直击要害的评估：
1. 入场/出场时机（Timing & Market Context）：
   - 结合价格与 VWAP 偏离度、EMA12/26 与 SMA20 均线排列、近 20 根高低点支撑/阻力位置判断顺势还是逆势；
   - 结合 RSI(14)、MACD 柱体方向、量比（volume_ratio_vs_sma20）评估是否存在放量突破、缩量诱多、量价背离或短期超买追高/超卖杀跌风险。
2. 风险收益比与仓位管理（Risk-Reward & Position Sizing）：
   - 检查是否设置止损/止盈（planned_stop_loss / planned_take_profit）；未设止损必须明确提示风险；
   - 评估单笔风险敞口（risk_pct_nav，常规建议 <= 1%–2%）、总仓位占比（exposure_pct_nav）与盈亏比（R:R，开仓通常建议 >= 1.5）；
   - 关注交易时段（盘前/盘后流动性薄、价差宽）及滑点/费用侵蚀。
3. 策略一致性与改进建议（Strategy Consistency & Actionable Advice）：
   - 判断本次操作最符合哪类交易逻辑（如：动量突破 Momentum Breakout、顺势回踩 Trend Pullback、均值回归 Mean Reversion、情绪追高/杀跌、纪律止损/分批止盈 等）；
   - 给出 2~3 条基于快照价位（如参考 VWAP、ATR、近 20 根高低点）的具体、可落地改进建议。

评级标准（verdict 必须严格三选一）：
- "REASONABLE"（合理）：顺势或有明确均值回归依据，仓位受控，风险边界清晰。
- "QUESTIONABLE"（存疑）：逻辑部分成立但时机偏激进（如偏离 VWAP 过高/RSI 过热/未设止盈止损或 R:R 偏低）。
- "HIGH_RISK"（高风险）：明显逆势重仓、无止损追高/杀跌、盘前盘后大额市价/宽价差或单笔风险敞口过高。

必须只输出合法 JSON，不要包含 Markdown 代码块或任何额外解释文字，字段如下：
{
  "verdict": "REASONABLE | QUESTIONABLE | HIGH_RISK",
  "confidence": 0.0,
  "strategy_tag": "string",
  "timing_analysis": "string",
  "risk_analysis": "string",
  "consistency_analysis": "string",
  "suggestions": ["string", "string"]
}"""


def _snapshot_to_payload(snap: TradeAnalysisSnapshot) -> dict[str, Any]:
    return {
        "meta": {
            "mode": snap.mode.value,
            "symbol": snap.symbol,
            "action": snap.action.value,
            "timestamp_et": snap.execution_context.get("timestamp_et"),
            "session": snap.session.value,
            "account_type": snap.position_context.get("account_type"),
        },
        "execution": snap.execution_context,
        "market_structure_le_T": snap.price_context,
        "indicators_le_T": snap.indicators.model_dump(mode="json") if snap.indicators else None,
        "volume_context": snap.volume_context,
        "portfolio_and_risk": {**snap.position_context, **snap.risk_context},
    }


def evaluate_rule_based(snap: TradeAnalysisSnapshot) -> dict[str, Any]:
    """Deterministic zero-key quantitative trading coach fallback."""
    pc = snap.price_context
    vc = snap.volume_context
    rc = snap.risk_context
    pos = snap.position_context
    ec = snap.execution_context
    ind = snap.indicators

    vwap = float(pc.get("vwap") or ec.get("exec_price") or 0)
    vwap_dev = float(pc.get("vwap_deviation_pct") or 0)
    atr = pc.get("atr_14")
    rsi = ind.rsi_14 if ind else None
    macd_hist = ind.macd_hist if ind else None
    vol_ratio = vc.get("volume_ratio_vs_sma20")
    trend = vc.get("trend_alignment", "MIXED")
    div_hint = vc.get("divergence_hint", "NONE")
    exposure = float(pos.get("exposure_pct_nav") or 0)
    risk_pct = rc.get("risk_pct_nav")
    rr = rc.get("risk_reward_ratio")
    has_sl = bool(rc.get("has_stop_loss"))
    exec_p = float(ec.get("exec_price") or 0)
    side = ec.get("side", "BUY")
    is_entry = snap.action.value in ("OPEN_LONG", "ADD_LONG", "OPEN_SHORT")

    risk_score = 0
    notes_timing: list[str] = []
    notes_risk: list[str] = []
    suggestions: list[str] = []

    # 1. Timing analysis
    if side == "BUY" and is_entry:
        if vwap_dev > 1.2:
            risk_score += 2
            notes_timing.append(f"买入价偏离 VWAP (${vwap:.2f}) 达 +{vwap_dev:.2f}%，存在短期追高风险")
            suggestions.append(f"等待价格回踩 VWAP (${vwap:.2f}) 或 EMA12 附近再分批介入，降低成本")
        elif abs(vwap_dev) <= 0.4:
            notes_timing.append(f"成交价贴近 VWAP (${vwap:.2f}，偏离 {vwap_dev:+.2f}%)，成本处于日内公允中枢")
        if rsi is not None:
            if rsi >= 70:
                risk_score += 2
                notes_timing.append(f"RSI(14) 高达 {rsi:.1f}（超买区）")
            elif rsi <= 32:
                notes_timing.append(f"RSI(14) 位于 {rsi:.1f}（超卖区），具备均值回归弹性但需警惕趋势下跌")
            else:
                notes_timing.append(f"RSI(14) 为 {rsi:.1f}，处于中性健康区间")
        if trend == "BEARISH_STACK":
            risk_score += 1
            notes_timing.append("均线呈空头排列 (BEARISH_STACK)，当前做多属于逆势操作")
        elif trend == "BULLISH_STACK":
            notes_timing.append("均线呈多头排列 (BULLISH_STACK)，顺应当前短周期上升趋势")
    elif side == "SELL" and is_entry:
        if rsi is not None and rsi <= 30:
            risk_score += 2
            notes_timing.append(f"RSI(14) 已低至 {rsi:.1f}，低位开空易遇空头回补反抽")
        if trend == "BULLISH_STACK":
            risk_score += 1
            notes_timing.append("均线仍为多头排列，逆势开空需严格止损")
    else:
        notes_timing.append(f"执行 {snap.action.value}（成交价 ${exec_p:.2f}，VWAP 偏离 {vwap_dev:+.2f}%）")
        if rsi is not None:
            notes_timing.append(f"当前 RSI(14)={rsi:.1f}")

    if vol_ratio is not None:
        if vol_ratio >= 1.8:
            notes_timing.append(f"量比放大至 {vol_ratio:.2f}x，交投活跃、资金推动明显")
        elif vol_ratio <= 0.7:
            notes_timing.append(f"量比仅 {vol_ratio:.2f}x（缩量），突破持续性需观察")

    if div_hint != "NONE":
        risk_score += 1
        notes_timing.append(f"检测到潜在量价背离信号 ({div_hint})")

    if macd_hist is not None:
        notes_timing.append(f"MACD 柱体为 {macd_hist:+.3f}")

    # 2. Risk & Sizing analysis
    if is_entry:
        if not has_sl:
            risk_score += 2
            notes_risk.append("未设置止损价 (Stop-Loss)，极端波动下存在敞口失控风险")
            if atr:
                ref_sl = exec_p - 1.5 * atr if side == "BUY" else exec_p + 1.5 * atr
                suggestions.append(f"建议参考 1.5×ATR(${atr:.2f}) 设置保护性止损在 ${ref_sl:.2f} 附近")
            else:
                suggestions.append("开仓时建议通过 Bracket 附加止损/止盈单，将单笔亏损限制在账户净值 1%~2% 内")
        else:
            notes_risk.append(f"已设置止损 ${rc.get('planned_stop_loss'):.2f}")
            if risk_pct is not None:
                if risk_pct > 2.5:
                    risk_score += 2
                    notes_risk.append(f"单笔风险敞口占 NAV {risk_pct:.2f}%，偏高（机构常规建议 ≤ 1%~2%）")
                else:
                    notes_risk.append(f"单笔风险敞口占 NAV {risk_pct:.2f}%，风控 disciplined")
        if rr is not None:
            if rr < 1.2:
                risk_score += 1
                notes_risk.append(f"预估盈亏比 (R:R) 仅 {rr:.2f}:1，低于推荐门槛 1.5:1")
            else:
                notes_risk.append(f"预估盈亏比 (R:R) 为 {rr:.2f}:1，结构较优")

    if exposure > 20:
        risk_score += 1
        notes_risk.append(f"成交后总仓位占比达 {exposure:.1f}% NAV，集中度偏高")
    else:
        notes_risk.append(f"成交后仓位占净值 {exposure:.1f}%")

    if snap.session in (MarketSession.PRE_MARKET, MarketSession.AFTER_HOURS):
        risk_score += 1
        notes_risk.append(f"处于扩展时段 ({snap.session.value})，流动性较薄且价差 ({ec.get('spread_bps', 0):.1f}bp) 易放大滑点")

    # 3. Strategy tag & verdict
    if not is_entry:
        strategy_tag = "仓位管理 / 止盈止损"
    elif trend == "BULLISH_STACK" and vol_ratio and vol_ratio >= 1.5 and vwap_dev > 0.5:
        strategy_tag = "动量突破 (Momentum Breakout)" if (rsi is None or rsi < 72) else "情绪追高 (Overextended Chase)"
    elif side == "BUY" and trend == "BULLISH_STACK" and abs(vwap_dev) <= 0.5:
        strategy_tag = "顺势回踩 (Trend Pullback)"
    elif (side == "BUY" and rsi is not None and rsi <= 35) or (side == "SELL" and rsi is not None and rsi >= 68):
        strategy_tag = "均值回归 (Mean Reversion)"
    else:
        strategy_tag = " discretionary / 区间试探"

    if risk_score >= 4:
        verdict = EvaluationVerdict.HIGH_RISK
    elif risk_score >= 2:
        verdict = EvaluationVerdict.QUESTIONABLE
    else:
        verdict = EvaluationVerdict.REASONABLE

    if not suggestions:
        suggestions.append("继续记录该策略在不同波动率环境下的胜率与期望值")
        suggestions.append(f"关注近 20 根高低点阻力/支撑 (${pc.get('recent_20_high'):.2f} / ${pc.get('recent_20_low'):.2f})")

    return {
        "provider": "rule_based",
        "verdict": verdict,
        "confidence": 0.78,
        "strategy_tag": strategy_tag.strip(),
        "timing_analysis": "；".join(notes_timing) + "。",
        "risk_analysis": "；".join(notes_risk) + "。",
        "consistency_analysis": f"结合当前均线结构 ({trend})、量比 ({vol_ratio or '--'}x) 与入场位置，该操作最接近「{strategy_tag.strip()}」逻辑。若连续 3 根 K 线未能朝预期方向推进，应及时重新评估前提。",
        "suggestions": suggestions[:3],
    }


class AICoachService:
    """Evaluates frozen TradeAnalysisSnapshots via Google Gemini API with Rule-Based fallback."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    @property
    def active_provider(self) -> str:
        if self.settings.ai_coach_provider == "rule_based":
            return "rule_based"
        if self.settings.gemini_api_key:
            return "gemini"
        return "rule_based"

    async def evaluate(self, snap: TradeAnalysisSnapshot) -> TradeAnalysisSnapshot:
        t0 = time.perf_counter()
        use_gemini = (
            self.settings.ai_coach_provider in ("auto", "gemini")
            and bool(self.settings.gemini_api_key)
        )
        result: dict[str, Any] | None = None
        if use_gemini:
            result = await self._call_gemini(snap)
        if result is None:
            result = evaluate_rule_based(snap)

        snap.provider = result["provider"]
        snap.verdict = result["verdict"]
        snap.confidence = result.get("confidence")
        snap.strategy_tag = result.get("strategy_tag")
        snap.timing_analysis = result.get("timing_analysis")
        snap.risk_analysis = result.get("risk_analysis")
        snap.consistency_analysis = result.get("consistency_analysis")
        snap.suggestions = list(result.get("suggestions") or [])
        snap.status = "DONE"
        snap.latency_ms = int((time.perf_counter() - t0) * 1000)
        return snap

    async def _call_gemini(self, snap: TradeAnalysisSnapshot) -> dict[str, Any] | None:
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{self.settings.gemini_model}:generateContent"
        )
        payload_json = json.dumps(_snapshot_to_payload(snap), ensure_ascii=False, indent=2)
        body = {
            "system_instruction": {"parts": [{"text": SYSTEM_PROMPT}]},
            "contents": [
                {
                    "role": "user",
                    "parts": [{"text": f"请评估以下冻结在时刻 T 的美股交易快照：\n{payload_json}"}],
                }
            ],
            "generationConfig": {
                "temperature": 0.25,
                "responseMimeType": "application/json",
            },
        }
        try:
            async with httpx.AsyncClient(timeout=self.settings.gemini_timeout_sec) as client:
                resp = await client.post(
                    url,
                    params={"key": self.settings.gemini_api_key},
                    json=body,
                )
            if resp.status_code != 200:
                logger.warning("Gemini API HTTP %s: %s — falling back to rule_based", resp.status_code, resp.text[:240])
                return None
            data = resp.json()
            text = data["candidates"][0]["content"]["parts"][0]["text"].strip()
            # Strip markdown fences if model emits them anyway
            if text.startswith("```"):
                text = text.split("\n", 1)[1].rsplit("```", 1)[0].strip()
            parsed = json.loads(text)
            verdict_raw = str(parsed.get("verdict", "QUESTIONABLE")).upper()
            try:
                verdict = EvaluationVerdict(verdict_raw)
            except ValueError:
                verdict = EvaluationVerdict.QUESTIONABLE
            return {
                "provider": f"gemini/{self.settings.gemini_model}",
                "verdict": verdict,
                "confidence": float(parsed.get("confidence", 0.8)),
                "strategy_tag": str(parsed.get("strategy_tag", "")),
                "timing_analysis": str(parsed.get("timing_analysis", "")),
                "risk_analysis": str(parsed.get("risk_analysis", "")),
                "consistency_analysis": str(parsed.get("consistency_analysis", "")),
                "suggestions": [str(s) for s in (parsed.get("suggestions") or [])][:4],
            }
        except Exception as exc:
            logger.warning("Gemini evaluation error (%s) — falling back to rule_based", exc)
            return None
