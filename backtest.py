#!/usr/bin/env python3
"""
Backtesting framework for Polymarket 15-minute BTC arbitrage strategy.

This simulates the Polymarket binary options environment using historical
BTC price data to test the arbitrage strategy before risking real capital.

Data sources supported:
1. TradingView CSV export (manual download)
2. Binance API (automatic, free)
3. Custom CSV files

Simulation modes:
1. Basic: Simple random arbitrage (faster)
2. Advanced: Realistic volatility patterns, liquidity regimes, arbitrage clustering

Usage:
    python backtest.py                    # Use Binance API (last 7 days)
    python backtest.py --csv data.csv     # Use TradingView/custom CSV
    python backtest.py --days 30          # Binance API, last 30 days
    python backtest.py --advanced         # Use advanced market simulation
"""

import os
import sys
import json
import argparse
import random
from datetime import datetime, timedelta, timezone
from dataclasses import dataclass, field
from typing import List, Dict, Optional, Tuple
import sqlite3

# For fetching data
import requests

# Try to import advanced simulator
try:
    from market_simulator import AdvancedMarketSimulator, MarketState
    ADVANCED_SIMULATOR_AVAILABLE = True
except ImportError:
    ADVANCED_SIMULATOR_AVAILABLE = False

# ========================== CONFIG ==========================

@dataclass
class BacktestConfig:
    """Configuration for backtesting"""
    # Strategy parameters (match your live bot)
    max_combined_price: float = 0.97
    yes_cheap_threshold: float = 0.48
    no_cheap_threshold: float = 0.48
    
    max_position_usd: float = 100.0
    min_order_usd: float = 5.0
    max_order_usd: float = 25.0
    
    # Simulation parameters
    initial_balance: float = 1000.0
    price_buffer: float = 0.02  # Slippage buffer
    
    # Market simulation parameters
    base_spread: float = 0.04  # Base bid-ask spread
    volatility_spread_factor: float = 0.5  # How volatility affects spread
    arbitrage_probability: float = 0.15  # How often arbitrage appears
    arbitrage_duration_candles: int = 3  # How long arbitrage lasts
    
    # Advanced simulation
    use_advanced_simulator: bool = False
    random_seed: Optional[int] = None  # For reproducibility


@dataclass
class Candle:
    """15-minute price candle"""
    timestamp: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float = 0.0
    
    @property
    def change_pct(self) -> float:
        """Percentage change from open to close"""
        return ((self.close - self.open) / self.open) * 100
    
    @property
    def went_up(self) -> bool:
        """Did price go up in this candle?"""
        return self.close >= self.open
    
    @property
    def volatility(self) -> float:
        """Intra-candle volatility as percentage"""
        return ((self.high - self.low) / self.open) * 100


@dataclass
class SimulatedMarket:
    """Simulated Polymarket 15-min market"""
    timestamp: datetime
    yes_bid: float
    yes_ask: float
    no_bid: float
    no_ask: float
    outcome: bool  # True = UP won, False = DOWN won
    
    @property
    def combined_ask(self) -> float:
        """Cost to buy both sides at ask"""
        return self.yes_ask + self.no_ask
    
    @property
    def has_arbitrage(self) -> bool:
        """Is there an arbitrage opportunity?"""
        return self.combined_ask < 0.97


@dataclass
class Position:
    """Trading position"""
    yes_shares: float = 0.0
    no_shares: float = 0.0
    yes_cost: float = 0.0
    no_cost: float = 0.0
    
    @property
    def total_cost(self) -> float:
        return self.yes_cost + self.no_cost
    
    @property
    def paired_shares(self) -> float:
        """Shares that can be redeemed for $1"""
        return min(self.yes_shares, self.no_shares)
    
    @property
    def guaranteed_profit(self) -> float:
        """Profit from paired shares"""
        if self.paired_shares == 0:
            return 0
        avg_combined = self.total_cost / self.paired_shares
        return self.paired_shares * (1.0 - avg_combined)


@dataclass
class Trade:
    """Record of a trade"""
    timestamp: datetime
    side: str  # 'YES' or 'NO'
    price: float
    shares: float
    cost: float
    combined_price: float
    outcome: Optional[bool] = None
    profit: float = 0.0


