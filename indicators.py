import pandas as pd


def compute_ema(series: pd.Series, span: int) -> pd.Series:
    return series.ewm(span=span, adjust=False).mean()


def compute_rsi(series: pd.Series, period: int = 14) -> pd.Series:
    """Wilder's smoothed RSI."""
    delta = series.diff()
    gain = delta.clip(lower=0.0)
    loss = -delta.clip(upper=0.0)

    avg_gain = gain.ewm(alpha=1 / period, min_periods=period, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1 / period, min_periods=period, adjust=False).mean()

    rs = avg_gain / avg_loss.replace(0, 1e-10)
    return 100.0 - (100.0 / (1.0 + rs))


def compute_atr(df: pd.DataFrame, period: int = 14) -> pd.Series:
    """Wilder's Average True Range (ATR)."""
    high = df["high"]
    low = df["low"]
    prev_close = df["close"].shift(1)

    tr1 = high - low
    tr2 = (high - prev_close).abs()
    tr3 = (low - prev_close).abs()

    true_range = pd.concat([tr1, tr2, tr3], axis=1).max(axis=1)
    return true_range.ewm(alpha=1 / period, min_periods=period, adjust=False).mean()


def compute_macd(
    series: pd.Series, fast: int = 12, slow: int = 26, signal: int = 9
) -> tuple[pd.Series, pd.Series, pd.Series]:
    ema_fast = compute_ema(series, fast)
    ema_slow = compute_ema(series, slow)
    macd_line = ema_fast - ema_slow
    signal_line = compute_ema(macd_line, signal)
    hist = macd_line - signal_line
    return macd_line, signal_line, hist


def enrich_indicators(df: pd.DataFrame) -> pd.DataFrame:
    """Tính đầy đủ bộ chỉ báo Swing + độ mạnh tín hiệu + chỉ số Chốt 5 bảo vệ vốn."""
    out = df.copy()
    out["ema20"] = compute_ema(out["close"], 20)
    out["ema50"] = compute_ema(out["close"], 50)
    out["ema200"] = compute_ema(out["close"], 200)
    out["rsi"] = compute_rsi(out["close"], 14)
    out["atr"] = compute_atr(out, 14)

    macd_line, signal_line, hist = compute_macd(out["close"])
    out["macd"] = macd_line
    out["macd_signal"] = signal_line
    out["macd_hist"] = hist

    out["vol_sma20"] = out["volume"].rolling(20, min_periods=5).mean()
    out["vol_ratio"] = out["volume"] / out["vol_sma20"].replace(0, 1e-10)

    # Chỉ số phục vụ Chốt 5 (Volatility Circuit Breaker - Cầu chì bảo vệ vốn)
    out["atr_sma50"] = out["atr"].rolling(50, min_periods=20).mean()
    out["atr_spike_ratio"] = out["atr"] / out["atr_sma50"].replace(0, 1e-10)
    out["atr_pct"] = out["atr"] / out["close"].replace(0, 1e-10)
    out["candle_range_pct"] = (out["high"] - out["low"]) / out["low"].replace(0, 1e-10)
    return out
