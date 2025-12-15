#!/usr/bin/env python3
"""
Asymmetric Arbitrage Strategy - Gabagool's Approach

Unlike simultaneous pair buying, this strategy:
1. Buys YES and NO at DIFFERENT times
2. Waits for each side to become "cheap" independently
3. Accumulates positions to achieve avg_YES + avg_NO < 1.00
4. Locks in profit over multiple trades within a 15-min window

Key Formula:
    Pair_Cost = avg_YES + avg_NO
    Profit = min(Qty_YES, Qty_NO) × (1.00 - Pair_Cost)

Usage:
    from asymmetric_strategy import AsymmetricArbitrageStrategy
    
    strategy = AsymmetricArbitrageStrategy(target_pair_cost=0.96)
    
    # During trading loop:
    if strategy.should_buy_yes(current_yes_price):
        # Buy YES
        strategy.record_buy('YES', price, shares)
    
    if strategy.should_buy_no(current_no_price):
        # Buy NO
        strategy.record_buy('NO', price, shares)
"""

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import List, Optional, Tuple
import statistics


@dataclass
class Trade:
    """Record of a single trade"""
    timestamp: datetime
    side: str  # 'YES' or 'NO'
    price: float
    shares: float
    cost: float
    
    # Running totals at time of trade
    cumulative_qty_yes: float = 0
    cumulative_qty_no: float = 0
    cumulative_cost_yes: float = 0
    cumulative_cost_no: float = 0
    pair_cost: float = 0


