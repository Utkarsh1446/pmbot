#!/usr/bin/env python3
"""
Advanced Market Simulation for realistic Polymarket orderbook modeling.

This module provides sophisticated market simulation that considers:
1. Historical volatility patterns (time-of-day, day-of-week effects)
2. Market microstructure (realistic spreads based on liquidity)
3. Order flow dynamics (momentum and mean-reversion)
4. Arbitrage appearance patterns based on real observations

Usage:
    from market_simulator import AdvancedMarketSimulator
    
    simulator = AdvancedMarketSimulator()
    markets = simulator.simulate_session(candles)
"""

import math
import random
from datetime import datetime, timezone, timedelta
from dataclasses import dataclass, field
from typing import List, Optional, Dict, Tuple
import statistics


@dataclass
class MarketState:
    """Represents the simulated state of a Polymarket 15-min market"""
    timestamp: datetime
    
    # Orderbook prices
    yes_bid: float
    yes_ask: float
    no_bid: float 
    no_ask: float
    
    # Liquidity (size available at best price)
    yes_bid_size: float = 100.0
    yes_ask_size: float = 100.0
    no_bid_size: float = 100.0
    no_ask_size: float = 100.0
    
    # Market metadata
    outcome: Optional[bool] = None  # True = UP won, False = DOWN won
    volatility_regime: str = "normal"  # low, normal, high
    liquidity_regime: str = "normal"  # thin, normal, deep
    
    @property
    def combined_ask(self) -> float:
        return self.yes_ask + self.no_ask
    
    @property
    def combined_bid(self) -> float:
        return self.yes_bid + self.no_bid
    
    @property
    def mid_yes(self) -> float:
        return (self.yes_bid + self.yes_ask) / 2
    
    @property
    def mid_no(self) -> float:
        return (self.no_bid + self.no_ask) / 2
    
    @property
    def spread_yes(self) -> float:
        return self.yes_ask - self.yes_bid
    
    @property
    def spread_no(self) -> float:
        return self.no_ask - self.no_bid
    
    @property
    def has_arbitrage(self) -> bool:
        return self.combined_ask < 1.0
    
    @property
    def arbitrage_margin(self) -> float:
        """Profit per pair if arbitrage exists"""
        return max(0, 1.0 - self.combined_ask)


@dataclass
class VolatilityProfile:
    """Time-of-day and day-of-week volatility patterns"""
    
    # Hour-of-day multipliers (UTC) - based on typical crypto market patterns
    hourly_multipliers: Dict[int, float] = field(default_factory=lambda: {
        0: 0.7, 1: 0.6, 2: 0.5, 3: 0.5, 4: 0.6, 5: 0.7,
        6: 0.8, 7: 0.9, 8: 1.0, 9: 1.1, 10: 1.0, 11: 0.9,
        12: 0.8, 13: 1.2, 14: 1.3, 15: 1.2, 16: 1.1, 17: 1.0,
        18: 0.9, 19: 0.8, 20: 0.9, 21: 1.0, 22: 0.9, 23: 0.8
    })
    
    # Day-of-week multipliers (0=Monday, 6=Sunday)
    daily_multipliers: Dict[int, float] = field(default_factory=lambda: {
        0: 1.1, 1: 1.0, 2: 1.0, 3: 1.0, 4: 1.1, 5: 0.8, 6: 0.7
    })
    
    def get_multiplier(self, dt: datetime) -> float:
        hour = dt.hour
        day = dt.weekday()
        return self.hourly_multipliers.get(hour, 1.0) * self.daily_multipliers.get(day, 1.0)


@dataclass
class ArbitrageProfile:
    """Patterns for when arbitrage opportunities appear"""
    
    # Base probability of arbitrage per candle
    base_probability: float = 0.12
    
    # Factors that increase arbitrage probability
    high_volatility_boost: float = 0.10  # During high volatility
    low_liquidity_boost: float = 0.08   # During thin liquidity
    news_event_boost: float = 0.15      # During news events (simulated)
    
    # Time patterns - arbitrage more likely during:
    # - Market opens (more order flow)
    # - Low liquidity periods (spreads widen)
    hourly_boost: Dict[int, float] = field(default_factory=lambda: {
        0: 0.02, 1: 0.03, 2: 0.04, 3: 0.05, 4: 0.04, 5: 0.03,  # Asian quiet
        6: 0.02, 7: 0.01, 8: 0.0, 9: -0.02, 10: -0.02, 11: -0.01,  # Europe active
        12: 0.01, 13: 0.0, 14: -0.02, 15: -0.03, 16: -0.02, 17: 0.0,  # US active
        18: 0.01, 19: 0.02, 20: 0.01, 21: 0.0, 22: 0.01, 23: 0.02  # Evening
    })
    
    def get_probability(self, dt: datetime, volatility: float = 1.0, liquidity: float = 1.0) -> float:
        prob = self.base_probability
        
        # Time adjustment
        hour = dt.hour
        prob += self.hourly_boost.get(hour, 0)
        
        # Volatility adjustment (high vol = more arb opportunities)
        if volatility > 1.5:
            prob += self.high_volatility_boost
        
        # Liquidity adjustment (low liquidity = more arb opportunities)
        if liquidity < 0.5:
            prob += self.low_liquidity_boost
        
        return max(0.01, min(0.50, prob))


