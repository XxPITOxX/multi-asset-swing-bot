import argparse
import logging
import sys
import time
from pathlib import Path

from config import MultiBotConfig
from exchange_client import MultiAssetFuturesClient
from strategy import AssetSignalPlan, calculate_sl_tp_levels, evaluate_asset_strategy


def setup_logging(log_file: Path) -> logging.Logger:
    logger = logging.getLogger("multi_asset_swing_bot")
    logger.setLevel(logging.INFO)
    if logger.handlers:
        return logger

    fmt = logging.Formatter(
        "%(asctime)s | %(levelname)-7s | %(message)s", datefmt="%Y-%m-%d %H:%M:%S"
    )
    ch = logging.StreamHandler(sys.stdout)
    ch.setFormatter(fmt)
    logger.addHandler(ch)

    fh = logging.FileHandler(log_file, encoding="utf-8")
    fh.setFormatter(fmt)
    logger.addHandler(fh)
    return logger


def normalize_symbol_input(raw: str, valid_watchlist: list[str]) -> str:
    s = raw.strip().upper()
    if "/" in s:
        return s
    candidate = f"{s}/USDT:USDT"
    for sym in valid_watchlist:
        if sym.upper() == candidate or sym.split("/")[0].upper() == s:
            return sym
    return candidate


def scan_all_watchlist(
    client: MultiAssetFuturesClient, cfg: MultiBotConfig, logger: logging.Logger
) -> list[AssetSignalPlan]:
    live_prices = client.fetch_live_prices(client.valid_watchlist)
    plans: list[AssetSignalPlan] = []

    for sym in client.valid_watchlist:
        try:
            df_ltf = client.fetch_ohlcv_df(sym, cfg.timeframe, limit=210)
            df_htf = client.fetch_ohlcv_df(sym, cfg.htf_timeframe, limit=210)
            px = live_prices.get(sym, 0.0)
            utype = str(((client.markets.get(sym) or {}).get("info") or {}).get("underlyingType") or "")
            plan = evaluate_asset_strategy(sym, df_ltf, df_htf, px, cfg, underlying_type=utype)
            plans.append(plan)
        except Exception as exc:
            logger.warning(f"[{sym}] Bỏ qua lần quét này do lỗi dữ liệu: {exc}")

    # Xếp hạng ưu tiên: Lệnh có tín hiệu LONG/SHORT đứng trên, sau đó sắp xếp theo Score giảm dần
    plans.sort(
        key=lambda p: (1 if p.action in ("LONG", "SHORT") else 0, p.score),
        reverse=True,
    )
    return plans