@dataclass
class BacktestResult:
    """Results of a backtest run"""
    config: BacktestConfig
    start_time: datetime
    end_time: datetime
    
    total_candles: int = 0
    arbitrage_opportunities: int = 0
    trades_executed: int = 0
    
    total_invested: float = 0.0
    total_profit: float = 0.0
    total_loss: float = 0.0
    net_pnl: float = 0.0
    
    win_rate: float = 0.0
    avg_combined_price: float = 0.0
    avg_profit_per_trade: float = 0.0
    
    max_drawdown: float = 0.0
    sharpe_ratio: float = 0.0
    
    trades: List[Trade] = field(default_factory=list)
    equity_curve: List[Tuple[datetime, float]] = field(default_factory=list)


# ========================== DATA LOADING ==========================

def fetch_binance_candles(symbol: str = "BTCUSDT", interval: str = "15m", days: int = 7) -> List[Candle]:
    """
    Fetch historical candles from Binance API (free, no auth required).
    """
    print(f"📊 Fetching {days} days of {symbol} {interval} candles from Binance...")
    
    candles = []
    end_time = int(datetime.now(timezone.utc).timestamp() * 1000)
    start_time = int((datetime.now(timezone.utc) - timedelta(days=days)).timestamp() * 1000)
    
    url = "https://api.binance.com/api/v3/klines"
    
    current_start = start_time
    while current_start < end_time:
        params = {
            "symbol": symbol,
            "interval": interval,
            "startTime": current_start,
            "endTime": end_time,
            "limit": 1000
        }
        
        try:
            resp = requests.get(url, params=params, timeout=10)
            resp.raise_for_status()
            data = resp.json()
            
            if not data:
                break
            
            for kline in data:
                candle = Candle(
                    timestamp=datetime.fromtimestamp(kline[0] / 1000, tz=timezone.utc),
                    open=float(kline[1]),
                    high=float(kline[2]),
                    low=float(kline[3]),
                    close=float(kline[4]),
                    volume=float(kline[5])
                )
                candles.append(candle)
            
            # Move to next batch
            current_start = int(data[-1][0]) + 1
            
            if len(data) < 1000:
                break
                
        except Exception as e:
            print(f"⚠️ Error fetching data: {e}")
            break
    
    print(f"✓ Fetched {len(candles)} candles")
    return candles


def load_tradingview_csv(filepath: str) -> List[Candle]:
    """
    Load candles from TradingView CSV export.
    
    TradingView CSV format:
    time,open,high,low,close,Volume
    2024-01-01T00:00:00Z,42000.5,42100.0,41900.0,42050.0,1234.5
    """
    print(f"📊 Loading candles from {filepath}...")
    
    candles = []
    
    try:
        with open(filepath, 'r') as f:
            lines = f.readlines()
        
        # Skip header
        header = lines[0].strip().lower()
        
        for line in lines[1:]:
            parts = line.strip().split(',')
            if len(parts) < 5:
                continue
            
            try:
                # Parse timestamp (various formats)
                ts_str = parts[0]
                if 'T' in ts_str:
                    ts = datetime.fromisoformat(ts_str.replace('Z', '+00:00'))
                else:
                    # Unix timestamp
                    ts = datetime.fromtimestamp(float(ts_str), tz=timezone.utc)
                
                candle = Candle(
                    timestamp=ts,
                    open=float(parts[1]),
                    high=float(parts[2]),
                    low=float(parts[3]),
                    close=float(parts[4]),
                    volume=float(parts[5]) if len(parts) > 5 else 0.0
                )
                candles.append(candle)
            except Exception as e:
                print(f"⚠️ Skipping malformed line: {line.strip()} ({e})")
                continue
        
        # Sort by timestamp
        candles.sort(key=lambda c: c.timestamp)
        
        print(f"✓ Loaded {len(candles)} candles")
        
    except FileNotFoundError:
        print(f"❌ File not found: {filepath}")
        print("\n📝 To export from TradingView:")
        print("   1. Open BTC/USD 15-minute chart")
        print("   2. Click 'Export chart data' in the menu")
        print("   3. Save as CSV and provide the path")
        return []
    
    return candles


# ========================== MARKET SIMULATION ==========================

