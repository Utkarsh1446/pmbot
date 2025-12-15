
import time
import requests
import logging
import json
import uuid
from datetime import datetime
from typing import Dict, List, Optional
from dataclasses import dataclass, field
import asyncio
import threading
from collections import deque

# ========================== CONFIG / CONSTANTS ==========================

MARKET_SYMBOL = "BTC"
MARKET_DURATION = "15m" 
MIN_TIME_TO_EXPIRY_SEC = 180         
MAX_TIME_TO_EXPIRY_SEC = 12 * 60     

# Entry filters
BTC_MOVE_MIN = 0.003                 # 0.3%
BTC_MOVE_MAX = 0.006                 # 0.6%
ENTRY_PRICE_MAX = 0.47               

# Rebalance targets
REBALANCE_PRICE_MOVE = 0.05          
OPPOSITE_PRICE_MAX = 0.52            
TARGET_COMBINED_COST = 0.97          
MIN_LOCKED_PROFIT = 0.03             

# Sizing & Risk
BANKROLL = 20000.0                   
MAX_PERCENT_PER_TRADE = 0.05         
MAX_POSITION_USD = BANKROLL * MAX_PERCENT_PER_TRADE
MAX_CONCURRENT_TRADES = 4
SLIPPAGE_BUFFER = 0.002              
FEE_ESTIMATE = 0.001                 

# Execution
ORDER_POLL_INTERVAL = 0.5            
PRICE_POLL_INTERVAL = 1.0            
LOG_LEVEL = logging.INFO

# Setup Logging
logging.basicConfig(
    level=LOG_LEVEL,
    format='%(asctime)s | %(levelname)s | %(message)s',
    datefmt='%H:%M:%S'
)
logger = logging.getLogger("DeltaNeutral")

# ========================== DATA STRUCTURES ==========================

@dataclass
class Leg:
    side: str  # "YES" or "NO"
    qty: float = 0.0
    avg_price: float = 0.0
    usd_cost: float = 0.0

@dataclass
class Trade:
    id: str
    direction: str  # "UP" (Bullish) or "DOWN" (Bearish)
    initial_leg: Leg
    opposite_leg: Leg = field(default_factory=lambda: Leg(side=""))
    status: str = "SEEDED" # SEEDED, WAITING_FOR_REBALANCE, REBALANCING, LOCKED, SETTLED, ABORTED
    created_at: float = field(default_factory=time.time)
    
    @property
    def total_cost(self) -> float:
        return self.initial_leg.usd_cost + self.opposite_leg.usd_cost
    
    @property
    def combined_price_per_unit(self) -> float:
        # Assuming we achieved 1:1 ratio or close to it.
        # This is an approximation if quantities differ.
        total_qty = max(self.initial_leg.qty, self.opposite_leg.qty)
        if total_qty == 0: return 0.0
        return self.total_cost / total_qty

# ========================== DATA SOURCES ==========================

class BinancePriceSource:
    def __init__(self, symbol="BTCUSDT"):
        self.symbol = symbol
        self.history = deque(maxlen=600)  # ~10 mins at 1s interval
        self.lock = threading.Lock()
        self.running = False
        self.thread = None

    def start(self):
        self.running = True
        self.thread = threading.Thread(target=self._poll, daemon=True)
        self.thread.start()
        logger.info(f"Binance feed started for {self.symbol}")

    def stop(self):
        self.running = False
        if self.thread:
            self.thread.join(timeout=2)

    def _poll(self):
        url = "https://api.binance.com/api/v3/ticker/price"
        params = {"symbol": self.symbol}
        
        while self.running:
            try:
                resp = requests.get(url, params=params, timeout=2)
                data = resp.json()
                price = float(data["price"])
                now = time.time()
                
                with self.lock:
                    self.history.append((now, price))
            except Exception as e:
                logger.error(f"Binance poll error: {e}")
                time.sleep(1)
            
            time.sleep(1)

    def get_price(self) -> float:
        with self.lock:
            if not self.history:
                return 0.0
            return self.history[-1][1]

    def get_price_ago(self, seconds_ago: int) -> float:
        with self.lock:
            if not self.history:
                return 0.0
            
            now = time.time()
            target_time = now - seconds_ago
            
            # Find closest price
            closest = None
            min_diff = float('inf')
            
            for ts, price in self.history:
                diff = abs(ts - target_time)
                if diff < min_diff:
                    min_diff = diff
                    closest = price
                    
            if min_diff > 10: # If data too old/missing > 10s gap
                return 0.0
                
            return closest if closest else 0.0

