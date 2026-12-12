from dataclasses import dataclass
import pandas as pd
from config import MultiBotConfig, classify_asset_group
from indicators import enrich_indicators


@dataclass
class AssetSignalPlan:
    symbol: str
    asset_group: str
    action: str  # "LONG", "SHORT", or "HOLD"
    score: float  # 0.0 - 100.0 (Dùng để xếp hạng ưu tiên Top kèo tối ưu nhất)
    reason: str
    htf_bias: str  # "BULLISH", "BEARISH", or "NEUTRAL"
    entry_price: float
    sl_price: float
    tp1_price: float
    tp2_price: float
    sl_pct_actual: float
    tp1_pct_actual: float
    tp2_pct_actual: float
    metrics: dict


def calculate_sl_tp_levels(
    side: str, entry_price: float, atr_value: float, cfg: MultiBotConfig
) -> tuple[float, float, float, float, float, float]:
    if cfg.use_atr_dynamic_sl_tp and atr_value > 0 and entry_price > 0:
        atr_pct = atr_value / entry_price
        sl_pct = min(max(2.0 * atr_pct, 0.016), 0.032)
        tp1_pct = min(max(1.6 * atr_pct, 0.014), 0.025)
        tp2_pct = min(max(3.4 * atr_pct, 0.030), 0.055)
    else:
        sl_pct = cfg.sl_pct
        tp1_pct = cfg.tp1_pct
        tp2_pct = cfg.tp2_pct

    if side.upper() == "LONG":
        sl_price = entry_price * (1.0 - sl_pct)
        tp1_price = entry_price * (1.0 + tp1_pct)
        tp2_price = entry_price * (1.0 + tp2_pct)
    else:
        sl_price = entry_price * (1.0 + sl_pct)
        tp1_price = entry_price * (1.0 - tp1_pct)
        tp2_price = entry_price * (1.0 - tp2_pct)

    return sl_price, tp1_price, tp2_price, sl_pct, tp1_pct, tp2_pct


def _compute_opportunity_score(
    side: str,
    is_crossover: bool,
    c: pd.Series,
    prev: pd.Series,
    h: pd.Series,
    h_prev: pd.Series,
    priority_bonus: float,
    atr_spike_ratio: float,
) -> float:
    """
    Chấm điểm chất lượng kèo (0 - 100 điểm) để chọn ra tối đa 3 lệnh tối ưu nhất:
    1. Sức mạnh & độ dốc xu hướng 1H (0 - 30đ)
    2. Độ sắc nét điểm vào 15m & thân nến xác nhận (0 - 25đ)
    3. Xung lực MACD & Dòng tiền Volume (0 - 20đ)
    4. Vị trí RSI tối ưu (còn dư địa tăng/giảm rộng) & độ êm ATR (0 - 15đ)
    5. Độ ưu tiên nhóm tài sản (BTC/ETH: 10đ, XAU: 9đ, TradFi: 8đ) (0 - 10đ)
    """
    score = 0.0

    # 1. Xu hướng 1H (tối đa 30đ)
    score += 18.0
    if side == "LONG":
        if h["ema20"] > h_prev["ema20"]:
            score += 7.0
        ema_gap_pct = max(0.0, (h["ema20"] - h["ema50"]) / max(h["ema50"], 1e-10))
    else:
        if h["ema20"] < h_prev["ema20"]:
            score += 7.0
        ema_gap_pct = max(0.0, (h["ema50"] - h["ema20"]) / max(h["ema50"], 1e-10))
    score += min(5.0, ema_gap_pct * 500.0)

    # 2. Điểm vào 15m & Độ dứt khoát thân nến (tối đa 25đ)
    score += 18.0 if not is_crossover else 17.0
    candle_span = max(float(c["high"] - c["low"]), 1e-10)
    body_ratio = abs(float(c["close"] - c["open"])) / candle_span
    score += min(7.0, body_ratio * 9.0)

    # 3. Xung lực MACD & Volume (tối đa 20đ)
    if side == "LONG":
        if c["macd_hist"] > 0 and c["macd_hist"] > prev["macd_hist"]:
            score += 10.0
        elif c["macd_hist"] > prev["macd_hist"]:
            score += 6.0
    else:
        if c["macd_hist"] < 0 and c["macd_hist"] < prev["macd_hist"]:
            score += 10.0
        elif c["macd_hist"] < prev["macd_hist"]:
            score += 6.0

    vol_ratio = float(c["vol_ratio"]) if pd.notna(c["vol_ratio"]) else 1.0
    score += min(10.0, max(2.0, vol_ratio * 6.5))

    # 4. Vị trí ngọt RSI & Độ êm biến động ATR (tối đa 15đ)
    rsi_val = float(c["rsi"])
    ideal_rsi = 54.0 if side == "LONG" else 46.0
    rsi_dist = abs(rsi_val - ideal_rsi)
    score += max(2.0, 10.0 - (rsi_dist * 0.55))

    if 0.65 <= atr_spike_ratio <= 1.35:
        score += 5.0
    elif atr_spike_ratio <= 1.75:
        score += 3.0
    else:
        score += 1.0

    # 5. Điểm ưu tiên nhóm tài sản của người dùng (tối đa 10đ)
    score += min(10.0, priority_bonus)

    return round(min(100.0, max(0.0, score)), 1)