def simulate_market_prices(candle: Candle, prev_candle: Optional[Candle], config: BacktestConfig) -> SimulatedMarket:
    """
    Simulate realistic Polymarket orderbook prices based on price action.
    
    The simulation considers:
    - Current price movement direction
    - Volatility (affects spread)
    - Random noise for realistic variation
    - Occasional arbitrage opportunities
    """
    
    # Calculate directional bias based on recent movement
    if prev_candle:
        momentum = (candle.open - prev_candle.close) / prev_candle.close
    else:
        momentum = 0
    
    # Base fair value: 0.5 with directional adjustment
    # If BTC is trending up, YES should be slightly favored
    direction_factor = 0.5 + (momentum * 10)  # Small adjustment
    direction_factor = max(0.3, min(0.7, direction_factor))  # Clamp
    
    # Calculate spread based on volatility
    volatility = candle.volatility
    spread = config.base_spread + (volatility * config.volatility_spread_factor * 0.01)
    spread = max(0.02, min(0.10, spread))  # 2-10% spread
    
    # Calculate YES prices
    yes_mid = direction_factor
    yes_bid = yes_mid - spread / 2
    yes_ask = yes_mid + spread / 2
    
    # Calculate NO prices (inverse of YES)
    no_mid = 1 - direction_factor
    no_bid = no_mid - spread / 2
    no_ask = no_mid + spread / 2
    
    # Add random noise
    noise = random.uniform(-0.02, 0.02)
    yes_bid += noise
    yes_ask += noise
    no_bid -= noise  # Inverse noise
    no_ask -= noise
    
    # Occasionally create arbitrage opportunities
    if random.random() < config.arbitrage_probability:
        # Compress spreads to create arbitrage
        compression = random.uniform(0.03, 0.06)
        yes_ask -= compression
        no_ask -= compression
    
    # Clamp prices to valid range
    yes_bid = max(0.01, min(0.99, yes_bid))
    yes_ask = max(0.01, min(0.99, yes_ask))
    no_bid = max(0.01, min(0.99, no_bid))
    no_ask = max(0.01, min(0.99, no_ask))
    
    # Round to 2 decimals (Polymarket precision)
    yes_bid = round(yes_bid, 2)
    yes_ask = round(yes_ask, 2)
    no_bid = round(no_bid, 2)
    no_ask = round(no_ask, 2)
    
    return SimulatedMarket(
        timestamp=candle.timestamp,
        yes_bid=yes_bid,
        yes_ask=yes_ask,
        no_bid=no_bid,
        no_ask=no_ask,
        outcome=candle.went_up
    )


# ========================== BACKTESTING ENGINE ==========================