class PolymarketInterface:
    """
    Interface to Polymarket. 
    In simulated mode, checks an internal mock orderbook or Gamma API.
    """
    def __init__(self, mock_mode=False):
        self.mock_mode = mock_mode
        self.gamma_url = "https://gamma-api.polymarket.com/markets"
        # Mock state
        self.mock_orders = {}

    def get_market_prices(self, symbol="BTC") -> dict:
        """
        Returns {yes_price, no_price, time_to_expiry_sec, slug}
        For simulation, we fetch real Gamma data but don't trade.
        """
        # 1. Find relevant market
        # This is simplified; in production we need robust slug discovery (imported from trading.py)
        # For now, let's just use the hardcoded test slug logic or fetch active
        
        # MOCK DATA for dry-run if connection fails
        if self.mock_mode:
             # Random walk logic could go here, or just return static
             return {
                 "yes_price": 0.45,
                 "no_price": 0.55,
                 "time_to_expiry_sec": 300,
                 "slug": "mock-market"
             }

        # Real fetch from Gamma (simplified)
        # We need to implement get_slug logic here properly or reuse
        from datetime import datetime, timezone
        # .. implement get_slug logic ...
        # For this standalone script, let's assume we can query by tag/event
        # But actually, reading the Gamma API is better.
        
        # TODO: Implement robust real-time fetching. 
        # For the purpose of this script, we'll return a placeholder to verify logic flow first.
        return {
             "yes_price": 0.45,
             "no_price": 0.55, 
             "time_to_expiry_sec": 600,
             "slug": "btc-15m-example"
        }

    def place_order(self, side: str, amount_usd: float, limit_price: float) -> dict:
        """
        Places an order. Returns {status, filled_qty, avg_price, id}
        """
        qty = amount_usd / limit_price
        
        if self.mock_mode:
            logger.info(f"[MOCK] Placing {side} BUY for ${amount_usd:.2f} @ {limit_price:.3f} (Qty: {qty:.1f})")
            return {
                "status": "FILLED",
                "filled_qty": qty,
                "avg_price": limit_price,
                "usd_spent": amount_usd,
                "id": str(uuid.uuid4())
            }
        
        # Real execution logic would go here (using ClobClient)
        logger.warning("Real execution not implemented in standalone script yet.")
        return {"status": "FAILED"}

    def cancel_order(self, order_id: str):
        if self.mock_mode:
            logger.info(f"[MOCK] Cancelled order {order_id}")

# ========================== STRATEGY LOGIC ==========================

