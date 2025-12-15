
from dataclasses import dataclass, field
import time
from typing import Tuple, List, Optional
import requests
import threading
from collections import deque
import logging

# Re-use constants or accept config
BTC_MOVE_MIN = 0.003
BTC_MOVE_MAX = 0.006
REBALANCE_PRICE_MOVE = 0.05
ENTRY_PRICE_MAX = 0.47
TARGET_COMBINED_COST = 0.97

@dataclass
class Trade:
    id: str
    direction: str  # "UP" or "DOWN"
    initial_leg: dict # {side, qty, avg_price, cost}
    opposite_leg: dict = field(default_factory=dict)
    status: str = "SEEDED"
    created_at: float = field(default_factory=time.time)

class BinancePriceSource:
    _instance = None
    _lock = threading.Lock()
    
    def __new__(cls):
        with cls._lock:
            if cls._instance is None:
                cls._instance = super(BinancePriceSource, cls).__new__(cls)
                cls._instance.history = deque(maxlen=600)
                cls._instance.running = False
                cls._instance.thread = None
        return cls._instance

    def start(self):
        if self.running: return
        self.running = True
        self.thread = threading.Thread(target=self._poll, daemon=True)
        self.thread.start()

    def _poll(self):
        url = "https://api.binance.com/api/v3/ticker/price"
        params = {"symbol": "BTCUSDT"}
        while self.running:
            try:
                resp = requests.get(url, params=params, timeout=2)
                data = resp.json()
                price = float(data["price"])
                with self._lock:
                    self.history.append((time.time(), price))
            except: pass
            time.sleep(1)

    def get_price(self):
        with self._lock:
            return self.history[-1][1] if self.history else 0.0

    def get_price_ago(self, seconds_ago):
        with self._lock:
            if not self.history: return 0.0
            target = time.time() - seconds_ago
            closest = None
            min_diff = 999
            for ts, px in self.history:
                diff = abs(ts - target)
                if diff < min_diff:
                    min_diff = diff
                    closest = px
            return closest if min_diff < 10 else 0.0

# ... Imports remain same ...