class AdvancedMarketSimulator:
    """
    Sophisticated market simulator that creates realistic Polymarket orderbook data.
    
    Features:
    - Time-varying volatility patterns
    - Realistic spread dynamics
    - Mean-reverting price paths
    - Momentum effects
    - Arbitrage opportunity clustering
    """
    
    def __init__(
        self,
        base_spread: float = 0.04,
        min_spread: float = 0.02,
        max_spread: float = 0.12,
        mean_reversion_speed: float = 0.3,
        momentum_factor: float = 0.2,
        seed: Optional[int] = None
    ):
        self.base_spread = base_spread
        self.min_spread = min_spread
        self.max_spread = max_spread
        self.mean_reversion_speed = mean_reversion_speed
        self.momentum_factor = momentum_factor
        
        self.volatility_profile = VolatilityProfile()
        self.arbitrage_profile = ArbitrageProfile()
        
        if seed is not None:
            random.seed(seed)
        
        # State tracking
        self.last_yes_mid = 0.5
        self.momentum = 0.0
        self.arb_streak = 0  # For clustering arbitrage opportunities
    
    def simulate_market(
        self,
        timestamp: datetime,
        btc_change_pct: float,
        btc_volatility: float,
        prev_state: Optional[MarketState] = None
    ) -> MarketState:
        """
        Simulate a single market state based on BTC price action.
        
        Args:
            timestamp: Market timestamp
            btc_change_pct: BTC price change (%) in this candle
            btc_volatility: Intra-candle volatility (high-low range as %)
            prev_state: Previous market state for continuity
        """
        
        # Determine volatility regime
        vol_multiplier = self.volatility_profile.get_multiplier(timestamp)
        effective_vol = btc_volatility * vol_multiplier
        
        if effective_vol < 0.3:
            vol_regime = "low"
        elif effective_vol > 1.0:
            vol_regime = "high"
        else:
            vol_regime = "normal"
        
        # Calculate YES fair value (probability BTC goes up)
        # Mean reversion towards 0.5 + momentum from recent price action
        fair_value = 0.5
        
        if prev_state:
            # Mean reversion
            fair_value = prev_state.mid_yes + self.mean_reversion_speed * (0.5 - prev_state.mid_yes)
            
            # Momentum from BTC price
            self.momentum = self.momentum * 0.7 + btc_change_pct * 0.3
            fair_value += self.momentum_factor * self.momentum * 0.1
        
        # Add directional bias from current candle
        # If BTC is currently up, slight bias towards YES
        direction_bias = btc_change_pct * 0.05  # 5% of move translates to probability
        fair_value += direction_bias
        
        # Add noise
        noise = random.gauss(0, 0.02 * effective_vol)
        fair_value += noise
        
        # Clamp fair value
        fair_value = max(0.25, min(0.75, fair_value))
        
        # Calculate spread based on volatility and liquidity
        base = self.base_spread
        vol_impact = (effective_vol - 0.5) * 0.02  # Higher vol = wider spread
        time_impact = self._get_time_spread_impact(timestamp)
        
        spread = base + vol_impact + time_impact + random.uniform(-0.01, 0.01)
        spread = max(self.min_spread, min(self.max_spread, spread))
        
        # Determine liquidity regime
        hour = timestamp.hour
        if hour in [1, 2, 3, 4, 5]:
            liq_regime = "thin"
            liq_factor = 0.5
        elif hour in [14, 15, 16]:
            liq_regime = "deep"
            liq_factor = 1.5
        else:
            liq_regime = "normal"
            liq_factor = 1.0
        
        # Calculate YES prices
        yes_mid = fair_value
        yes_bid = round(yes_mid - spread / 2, 2)
        yes_ask = round(yes_mid + spread / 2, 2)
        
        # Calculate NO prices (should roughly mirror YES)
        no_mid = 1 - fair_value
        no_bid = round(no_mid - spread / 2, 2)
        no_ask = round(no_mid + spread / 2, 2)
        
        # Check for arbitrage opportunity
        arb_prob = self.arbitrage_profile.get_probability(
            timestamp, 
            effective_vol, 
            liq_factor
        )
        
        # Arbitrage clustering - if we had arb recently, more likely to continue
        if self.arb_streak > 0:
            arb_prob += 0.1 * min(self.arb_streak, 3)
        
        has_arb = random.random() < arb_prob
        
        if has_arb:
            # Compress prices to create arbitrage with margin for the 0.97 threshold
            # Need combined < 0.97 after accounting for ~0.04 price buffer
            # So target combined around 0.90-0.95
            compression = random.uniform(0.06, 0.12)  # Stronger compression for real arbitrage
            yes_ask = round(yes_ask - compression / 2, 2)
            no_ask = round(no_ask - compression / 2, 2)
            self.arb_streak += 1
        else:
            # Ensure NO arbitrage (combined >= 1.0)
            if yes_ask + no_ask < 1.0:
                adjustment = (1.0 - yes_ask - no_ask) / 2 + 0.01
                yes_ask = round(yes_ask + adjustment, 2)
                no_ask = round(no_ask + adjustment, 2)
            self.arb_streak = max(0, self.arb_streak - 1)
        
        # Clamp all prices
        yes_bid = max(0.01, min(0.98, yes_bid))
        yes_ask = max(0.02, min(0.99, yes_ask))
        no_bid = max(0.01, min(0.98, no_bid))
        no_ask = max(0.02, min(0.99, no_ask))
        
        # Ensure bid < ask
        if yes_bid >= yes_ask:
            yes_bid = yes_ask - 0.01
        if no_bid >= no_ask:
            no_bid = no_ask - 0.01
        
        # Calculate sizes
        base_size = 100 * liq_factor
        yes_bid_size = base_size * random.uniform(0.5, 1.5)
        yes_ask_size = base_size * random.uniform(0.5, 1.5)
        no_bid_size = base_size * random.uniform(0.5, 1.5)
        no_ask_size = base_size * random.uniform(0.5, 1.5)
        
        # Determine outcome (based on whether BTC actually went up)
        outcome = btc_change_pct >= 0
        
        self.last_yes_mid = yes_mid
        
        return MarketState(
            timestamp=timestamp,
            yes_bid=yes_bid,
            yes_ask=yes_ask,
            no_bid=no_bid,
            no_ask=no_ask,
            yes_bid_size=yes_bid_size,
            yes_ask_size=yes_ask_size,
            no_bid_size=no_bid_size,
            no_ask_size=no_ask_size,
            outcome=outcome,
            volatility_regime=vol_regime,
            liquidity_regime=liq_regime
        )
    
    def _get_time_spread_impact(self, dt: datetime) -> float:
        """Calculate spread widening based on time (wider during low liquidity)"""
        hour = dt.hour
        
        # Wider spreads during Asian session (low liquidity)
        if hour in [1, 2, 3, 4, 5]:
            return 0.02
        # Tighter spreads during US session (high liquidity)
        elif hour in [14, 15, 16, 17]:
            return -0.01
        else:
            return 0
    
    def simulate_session(
        self, 
        candles: List['Candle'],
        verbose: bool = False
    ) -> List[MarketState]:
        """
        Simulate an entire trading session from candle data.
        
        Args:
            candles: List of price candles
            verbose: Print detailed progress
        
        Returns:
            List of MarketState for each candle
        """
        markets = []
        prev_state = None
        
        for i, candle in enumerate(candles):
            state = self.simulate_market(
                timestamp=candle.timestamp,
                btc_change_pct=candle.change_pct,
                btc_volatility=candle.volatility,
                prev_state=prev_state
            )
            
            markets.append(state)
            prev_state = state
            
            if verbose and i % 100 == 0:
                arb_count = sum(1 for m in markets if m.has_arbitrage)
                print(f"Simulated {i+1}/{len(candles)} candles, {arb_count} arb opportunities")
        
        return markets
    
    def analyze_simulation(self, markets: List[MarketState]) -> Dict:
        """Analyze the simulated market data"""
        
        arb_markets = [m for m in markets if m.has_arbitrage]
        
        analysis = {
            'total_markets': len(markets),
            'arbitrage_count': len(arb_markets),
            'arbitrage_rate': len(arb_markets) / len(markets) * 100 if markets else 0,
            
            'avg_yes_ask': statistics.mean(m.yes_ask for m in markets),
            'avg_no_ask': statistics.mean(m.no_ask for m in markets),
            'avg_combined_ask': statistics.mean(m.combined_ask for m in markets),
            
            'avg_spread_yes': statistics.mean(m.spread_yes for m in markets),
            'avg_spread_no': statistics.mean(m.spread_no for m in markets),
            
            'avg_arb_margin': statistics.mean(m.arbitrage_margin for m in arb_markets) if arb_markets else 0,
            'max_arb_margin': max((m.arbitrage_margin for m in arb_markets), default=0),
            
            'volatility_regimes': {
                'low': sum(1 for m in markets if m.volatility_regime == 'low'),
                'normal': sum(1 for m in markets if m.volatility_regime == 'normal'),
                'high': sum(1 for m in markets if m.volatility_regime == 'high'),
            },
            
            'liquidity_regimes': {
                'thin': sum(1 for m in markets if m.liquidity_regime == 'thin'),
                'normal': sum(1 for m in markets if m.liquidity_regime == 'normal'),
                'deep': sum(1 for m in markets if m.liquidity_regime == 'deep'),
            }
        }
        
        return analysis
    
    def print_analysis(self, analysis: Dict):
        """Print formatted analysis"""
        
        print("\n" + "=" * 60)
        print("📊 MARKET SIMULATION ANALYSIS")
        print("=" * 60)
        
        print(f"\n📈 OVERVIEW:")
        print(f"   Total markets simulated: {analysis['total_markets']}")
        print(f"   Arbitrage opportunities: {analysis['arbitrage_count']} ({analysis['arbitrage_rate']:.1f}%)")
        
        print(f"\n💰 PRICING:")
        print(f"   Avg YES ask: {analysis['avg_yes_ask']:.4f}")
        print(f"   Avg NO ask:  {analysis['avg_no_ask']:.4f}")
        print(f"   Avg combined: {analysis['avg_combined_ask']:.4f}")
        
        print(f"\n📊 SPREADS:")
        print(f"   Avg YES spread: {analysis['avg_spread_yes']:.4f}")
        print(f"   Avg NO spread:  {analysis['avg_spread_no']:.4f}")
        
        if analysis['avg_arb_margin'] > 0:
            print(f"\n💎 ARBITRAGE:")
            print(f"   Avg margin: {analysis['avg_arb_margin']*100:.2f}%")
            print(f"   Max margin: {analysis['max_arb_margin']*100:.2f}%")
        
        print(f"\n📉 VOLATILITY REGIMES:")
        vol = analysis['volatility_regimes']
        total = sum(vol.values())
        print(f"   Low:    {vol['low']} ({vol['low']/total*100:.1f}%)")
        print(f"   Normal: {vol['normal']} ({vol['normal']/total*100:.1f}%)")
        print(f"   High:   {vol['high']} ({vol['high']/total*100:.1f}%)")
        
        print(f"\n💧 LIQUIDITY REGIMES:")
        liq = analysis['liquidity_regimes']
        print(f"   Thin:   {liq['thin']} ({liq['thin']/total*100:.1f}%)")
        print(f"   Normal: {liq['normal']} ({liq['normal']/total*100:.1f}%)")
        print(f"   Deep:   {liq['deep']} ({liq['deep']/total*100:.1f}%)")
        
        print()