class Backtester:
    def __init__(self, config: BacktestConfig):
        self.config = config
        self.balance = config.initial_balance
        self.position = Position()
        self.trades: List[Trade] = []
        self.equity_curve: List[Tuple[datetime, float]] = []
        
        # Stats
        self.total_arb_opportunities = 0
        self.trades_executed = 0
        
        # Advanced simulator
        self.advanced_simulator = None
        if config.use_advanced_simulator and ADVANCED_SIMULATOR_AVAILABLE:
            self.advanced_simulator = AdvancedMarketSimulator(
                base_spread=config.base_spread,
                seed=config.random_seed
            )
            print("🔬 Using ADVANCED market simulation")
        elif config.use_advanced_simulator:
            print("⚠️ Advanced simulator not available, using basic simulation")
    
    def run(self, candles: List[Candle]) -> BacktestResult:
        """Run backtest on historical candles"""
        
        if not candles:
            print("❌ No candles to backtest")
            return BacktestResult(self.config, datetime.now(), datetime.now())
        
        sim_mode = "ADVANCED" if self.advanced_simulator else "BASIC"
        print(f"\n🚀 Running backtest [{sim_mode}] on {len(candles)} candles...")
        print(f"   Period: {candles[0].timestamp} to {candles[-1].timestamp}")
        print(f"   Strategy: Buy when combined < {self.config.max_combined_price}")
        print(f"   Position limit: ${self.config.max_position_usd}")
        print()
        
        # Pre-compute all market states if using advanced simulator
        if self.advanced_simulator:
            print("   Generating realistic market states...")
            advanced_markets = self.advanced_simulator.simulate_session(candles, verbose=False)
            
            # Show simulation analysis
            analysis = self.advanced_simulator.analyze_simulation(advanced_markets)
            print(f"   Generated {len(advanced_markets)} markets with {analysis['arbitrage_count']} arb opportunities ({analysis['arbitrage_rate']:.1f}%)")
            print()
        else:
            advanced_markets = None
        
        # Track pending position for each market period
        pending_position = Position()
        market_start = None
        
        for i, candle in enumerate(candles):
            prev_candle = candles[i-1] if i > 0 else None
            
            # Simulate market prices - use advanced or basic
            if advanced_markets:
                adv_market = advanced_markets[i]
                market = SimulatedMarket(
                    timestamp=adv_market.timestamp,
                    yes_bid=adv_market.yes_bid,
                    yes_ask=adv_market.yes_ask,
                    no_bid=adv_market.no_bid,
                    no_ask=adv_market.no_ask,
                    outcome=adv_market.outcome
                )
            else:
                market = simulate_market_prices(candle, prev_candle, self.config)
            
            # If we have a pending position, resolve it
            if pending_position.paired_shares > 0:
                # Calculate P&L
                if market.outcome:
                    # YES won - we get $1 per YES share
                    payout = pending_position.yes_shares * 1.0
                else:
                    # NO won - we get $1 per NO share
                    payout = pending_position.no_shares * 1.0
                
                # But with paired arbitrage, we get $1 per pair regardless
                paired = pending_position.paired_shares
                payout = paired * 1.0
                
                profit = payout - pending_position.total_cost
                self.balance += payout
                
                outcome_str = "UP ✓" if market.outcome else "DOWN ✓"
                print(f"  [{candle.timestamp}] Market resolved: {outcome_str} | "
                      f"Payout: ${payout:.2f} | Cost: ${pending_position.total_cost:.2f} | "
                      f"Profit: ${profit:.2f}")
                
                # Record trade result
                pending_trades = [t for t in self.trades if t.outcome is None]
                if pending_trades:
                    profit_per_trade = profit / len(pending_trades)
                    for trade in pending_trades:
                        trade.outcome = market.outcome
                        trade.profit = profit_per_trade
                
                pending_position = Position()
            
            # Check for arbitrage opportunity
            if market.has_arbitrage:
                self.total_arb_opportunities += 1
                
                combined = market.combined_ask
                price_with_buffer = combined + (self.config.price_buffer * 2)
                
                if price_with_buffer < self.config.max_combined_price:
                    # Check position limits
                    remaining = self.config.max_position_usd - pending_position.total_cost
                    
                    if remaining >= self.config.min_order_usd * 2:
                        # Calculate shares to buy
                        cost_per_pair = combined
                        max_pairs = remaining / cost_per_pair
                        max_pairs_by_order = (self.config.max_order_usd * 2) / cost_per_pair
                        shares = min(max_pairs, max_pairs_by_order)
                        shares = int(shares)
                        
                        if shares >= 1:
                            # Execute arbitrage
                            yes_price = round(market.yes_ask + self.config.price_buffer, 2)
                            no_price = round(market.no_ask + self.config.price_buffer, 2)
                            
                            yes_cost = shares * yes_price
                            no_cost = shares * no_price
                            total_cost = yes_cost + no_cost
                            
                            if self.balance >= total_cost:
                                # Execute trades
                                self.balance -= total_cost
                                
                                pending_position.yes_shares += shares
                                pending_position.no_shares += shares
                                pending_position.yes_cost += yes_cost
                                pending_position.no_cost += no_cost
                                
                                self.trades_executed += 1
                                
                                expected_profit = shares * (1.0 - yes_price - no_price)
                                
                                print(f"  [{candle.timestamp}] 💰 ARBITRAGE: Combined={combined:.4f} | "
                                      f"Buying {shares} pairs @ {yes_price + no_price:.4f} = ${total_cost:.2f} | "
                                      f"Expected: ${expected_profit:.2f}")
                                
                                # Record trades
                                self.trades.append(Trade(
                                    timestamp=candle.timestamp,
                                    side='PAIR',
                                    price=yes_price + no_price,
                                    shares=shares,
                                    cost=total_cost,
                                    combined_price=yes_price + no_price
                                ))
            
            # Update equity curve
            unrealized = pending_position.paired_shares  # At worst, we get back the paired shares
            equity = self.balance + unrealized
            self.equity_curve.append((candle.timestamp, equity))
        
        # Calculate final results
        return self._calculate_results(candles)
    
    def _calculate_results(self, candles: List[Candle]) -> BacktestResult:
        """Calculate backtest statistics"""
        
        total_profit = sum(t.profit for t in self.trades if t.profit > 0)
        total_loss = sum(abs(t.profit) for t in self.trades if t.profit < 0)
        net_pnl = self.balance - self.config.initial_balance
        
        winning_trades = len([t for t in self.trades if t.profit > 0])
        total_trades = len([t for t in self.trades if t.profit != 0])
        win_rate = (winning_trades / total_trades * 100) if total_trades > 0 else 0
        
        avg_combined = sum(t.combined_price for t in self.trades) / len(self.trades) if self.trades else 0
        avg_profit = net_pnl / len(self.trades) if self.trades else 0
        
        # Calculate max drawdown
        peak = self.config.initial_balance
        max_drawdown = 0
        for _, equity in self.equity_curve:
            if equity > peak:
                peak = equity
            drawdown = (peak - equity) / peak * 100
            max_drawdown = max(max_drawdown, drawdown)
        
        return BacktestResult(
            config=self.config,
            start_time=candles[0].timestamp,
            end_time=candles[-1].timestamp,
            total_candles=len(candles),
            arbitrage_opportunities=self.total_arb_opportunities,
            trades_executed=self.trades_executed,
            total_invested=sum(t.cost for t in self.trades),
            total_profit=total_profit,
            total_loss=total_loss,
            net_pnl=net_pnl,
            win_rate=win_rate,
            avg_combined_price=avg_combined,
            avg_profit_per_trade=avg_profit,
            max_drawdown=max_drawdown,
            trades=self.trades,
            equity_curve=self.equity_curve
        )


