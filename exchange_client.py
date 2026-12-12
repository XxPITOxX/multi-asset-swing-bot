import json
import logging
from typing import Optional
import ccxt
import pandas as pd
from config import MultiBotConfig

logger = logging.getLogger("multi_asset_swing_bot")


class MultiAssetFuturesClient:
    """
    Client quản lý danh mục Đa Tài Sản trên Binance USD-M Futures.
    CAM KẾT BẢO VỆ VÍ:
    - Chỉ khởi tạo với `defaultType = 'future'` (chỉ đọc và giao dịch trong ví USD-M Futures).
    - Không chứa bất kỳ hàm chuyển tiền nội bộ (transfer/sapi) nào -> tuyệt đối không bao giờ
      lấy tiền từ ví Spot, Funding hay Earn.
    """

    def __init__(self, cfg: MultiBotConfig):
        self.cfg = cfg
        self.exchange = ccxt.binance(
            {
                "apiKey": cfg.api_key,
                "secret": cfg.api_secret,
                "enableRateLimit": True,
                "options": {
                    "defaultType": "future",
                    "adjustForTimeDifference": True,
                },
            }
        )

        if cfg.demo_mode:
            self.exchange.enable_demo_trading(True)

        self.markets: dict = {}
        self.leverage_tiers: dict = {}
        self.valid_watchlist: list[str] = []
        self.skipped_symbols: list[tuple[str, str]] = []
        self.hedged_mode: bool = False
        self._configured_symbols: set[str] = set()

    def initialize(self) -> dict:
        self.markets = self.exchange.load_markets()

        try:
            pos_mode = self.exchange.fetch_position_mode(self.cfg.watchlist[0])
            self.hedged_mode = bool(pos_mode.get("hedged", False))
        except Exception as exc:
            logger.warning(f"Không đọc được position mode (mặc định One-Way): {exc}")
            self.hedged_mode = False

        self.valid_watchlist = []
        self.skipped_symbols = []

        for sym in self.cfg.watchlist:
            m = self.markets.get(sym)
            if not m:
                self.skipped_symbols.append((sym, "Không tồn tại trên sàn"))
                continue
            status = str((m.get("info") or {}).get("status") or "TRADING")
            if not m.get("active", True) or status != "TRADING":
                self.skipped_symbols.append((sym, f"Trạng thái sàn={status}"))
                continue
            self.valid_watchlist.append(sym)

        # Đọc bảng giới hạn trần khối lượng theo từng mức đòn bẩy (Leverage Brackets) của Binance
        if self.valid_watchlist:
            try:
                self.leverage_tiers = self.exchange.fetch_leverage_tiers(self.valid_watchlist)
            except Exception as exc:
                logger.warning(f"Không tải được bảng leverage tiers (sẽ dùng hạn mức mặc định): {exc}")
                self.leverage_tiers = {}

        for sym in self.valid_watchlist:
            self._ensure_symbol_leverage_and_margin(sym)

        return {
            "demo_mode": self.cfg.demo_mode,
            "hedged_mode": self.hedged_mode,
            "valid_watchlist": self.valid_watchlist,
            "skipped_symbols": self.skipped_symbols,
        }

    def get_effective_leverage_and_max_notional(
        self, symbol: str
    ) -> tuple[int, Optional[float]]:
        """
        Tra cứu bảng Leverage Bracket của Binance cho từng mã (vd: TSLA ở x5 tối đa 5,000 USDT):
        - Nếu mã có trần đòn bẩy tối đa thấp hơn cấu hình, tự hạ về mức tối đa sàn cho phép.
        - Trả về `(effective_leverage, max_notional_usdt)` để tự động kẹp khối lượng không bao giờ dính lỗi -2027.
        """
        tiers = self.leverage_tiers.get(symbol) or []
        if not tiers:
            return self.cfg.leverage, None

        max_supported_lev = max(
            int(float(t.get("maxLeverage") or 1)) for t in tiers
        )
        eff_lev = min(self.cfg.leverage, max(1, max_supported_lev))

        eligible_caps = [
            float(t["maxNotional"])
            for t in tiers
            if float(t.get("maxLeverage") or 0) >= eff_lev
            and t.get("maxNotional") is not None
        ]
        max_notional = max(eligible_caps) if eligible_caps else None
        return eff_lev, max_notional

    def _ensure_symbol_leverage_and_margin(self, symbol: str) -> None:
        if symbol in self._configured_symbols:
            return

        eff_lev, _ = self.get_effective_leverage_and_max_notional(symbol)

        try:
            self.exchange.set_margin_mode(self.cfg.margin_mode, symbol)
        except Exception as exc:
            msg = str(exc)
            if (
                "-4046" not in msg
                and "-4067" not in msg
                and "No need to change margin type" not in msg
            ):
                logger.warning(f"[{symbol}] Lưu ý set margin mode: {msg}")

        try:
            self.exchange.set_leverage(eff_lev, symbol)
            self._configured_symbols.add(symbol)
        except Exception as exc:
            logger.warning(f"[{symbol}] Lưu ý set leverage x{eff_lev}: {exc}")

    def get_symbol_limits(self, symbol: str) -> tuple[float, float]:
        m = self.markets.get(symbol) or {}
        limits = m.get("limits", {})
        min_notional = float((limits.get("cost") or {}).get("min") or 5.0)
        min_amount = float((limits.get("amount") or {}).get("min") or 0.001)
        return min_notional, min_amount

    def round_amount(self, symbol: str, qty: float) -> float:
        return float(self.exchange.amount_to_precision(symbol, qty))

    def round_price(self, symbol: str, price: float) -> float:
        return float(self.exchange.price_to_precision(symbol, price))

    def fetch_futures_usdt_wallet(self) -> dict:
        """
        Đọc trực tiếp số dư USDT nằm riêng trong ví USD-M Futures.
        Tuyệt đối chỉ sử dụng nguồn vốn có sẵn trong ví Futures này.
        """
        bal = self.exchange.fetch_balance()
        usdt = bal.get("USDT", {})
        wallet_total = float(usdt.get("total") or 0.0)
        free_usdt = float(usdt.get("free") or 0.0)
        used_usdt = float(usdt.get("used") or 0.0)
        return {
            "wallet_total": wallet_total,
            "free": free_usdt,
            "used": used_usdt,
        }

    def compute_portfolio_budget(self, wallet: dict, active_positions_count: int) -> dict:
        """
        Tính toán phân bổ Margin thông minh từ ví Futures:
        1. Lấy tổng vốn ví Futures (hoặc giới hạn theo FUTURES_BUDGET_CAP_USDT nếu > 0).
        2. Luôn khóa lại `portfolio_reserve_ratio` (mặc định 20%) làm đệm dự phòng trong ví Futures.
        3. Phần vốn triển khai (80%) chia đều cho `max_concurrent_positions` (3 lệnh -> ~26.67% ví/lệnh).
        4. Luôn kiểm tra chéo với `free` (margin khả dụng thực tế trừ đi đệm dự phòng) để không bao giờ
           vượt quá số dư khả dụng hiện có trong ví Futures.
        """
        wallet_total = wallet["wallet_total"]
        free_usdt = wallet["free"]
        used_usdt = wallet["used"]

        if self.cfg.futures_budget_cap_usdt > 0:
            effective_total = min(wallet_total, self.cfg.futures_budget_cap_usdt)
        else:
            effective_total = wallet_total

        reserve_usdt = round(effective_total * self.cfg.portfolio_reserve_ratio, 2)
        deployable_pool = round(max(0.0, effective_total - reserve_usdt), 2)
        target_slot_margin = round(deployable_pool / self.cfg.max_concurrent_positions, 2)

        # Kiểm tra margin thực sự còn rảnh cho các slot còn trống (không lấn vào 20% reserve)
        open_slots_left = max(0, self.cfg.max_concurrent_positions - active_positions_count)
        free_above_reserve = max(0.0, free_usdt - (wallet_total - effective_total) - reserve_usdt)
        if self.cfg.futures_budget_cap_usdt > 0:
            pool_remaining = max(0.0, deployable_pool - used_usdt)
            free_above_reserve = min(free_above_reserve, pool_remaining)

        if open_slots_left > 0:
            safe_slot_margin = round(
                min(target_slot_margin, free_above_reserve / open_slots_left), 2
            )
        else:
            safe_slot_margin = 0.0

        return {
            "wallet_total_usdt": round(wallet_total, 2),
            "free_usdt": round(free_usdt, 2),
            "used_usdt": round(used_usdt, 2),
            "effective_budget_usdt": round(effective_total, 2),
            "reserve_usdt": reserve_usdt,
            "deployable_pool_usdt": deployable_pool,
            "target_slot_margin_usdt": target_slot_margin,
            "target_slot_notional_usdt": round(target_slot_margin * self.cfg.leverage, 2),
            "safe_slot_margin_usdt": safe_slot_margin,
            "safe_slot_notional_usdt": round(safe_slot_margin * self.cfg.leverage, 2),
            "open_slots_left": open_slots_left,
        }

    def calculate_symbol_quantities(
        self, symbol: str, entry_price: float, slot_margin_usdt: float
    ) -> dict:
        """
        Tính khối lượng chuẩn precision cho từng mã (BTC, ETH, XAU, NVDA, TSLA...) và tách TP1/TP2.
        Tự động kẹp khối lượng theo trần Leverage Bracket của sàn (95% maxNotional) để tránh lỗi -2027.
        """
        min_notional, min_amount = self.get_symbol_limits(symbol)
        eff_lev, bracket_max_notional = self.get_effective_leverage_and_max_notional(symbol)
        target_notional = slot_margin_usdt * eff_lev

        capped_by_bracket = False
        if bracket_max_notional is not None:
            safe_bracket_cap = round(bracket_max_notional * 0.95, 2)
            if target_notional > safe_bracket_cap:
                target_notional = safe_bracket_cap
                capped_by_bracket = True

        if target_notional < min_notional:
            return {
                "tradable": False,
                "reason": (
                    f"Notional mỗi slot ({target_notional:.2f} USDT) nhỏ hơn mức tối thiểu "
                    f"của {symbol} ({min_notional:.2f} USDT)"
                ),
                "min_notional": min_notional,
            }

        raw_qty = target_notional / entry_price
        total_qty = self.round_amount(symbol, raw_qty)
        if total_qty < min_amount:
            total_qty = min_amount

        if total_qty * entry_price < min_notional:
            total_qty = self.round_amount(symbol, total_qty + min_amount)

        actual_notional = round(total_qty * entry_price, 2)
        actual_margin = round(actual_notional / eff_lev, 2)

        # Đảm bảo làm tròn lên không vượt trần bracket của sàn và không vượt quá 115% margin slot
        if bracket_max_notional is not None and actual_notional >= bracket_max_notional:
            total_qty = self.round_amount(symbol, max(min_amount, total_qty - min_amount))
            actual_notional = round(total_qty * entry_price, 2)
            actual_margin = round(actual_notional / eff_lev, 2)

        if actual_margin > max(slot_margin_usdt * 1.15, slot_margin_usdt + 1.0):
            return {
                "tradable": False,
                "reason": (
                    f"Bước nhảy tối thiểu ({min_amount}) của {symbol} yêu cầu {actual_margin:.2f} USDT margin "
                    f"(vượt hạn mức slot {slot_margin_usdt:.2f} USDT)"
                ),
                "min_notional": min_notional,
            }

        tp1_qty = self.round_amount(symbol, total_qty * self.cfg.tp1_close_ratio)
        tp2_qty = self.round_amount(symbol, total_qty - tp1_qty)

        can_split_tp = (
            tp1_qty >= min_amount
            and tp2_qty >= min_amount
            and (tp1_qty * entry_price >= min_notional)
            and (tp2_qty * entry_price >= min_notional)
        )
        if not can_split_tp:
            tp1_qty = 0.0
            tp2_qty = total_qty

        return {
            "tradable": True,
            "min_notional": min_notional,
            "effective_leverage": eff_lev,
            "bracket_max_notional": bracket_max_notional,
            "capped_by_bracket": capped_by_bracket,
            "actual_margin_usdt": actual_margin,
            "actual_notional_usdt": actual_notional,
            "total_qty": total_qty,
            "tp1_qty": tp1_qty,
            "tp2_qty": tp2_qty,
            "can_split_tp": can_split_tp,
        }

    def fetch_live_prices(self, symbols: list[str]) -> dict[str, float]:
        prices = {}
        try:
            tickers = self.exchange.fetch_tickers(symbols)
            for sym, t in tickers.items():
                prices[sym] = float(t.get("last") or t.get("close") or 0.0)
        except Exception:
            for sym in symbols:
                try:
                    t = self.exchange.fetch_ticker(sym)
                    prices[sym] = float(t.get("last") or t.get("close") or 0.0)
                except Exception:
                    prices[sym] = 0.0
        return prices

    def fetch_ohlcv_df(self, symbol: str, timeframe: str, limit: int = 210) -> pd.DataFrame:
        ohlcv = self.exchange.fetch_ohlcv(symbol, timeframe=timeframe, limit=limit)
        df = pd.DataFrame(
            ohlcv, columns=["timestamp", "open", "high", "low", "close", "volume"]
        )
        df["datetime"] = pd.to_datetime(df["timestamp"], unit="ms", utc=True)
        return df

    def get_all_open_positions(self) -> dict[str, dict]:
        """Lấy TOÀN BỘ vị thế Futures đang mở trên tài khoản để đếm đúng giới hạn tối đa 3 lệnh."""
        positions = self.exchange.fetch_positions()
        active: dict[str, dict] = {}
        for pos in positions:
            contracts = float(pos.get("contracts") or 0.0)
            if abs(contracts) > 0:
                sym = pos.get("symbol")
                side = (pos.get("side") or "").upper()
                entry_price = float(pos.get("entryPrice") or 0.0)
                unrealized_pnl = float(pos.get("unrealizedPnl") or 0.0)
                notional = abs(float(pos.get("notional") or (contracts * entry_price)))
                leverage = int(pos.get("leverage") or self.cfg.leverage)
                active[sym] = {
                    "symbol": sym,
                    "side": side,
                    "contracts": abs(contracts),
                    "entry_price": entry_price,
                    "unrealized_pnl": unrealized_pnl,
                    "notional": notional,
                    "leverage": leverage,
                }
        return active

    def fetch_symbol_open_orders(self, symbol: str) -> list[dict]:
        regular_orders = []
        trigger_orders = []
        try:
            regular_orders = self.exchange.fetch_open_orders(symbol)
        except Exception:
            pass
        try:
            trigger_orders = self.exchange.fetch_open_orders(
                symbol, params={"trigger": True}
            )
        except Exception:
            pass

        seen = set()
        merged = []
        for o in regular_orders + trigger_orders:
            oid = str(o.get("id"))
            if oid not in seen:
                seen.add(oid)
                merged.append(o)
        return merged

    def cancel_symbol_orders(self, symbol: str) -> int:
        cancelled = 0
        for o in self.fetch_symbol_open_orders(symbol):
            oid = o.get("id")
            is_trig = bool(
                o.get("triggerPrice")
                or o.get("stopPrice")
                or (o.get("info") or {}).get("algoId")
            )
            try:
                if is_trig:
                    self.exchange.cancel_order(oid, symbol, params={"trigger": True})
                else:
                    self.exchange.cancel_order(oid, symbol)
                cancelled += 1
            except Exception:
                try:
                    self.exchange.cancel_order(oid, symbol)
                    cancelled += 1
                except Exception as exc:
                    logger.warning(f"[{symbol}] Không hủy được order {oid}: {exc}")
        return cancelled

    def _position_params(self, pos_side: str, is_reduce: bool) -> dict:
        params = {}
        if self.hedged_mode:
            params["positionSide"] = pos_side.upper()
        elif is_reduce:
            params["reduceOnly"] = True
        return params

    def place_protective_trigger(
        self, symbol: str, kind: str, pos_side: str, qty: float, trigger_price: float
    ) -> dict:
        close_side = "sell" if pos_side.upper() == "LONG" else "buy"
        rounded_qty = self.round_amount(symbol, qty)
        rounded_trig = self.round_price(symbol, trigger_price)
        order_type = "STOP_MARKET" if kind.upper() == "SL" else "TAKE_PROFIT_MARKET"

        params = self._position_params(pos_side, is_reduce=True)
        params["triggerPrice"] = rounded_trig
        params["workingType"] = "MARK_PRICE"

        return self.exchange.create_order(
            symbol=symbol,
            type=order_type,
            side=close_side,
            amount=rounded_qty,
            price=None,
            params=params,
        )

    def open_position_with_sl_tp(
        self,
        symbol: str,
        pos_side: str,
        entry_ref_price: float,
        slot_margin_usdt: float,
        sl_price: float,
        tp1_price: float,
        tp2_price: float,
        score: float = 0.0,
    ) -> dict:
        self._ensure_symbol_leverage_and_margin(symbol)
        self.cancel_symbol_orders(symbol)

        sizing = self.calculate_symbol_quantities(symbol, entry_ref_price, slot_margin_usdt)
        if not sizing["tradable"]:
            raise ValueError(f"[{symbol}] Không đủ điều kiện khối lượng: {sizing['reason']}")

        total_qty = sizing["total_qty"]
        entry_order_side = "buy" if pos_side.upper() == "LONG" else "sell"

        cap_note = (
            f" | Đã tự kẹp theo trần sàn {sizing['bracket_max_notional']:.0f}$ @ x{sizing['effective_leverage']}"
            if sizing.get("capped_by_bracket")
            else ""
        )
        logger.info(
            f"[{symbol}] Gửi lệnh {pos_side} {total_qty} (~{sizing['actual_notional_usdt']} USDT | "
            f"Margin ~{sizing['actual_margin_usdt']} USDT{cap_note} | Score={score})..."
        )
        entry_order = self.exchange.create_order(
            symbol=symbol,
            type="market",
            side=entry_order_side,
            amount=total_qty,
            price=None,
            params=self._position_params(pos_side, is_reduce=False),
        )
        filled_price = float(entry_order.get("average") or entry_ref_price)

        try:
            sl_order = self.place_protective_trigger(symbol, "SL", pos_side, total_qty, sl_price)
        except Exception as exc:
            logger.error(f"[{symbol}] LỖI ĐẶT SL! Đóng khẩn cấp vị thế để bảo vệ vốn: {exc}")
            close_side = "sell" if pos_side.upper() == "LONG" else "buy"
            self.exchange.create_order(
                symbol,
                "market",
                close_side,
                total_qty,
                None,
                self._position_params(pos_side, is_reduce=True),
            )
            raise

        tp_orders = []
        if sizing["can_split_tp"] and sizing["tp1_qty"] > 0:
            tp1_o = self.place_protective_trigger(
                symbol, "TP", pos_side, sizing["tp1_qty"], tp1_price
            )
            tp2_o = self.place_protective_trigger(
                symbol, "TP", pos_side, sizing["tp2_qty"], tp2_price
            )
            tp_orders = [tp1_o, tp2_o]
        else:
            tp2_o = self.place_protective_trigger(symbol, "TP", pos_side, total_qty, tp2_price)
            tp_orders = [tp2_o]

        all_state = self.load_all_state()
        sym_state = {
            "symbol": symbol,
            "side": pos_side.upper(),
            "score": score,
            "entry_price": filled_price,
            "initial_qty": total_qty,
            "tp1_qty": sizing["tp1_qty"],
            "tp2_qty": sizing["tp2_qty"],
            "sl_price": self.round_price(symbol, sl_price),
            "tp1_price": self.round_price(symbol, tp1_price),
            "tp2_price": self.round_price(symbol, tp2_price),
            "sl_order_id": str(sl_order.get("id")),
            "breakeven_moved": False,
        }
        all_state[symbol] = sym_state
        self.save_all_state(all_state)

        return {
            "entry_order": entry_order,
            "sl_order": sl_order,
            "tp_orders": tp_orders,
            "sizing": sizing,
            "state": sym_state,
        }

    def manage_position_protection(self, pos: dict, live_price: float) -> Optional[str]:
        """Dời SL về Hòa Vốn khi TP1 khớp & tự bổ sung SL nếu vị thế trên sàn bị thiếu SL."""
        symbol = pos["symbol"]
        if symbol not in self.markets:
            return None

        all_state = self.load_all_state()
        sym_state = all_state.get(symbol)
        open_orders = self.fetch_symbol_open_orders(symbol)

        pos_side = pos["side"].upper()
        current_qty = pos["contracts"]
        entry_price = pos["entry_price"]
        close_side = "sell" if pos_side == "LONG" else "buy"

        active_sl_orders = []
        for o in open_orders:
            otype = str(o.get("type") or "").upper()
            oside = str(o.get("side") or "").lower()
            raw_type = str(
                (o.get("info") or {}).get("orderType")
                or (o.get("info") or {}).get("type")
                or ""
            ).upper()
            if oside == close_side and ("STOP" in otype or "STOP" in raw_type):
                active_sl_orders.append(o)

        # Kiểm tra khớp TP1 -> Dời SL về Hòa Vốn (+0.12% phí)
        if (
            sym_state
            and not sym_state.get("breakeven_moved", False)
            and sym_state.get("tp1_qty", 0) > 0
            and current_qty <= (sym_state["initial_qty"] - sym_state["tp1_qty"] * 0.85)
        ):
            fee_buf = 0.0012
            be_price = (
                entry_price * (1.0 + fee_buf)
                if pos_side == "LONG"
                else entry_price * (1.0 - fee_buf)
            )
            px = live_price if live_price > 0 else entry_price
            can_move = (pos_side == "LONG" and px > be_price) or (
                pos_side == "SHORT" and px < be_price
            )
            if can_move:
                for sl_o in active_sl_orders:
                    oid = sl_o.get("id")
                    try:
                        self.exchange.cancel_order(oid, symbol, params={"trigger": True})
                    except Exception:
                        try:
                            self.exchange.cancel_order(oid, symbol)
                        except Exception:
                            pass

                new_sl = self.place_protective_trigger(symbol, "SL", pos_side, current_qty, be_price)
                sym_state["breakeven_moved"] = True
                sym_state["sl_price"] = self.round_price(symbol, be_price)
                sym_state["sl_order_id"] = str(new_sl.get("id"))
                all_state[symbol] = sym_state
                self.save_all_state(all_state)
                return (
                    f"[{symbol}] TP1 đã khớp! Còn {current_qty} -> Đã dời SL về Hòa Vốn "
                    f"({self.round_price(symbol, be_price)} USDT)."
                )

        if not active_sl_orders:
            fallback_sl = (
                entry_price * (1.0 - self.cfg.sl_pct)
                if pos_side == "LONG"
                else entry_price * (1.0 + self.cfg.sl_pct)
            )
            new_sl = self.place_protective_trigger(symbol, "SL", pos_side, current_qty, fallback_sl)
            return (
                f"[{symbol}] Vị thế {pos_side} {current_qty} chưa có SL -> "
                f"Đã tự động đặt SL tại {self.round_price(symbol, fallback_sl)} USDT."
            )

        return None

    def cleanup_closed_symbols_orders(self, active_positions: dict[str, dict]) -> list[str]:
        """Dọn lệnh SL/TP chờ còn sót của những mã vừa đóng vị thế."""
        cleaned = []
        all_state = self.load_all_state()
        state_changed = False

        tracked_symbols = set(self.valid_watchlist) | set(all_state.keys())
        for sym in tracked_symbols:
            if sym in active_positions:
                continue
            if sym in all_state:
                n = self.cancel_symbol_orders(sym)
                del all_state[sym]
                state_changed = True
                if n > 0:
                    cleaned.append(f"{sym} ({n} lệnh chờ)")

        if state_changed:
            self.save_all_state(all_state)
        return cleaned

    def close_symbol_position(self, symbol: str) -> Optional[dict]:
        active = self.get_all_open_positions()
        pos = active.get(symbol)
        self.cancel_symbol_orders(symbol)

        all_state = self.load_all_state()
        if symbol in all_state:
            del all_state[symbol]
            self.save_all_state(all_state)

        if not pos:
            return None

        close_side = "sell" if pos["side"].upper() == "LONG" else "buy"
        return self.exchange.create_order(
            symbol=symbol,
            type="market",
            side=close_side,
            amount=self.round_amount(symbol, pos["contracts"]),
            price=None,
            params=self._position_params(pos["side"], is_reduce=True),
        )

    def close_all_portfolio_positions(self) -> list[str]:
        active = self.get_all_open_positions()
        closed_syms = []
        for sym in list(active.keys()):
            if sym in self.markets:
                self.close_symbol_position(sym)
                closed_syms.append(sym)
        for sym in self.valid_watchlist:
            if sym not in active:
                self.cancel_symbol_orders(sym)
        self.save_all_state({})
        return closed_syms

    def load_all_state(self) -> dict:
        if not self.cfg.state_file.exists():
            return {}
        try:
            return json.loads(self.cfg.state_file.read_text(encoding="utf-8"))
        except Exception:
            return {}

    def save_all_state(self, data: dict) -> None:
        self.cfg.state_file.write_text(json.dumps(data, indent=2), encoding="utf-8")