def print_portfolio_status(
    client: MultiAssetFuturesClient, cfg: MultiBotConfig, logger: logging.Logger
) -> None:
    env_label = "DEMO TRADING (demo.binance.com)" if cfg.demo_mode else "MAINNET (TIỀN THẬT)"
    init_info = client.initialize()
    wallet = client.fetch_futures_usdt_wallet()
    active_positions = client.get_all_open_positions()
    budget = client.compute_portfolio_budget(wallet, len(active_positions))
    plans = scan_all_watchlist(client, cfg, logger)

    print("\n" + "=" * 92)
    print(f" MULTI-ASSET SWING BOT v2 - BẢNG ĐIỀU KHIỂN DANH MỤC [{env_label}]")
    print("=" * 92)
    print(
        f"• Phạm vi vốn     : CHỈ VÍ USD-M FUTURES (Tuyệt đối không lấy tiền từ ví Spot/Funding)"
    )
    print(
        f"• Số dư Ví Futures: Tổng = {budget['wallet_total_usdt']:.2f} USDT | "
        f"Đang ký quỹ = {budget['used_usdt']:.2f} USDT | Khả dụng = {budget['free_usdt']:.2f} USDT"
    )
    cap_note = (
        f"Giới hạn trần {cfg.futures_budget_cap_usdt:.2f} USDT"
        if cfg.futures_budget_cap_usdt > 0
        else "Tự động 100% theo ví Futures"
    )
    print(
        f"• Phân bổ kiểu Yy : Ngân sách tính = {budget['effective_budget_usdt']:.2f} USDT ({cap_note}) | "
        f"Đòn bẩy: x{cfg.leverage} ({cfg.margin_mode.upper()})"
    )
    print(
        f"• Đệm dự phòng 20%: {budget['reserve_usdt']:.2f} USDT | "
        f"Quỹ đánh tối đa (80%): {budget['deployable_pool_usdt']:.2f} USDT chia tối đa {cfg.max_concurrent_positions} lệnh"
    )
    print(
        f"• Hạn mức 1 Slot  : Margin ~{budget['target_slot_margin_usdt']:.2f} USDT "
        f"(Notional ~{budget['target_slot_notional_usdt']:.2f} USDT) | "
        f"Slot khả dụng hiện tại: {budget['open_slots_left']}/{cfg.max_concurrent_positions} "
        f"(Margin rảnh/slot: ~{budget['safe_slot_margin_usdt']:.2f} USDT)"
    )
    if init_info["skipped_symbols"]:
        skipped_str = ", ".join(f"{s} ({r})" for s, r in init_info["skipped_symbols"])
        print(f"• Mã tạm bỏ qua   : {skipped_str}")

    print("-" * 92)
    print(
        f" BẢNG XẾP HẠNG TỐI ƯU TÀI SẢN (Ngưỡng vào lệnh: Score >= {cfg.min_signal_score:.0f}/100)"
    )
    print("-" * 92)
    header = (
        f"{'#':<3} {'Tài sản':<16} {'Nhóm':<12} {'Giá':>10} {'1H Bias':>9} "
        f"{'15m RSI':>8} {'Chốt 5':>10} {'Tín hiệu':>9} {'Score':>7}"
    )
    print(header)
    print("-" * 92)

    for idx, p in enumerate(plans, start=1):
        m = p.metrics
        cb_tag = "NGẮT MẠCH" if m["cb_tripped"] else ("TẠM NGHỈ" if m["market_paused"] else "AN TOÀN")
        pos_tag = "*" if p.symbol in active_positions else " "
        print(
            f"{idx:<2}{pos_tag} {p.symbol:<16} {p.asset_group:<12} {m['live_price']:>10} "
            f"{p.htf_bias:>9} {m['ltf_rsi']:>8.1f} {cb_tag:>10} {p.action:>9} {p.score:>7.1f}"
        )

    print("-" * 92)
    triggered = [p for p in plans if p.action in ("LONG", "SHORT")]
    if triggered:
        print(" CHI TIẾT KÈO ĐỦ ĐIỀU KIỆN (Ưu tiên từ điểm cao xuống thấp):")
        for p in triggered:
            in_pos = " [ĐANG GIỮ VỊ THẾ]" if p.symbol in active_positions else ""
            print(
                f"  • {p.symbol} [{p.action}] Score={p.score}/100{in_pos}: {p.reason} | "
                f"SL={client.round_price(p.symbol, p.sl_price)} (-{p.sl_pct_actual*100:.2f}%) | "
                f"TP1={client.round_price(p.symbol, p.tp1_price)} | TP2={client.round_price(p.symbol, p.tp2_price)}"
            )
    else:
        print("• Hiện chưa có mã nào vượt ngưỡng điểm vào lệnh tối ưu (đang kiên nhẫn chờ setup đẹp).")

    print("-" * 92)
    print(f" VỊ THẾ ĐANG MỞ ({len(active_positions)}/{cfg.max_concurrent_positions} SLOTS):")
    if not active_positions:
        print("  • Không có vị thế nào đang mở.")
    else:
        for sym, pos in active_positions.items():
            orders = client.fetch_symbol_open_orders(sym) if sym in client.markets else []
            print(
                f"  • {sym:<16} | {pos['side']:<5} {pos['contracts']} @ {pos['entry_price']:.2f} USDT | "
                f"Notional ~{pos['notional']:.2f} USDT | PnL: {pos['unrealized_pnl']:+.2f} USDT | "
                f"Lệnh SL/TP chờ: {len(orders)}"
            )
    print("=" * 92 + "\n")