class AsymmetricArbitrageStrategy:
    """
    Implements gabagool's asymmetric arbitrage strategy.
    
    Buys YES and NO independently when each becomes cheap,
    aiming for avg_YES + avg_NO < target_pair_cost.
    """
    
    def __init__(
        self,
        target_pair_cost: float = 0.99, 
        cheap_threshold: float = 0.49, # Safer for 750ms latency
        max_imbalance_ratio: float = 1.2, # Tightened to 1.2 to force equal-weighting (rebalancing)
        min_order_usd: float = 5.0,
        max_order_usd: float = 25.0,
        max_position_usd: float = 100.0,
        risk_coefficient: float = 0.5
    ):
        """
        Args:
            target_pair_cost: Target for avg_YES + avg_NO (profit locked when below this)
            cheap_threshold: Static price threshold for considering a side "cheap"
            max_imbalance_ratio: Maximum allowed ratio between YES and NO quantities
            min_order_usd: Minimum order size in USD
            max_order_usd: Maximum order size in USD
            max_position_usd: Maximum total position size in USD
            risk_coefficient: 0.0 to 1.0 factor for risk aversion (affects imbalance & size)
        """
        self.target_pair_cost = target_pair_cost
        self.cheap_threshold = cheap_threshold
        self.max_imbalance_ratio = max_imbalance_ratio
        self.min_order_usd = min_order_usd
        self.max_order_usd = max_order_usd
        self.max_position_usd = max_position_usd
        self.risk_coefficient = max(0.0, min(1.0, risk_coefficient))
        
        # Running totals for current 15-min window
        self.qty_yes = 0.0
        self.qty_no = 0.0
        self.cost_yes = 0.0
        self.cost_no = 0.0
        
        # Trade history
        self.trades: List[Trade] = []
        
        # Price history for dynamic thresholds
        self.yes_prices: List[float] = []
        self.no_prices: List[float] = []
    
    def reset(self):
        """Reset for new 15-minute window"""
        self.qty_yes = 0.0
        self.qty_no = 0.0
        self.cost_yes = 0.0
        self.cost_no = 0.0
        self.trades = []
        self.yes_prices = []
        self.no_prices = []
    
    # ==================== POSITION PROPERTIES ====================
    
    @property
    def avg_yes(self) -> float:
        """Average price paid per YES share"""
        return self.cost_yes / self.qty_yes if self.qty_yes > 0 else 0
    
    @property
    def avg_no(self) -> float:
        """Average price paid per NO share"""
        return self.cost_no / self.qty_no if self.qty_no > 0 else 0
    
    @property
    def pair_cost(self) -> float:
        """Combined average cost of one YES + one NO share"""
        if self.qty_yes == 0 or self.qty_no == 0:
            # If we only have one side, estimate based on threshold
            if self.qty_yes > 0:
                return self.avg_yes + self.cheap_threshold
            elif self.qty_no > 0:
                return self.cheap_threshold + self.avg_no
            return 1.0  # No position
        return self.avg_yes + self.avg_no
    
    @property
    def min_quantity(self) -> float:
        """Minimum of YES and NO quantities (matched pairs)"""
        return min(self.qty_yes, self.qty_no)
    
    @property
    def total_cost(self) -> float:
        """Total USD invested"""
        return self.cost_yes + self.cost_no
    
    @property
    def guaranteed_payout(self) -> float:
        """Guaranteed payout at settlement (min of quantities)"""
        return self.min_quantity * 1.0
    
    @property
    def guaranteed_profit(self) -> float:
        """Locked-in profit if pair_cost < 1.0"""
        if self.min_quantity <= 0:
            return 0
        return self.min_quantity * (1.0 - self.pair_cost)
    
    @property
    def is_profit_locked(self) -> bool:
        """True when we're guaranteed profit regardless of outcome"""
        return self.min_quantity > 0 and self.pair_cost < 1.0
    
    @property
    def imbalance_ratio(self) -> float:
        """Ratio of larger to smaller quantity"""
        if self.qty_yes == 0 or self.qty_no == 0:
            return float('inf') if (self.qty_yes > 0 or self.qty_no > 0) else 1.0
        return max(self.qty_yes, self.qty_no) / min(self.qty_yes, self.qty_no)
    
    # ==================== TRADING DECISIONS ====================
    
    def update_prices(self, yes_price: float, no_price: float):
        """Update price history for dynamic thresholds"""
        if yes_price > 0:
            self.yes_prices.append(yes_price)
            # Keep last 100 prices
            if len(self.yes_prices) > 100:
                self.yes_prices = self.yes_prices[-100:]
        
        if no_price > 0:
            self.no_prices.append(no_price)
            if len(self.no_prices) > 100:
                self.no_prices = self.no_prices[-100:]
    
    def get_dynamic_threshold(self, side: str) -> float:
        """Calculate dynamic threshold based on recent prices"""
        prices = self.yes_prices if side == 'YES' else self.no_prices
        
        if len(prices) < 10:
            return self.cheap_threshold
        
        # Use lower quartile as threshold
        sorted_prices = sorted(prices)
        percentile_25 = sorted_prices[len(sorted_prices) // 4]
        
        return min(percentile_25, self.cheap_threshold)
    
    def simulate_buy(self, side: str, price: float, shares: float) -> Tuple[float, float]:
        """
        Simulate what pair_cost would be after a hypothetical buy.
        Returns (new_pair_cost, new_guaranteed_profit)
        """
        if side == 'YES':
            new_qty_yes = self.qty_yes + shares
            new_cost_yes = self.cost_yes + (price * shares)
            new_avg_yes = new_cost_yes / new_qty_yes
            new_avg_no = self.avg_no if self.qty_no > 0 else self.cheap_threshold
            new_pair_cost = new_avg_yes + new_avg_no
            new_min_qty = min(new_qty_yes, self.qty_no)
        else:
            new_qty_no = self.qty_no + shares
            new_cost_no = self.cost_no + (price * shares)
            new_avg_no = new_cost_no / new_qty_no
            new_avg_yes = self.avg_yes if self.qty_yes > 0 else self.cheap_threshold
            new_pair_cost = new_avg_yes + new_avg_no
            new_min_qty = min(self.qty_yes, new_qty_no)
        
        new_profit = new_min_qty * (1.0 - new_pair_cost) if new_pair_cost < 1.0 else 0
        return new_pair_cost, new_profit
    
    def should_buy_yes(self, yes_price: float, current_balance: float = 1000.0, minutes_remaining: float = 15.0, pending_cost: float = 0.0) -> Tuple[bool, float, str]:
        """
        Determine if we should buy YES at this price.
        pending_cost: Estimated cost of YES trades currently in latency queue.
        """
        # Effective cost including pending trades
        effective_cost_yes = self.cost_yes + pending_cost
        
        # Check position limit (Global check usually handled by dashboard, but good backstop)
        if (self.total_cost + pending_cost) >= self.max_position_usd:
            return False, 0, "Position limit reached"
            
        # EARLY DEEP DIP CONDITION
        # Optimized based on 'distinct-baguette' analysis:
        # 1. Higher threshold (< 0.25 instead of < 0.20) to catch more dips.
        # 2. More time flexibility (> 5 mins instead of > 7 mins).
        if yes_price < 0.25 and minutes_remaining > 5.0:
            # SAFETY: Don't let one side consume the entire max position.
            # Limit single side to 60% of max_position_usd to leave room for hedging.
            if effective_cost_yes >= (self.max_position_usd * 0.6):
                 return False, 0, "Deep Dip limit reached (60% cap)"

            # We skip standard imbalance/threshold checks for this special condition
            # But we must respect max position and balance
            
            target_size = current_balance * 0.002
            effective_budget = max(target_size, self.min_order_usd)
            
            trade_budget = min(
                effective_budget,
                self.max_order_usd,
                self.max_position_usd - self.total_cost,
                current_balance
            )
            shares = int(trade_budget / yes_price)
            if shares < 1: return False, 0, "insufficient funds/limit"
            # Return immediately
            return True, shares, f"EARLY DIP: price {yes_price:.3f} < 0.2 & {minutes_remaining:.1f}m > 7m"
        
        # FIRST ORDER CONSTRAINT (User Request)
        # "for the first order buy in range of 0.42-0.46 after than carry on rebalancing"
        if self.qty_yes == 0 and self.qty_no == 0:
            if 0.42 <= yes_price <= 0.46:
                 # FORCE BUY: This is a valid first entry. 
                 # We bypass imbalance/threshold/pair_cost checks.
                 # Just check sizing.
                 target_size = current_balance * 0.002
                 effective_budget = max(target_size, self.min_order_usd)
                 trade_budget = min(effective_budget, self.max_order_usd, self.max_position_usd, current_balance)
                 shares = int(trade_budget / yes_price)
                 
                 if shares < 1: return False, 0, "insufficient funds"
                 return True, shares, f"FIRST ENTRY: {yes_price:.3f} in range 0.42-0.46"
            else:
                 # If empty position and price NOT in range, forbid buying (unless Deep Dip caught above)
                 return False, 0, f"First entry {yes_price:.3f} outside 0.42-0.46"

        # Risk-adjusted imbalance limit
        # Higher risk coefficient -> tighter imbalance allowed
        adjusted_imbalance_limit = self.max_imbalance_ratio * (1.0 - (self.risk_coefficient * 0.5))
        
        # Check imbalance (don't buy more YES if already too many)
        if self.qty_yes > 0 and self.qty_no > 0:
            if self.qty_yes / self.qty_no > adjusted_imbalance_limit:
                return False, 0, f"Too many YES (ratio {self.qty_yes/self.qty_no:.2f} > {adjusted_imbalance_limit:.2f})"
        elif self.qty_no == 0 and effective_cost_yes >= (self.max_position_usd * 0.7):
            # SOLITARY CAP: If we only hold YES, don't let it fill the whole bag.
            # Leave 30% room for NO.
            return False, 0, "Solitary Cap (YES): 70% limit reached waiting for NO"
        
        # DCA Logic: heavy discount check (60% drop from average)
        is_deep_value = False
        if self.qty_yes > 0 and yes_price < (self.avg_yes * 0.4):
            is_deep_value = True
        
        # DECISION LOGIC
        # 1. Closing/Hedging: If we have NO > YES
        is_closing = self.qty_no > self.qty_yes
        
        # Check if YES is cheap (Only relevant if NOT closing for profit)
        # If we are closing, we only care about pair_cost < 1.0
        threshold = self.get_dynamic_threshold('YES')
        
        if not is_closing and not is_deep_value:
            if yes_price > threshold:
                return False, 0, f"YES {yes_price:.3f} > threshold {threshold:.3f}"
        
        # Calculate optimal shares to buy
        # Position Sizing: Target 0.2% of total balance per trade
        # BUT must meet min_order_usd ($5). 
        # If 0.2% < $5, we must use $5 (if balance allows).
        target_size = current_balance * 0.002
        effective_budget = max(target_size, self.min_order_usd)
        
        # Also respect max order size
        trade_budget = min(
            effective_budget,
            self.max_order_usd,
            self.max_position_usd - self.total_cost,
            current_balance # Can't spend what we don't have
        )
        
        shares = int(trade_budget / yes_price)
        
        # FIX: Rounding down might drop us below min_order. 
        # If so, try adding 1 share to satisfy the limit.
        if (shares * yes_price) < self.min_order_usd:
            if ((shares + 1) * yes_price) <= current_balance:
                shares += 1
        
        if shares < 1 or (shares * yes_price) < self.min_order_usd:
             return False, 0, "Order too small (alloc < min_order)"

        # Simulate the buy
        new_pair_cost, new_profit = self.simulate_buy('YES', yes_price, shares)
        
        # DECISION LOGIC
        
        if is_closing:
            if new_pair_cost >= 1.0:
                 # If closing but not profitable, then maybe check threshold? 
                 # But usually we only close to lock profit.
                 # Unless we are aggressively hedging? 
                 # Let's say: if closing and NOT profitable, we fallback to cheapness check?
                 # Actually simpler: If closing, we require pair_cost < 1.0.
                 return False, 0, f"Closing but pair cost {new_pair_cost:.4f} >= 1.0"
            # Else: Good to buy! We skip threshold check.
            
        else:
            # 2. Opening/Adding Risk: Strict target check, unless deep value
            if yes_price > threshold and not is_deep_value:
                 return False, 0, f"YES {yes_price:.3f} > threshold {threshold:.3f}"

            if not is_deep_value and new_pair_cost > self.target_pair_cost:
                 return False, 0, f"Would raise pair cost to {new_pair_cost:.4f}"
            
            # Deep value override
            if is_deep_value and new_pair_cost >= 1.0:
                 return False, 0, f"Deep value but pair cost {new_pair_cost:.4f} >= 1.0"

        return True, shares, f"YES {'closing' if is_closing else 'cheap'} at {yes_price:.3f}"
    
    def should_buy_no(self, no_price: float, current_balance: float = 1000.0, minutes_remaining: float = 15.0, pending_cost: float = 0.0) -> Tuple[bool, float, str]:
        """
        Determine if we should buy NO at this price.
        pending_cost: Estimated cost of NO trades currently in latency queue.
        """
        effective_cost_no = self.cost_no + pending_cost

        # Check position limit
        if (self.total_cost + pending_cost) >= self.max_position_usd:
            return False, 0, "Position limit reached"
            
        # EARLY DEEP DIP CONDITION
        if no_price < 0.25 and minutes_remaining > 5.0:
            # SAFETY: Limit single side to 60% of max_position_usd
            if effective_cost_no >= (self.max_position_usd * 0.6):
                 return False, 0, "Deep Dip limit reached (60% cap)"
                 
            target_size = current_balance * 0.002
            effective_budget = max(target_size, self.min_order_usd)
            
            trade_budget = min(
                effective_budget,
                self.max_order_usd,
                self.max_position_usd - self.total_cost,
                current_balance
            )
            shares = int(trade_budget / no_price)
            if shares < 1: return False, 0, "insufficient funds/limit"
            return True, shares, f"EARLY DIP: price {no_price:.3f} < 0.2 & {minutes_remaining:.1f}m > 7m"

        # FIRST ORDER CONSTRAINT (User Request)
        if self.qty_yes == 0 and self.qty_no == 0:
            if 0.42 <= no_price <= 0.46:
                 # FORCE BUY: Valid first entry.
                 target_size = current_balance * 0.002
                 effective_budget = max(target_size, self.min_order_usd)
                 trade_budget = min(effective_budget, self.max_order_usd, self.max_position_usd, current_balance)
                 shares = int(trade_budget / no_price)
                 
                 if shares < 1: return False, 0, "insufficient funds"
                 return True, shares, f"FIRST ENTRY: {no_price:.3f} in range 0.42-0.46"
            else:
                 return False, 0, f"First entry {no_price:.3f} outside 0.42-0.46"
    
        # Risk-adjusted imbalance limit
        adjusted_imbalance_limit = self.max_imbalance_ratio * (1.0 - (self.risk_coefficient * 0.5))
        
        # Check imbalance (don't buy more NO if already too many)
        if self.qty_yes > 0 and self.qty_no > 0:
            if self.qty_no / self.qty_yes > adjusted_imbalance_limit:
                return False, 0, f"Too many NO (ratio {self.qty_no/self.qty_yes:.2f} > {adjusted_imbalance_limit:.2f})"
        elif self.qty_yes == 0 and effective_cost_no >= (self.max_position_usd * 0.7):
            # SOLITARY CAP: If we only hold NO, don't let it fill the whole bag.
            return False, 0, "Solitary Cap (NO): 70% limit reached waiting for YES"
        
        # DCA Logic: heavy discount check (60% drop from average)
        is_deep_value = False
        if self.qty_no > 0 and no_price < (self.avg_no * 0.4):
            is_deep_value = True
        
        # DECISION LOGIC
        # 1. Closing/Hedging: If we have YES > NO
        is_closing = self.qty_yes > self.qty_no

        # Check if NO is cheap (Only relevant if NOT closing for profit)
        threshold = self.get_dynamic_threshold('NO')
        if not is_closing and not is_deep_value:
            if no_price > threshold:
                 return False, 0, f"NO price {no_price:.3f} > threshold {threshold:.3f}"
        
        # Calculate optimal shares to buy
        target_size = current_balance * 0.002
        effective_budget = max(target_size, self.min_order_usd)
        
        trade_budget = min(
            effective_budget,
            self.max_order_usd,
            self.max_position_usd - self.total_cost,
            current_balance
        )
        shares = int(trade_budget / no_price)

        # FIX: Rounding down might drop us below min_order. 
        # If so, try adding 1 share to satisfy the limit.
        if (shares * no_price) < self.min_order_usd:
            if ((shares + 1) * no_price) <= current_balance:
                shares += 1
        
        if shares < 1 or (shares * no_price) < self.min_order_usd:
             return False, 0, "Order too small"
        
        # Simulate the buy
        new_pair_cost, new_profit = self.simulate_buy('NO', no_price, shares)
        
        # DECISION LOGIC
        
        if is_closing:
            if new_pair_cost >= 1.0:
                 return False, 0, f"Closing but pair cost {new_pair_cost:.4f} >= 1.0"
            # Else: Good to buy! Skip threshold.
            
        else:
            # 2. Opening/Adding Risk: Strict target check, unless deep value
            if no_price > threshold and not is_deep_value:
                 # Check threshold here for opening logic
                 return False, 0, f"NO price {no_price:.3f} > threshold {threshold:.3f}"

            # 2. Opening/Adding Risk: Strict target check, unless deep value
            if not is_deep_value and new_pair_cost > self.target_pair_cost:
                 return False, 0, f"Would raise pair cost to {new_pair_cost:.4f}"
            
            # Deep value override
            if is_deep_value and new_pair_cost >= 1.0:
                 return False, 0, f"Deep value but pair cost {new_pair_cost:.4f} >= 1.0"
        
        return True, shares, f"NO {'closing' if is_closing else 'cheap'} at {no_price:.3f}"
    
    # ==================== TRADE RECORDING ====================
    
    def record_buy(self, side: str, price: float, shares: float) -> Trade:
        """Record a completed buy"""
        cost = price * shares
        
        if side == 'YES':
            self.qty_yes += shares
            self.cost_yes += cost
        else:
            self.qty_no += shares
            self.cost_no += cost
        
        trade = Trade(
            timestamp=datetime.now(timezone.utc),
            side=side,
            price=price,
            shares=shares,
            cost=cost,
            cumulative_qty_yes=self.qty_yes,
            cumulative_qty_no=self.qty_no,
            cumulative_cost_yes=self.cost_yes,
            cumulative_cost_no=self.cost_no,
            pair_cost=self.pair_cost
        )
        self.trades.append(trade)
        
        return trade
    
    # ==================== REPORTING ====================
    
    def get_status(self) -> dict:
        """Get current strategy status"""
        return {
            'qty_yes': self.qty_yes,
            'qty_no': self.qty_no,
            'cost_yes': self.cost_yes,
            'cost_no': self.cost_no,
            'avg_yes': self.avg_yes,
            'avg_no': self.avg_no,
            'pair_cost': self.pair_cost,
            'total_cost': self.total_cost,
            'min_quantity': self.min_quantity,
            'guaranteed_profit': self.guaranteed_profit,
            'is_profit_locked': self.is_profit_locked,
            'imbalance_ratio': self.imbalance_ratio,
            'trades_count': len(self.trades)
        }
    
    def get_summary(self) -> str:
        """Get human-readable summary"""
        s = self.get_status()
        
        lines = [
            "=" * 50,
            "ASYMMETRIC ARBITRAGE STATUS",
            "=" * 50,
            f"YES: {s['qty_yes']:.0f} shares @ avg ${s['avg_yes']:.4f} (${s['cost_yes']:.2f})",
            f"NO:  {s['qty_no']:.0f} shares @ avg ${s['avg_no']:.4f} (${s['cost_no']:.2f})",
            f"",
            f"Pair Cost: {s['pair_cost']:.4f}",
            f"Min Qty: {s['min_quantity']:.0f}",
            f"Total Invested: ${s['total_cost']:.2f}",
            f"Guaranteed Profit: ${s['guaranteed_profit']:.2f}",
            f"Profit Locked: {'✓ YES' if s['is_profit_locked'] else '✗ NO'}",
            f"Imbalance: {s['imbalance_ratio']:.2f}x",
            f"Trades: {s['trades_count']}",
            "=" * 50,
        ]
        
        return "\n".join(lines)


# ==================== TESTING ====================

if __name__ == "__main__":
    # Test the strategy
    strategy = AsymmetricArbitrageStrategy(
        target_pair_cost=0.96,
        cheap_threshold=0.48
    )
    
    print("Testing Asymmetric Arbitrage Strategy")
    print()
    
    # Simulate gabagool's example trades
    # YES: 1266.72 shares, $655.18 cost (avg 0.517)
    # NO: 1294.98 shares, $581.27 cost (avg 0.449)
    
    # Simulate building up the position
    test_trades = [
        ('YES', 0.52, 200),
        ('NO', 0.45, 250),
        ('YES', 0.51, 300),
        ('NO', 0.44, 350),
        ('YES', 0.52, 400),
        ('NO', 0.46, 400),
        ('YES', 0.51, 366),
        ('NO', 0.45, 294),
    ]
    
    for side, price, shares in test_trades:
        trade = strategy.record_buy(side, price, shares)
        print(f"Bought {shares} {side} @ {price:.3f} = ${trade.cost:.2f}")
        print(f"  -> Pair Cost: {strategy.pair_cost:.4f}, Profit: ${strategy.guaranteed_profit:.2f}")
    
    print()
    print(strategy.get_summary())