def _compute_readiness_score(htf_bias: str, c: pd.Series, priority_bonus: float, cb_tripped: bool) -> float:
    """Điểm theo dõi (0 - 49đ) cho các mã đang HOLD để dễ quan sát mã nào sắp vào form."""
    if cb_tripped:
        return 0.0
    readiness = priority_bonus * 1.5  # 7.5 - 15
    if htf_bias != "NEUTRAL":
        readiness += 15.0
        if htf_bias == "BULLISH" and c["ema20"] > c["ema50"] and 42 <= c["rsi"] <= 68:
            readiness += 12.0
        elif htf_bias == "BEARISH" and c["ema20"] < c["ema50"] and 32 <= c["rsi"] <= 58:
            readiness += 12.0
    return round(min(49.0, readiness), 1)


def evaluate_asset_strategy(
    symbol: str,
    df_ltf_raw: pd.DataFrame,
    df_htf_raw: pd.DataFrame,
    live_price: float,
    cfg: MultiBotConfig,
    underlying_type: str = "",
) -> AssetSignalPlan:
    asset_group, priority_bonus = classify_asset_group(symbol, underlying_type)
    df_ltf = enrich_indicators(df_ltf_raw)
    df_htf = enrich_indicators(df_htf_raw)

    c = df_ltf.iloc[-2]
    prev = df_ltf.iloc[-3]
    h = df_htf.iloc[-2]
    h_prev = df_htf.iloc[-3]

    entry_ref = live_price if live_price > 0 else float(c["close"])
    atr_val = float(c["atr"])

    # Chốt 0: Kiểm tra thanh khoản phiên (đề phòng ngày nghỉ lễ của XAU / TradFi)
    recent_3_vol = float(df_ltf.iloc[-4:-1]["volume"].sum())
    now_utc = pd.Timestamp.now(tz="UTC")
    last_closed_dt = df_ltf.iloc[-2]["datetime"]
    candle_age_minutes = (now_utc - last_closed_dt).total_seconds() / 60.0
    market_paused = (recent_3_vol <= 0) or (candle_age_minutes > 60.0)

    # Chốt 1: Xu hướng khung lớn 1H
    htf_bull = (h["close"] > h["ema50"]) and (h["ema20"] >= h["ema50"] * 0.998)
    htf_bear = (h["close"] < h["ema50"]) and (h["ema20"] <= h["ema50"] * 1.002)
    if htf_bull and not htf_bear:
        htf_bias = "BULLISH"
    elif htf_bear and not htf_bull:
        htf_bias = "BEARISH"
    else:
        htf_bias = "NEUTRAL"

    # Chốt 5: Cầu chì bảo vệ vốn (Volatility & News-Shock Circuit Breaker)
    recent_window = df_ltf.iloc[-5:]
    max_recent_candle_range = float(recent_window["candle_range_pct"].max())
    window_high = max(float(recent_window["high"].max()), entry_ref)
    window_low = min(float(recent_window["low"].min()), entry_ref)
    window_1h_swing_pct = (window_high - window_low) / max(window_low, 1e-10)
    atr_spike_ratio = float(c["atr_spike_ratio"]) if pd.notna(c["atr_spike_ratio"]) else 1.0
    atr_pct = float(c["atr_pct"])

    cb_reasons = []
    if cfg.enable_circuit_breaker:
        if atr_spike_ratio > cfg.cb_max_atr_spike_ratio:
            cb_reasons.append(f"ATR vọt {atr_spike_ratio:.2f}x")
        if max_recent_candle_range > cfg.cb_max_candle_range_pct:
            cb_reasons.append(f"Nến 15m giật {max_recent_candle_range*100:.2f}%")
        if window_1h_swing_pct > cfg.cb_max_1h_swing_pct:
            cb_reasons.append(f"Biên độ 1h {window_1h_swing_pct*100:.2f}%")
        if atr_pct > cfg.cb_max_atr_pct:
            cb_reasons.append(f"ATR/Giá {atr_pct*100:.2f}%")

    cb_tripped = len(cb_reasons) > 0

    metrics = {
        "live_price": round(entry_ref, 4 if entry_ref < 10 else 2),
        "ltf_close": round(float(c["close"]), 2),
        "ltf_ema20": round(float(c["ema20"]), 2),
        "ltf_ema50": round(float(c["ema50"]), 2),
        "ltf_rsi": round(float(c["rsi"]), 1),
        "ltf_atr": round(atr_val, 4 if entry_ref < 10 else 2),
        "ltf_macd_hist": round(float(c["macd_hist"]), 4),
        "htf_close": round(float(h["close"]), 2),
        "htf_ema20": round(float(h["ema20"]), 2),
        "htf_ema50": round(float(h["ema50"]), 2),
        "htf_rsi": round(float(h["rsi"]), 1),
        "market_paused": market_paused,
        "cb_tripped": cb_tripped,
        "cb_reasons": cb_reasons,
        "cb_atr_spike_ratio": round(atr_spike_ratio, 2),
        "cb_max_15m_range_pct": round(max_recent_candle_range * 100, 2),
        "cb_1h_swing_pct": round(window_1h_swing_pct * 100, 2),
    }

    ref_side = "SHORT" if htf_bias == "BEARISH" else "LONG"
    ref_sl, ref_tp1, ref_tp2, ref_sl_p, ref_tp1_p, ref_tp2_p = calculate_sl_tp_levels(
        ref_side, entry_ref, atr_val, cfg
    )

    if market_paused:
        return AssetSignalPlan(
            symbol=symbol,
            asset_group=asset_group,
            action="HOLD",
            score=0.0,
            reason="Phiên tạm nghỉ hoặc không có thanh khoản mới",
            htf_bias=htf_bias,
            entry_price=entry_ref,
            sl_price=ref_sl,
            tp1_price=ref_tp1,
            tp2_price=ref_tp2,
            sl_pct_actual=ref_sl_p,
            tp1_pct_actual=ref_tp1_p,
            tp2_pct_actual=ref_tp2_p,
            metrics=metrics,
        )

    if cb_tripped:
        return AssetSignalPlan(
            symbol=symbol,
            asset_group=asset_group,
            action="HOLD",
            score=0.0,
            reason=f"[CHỐT 5 NGẮT MẠCH] {', '.join(cb_reasons)}",
            htf_bias=htf_bias,
            entry_price=entry_ref,
            sl_price=ref_sl,
            tp1_price=ref_tp1,
            tp2_price=ref_tp2,
            sl_pct_actual=ref_sl_p,
            tp1_pct_actual=ref_tp1_p,
            tp2_pct_actual=ref_tp2_p,
            metrics=metrics,
        )

    # Xét tín hiệu LONG
    ltf_uptrend = c["ema20"] > c["ema50"]
    ema_bull_cross = (prev["ema20"] <= prev["ema50"]) and (c["ema20"] > c["ema50"])
    ema_bull_pullback = (
        ltf_uptrend
        and (c["low"] <= c["ema20"] + 0.35 * atr_val)
        and (c["close"] > c["ema20"])
        and (c["close"] > c["open"])
    )
    macd_bull_ok = (c["macd_hist"] > 0) or (c["macd_hist"] > prev["macd_hist"])
    rsi_bull_ok = 44.0 <= c["rsi"] <= 68.0

    if htf_bias == "BULLISH" and rsi_bull_ok and macd_bull_ok and (ema_bull_cross or ema_bull_pullback):
        score = _compute_opportunity_score(
            "LONG", ema_bull_cross, c, prev, h, h_prev, priority_bonus, atr_spike_ratio
        )
        setup_name = "EMA20 cắt lên EMA50" if ema_bull_cross else "Pullback EMA20 rút chân"
        sl, tp1, tp2, sl_p, tp1_p, tp2_p = calculate_sl_tp_levels("LONG", entry_ref, atr_val, cfg)
        if score >= cfg.min_signal_score:
            return AssetSignalPlan(
                symbol=symbol,
                asset_group=asset_group,
                action="LONG",
                score=score,
                reason=f"1H BULL + 15m {setup_name} (RSI={c['rsi']:.1f}, Score={score})",
                htf_bias=htf_bias,
                entry_price=entry_ref,
                sl_price=sl,
                tp1_price=tp1,
                tp2_price=tp2,
                sl_pct_actual=sl_p,
                tp1_pct_actual=tp1_p,
                tp2_pct_actual=tp2_p,
                metrics=metrics,
            )
        return AssetSignalPlan(
            symbol=symbol,
            asset_group=asset_group,
            action="HOLD",
            score=score,
            reason=f"Có form LONG nhưng điểm tối ưu ({score}) < ngưỡng {cfg.min_signal_score}",
            htf_bias=htf_bias,
            entry_price=entry_ref,
            sl_price=sl,
            tp1_price=tp1,
            tp2_price=tp2,
            sl_pct_actual=sl_p,
            tp1_pct_actual=tp1_p,
            tp2_pct_actual=tp2_p,
            metrics=metrics,
        )

    # Xét tín hiệu SHORT
    ltf_downtrend = c["ema20"] < c["ema50"]
    ema_bear_cross = (prev["ema20"] >= prev["ema50"]) and (c["ema20"] < c["ema50"])
    ema_bear_pullback = (
        ltf_downtrend
        and (c["high"] >= c["ema20"] - 0.35 * atr_val)
        and (c["close"] < c["ema20"])
        and (c["close"] < c["open"])
    )
    macd_bear_ok = (c["macd_hist"] < 0) or (c["macd_hist"] < prev["macd_hist"])
    rsi_bear_ok = 32.0 <= c["rsi"] <= 56.0

    if htf_bias == "BEARISH" and rsi_bear_ok and macd_bear_ok and (ema_bear_cross or ema_bear_pullback):
        score = _compute_opportunity_score(
            "SHORT", ema_bear_cross, c, prev, h, h_prev, priority_bonus, atr_spike_ratio
        )
        setup_name = "EMA20 cắt xuống EMA50" if ema_bear_cross else "Pullback EMA20 từ chối giá"
        sl, tp1, tp2, sl_p, tp1_p, tp2_p = calculate_sl_tp_levels("SHORT", entry_ref, atr_val, cfg)
        if score >= cfg.min_signal_score:
            return AssetSignalPlan(
                symbol=symbol,
                asset_group=asset_group,
                action="SHORT",
                score=score,
                reason=f"1H BEAR + 15m {setup_name} (RSI={c['rsi']:.1f}, Score={score})",
                htf_bias=htf_bias,
                entry_price=entry_ref,
                sl_price=sl,
                tp1_price=tp1,
                tp2_price=tp2,
                sl_pct_actual=sl_p,
                tp1_pct_actual=tp1_p,
                tp2_pct_actual=tp2_p,
                metrics=metrics,
            )
        return AssetSignalPlan(
            symbol=symbol,
            asset_group=asset_group,
            action="HOLD",
            score=score,
            reason=f"Có form SHORT nhưng điểm tối ưu ({score}) < ngưỡng {cfg.min_signal_score}",
            htf_bias=htf_bias,
            entry_price=entry_ref,
            sl_price=sl,
            tp1_price=tp1,
            tp2_price=tp2,
            sl_pct_actual=sl_p,
            tp1_pct_actual=tp1_p,
            tp2_pct_actual=tp2_p,
            metrics=metrics,
        )

    readiness = _compute_readiness_score(htf_bias, c, priority_bonus, cb_tripped)
    return AssetSignalPlan(
        symbol=symbol,
        asset_group=asset_group,
        action="HOLD",
        score=readiness,
        reason=f"Chờ setup (1H={htf_bias}, RSI={c['rsi']:.1f})",
        htf_bias=htf_bias,
        entry_price=entry_ref,
        sl_price=ref_sl,
        tp1_price=ref_tp1,
        tp2_price=ref_tp2,
        sl_pct_actual=ref_sl_p,
        tp1_pct_actual=ref_tp1_p,
        tp2_pct_actual=ref_tp2_p,
        metrics=metrics,
    )