class AsymmetricArbitrageStrategy:
    def __init__(self, config: dict):
        self.config = config
        self.binance = BinancePriceSource()
        self.binance.start()
        
        # --- Asymmetric Strategy State ---
        self.qty_yes = 0.0
        self.qty_no = 0.0
        self.cost_yes = 0.0
        self.cost_no = 0.0
        self.trades_history: List[Trade] = []
        
        # Price history for dynamic thresholds (Gabagool logic)
        self.yes_prices = []
        self.no_prices = []
        
        # Config (Hybrid)
        self.max_position_usd = config.get('max_position', 100.0)
        self.min_order_usd = 5.0
        self.max_order_usd = 25.0
        self.target_pair_cost = 0.98
        self.cheap_threshold = 0.49
        
        # Active Trade (Legacy compatibility, mostly for 'is_locked' status)
        self.active_trade: Optional[Trade] = None
        self.last_yes = 0.0
        self.last_no = 0.0

    # --- Properties (Asymmetric Core) ---
    @property
    def total_cost(self): return self.cost_yes + self.cost_no
    
    @property
    def avg_yes(self): return self.cost_yes / self.qty_yes if self.qty_yes > 0 else 0
    
    @property
    def avg_no(self): return self.cost_no / self.qty_no if self.qty_no > 0 else 0
    
    @property
    def pair_cost(self):
        if self.qty_yes == 0 or self.qty_no == 0:
            if self.qty_yes > 0: return self.avg_yes + self.cheap_threshold
            elif self.qty_no > 0: return self.cheap_threshold + self.avg_no
            return 1.0
        return self.avg_yes + self.avg_no
        
    @property
    def guaranteed_profit(self):
        min_qty = min(self.qty_yes, self.qty_no)
        if min_qty <= 0: return 0.0
        # Realized profit is (Payout - Cost)
        # Payout = min_qty * 1.0
        # Cost portion = min_qty * pair_cost
        return min_qty * (1.0 - self.pair_cost)

    @property
    def is_profit_locked(self):
        return min(self.qty_yes, self.qty_no) > 0 and self.pair_cost < 1.0

    # --- Methods ---

    def reset(self):
        self.qty_yes = 0; self.qty_no = 0
        self.cost_yes = 0; self.cost_no = 0
        self.active_trade = None
        self.yes_prices = []; self.no_prices = []
        
    def update_prices(self, yes, no):
        self.last_yes = yes
        self.last_no = no
        if yes > 0:
            self.yes_prices.append(yes)
            if len(self.yes_prices) > 100: self.yes_prices = self.yes_prices[-100:]
        if no > 0:
            self.no_prices.append(no)
            if len(self.no_prices) > 100: self.no_prices = self.no_prices[-100:]

    def get_dynamic_threshold(self, side: str) -> float:
        """Calculate dynamic threshold based on recent prices (Asymmetric Logic)"""
        prices = self.yes_prices if side == 'YES' else self.no_prices
        if len(prices) < 10: return self.cheap_threshold
        
        # Use lower quartile
        sorted_prices = sorted(prices)
        p25 = sorted_prices[len(sorted_prices) // 4]
        return min(p25, self.cheap_threshold)

    def should_buy_yes(self, price: float, balance: float, minutes_remaining: float, pending_cost: float) -> Tuple[bool, float, str]:
        return self._evaluate_side('YES', price, balance, minutes_remaining, pending_cost)

    def should_buy_no(self, price: float, balance: float, minutes_remaining: float, pending_cost: float) -> Tuple[bool, float, str]:
         return self._evaluate_side('NO', price, balance, minutes_remaining, pending_cost)

    def _evaluate_side(self, side: str, price: float, balance: float, tte: float, pending_cost: float) -> Tuple[bool, float, str]:
        # HYBRID LOGIC:
        
        # 0. Expiration Guard
        if tte < 3.0 and self.qty_yes == 0 and self.qty_no == 0:
             return False, 0, f"Expiry < 3m ({tte:.1f}m)"

        # --- PRE-CALCULATE SIZING ---
        # We must validate the ACTUAL size we intend to trade, not a phantom "0 shares".
        
        # Target 1% of balance or min_order_usd
        target_size_usd = max(self.min_order_usd, balance * 0.01)
        # Cap at max order
        target_size_usd = min(target_size_usd, self.max_order_usd)
        
        # Calculate proposed shares
        proposed_shares = int(target_size_usd / price) if price > 0 else 0
        
        # Helper: Current State
        current_qty = self.qty_yes if side == 'YES' else self.qty_no
        current_cost = self.cost_yes if side == 'YES' else self.cost_no
        other_qty = self.qty_no if side == 'YES' else self.qty_yes
        other_avg = self.avg_no if side == 'YES' else self.avg_yes
        
        # Log entry
        btc = self.binance.get_price()
        btc_old = self.binance.get_price_ago(180)
        btc_change = (btc - btc_old) / btc_old if btc_old > 0 else 0
        thresh = self.get_dynamic_threshold(side)
        
        print(f"[DEBUG] {side} {price:.3f} | Cost: {self.total_cost:.2f}+{pending_cost:.2f} | BTC d: {btc_change*100:.4f}% | Thresh: {thresh:.3f}")

        # Update stored price
        if side == 'YES': self.last_yes = price
        else: self.last_no = price
        
        # --- 1. VALIDATION (Using proposed_shares) ---
        
        effective_cost = (self.cost_yes if side == 'YES' else self.cost_no) + pending_cost
        total_effective_cost = self.total_cost + pending_cost
         
        # Proposed State
        est_cost = proposed_shares * price # Cost of this specific trade
        new_total_qty = current_qty + proposed_shares
        new_total_cost = current_cost + pending_cost + est_cost # Add ALL pending costs
        new_avg = new_total_cost / new_total_qty if new_total_qty > 0 else 0
        
        projected_pair_cost = new_avg + other_avg
        
        # A. Flags
        is_balanced_arb = new_total_qty <= (other_qty + 10)
        is_safe_scale = (other_avg > 0 and projected_pair_cost < 0.995 and is_balanced_arb) 

        current_imbalance = abs(current_cost - (self.cost_no if side == 'YES' else self.cost_yes))
        new_imbalance_val = abs(new_total_cost - (self.cost_no if side == 'YES' else self.cost_yes))
        is_hedging = new_imbalance_val < current_imbalance
        
        # B. Global Quantity Balance Check (STRICT)
        # "Quantity of Up and Down must be almost equal"
        # User Request: STRICT 10 share difference. No percentage buffer.
        allowed_qty_lead = (other_qty + 10)
        
        # CLAMP INTENTION: If we want 20 but allowed 10, buy 10.
        # Don't just reject.
        if new_total_qty > allowed_qty_lead:
             max_allowed_buy = max(0, int(allowed_qty_lead - current_qty))
             if max_allowed_buy < proposed_shares:
                 print(f"[DEBUG-BAL] Clamping size {proposed_shares} -> {max_allowed_buy} to fit limit.")
                 proposed_shares = max_allowed_buy
                 
                 # Recalculate Proposed State with clamped size
                 est_cost = proposed_shares * price
                 new_total_qty = current_qty + proposed_shares
                 new_total_cost = current_cost + pending_cost + est_cost
                 new_avg = new_total_cost / new_total_qty if new_total_qty > 0 else 0
                 projected_pair_cost = new_avg + other_avg
                 
                 # Recheck Imbalance flags
                 is_balanced_arb = new_total_qty <= (other_qty * 1.1 + 10)
                 is_safe_scale = (other_avg > 0 and projected_pair_cost < 0.995 and is_balanced_arb)
                 
             if proposed_shares <= 0:
                  return False, 0, f"Qty Bal Exceeded (New:{new_total_qty:.1f} > Allowed:{allowed_qty_lead:.1f})"

        print(f"[DEBUG-BAL] Side:{side} Cur:{current_qty:.1f} Prop:{proposed_shares} New:{new_total_qty:.1f} Other:{other_qty:.1f} Allowed:{allowed_qty_lead:.1f}")

        # C. Max Position Cap
        if (total_effective_cost + est_cost) >= self.max_position_usd and not (is_safe_scale or is_hedging):
            return False, 0, f"Max Pos Reached ({(total_effective_cost+est_cost):.2f}/{self.max_position_usd})"

        # D. Net Exposure Cap ($20)
        other_cost = self.cost_no if side == 'YES' else self.cost_yes
        net_exposure = (effective_cost + est_cost) - other_cost
        
        if net_exposure > 20.0 and not is_safe_scale:
             return False, 0, f"Net Exposure > $20 ({net_exposure:.2f})"


        # --- 2. SIGNAL LOGIC ---
        signal_boost = 0.0
        is_favored = (side == 'YES' and btc_change > 0.0001) or (side == 'NO' and btc_change < -0.0001)
        
        if is_favored:
            boost = min(0.05, abs(btc_change) * 5.0) 
            signal_boost = boost
        
        # A. Deep Value 
        avg_price = self.avg_yes if side == 'YES' else self.avg_no
        is_deep_value = False
        if other_qty > 0 and price < (avg_price * 0.6): # 40% discount to our avg
             is_deep_value = True
        
        if price < 0.20 and tte > 5.0: # Absolute panic dump
             is_deep_value = True
             
        # B. Dynamic Threshold
        base_threshold = self.get_dynamic_threshold(side)
        final_threshold = base_threshold + signal_boost
        
        should_buy = False
        reason = ""
        
        if is_deep_value:
            should_buy = True
            reason = f"DEEP VALUE @ {price:.3f}"
        elif price <= final_threshold:
            should_buy = True
            reason = f"Signal Buy: {price:.3f} < {final_threshold:.3f} (Boost {signal_boost:.3f})"
        
        # C. Rebalance Check
        if not should_buy and other_qty > 0:
             avg_other = self.avg_no if side == 'YES' else self.avg_yes
             if (price + avg_other) < self.target_pair_cost:
                 should_buy = True
                 reason = f"Arb Rebalance: Comb {price+avg_other:.3f} < {self.target_pair_cost}"

        if not should_buy:
             return False, 0, f"No signal (Px {price:.3f} > {final_threshold:.3f})"
             
        # SUCCESS
        return True, proposed_shares, reason

    def record_buy(self, side, price, shares):
        cost = price * shares
        if side == 'YES': 
            self.qty_yes += shares
            self.cost_yes += cost
        else: 
            self.qty_no += shares
            self.cost_no += cost
            
        # Update dummy active_trade for dashboard status
        # In hybrid, we might have multiple trades. Use a dummy object.
        self.active_trade = type('obj', (object,), {
            'status': 'LOCKED' if self.is_profit_locked else 'OPEN',
            'initial_leg': {'cost': 0, 'qty': 0}, # Dummy
            'opposite_leg': {'cost': 0}, # Dummy
            'direction': 'HYBRID'
        })()
        return self.active_trade

    def get_status(self):
        btc = self.binance.get_price()
        btc_old = self.binance.get_price_ago(180)
        btc_change = (btc - btc_old) / btc_old if btc_old > 0 else 0
        
        return {
            'pair_cost': self.pair_cost,
            'guaranteed_profit': self.guaranteed_profit,
            'qty_yes': self.qty_yes,
            'qty_no': self.qty_no,
            'cost_yes': self.cost_yes,
            'cost_no': self.cost_no,
            'avg_yes': self.avg_yes,
            'avg_no': self.avg_no,
            'cheap_threshold': self.cheap_threshold,
            'is_profit_locked': self.is_profit_locked,
            'btc_price': btc,
            'btc_change_180s': btc_change,
            'thresh_yes': self.get_dynamic_threshold('YES'),
            'thresh_no': self.get_dynamic_threshold('NO')
        }