# ========================== INTEGRATION WITH BACKTEST ==========================

def create_realistic_simulation(
    candles: List,
    seed: Optional[int] = None
) -> List[MarketState]:
    """
    Create realistic market simulation for backtesting.
    
    This is the main entry point for integrating with backtest.py
    """
    simulator = AdvancedMarketSimulator(seed=seed)
    return simulator.simulate_session(candles, verbose=True)


# ========================== STANDALONE TESTING ==========================

if __name__ == "__main__":
    # Test the simulator with synthetic candle data
    from dataclasses import dataclass
    
    @dataclass
    class TestCandle:
        timestamp: datetime
        open: float
        high: float 
        low: float
        close: float
        
        @property
        def change_pct(self) -> float:
            return ((self.close - self.open) / self.open) * 100
        
        @property
        def volatility(self) -> float:
            return ((self.high - self.low) / self.open) * 100
    
    # Generate test candles
    print("Generating test candles...")
    candles = []
    price = 100000.0
    base_time = datetime.now(timezone.utc) - timedelta(days=7)
    
    for i in range(672):  # 7 days of 15-min candles
        change = random.gauss(0, 0.3)
        volatility = abs(random.gauss(0.5, 0.2))
        
        open_p = price
        close_p = price * (1 + change / 100)
        high_p = max(open_p, close_p) * (1 + volatility / 100)
        low_p = min(open_p, close_p) * (1 - volatility / 100)
        
        candles.append(TestCandle(
            timestamp=base_time + timedelta(minutes=15 * i),
            open=open_p,
            high=high_p,
            low=low_p,
            close=close_p
        ))
        
        price = close_p
    
    # Run simulation
    simulator = AdvancedMarketSimulator(seed=42)
    markets = simulator.simulate_session(candles, verbose=True)
    
    # Analyze
    analysis = simulator.analyze_simulation(markets)
    simulator.print_analysis(analysis)
    
    # Show some example markets
    print("\n📝 SAMPLE MARKETS:")
    for m in markets[:5]:
        arb = "✓ ARB" if m.has_arbitrage else ""
        print(f"   [{m.timestamp}] YES={m.yes_ask:.2f} NO={m.no_ask:.2f} "
              f"Combined={m.combined_ask:.2f} {arb}")