def run_demo_test_order(
    raw_symbol: str,
    side: str,
    client: MultiAssetFuturesClient,
    cfg: MultiBotConfig,
    logger: logging.Logger,
) -> None:
    if not cfg.demo_mode:
        logger.error("Lệnh --test-order chỉ cho phép chạy khi DEMO_MODE=true để bảo vệ tiền thật!")
        sys.exit(1)

    client.initialize()
    symbol = normalize_symbol_input(raw_symbol, client.valid_watchlist)
    if symbol not in client.markets:
        logger.error(f"Không tìm thấy mã {symbol} trên Binance Futures!")
        sys.exit(1)

    active_positions = client.get_all_open_positions()
    if symbol in active_positions:
        logger.warning(f"Đã có vị thế mở tại {symbol}. Hãy đóng trước khi test lệnh mới.")
        return

    if len(active_positions) >= cfg.max_concurrent_positions:
        logger.warning(
            f"Đã chạm trần tối đa {len(active_positions)}/{cfg.max_concurrent_positions} lệnh mở cùng lúc! "
            f"Hãy đóng bớt vị thế trước khi mở lệnh mới."
        )
        return

    wallet = client.fetch_futures_usdt_wallet()
    budget = client.compute_portfolio_budget(wallet, len(active_positions))
    slot_margin = budget["safe_slot_margin_usdt"]

    df_ltf = client.fetch_ohlcv_df(symbol, cfg.timeframe, limit=120)
    live_price = client.fetch_live_prices([symbol]).get(symbol, float(df_ltf.iloc[-1]["close"]))
    plan = evaluate_asset_strategy(symbol, df_ltf, df_ltf, live_price, cfg)
    atr_val = float(plan.metrics["ltf_atr"])

    pos_side = side.upper()
    sl, tp1, tp2, sl_p, tp1_p, tp2_p = calculate_sl_tp_levels(pos_side, live_price, atr_val, cfg)

    try:
        res = client.open_position_with_sl_tp(
            symbol=symbol,
            pos_side=pos_side,
            entry_ref_price=live_price,
            slot_margin_usdt=slot_margin,
            sl_price=sl,
            tp1_price=tp1,
            tp2_price=tp2,
            score=plan.score,
        )
    except Exception as exc:
        if "-4411" in str(exc) or "TradFi-Perps agreement" in str(exc):
            logger.error(
                f"[{symbol}] Tài khoản chưa ký điều khoản 'TradFi-Perps Agreement' trên web Binance (mã -4411). "
                f"Hãy mở cặp {symbol.split('/')[0]}USDT trên web Binance Futures -> bấm tích đồng ý hợp đồng TradFi 1 lần là đặt lệnh được ngay!"
            )
            return
        raise
    logger.info(
        f"[TEST DEMO THÀNH CÔNG] {symbol} {pos_side} {res['sizing']['total_qty']} | "
        f"Margin ~{res['sizing']['actual_margin_usdt']} USDT | "
        f"SL={res['state']['sl_price']} | TP1={res['state']['tp1_price']} | TP2={res['state']['tp2_price']}"
    )


