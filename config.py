import os
from dataclasses import dataclass
from pathlib import Path
from dotenv import load_dotenv


BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")


def _get_bool(key: str, default: bool) -> bool:
    val = os.getenv(key)
    if val is None:
        return default
    return val.strip().lower() in ("1", "true", "yes", "on")


def classify_asset_group(symbol: str, underlying_type: str = "") -> tuple[str, float]:
    """
    Phân nhóm tài sản và điểm cộng ưu tiên danh mục (0 - 10 điểm) theo thứ tự ưu tiên:
    BTC / ETH -> XAU (Vàng) -> Crypto Top (SOL...) -> TradFi (NVDA, SPY, QQQ, TSLA, MU, ANT, SNDK, SPCX...) -> Khác.
    Tự động nhận diện cả theo `underlyingType` từ API Binance (`EQUITY`, `HK_EQUITY`, `COMMODITY`, `INDEX`).
    """
    base = symbol.split("/")[0].upper()
    utype = (underlying_type or "").upper()

    if base in ("BTC", "ETH"):
        return "CRYPTO_CORE", 10.0
    if base in ("XAU", "XAG", "XPT", "XPD") or utype == "COMMODITY":
        return "COMMODITY", 9.0
    if base in ("SOL", "BNB", "XRP"):
        return "CRYPTO_TOP", 8.5
    if utype in ("EQUITY", "HK_EQUITY", "INDEX") or base in (
        "NVDA",
        "SPY",
        "QQQ",
        "TSLA",
        "GOOGL",
        "AMZN",
        "META",
        "MU",
        "MSFT",
        "AAPL",
        "COIN",
        "MSTR",
        "PLTR",
        "SOXL",
        "ANT",
        "SNDK",
        "SPCX",
        "SKHYNIX",
        "SAMSUNG",
    ):
        return "TRADFI", 8.0
    return "OTHER", 5.0


@dataclass
class MultiBotConfig:
    api_key: str
    api_secret: str
    demo_mode: bool

    watchlist: list[str]
    timeframe: str
    htf_timeframe: str

    # Portfolio & Futures-Only Auto Capital Management
    max_concurrent_positions: int
    leverage: int
    margin_mode: str
    portfolio_reserve_ratio: float  # e.g. 0.20 -> giữ 20% ví Futures dự phòng
    futures_budget_cap_usdt: float  # 0.0 = tự động theo 100% ví Futures hiện có
    min_signal_score: float         # Điểm tối thiểu (0-100) để vào lệnh

    # SL / Partial TP
    tp1_close_ratio: float
    sl_pct: float
    tp1_pct: float
    tp2_pct: float
    use_atr_dynamic_sl_tp: bool

    # Gate 5: Volatility Circuit Breaker
    enable_circuit_breaker: bool
    cb_max_atr_spike_ratio: float
    cb_max_candle_range_pct: float
    cb_max_1h_swing_pct: float
    cb_max_atr_pct: float

    poll_interval_seconds: int
    state_file: Path

    @classmethod
    def from_env(cls) -> "MultiBotConfig":
        api_key = os.getenv("BINANCE_API_KEY", "").strip()
        api_secret = os.getenv("BINANCE_API_SECRET", "").strip()
        if not api_key or not api_secret:
            raise ValueError("Thiếu BINANCE_API_KEY hoặc BINANCE_API_SECRET trong file .env!")

        raw_watchlist = os.getenv(
            "WATCHLIST",
            "BTC/USDT:USDT,ETH/USDT:USDT,XAU/USDT:USDT,NVDA/USDT:USDT,SPY/USDT:USDT,QQQ/USDT:USDT,TSLA/USDT:USDT,MU/USDT:USDT",
        )
        watchlist = [s.strip() for s in raw_watchlist.split(",") if s.strip()]
        if not watchlist:
            raise ValueError("WATCHLIST không được để trống!")

        max_pos = max(1, int(os.getenv("MAX_CONCURRENT_POSITIONS", "3")))

        return cls(
            api_key=api_key,
            api_secret=api_secret,
            demo_mode=_get_bool("DEMO_MODE", True),
            watchlist=watchlist,
            timeframe=os.getenv("TIMEFRAME", "15m").strip(),
            htf_timeframe=os.getenv("HTF_TIMEFRAME", "1h").strip(),
            max_concurrent_positions=max_pos,
            leverage=int(os.getenv("LEVERAGE", "5")),
            margin_mode=os.getenv("MARGIN_MODE", "isolated").strip().lower(),
            portfolio_reserve_ratio=float(os.getenv("PORTFOLIO_RESERVE_RATIO", "0.20")),
            futures_budget_cap_usdt=float(os.getenv("FUTURES_BUDGET_CAP_USDT", "0.0")),
            min_signal_score=float(os.getenv("MIN_SIGNAL_SCORE", "58.0")),
            tp1_close_ratio=float(os.getenv("TP1_CLOSE_RATIO", "0.50")),
            sl_pct=float(os.getenv("SL_PCT", "0.030")),
            tp1_pct=float(os.getenv("TP1_PCT", "0.020")),
            tp2_pct=float(os.getenv("TP2_PCT", "0.045")),
            use_atr_dynamic_sl_tp=_get_bool("USE_ATR_DYNAMIC_SL_TP", True),
            enable_circuit_breaker=_get_bool("ENABLE_CIRCUIT_BREAKER", True),
            cb_max_atr_spike_ratio=float(os.getenv("CB_MAX_ATR_SPIKE_RATIO", "2.2")),
            cb_max_candle_range_pct=float(os.getenv("CB_MAX_CANDLE_RANGE_PCT", "0.028")),
            cb_max_1h_swing_pct=float(os.getenv("CB_MAX_1H_SWING_PCT", "0.048")),
            cb_max_atr_pct=float(os.getenv("CB_MAX_ATR_PCT", "0.015")),
            poll_interval_seconds=int(os.getenv("POLL_INTERVAL_SECONDS", "45")),
            state_file=BASE_DIR / "portfolio_state.json",
        )