class DeltaNeutralStrategy:
    def __init__(self, mock_mode=True):
        self.mock_mode = mock_mode
        self.binance = BinancePriceSource()
        self.poly = PolymarketInterface(mock_mode=mock_mode)
        self.trades: Dict[str, Trade] = {}
        self.active = True

    def start(self):
        logger.info(f"Starting Delta Neutral Strategy (Mock={self.mock_mode})")
        self.binance.start()
        
        # Wait for data
        logger.info("Waiting for Binance data...")
        while self.binance.get_price() == 0:
            time.sleep(1)
        logger.info(f"Binance connected. BTC: ${self.binance.get_price():.2f}")
        
        try:
            while self.active:
                self.loop()
                time.sleep(ORDER_POLL_INTERVAL)
        except KeyboardInterrupt:
            logger.info("Stopping...")
        finally:
            self.binance.stop()

    def loop(self):
        # 1. Manage Active Trades
        active_trades = [t for t in self.trades.values() if t.status not in ["LOCKED", "SETTLED", "ABORTED"]]
        
        # Monitor each active trade
        for trade in active_trades:
            self.monitor_trade(trade)

        # 2. Scan for New Entries (if bandwidth allowed)
        if len(active_trades) < MAX_CONCURRENT_TRADES:
            self.scan_for_entry()

    def scan_for_entry(self):
        market = self.poly.get_market_prices()
        tte = market["time_to_expiry_sec"]
        
        if tte < MIN_TIME_TO_EXPIRY_SEC:
            return

        yes_price = market["yes_price"]
        no_price = market["no_price"]

        btc_now = self.binance.get_price()
        btc_old = self.binance.get_price_ago(180) # 3 mins ago
        
        if btc_old == 0:
            return

        change_pct = (btc_now - btc_old) / btc_old
        
        # Decide direction
        # UP: BTC pumps, YES should be cheap? No, if BTC pumps, YES goes UP.
        # Strategy says: "Entry selection + buy-only".
        # If BTC pumps (Bullish), we expect YES to rise. We want to buy YES early?
        # Actually, the strategy relies on MOMENTUM.
        # If BTC moved UP significantly (0.3% - 0.6%), assumption is it continues or YES reprices higher.
        # We buy YES (Seed) if it's still cheap (lagging).
        
        if BTC_MOVE_MIN <= change_pct <= BTC_MOVE_MAX:
            # Bullish signal
            if yes_price <= ENTRY_PRICE_MAX:
                logger.info(f"SIGNAL UP: BTC +{change_pct*100:.3f}% | YES at {yes_price:.2f}")
                self.spawn_trade("UP", "YES", yes_price)
                
        elif -BTC_MOVE_MAX <= change_pct <= -BTC_MOVE_MIN:
            # Bearish signal
            if no_price <= ENTRY_PRICE_MAX:
                logger.info(f"SIGNAL DOWN: BTC {change_pct*100:.3f}% | NO at {no_price:.2f}")
                self.spawn_trade("DOWN", "NO", no_price)

    def spawn_trade(self, direction, seed_side, seed_price):
        usd_to_use = min(MAX_POSITION_USD, BANKROLL * MAX_PERCENT_PER_TRADE)
        price_limit = seed_price * (1 + SLIPPAGE_BUFFER)
        
        order = self.poly.place_order(seed_side, usd_to_use, price_limit)
        
        if order["status"] == "FILLED":
            t = Trade(
                id=order["id"],
                direction=direction,
                initial_leg=Leg(
                    side=seed_side,
                    qty=order["filled_qty"],
                    avg_price=order["avg_price"],
                    usd_cost=order["usd_spent"]
                )
            )
            self.trades[t.id] = t
            logger.info(f"Trade {t.id} SEEDED: {direction} ({seed_side}) Qty:{t.initial_leg.qty:.1f} @ {t.initial_leg.avg_price:.3f}")
        else:
            logger.warning("Seed order failed.")

    def monitor_trade(self, trade: Trade):
        market = self.poly.get_market_prices()
        # In mock mode, we need to simulate price movement for the trade to progress
        # For now, let's just simulate 'YES' going up if it was a 'UP' trade
        
        curr_price = market["yes_price"] if trade.initial_leg.side == "YES" else market["no_price"]
        
        # MOCK simulation hack: artificially increase price to test rebalance logic
        if self.mock_mode:
            curr_price = trade.initial_leg.avg_price + 0.06 # Force a pump
            market["yes_price"] = curr_price if trade.initial_leg.side == "YES" else market["yes_price"]
            market["no_price"] = 1.0 - curr_price # roughly

        # Check rebalance condition
        price_move = curr_price - trade.initial_leg.avg_price
        
        if price_move >= REBALANCE_PRICE_MOVE:
            if trade.status == "SEEDED":
                logger.info(f"Trade {trade.id}: Rebalance trigger hit! Move={price_move:.3f}")
                trade.status = "WAITING_FOR_REBALANCE"
                self.attempt_rebalance(trade, market)
        
        elif price_move < -(REBALANCE_PRICE_MOVE * 0.5):
            logger.warning(f"Trade {trade.id}: Adverse move {price_move:.3f}. Aborting.")
            trade.status = "ABORTED"

    def attempt_rebalance(self, trade: Trade, market_data):
        seed_qty = trade.initial_leg.qty
        
        # We want Total_YES = Total_NO.
        # But wait, Polymarket "shares" are binary.
        # To lock profit, we need to buy the OPPOSITE side such that:
        # Payout is constant regardless of outcome.
        # This implies we hold equal quantities of YES and NO?
        # If we have 100 YES and 100 NO, we get $100 payout guaranteed.
        # So yes, we need equal shares.
        
        needed_opposite_qty = seed_qty # Target equal qty
        # Wait, pseudocode says: needed_opposite_qty = max(0, 1.0 - seed_qty)
        # That assumes "units are fraction of 1 payout". 
        # But our `qty` is raw shares (e.g. 2173).
        # If I have 2173 YES, I need 2173 NO to be neutral.
        
        opposite_side = "NO" if trade.initial_leg.side == "YES" else "YES"
        opposite_price = market_data["no_price"] if opposite_side == "NO" else market_data["yes_price"]
        
        # Sizing check
        # Cost to buy opposite
        est_cost = needed_opposite_qty * opposite_price
        
        # Check combined cost
        total_qty = seed_qty # Since we match it
        total_payout = total_qty * 1.0
        total_spend = trade.initial_leg.usd_cost + est_cost
        
        implied_profit = total_payout - total_spend
        profit_margin = implied_profit / total_payout # (1 - combined_price)
        
        # Combined price per unit
        combined_price = total_spend / total_qty
        
        if combined_price <= TARGET_COMBINED_COST:
            # Good to go!
            price_limit = opposite_price * (1 + SLIPPAGE_BUFFER)
            
            logger.info(f"Trade {trade.id}: Rebalancing... Need {needed_opposite_qty:.1f} {opposite_side}. Comb Price: {combined_price:.3f}")
            
            order = self.poly.place_order(opposite_side, est_cost, price_limit)
            
            if order["status"] == "FILLED":
                trade.opposite_leg = Leg(
                    side=opposite_side,
                    qty=order["filled_qty"],
                    avg_price=order["avg_price"],
                    usd_cost=order["usd_spent"]
                )
                trade.status = "LOCKED"
                
                realized_cost = trade.total_cost
                guaranteed_payout = min(trade.initial_leg.qty, trade.opposite_leg.qty)
                locked_profit = guaranteed_payout - realized_cost
                
                logger.info(f"Trade {trade.id} LOCKED 🔒. Profit: ${locked_profit:.2f} ({locked_profit/realized_cost*100:.1f}%)")
            else:
                logger.warning(f"Trade {trade.id}: Rebalance order failed.")
        else:
            # Price not good enough yet
            # logger.info(f"Trade {trade.id}: Waiting for better opposite price. Curr Comb: {combined_price:.3f}")
            pass

if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--mock", action="store_true", default=False, help="Run in mock mode")
    parser.add_argument("--test-trade", action="store_true", help="Force spawn a test trade immediately")
    args = parser.parse_args()
    
    strategy = DeltaNeutralStrategy(mock_mode=args.mock)
    
    if args.test_trade:
        # Launch strategy in a thread or just run loop
        t = threading.Thread(target=strategy.start, daemon=True)
        t.start()
        
        time.sleep(5) # Wait for connect
        logger.info("⚡️ FORCING TEST TRADE ⚡️")
        strategy.spawn_trade("UP", "YES", 0.45)
        
        # Keep alive
        try:
            while True: time.sleep(1)
        except KeyboardInterrupt:
            pass
    else:
        strategy.start()