def print_results(result: BacktestResult):
    """Print backtest results in a nice format"""
    
    print("\n" + "=" * 70)
    print("📊 BACKTEST RESULTS")
    print("=" * 70)
    
    duration = result.end_time - result.start_time
    print(f"\n📅 Period: {result.start_time.date()} to {result.end_time.date()} ({duration.days} days)")
    print(f"📈 Candles analyzed: {result.total_candles}")
    
    print(f"\n💰 PERFORMANCE:")
    print(f"   Initial balance:    ${result.config.initial_balance:,.2f}")
    print(f"   Final balance:      ${result.config.initial_balance + result.net_pnl:,.2f}")
    print(f"   Net P&L:            ${result.net_pnl:,.2f} ({result.net_pnl/result.config.initial_balance*100:.1f}%)")
    print(f"   Total invested:     ${result.total_invested:,.2f}")
    
    print(f"\n📊 TRADING STATS:")
    print(f"   Arbitrage opportunities: {result.arbitrage_opportunities}")
    print(f"   Trades executed:         {result.trades_executed}")
    print(f"   Win rate:                {result.win_rate:.1f}%")
    print(f"   Avg combined price:      {result.avg_combined_price:.4f}")
    print(f"   Avg profit per trade:    ${result.avg_profit_per_trade:.2f}")
    
    print(f"\n⚠️ RISK METRICS:")
    print(f"   Max drawdown:        {result.max_drawdown:.1f}%")
    
    if result.trades:
        print(f"\n📝 RECENT TRADES (last 10):")
        for trade in result.trades[-10:]:
            outcome = "✓" if trade.profit > 0 else "✗" if trade.profit < 0 else "?"
            print(f"   [{trade.timestamp}] {trade.side} {trade.shares:.0f} @ {trade.price:.4f} "
                  f"= ${trade.cost:.2f} | P&L: ${trade.profit:.2f} {outcome}")
    
    print("\n" + "=" * 70)
    
    # Strategy recommendations
    print("\n💡 OBSERVATIONS:")
    
    arb_rate = result.arbitrage_opportunities / result.total_candles * 100 if result.total_candles > 0 else 0
    print(f"   - Arbitrage appeared in {arb_rate:.1f}% of candles")
    
    if result.avg_combined_price > 0:
        expected_margin = (1.0 - result.avg_combined_price) * 100
        print(f"   - Average profit margin per pair: {expected_margin:.2f}%")
    
    if result.net_pnl > 0:
        print(f"   - Strategy is PROFITABLE in this period ✓")
    else:
        print(f"   - Strategy showed LOSSES in this period ✗")
        print(f"   - Consider adjusting max_combined_price threshold")
    
    print()