def run_portfolio_loop(
    client: MultiAssetFuturesClient, cfg: MultiBotConfig, logger: logging.Logger
) -> None:
    env_label = "DEMO (demo.binance.com)" if cfg.demo_mode else "MAINNET (TIỀN THẬT)"
    init_info = client.initialize()
    logger.info(
        f"Khởi động Multi-Asset Swing Bot v2 [{env_label}] | "
        f"Theo dõi {len(client.valid_watchlist)} tài sản: {', '.join(s.split('/')[0] for s in client.valid_watchlist)} | "
        f"Tối đa {cfg.max_concurrent_positions} lệnh x{cfg.leverage}"
    )
    if init_info["skipped_symbols"]:
        skipped_msg = ", ".join(f"{s} ({r})" for s, r in init_info["skipped_symbols"])
        logger.warning(
            f"Tạm bỏ qua {len(init_info['skipped_symbols'])} mã chưa hỗ trợ trên môi trường [{env_label}]: {skipped_msg}"
        )

    last_logged_candle_ts = None
    symbol_cooldown_until: dict[str, float] = {}
    tradfi_agreement_cooldown_until: float = 0.0

    while True:
        try:
            active_positions = client.get_all_open_positions()

            # 1. Dọn dẹp các lệnh SL/TP mồ côi của những mã vừa đóng xong
            cleaned = client.cleanup_closed_symbols_orders(active_positions)
            if cleaned:
                logger.info(f"Đã dọn lệnh chờ sau khi đóng vị thế: {', '.join(cleaned)}")

            # 2. Quản lý các vị thế đang mở (Dời SL về Hòa Vốn khi khớp TP1 + Đảm bảo luôn có SL)
            if active_positions:
                pos_symbols = [s for s in active_positions if s in client.markets]
                live_pos_prices = client.fetch_live_prices(pos_symbols) if pos_symbols else {}
                for sym, pos in active_positions.items():
                    msg = client.manage_position_protection(pos, live_pos_prices.get(sym, 0.0))
                    if msg:
                        logger.info(msg)

            # 3. Kiểm tra số slot còn trống (tối đa 3 lệnh cùng thời điểm)
            slots_left = cfg.max_concurrent_positions - len(active_positions)

            if slots_left <= 0:
                pnl_sum = sum(p["unrealized_pnl"] for p in active_positions.values())
                held_list = ", ".join(
                    f"{s.split('/')[0]}({p['side']} {p['unrealized_pnl']:+.2f}$)"
                    for s, p in active_positions.items()
                )
                logger.info(
                    f"Danh mục đã đầy ({len(active_positions)}/{cfg.max_concurrent_positions} lệnh): "
                    f"{held_list} | Tổng PnL tạm tính: {pnl_sum:+.2f} USDT"
                )
            else:
                # 4. Tự động kiểm tra số dư ví Futures và quét xếp hạng toàn bộ tài sản chưa mở lệnh
                wallet = client.fetch_futures_usdt_wallet()
                budget = client.compute_portfolio_budget(wallet, len(active_positions))
                slot_margin = budget["safe_slot_margin_usdt"]

                plans = scan_all_watchlist(client, cfg, logger)

                # Lọc ra các ứng viên có tín hiệu LONG/SHORT, chưa mở vị thế và không nằm trong thời gian tạm hoãn
                now_ts = time.time()
                candidates = [
                    p
                    for p in plans
                    if p.action in ("LONG", "SHORT")
                    and p.symbol not in active_positions
                    and now_ts >= symbol_cooldown_until.get(p.symbol, 0.0)
                    and not (
                        p.asset_group == "TRADFI"
                        and now_ts < tradfi_agreement_cooldown_until
                    )
                ]
                # Đã được sắp xếp giảm dần theo Score tối ưu từ scan_all_watchlist

                opened_this_round = 0
                for cand in candidates:
                    if opened_this_round >= slots_left:
                        break

                    if slot_margin <= 0:
                        logger.warning(
                            "Margin khả dụng trong ví Futures (sau khi trừ 20% dự phòng) không đủ mở thêm lệnh."
                        )
                        break

                    sizing_check = client.calculate_symbol_quantities(
                        cand.symbol, cand.entry_price, slot_margin
                    )
                    if not sizing_check["tradable"]:
                        logger.info(
                            f"[{cand.symbol}] Có tín hiệu {cand.action} (Score={cand.score}) nhưng bỏ qua: "
                            f"{sizing_check['reason']} -> Xét kèo tối ưu tiếp theo."
                        )
                        continue

                    logger.info(
                        f"CHỌN KÈO TỐI ƯU #{opened_this_round + 1} [{cand.symbol} - {cand.action}] "
                        f"Score={cand.score}/100: {cand.reason}"
                    )
                    try:
                        res = client.open_position_with_sl_tp(
                            symbol=cand.symbol,
                            pos_side=cand.action,
                            entry_ref_price=cand.entry_price,
                            slot_margin_usdt=slot_margin,
                            sl_price=cand.sl_price,
                            tp1_price=cand.tp1_price,
                            tp2_price=cand.tp2_price,
                            score=cand.score,
                        )
                    except Exception as order_exc:
                        err_str = str(order_exc)
                        if "-4411" in err_str or "TradFi-Perps agreement" in err_str:
                            tradfi_agreement_cooldown_until = time.time() + 600.0
                            symbol_cooldown_until[cand.symbol] = time.time() + 600.0
                            logger.warning(
                                f"[{cand.symbol}] Tài khoản chưa ký điều khoản 'TradFi-Perps Agreement' trên web Binance (-4411) -> "
                                f"Tạm bỏ qua nhóm TradFi 10 phút để nhường slot cho BTC/ETH/XAU! "
                                f"(Hãy mở 1 mã cổ phiếu như MUUSDT/NVDAUSDT trên web Binance và bấm Agree 1 lần)."
                            )
                        else:
                            symbol_cooldown_until[cand.symbol] = time.time() + 300.0
                            logger.error(
                                f"[{cand.symbol}] Không mở được lệnh ({err_str}) -> Tạm bỏ qua 5 phút và xét kèo tiếp theo."
                            )
                        continue

                    logger.info(
                        f"[{cand.symbol}] ĐÃ KHỚP {cand.action} {res['sizing']['total_qty']} | "
                        f"SL={res['state']['sl_price']} | TP1={res['state']['tp1_price']} | TP2={res['state']['tp2_price']}"
                    )
                    opened_this_round += 1
                    active_positions[cand.symbol] = {"side": cand.action}

                # In tóm tắt mỗi khi đóng nến 15m mới nếu không có lệnh mới nào mở
                if opened_this_round == 0 and client.valid_watchlist:
                    ref_df = client.fetch_ohlcv_df(client.valid_watchlist[0], cfg.timeframe, limit=3)
                    closed_ts = int(ref_df.iloc[-2]["timestamp"])
                    if closed_ts != last_logged_candle_ts:
                        top3 = ", ".join(
                            f"{p.symbol.split('/')[0]}({p.htf_bias}:{p.score})" for p in plans[:3]
                        )
                        logger.info(
                            f"[QUÉT DANH MỤC {cfg.timeframe}] Slot đang mở: {len(active_positions)}/{cfg.max_concurrent_positions} | "
                            f"Ví Futures khả dụng: {budget['free_usdt']:.2f}$ | Top theo dõi: {top3}"
                        )
                        last_logged_candle_ts = closed_ts

        except KeyboardInterrupt:
            logger.info("Đã dừng Multi-Asset Bot theo yêu cầu người dùng (Ctrl+C).")
            break
        except Exception as exc:
            logger.error(f"Lỗi trong vòng lặp (thử lại sau {cfg.poll_interval_seconds}s): {exc}")

        time.sleep(cfg.poll_interval_seconds)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Multi-Asset Swing Trading Bot v2 (BTC, ETH, XAU, TradFi - Binance Futures)"
    )
    parser.add_argument(
        "--status",
        action="store_true",
        help="Xem số dư ví Futures, phân bổ 3 slots và bảng xếp hạng điểm tối ưu toàn danh mục",
    )
    parser.add_argument(
        "--test-order",
         nargs=2,
        metavar=("SYMBOL", "SIDE"),
        help="Đặt thử 1 lệnh trên DEMO, ví dụ: --test-order BTC long hoặc --test-order NVDA short",
    )
    parser.add_argument(
        "--close",
        metavar="SYMBOL",
        help="Đóng ngay vị thế của 1 mã, ví dụ: --close ETH hoặc --close XAU",
    )
    parser.add_argument(
        "--close-all",
        action="store_true",
        help="Đóng toàn bộ vị thế đang mở và hủy sạch lệnh SL/TP chờ",
    )
    args = parser.parse_args()

    cfg = MultiBotConfig.from_env()
    logger = setup_logging(Path(__file__).resolve().parent / "bot.log")
    client = MultiAssetFuturesClient(cfg)

    if args.status:
        print_portfolio_status(client, cfg, logger)
    elif args.test_order:
        sym_arg, side_arg = args.test_order
        if side_arg.lower() not in ("long", "short"):
            logger.error("SIDE phải là 'long' hoặc 'short' (vd: --test-order XAU long)")
            sys.exit(1)
        run_demo_test_order(sym_arg, side_arg, client, cfg, logger)
    elif args.close:
        client.initialize()
        target_sym = normalize_symbol_input(args.close, client.valid_watchlist)
        res = client.close_symbol_position(target_sym)
        if res:
            logger.info(f"Đã đóng vị thế {target_sym} thành công (Order ID: {res.get('id')}).")
        else:
            logger.info(f"Không có vị thế mở tại {target_sym} (đã dọn lệnh chờ nếu có).")
    elif args.close_all:
        client.initialize()
        closed = client.close_all_portfolio_positions()
        logger.info(
            f"Đã đóng toàn bộ vị thế: {', '.join(closed) if closed else 'Không có vị thế mở'}."
        )
    else:
        run_portfolio_loop(client, cfg, logger)


if __name__ == "__main__":
    main()