def save_results_to_db(result: BacktestResult, db_path: str = "backtest_results.db"):
    """Save backtest results to SQLite database"""
    
    conn = sqlite3.connect(db_path)
    
    # Create tables
    conn.execute('''
        CREATE TABLE IF NOT EXISTS backtests (
            id INTEGER PRIMARY KEY,
            timestamp TEXT,
            start_time TEXT,
            end_time TEXT,
            total_candles INTEGER,
            arbitrage_opportunities INTEGER,
            trades_executed INTEGER,
            total_invested REAL,
            net_pnl REAL,
            win_rate REAL,
            max_drawdown REAL,
            config TEXT
        )
    ''')
    
    conn.execute('''
        CREATE TABLE IF NOT EXISTS backtest_trades (
            id INTEGER PRIMARY KEY,
            backtest_id INTEGER,
            timestamp TEXT,
            side TEXT,
            price REAL,
            shares REAL,
            cost REAL,
            profit REAL,
            FOREIGN KEY (backtest_id) REFERENCES backtests(id)
        )
    ''')
    
    # Insert backtest
    cursor = conn.execute('''
        INSERT INTO backtests VALUES (NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    ''', (
        datetime.now(timezone.utc).isoformat(),
        result.start_time.isoformat(),
        result.end_time.isoformat(),
        result.total_candles,
        result.arbitrage_opportunities,
        result.trades_executed,
        result.total_invested,
        result.net_pnl,
        result.win_rate,
        result.max_drawdown,
        json.dumps({
            'max_combined_price': result.config.max_combined_price,
            'max_position_usd': result.config.max_position_usd,
            'min_order_usd': result.config.min_order_usd,
            'max_order_usd': result.config.max_order_usd
        })
    ))
    
    backtest_id = cursor.lastrowid
    
    # Insert trades
    for trade in result.trades:
        conn.execute('''
            INSERT INTO backtest_trades VALUES (NULL, ?, ?, ?, ?, ?, ?, ?)
        ''', (
            backtest_id,
            trade.timestamp.isoformat(),
            trade.side,
            trade.price,
            trade.shares,
            trade.cost,
            trade.profit
        ))
    
    conn.commit()
    conn.close()
    
    print(f"💾 Results saved to {db_path}")


# ========================== MAIN ==========================

def main():
    parser = argparse.ArgumentParser(
        description="Backtest Polymarket 15-min BTC arbitrage strategy"
    )
    
    parser.add_argument(
        '--csv', 
        type=str, 
        help='Path to TradingView CSV file (optional, uses Binance API if not provided)'
    )
    
    parser.add_argument(
        '--days', 
        type=int, 
        default=7,
        help='Number of days to fetch from Binance (default: 7)'
    )
    
    parser.add_argument(
        '--max-combined', 
        type=float, 
        default=0.97,
        help='Maximum combined price for arbitrage (default: 0.97)'
    )
    
    parser.add_argument(
        '--max-position', 
        type=float, 
        default=100.0,
        help='Maximum position size in USD (default: 100)'
    )
    
    parser.add_argument(
        '--balance', 
        type=float, 
        default=1000.0,
        help='Starting balance in USD (default: 1000)'
    )
    
    parser.add_argument(
        '--arb-probability', 
        type=float, 
        default=0.15,
        help='Probability of arbitrage appearing (default: 0.15)'
    )
    
    parser.add_argument(
        '--save', 
        action='store_true',
        help='Save results to database'
    )
    
    parser.add_argument(
        '--advanced',
        action='store_true',
        help='Use advanced market simulation with realistic volatility patterns'
    )
    
    parser.add_argument(
        '--seed',
        type=int,
        default=None,
        help='Random seed for reproducible results'
    )
    
    args = parser.parse_args()
    
    # Setup config
    config = BacktestConfig(
        max_combined_price=args.max_combined,
        max_position_usd=args.max_position,
        initial_balance=args.balance,
        arbitrage_probability=args.arb_probability,
        use_advanced_simulator=args.advanced,
        random_seed=args.seed
    )
    
    sim_mode = "ADVANCED" if args.advanced else "BASIC"
    print("=" * 70)
    print(f"🔬 POLYMARKET ARBITRAGE STRATEGY BACKTESTER [{sim_mode}]")
    print("=" * 70)
    print(f"\nConfiguration:")
    print(f"  Max combined price: {config.max_combined_price}")
    print(f"  Max position: ${config.max_position_usd}")
    print(f"  Starting balance: ${config.initial_balance}")
    if not args.advanced:
        print(f"  Arbitrage probability: {config.arbitrage_probability*100:.0f}%")
    else:
        print(f"  Simulation: Advanced (time-varying volatility, liquidity regimes)")
    
    # Load data
    if args.csv:
        candles = load_tradingview_csv(args.csv)
    else:
        candles = fetch_binance_candles(days=args.days)
    
    if not candles:
        print("❌ No data to backtest. Exiting.")
        sys.exit(1)
    
    # Run backtest
    backtester = Backtester(config)
    result = backtester.run(candles)
    
    # Print results
    print_results(result)
    
    # Save if requested
    if args.save:
        save_results_to_db(result)
    
    return result


if __name__ == "__main__":
    main()
