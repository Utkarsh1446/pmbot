#!/usr/bin/env python3
"""
Visualization tools for Polymarket trading strategy analysis.

Creates charts for:
- Equity curve over time
- Trade distribution (profit/loss)
- Arbitrage opportunity analysis
- Combined price distribution
- Win rate over time

Usage:
    python visualize.py                    # Visualize latest backtest
    python visualize.py --paper            # Visualize paper trading results
    python visualize.py --live data.db     # Visualize live trading results
"""

import os
import sys
import json
import sqlite3
import argparse
from datetime import datetime, timezone, timedelta
from dataclasses import dataclass
from typing import List, Tuple, Optional, Dict
import math

try:
    import matplotlib.pyplot as plt
    import matplotlib.dates as mdates
    from matplotlib.patches import Rectangle
    import matplotlib.patches as mpatches
except ImportError:
    print("❌ matplotlib required. Install with: pip install matplotlib")
    sys.exit(1)

try:
    import numpy as np
except ImportError:
    print("❌ numpy required. Install with: pip install numpy")
    sys.exit(1)


# ========================== DATA LOADING ==========================

@dataclass
class TradeData:
    timestamp: datetime
    side: str
    price: float
    shares: float
    cost: float
    profit: float
    combined_price: float


@dataclass
class SessionData:
    start_time: datetime
    end_time: datetime
    starting_balance: float
    ending_balance: float
    total_trades: int
    total_pnl: float
    trades: List[TradeData]
    equity_curve: List[Tuple[datetime, float]]


def load_backtest_data(db_path: str = "backtest_results.db") -> Optional[SessionData]:
    """Load data from backtest database"""
    if not os.path.exists(db_path):
        print(f"⚠️ Database not found: {db_path}")
        return None
    
    conn = sqlite3.connect(db_path)
    
    # Get latest backtest
    cursor = conn.execute('''
        SELECT id, start_time, end_time, net_pnl, total_invested, trades_executed
        FROM backtests ORDER BY id DESC LIMIT 1
    ''')
    row = cursor.fetchone()
    
    if not row:
        print("⚠️ No backtest data found")
        conn.close()
        return None
    
    backtest_id, start_time, end_time, net_pnl, total_invested, trades_executed = row
    
    # Get trades
    cursor = conn.execute('''
        SELECT timestamp, side, price, shares, cost, profit
        FROM backtest_trades WHERE backtest_id = ? ORDER BY timestamp
    ''', (backtest_id,))
    
    trades = []
    for row in cursor.fetchall():
        trades.append(TradeData(
            timestamp=datetime.fromisoformat(row[0]),
            side=row[1],
            price=row[2],
            shares=row[3],
            cost=row[4],
            profit=row[5],
            combined_price=row[2]
        ))
    
    conn.close()
    
    # Calculate equity curve
    starting_balance = 1000.0  # Default
    equity_curve = []
    current_equity = starting_balance
    
    for trade in trades:
        current_equity += trade.profit
        equity_curve.append((trade.timestamp, current_equity))
    
    return SessionData(
        start_time=datetime.fromisoformat(start_time),
        end_time=datetime.fromisoformat(end_time),
        starting_balance=starting_balance,
        ending_balance=starting_balance + net_pnl,
        total_trades=trades_executed,
        total_pnl=net_pnl,
        trades=trades,
        equity_curve=equity_curve
    )


def load_paper_trading_data(db_path: str = "paper_trading.db") -> Optional[SessionData]:
    """Load data from paper trading database"""
    if not os.path.exists(db_path):
        print(f"⚠️ Database not found: {db_path}")
        return None
    
    conn = sqlite3.connect(db_path)
    
    # Get latest session
    cursor = conn.execute('''
        SELECT id, start_time, end_time, starting_balance, ending_balance, total_trades, total_pnl
        FROM paper_sessions ORDER BY id DESC LIMIT 1
    ''')
    row = cursor.fetchone()
    
    if not row:
        # Fall back to trades table
        cursor = conn.execute('''
            SELECT timestamp, side, price, shares, cost, combined_price, pnl
            FROM paper_trades ORDER BY timestamp
        ''')
        
        trades = []
        for row in cursor.fetchall():
            trades.append(TradeData(
                timestamp=datetime.fromisoformat(row[0]),
                side=row[1],
                price=row[2],
                shares=row[3],
                cost=row[4],
                profit=row[6],
                combined_price=row[5]
            ))
        
        if not trades:
            print("⚠️ No paper trading data found")
            conn.close()
            return None
        
        starting_balance = 1000.0
        total_pnl = sum(t.profit for t in trades)
        
        equity_curve = []
        current_equity = starting_balance
        for trade in trades:
            current_equity += trade.profit
            equity_curve.append((trade.timestamp, current_equity))
        
        conn.close()
        
        return SessionData(
            start_time=trades[0].timestamp,
            end_time=trades[-1].timestamp,
            starting_balance=starting_balance,
            ending_balance=starting_balance + total_pnl,
            total_trades=len(trades),
            total_pnl=total_pnl,
            trades=trades,
            equity_curve=equity_curve
        )
    
    session_id, start_time, end_time, starting_balance, ending_balance, total_trades, total_pnl = row
    
    # Get trades
    cursor = conn.execute('''
        SELECT timestamp, side, price, shares, cost, combined_price, pnl
        FROM paper_trades ORDER BY timestamp
    ''')
    
    trades = []
    for row in cursor.fetchall():
        trades.append(TradeData(
            timestamp=datetime.fromisoformat(row[0]),
            side=row[1],
            price=row[2],
            shares=row[3],
            cost=row[4],
            profit=row[6],
            combined_price=row[5]
        ))
    
    conn.close()
    
    # Calculate equity curve
    equity_curve = []
    current_equity = starting_balance
    for trade in trades:
        current_equity += trade.profit
        equity_curve.append((trade.timestamp, current_equity))
    
    return SessionData(
        start_time=datetime.fromisoformat(start_time),
        end_time=datetime.fromisoformat(end_time),
        starting_balance=starting_balance,
        ending_balance=ending_balance,
        total_trades=total_trades,
        total_pnl=total_pnl,
        trades=trades,
        equity_curve=equity_curve
    )


def load_live_trading_data(db_path: str = "gabagool_ultra.db") -> Optional[SessionData]:
    """Load data from live trading database"""
    if not os.path.exists(db_path):
        print(f"⚠️ Database not found: {db_path}")
        return None
    
    conn = sqlite3.connect(db_path)
    
    cursor = conn.execute('''
        SELECT timestamp, side, price, shares, cost, combined_price, profit
        FROM trades ORDER BY timestamp
    ''')
    
    trades = []
    for row in cursor.fetchall():
        trades.append(TradeData(
            timestamp=datetime.fromisoformat(row[0]),
            side=row[1],
            price=row[2],
            shares=row[3],
            cost=row[4],
            profit=row[6],
            combined_price=row[5]
        ))
    
    conn.close()
    
    if not trades:
        print("⚠️ No live trading data found")
        return None
    
    starting_balance = 1000.0
    total_pnl = sum(t.profit for t in trades)
    
    equity_curve = []
    current_equity = starting_balance
    for trade in trades:
        current_equity += trade.profit
        equity_curve.append((trade.timestamp, current_equity))
    
    return SessionData(
        start_time=trades[0].timestamp,
        end_time=trades[-1].timestamp,
        starting_balance=starting_balance,
        ending_balance=starting_balance + total_pnl,
        total_trades=len(trades),
        total_pnl=total_pnl,
        trades=trades,
        equity_curve=equity_curve
    )


# ========================== VISUALIZATION ==========================

def create_dashboard(data: SessionData, title: str = "Trading Analysis", save_path: Optional[str] = None):
    """Create comprehensive trading analysis dashboard"""
    
    # Set style
    plt.style.use('dark_background')
    
    fig = plt.figure(figsize=(16, 12))
    fig.suptitle(title, fontsize=16, fontweight='bold', color='white')
    
    # Create grid
    gs = fig.add_gridspec(3, 3, hspace=0.3, wspace=0.3)
    
    # 1. Equity Curve (top, spans 2 columns)
    ax1 = fig.add_subplot(gs[0, :2])
    plot_equity_curve(ax1, data)
    
    # 2. Summary Stats (top right)
    ax2 = fig.add_subplot(gs[0, 2])
    plot_summary_stats(ax2, data)
    
    # 3. Trade P&L Distribution (middle left)
    ax3 = fig.add_subplot(gs[1, 0])
    plot_pnl_distribution(ax3, data)
    
    # 4. Combined Price Distribution (middle center)
    ax4 = fig.add_subplot(gs[1, 1])
    plot_combined_price_distribution(ax4, data)
    
    # 5. Cumulative P&L (middle right)
    ax5 = fig.add_subplot(gs[1, 2])
    plot_cumulative_pnl(ax5, data)
    
    # 6. Trade Timeline (bottom, spans all)
    ax6 = fig.add_subplot(gs[2, :])
    plot_trade_timeline(ax6, data)
    
    plt.tight_layout()
    
    if save_path:
        plt.savefig(save_path, dpi=150, bbox_inches='tight', facecolor='#1a1a2e')
        print(f"💾 Dashboard saved to {save_path}")
    
    plt.show()


def plot_equity_curve(ax: plt.Axes, data: SessionData):
    """Plot equity curve over time"""
    if not data.equity_curve:
        ax.text(0.5, 0.5, 'No equity data', ha='center', va='center', color='gray')
        ax.set_title('Equity Curve')
        return
    
    times = [t[0] for t in data.equity_curve]
    values = [t[1] for t in data.equity_curve]
    
    # Plot line
    ax.plot(times, values, color='#00d4aa', linewidth=2, label='Equity')
    
    # Fill under curve
    ax.fill_between(times, data.starting_balance, values, alpha=0.3, 
                    color='#00d4aa' if data.total_pnl >= 0 else '#ff4757')
    
    # Starting balance line
    ax.axhline(y=data.starting_balance, color='gray', linestyle='--', alpha=0.5, label='Starting')
    
    # Formatting
    ax.set_title('Equity Curve', fontweight='bold', color='white')
    ax.set_xlabel('Time')
    ax.set_ylabel('Equity ($)')
    ax.legend(loc='upper left')
    ax.grid(True, alpha=0.2)
    
    # Format x-axis dates
    ax.xaxis.set_major_formatter(mdates.DateFormatter('%m/%d %H:%M'))
    ax.tick_params(axis='x', rotation=45)


def plot_summary_stats(ax: plt.Axes, data: SessionData):
    """Plot summary statistics box"""
    ax.axis('off')
    
    pnl_pct = (data.total_pnl / data.starting_balance) * 100
    win_trades = len([t for t in data.trades if t.profit > 0])
    loss_trades = len([t for t in data.trades if t.profit < 0])
    win_rate = (win_trades / len(data.trades) * 100) if data.trades else 0
    
    avg_profit = sum(t.profit for t in data.trades if t.profit > 0) / win_trades if win_trades else 0
    avg_loss = sum(t.profit for t in data.trades if t.profit < 0) / loss_trades if loss_trades else 0
    
    duration = data.end_time - data.start_time
    
    # Stats text
    stats = [
        ('Starting Balance', f'${data.starting_balance:,.2f}'),
        ('Ending Balance', f'${data.ending_balance:,.2f}'),
        ('Net P&L', f'${data.total_pnl:,.2f} ({pnl_pct:+.1f}%)'),
        ('', ''),
        ('Total Trades', f'{data.total_trades}'),
        ('Win Rate', f'{win_rate:.1f}%'),
        ('Avg Win', f'${avg_profit:.2f}'),
        ('Avg Loss', f'${avg_loss:.2f}'),
        ('', ''),
        ('Duration', f'{duration.days}d {duration.seconds//3600}h'),
    ]
    
    y_pos = 0.95
    for label, value in stats:
        if label == '':
            y_pos -= 0.05
            continue
        
        color = 'white'
        if 'P&L' in label:
            color = '#00d4aa' if data.total_pnl >= 0 else '#ff4757'
        
        ax.text(0.1, y_pos, label + ':', fontsize=10, color='gray', transform=ax.transAxes)
        ax.text(0.9, y_pos, value, fontsize=10, color=color, ha='right', transform=ax.transAxes)
        y_pos -= 0.085
    
    ax.set_title('Summary', fontweight='bold', color='white')


def plot_pnl_distribution(ax: plt.Axes, data: SessionData):
    """Plot P&L distribution histogram"""
    if not data.trades:
        ax.text(0.5, 0.5, 'No trade data', ha='center', va='center', color='gray')
        ax.set_title('P&L Distribution')
        return
    
    profits = [t.profit for t in data.trades]
    
    # Create histogram
    colors = ['#00d4aa' if p >= 0 else '#ff4757' for p in profits]
    
    n_bins = min(20, len(profits))
    n, bins, patches = ax.hist(profits, bins=n_bins, edgecolor='black', alpha=0.7)
    
    # Color bars
    for patch, value in zip(patches, bins[:-1]):
        if value >= 0:
            patch.set_facecolor('#00d4aa')
        else:
            patch.set_facecolor('#ff4757')
    
    ax.axvline(x=0, color='white', linestyle='--', alpha=0.5)
    ax.axvline(x=np.mean(profits), color='yellow', linestyle='-', alpha=0.7, label=f'Mean: ${np.mean(profits):.2f}')
    
    ax.set_title('P&L Distribution', fontweight='bold', color='white')
    ax.set_xlabel('Profit ($)')
    ax.set_ylabel('Count')
    ax.legend()
    ax.grid(True, alpha=0.2)


def plot_combined_price_distribution(ax: plt.Axes, data: SessionData):
    """Plot combined price distribution"""
    if not data.trades:
        ax.text(0.5, 0.5, 'No trade data', ha='center', va='center', color='gray')
        ax.set_title('Combined Price')
        return
    
    prices = [t.combined_price for t in data.trades]
    
    ax.hist(prices, bins=15, color='#5dade2', edgecolor='black', alpha=0.7)
    
    # Add threshold line
    ax.axvline(x=0.97, color='#ff4757', linestyle='--', linewidth=2, label='Max threshold (0.97)')
    ax.axvline(x=np.mean(prices), color='yellow', linestyle='-', alpha=0.7, label=f'Mean: {np.mean(prices):.4f}')
    
    ax.set_title('Combined Price Distribution', fontweight='bold', color='white')
    ax.set_xlabel('Combined Price')
    ax.set_ylabel('Count')
    ax.legend()
    ax.grid(True, alpha=0.2)


def plot_cumulative_pnl(ax: plt.Axes, data: SessionData):
    """Plot cumulative P&L over trades"""
    if not data.trades:
        ax.text(0.5, 0.5, 'No trade data', ha='center', va='center', color='gray')
        ax.set_title('Cumulative P&L')
        return
    
    cumulative = []
    total = 0
    for trade in data.trades:
        total += trade.profit
        cumulative.append(total)
    
    x = range(1, len(cumulative) + 1)
    
    # Color based on positive/negative
    colors = ['#00d4aa' if c >= 0 else '#ff4757' for c in cumulative]
    
    ax.bar(x, cumulative, color=colors, alpha=0.7, edgecolor='black')
    ax.axhline(y=0, color='white', linestyle='-', alpha=0.3)
    
    ax.set_title('Cumulative P&L by Trade', fontweight='bold', color='white')
    ax.set_xlabel('Trade #')
    ax.set_ylabel('Cumulative P&L ($)')
    ax.grid(True, alpha=0.2)


def plot_trade_timeline(ax: plt.Axes, data: SessionData):
    """Plot trades on a timeline"""
    if not data.trades:
        ax.text(0.5, 0.5, 'No trade data', ha='center', va='center', color='gray')
        ax.set_title('Trade Timeline')
        return
    
    times = [t.timestamp for t in data.trades]
    profits = [t.profit for t in data.trades]
    sizes = [t.shares * 2 for t in data.trades]  # Scale for visibility
    
    colors = ['#00d4aa' if p >= 0 else '#ff4757' for p in profits]
    
    ax.scatter(times, profits, c=colors, s=sizes, alpha=0.7, edgecolors='white', linewidths=0.5)
    ax.axhline(y=0, color='white', linestyle='-', alpha=0.3)
    
    ax.set_title('Trade Timeline (size = shares)', fontweight='bold', color='white')
    ax.set_xlabel('Time')
    ax.set_ylabel('Profit ($)')
    ax.grid(True, alpha=0.2)
    
    ax.xaxis.set_major_formatter(mdates.DateFormatter('%m/%d %H:%M'))
    ax.tick_params(axis='x', rotation=45)


def create_simple_chart(data: SessionData, chart_type: str = "equity", save_path: Optional[str] = None):
    """Create a single chart"""
    
    plt.style.use('dark_background')
    fig, ax = plt.subplots(figsize=(12, 6))
    
    if chart_type == "equity":
        plot_equity_curve(ax, data)
    elif chart_type == "pnl":
        plot_pnl_distribution(ax, data)
    elif chart_type == "cumulative":
        plot_cumulative_pnl(ax, data)
    elif chart_type == "timeline":
        plot_trade_timeline(ax, data)
    else:
        plot_equity_curve(ax, data)
    
    plt.tight_layout()
    
    if save_path:
        plt.savefig(save_path, dpi=150, bbox_inches='tight', facecolor='#1a1a2e')
        print(f"💾 Chart saved to {save_path}")
    
    plt.show()


# ========================== MAIN ==========================

def main():
    parser = argparse.ArgumentParser(description="Visualize trading results")
    
    parser.add_argument('--backtest', action='store_true', help='Visualize backtest results')
    parser.add_argument('--paper', action='store_true', help='Visualize paper trading results')
    parser.add_argument('--live', type=str, help='Path to live trading database')
    
    parser.add_argument('--chart', type=str, choices=['equity', 'pnl', 'cumulative', 'timeline', 'dashboard'],
                        default='dashboard', help='Chart type to generate')
    
    parser.add_argument('--save', type=str, help='Save chart to file')
    
    args = parser.parse_args()
    
    # Load data
    data = None
    title = "Trading Analysis"
    
    if args.live:
        data = load_live_trading_data(args.live)
        title = "Live Trading Analysis"
    elif args.paper:
        data = load_paper_trading_data()
        title = "Paper Trading Analysis"
    else:
        data = load_backtest_data()
        title = "Backtest Analysis"
    
    if not data:
        print("❌ No data to visualize. Run a backtest or paper trading session first.")
        print("\nTry:")
        print("  python backtest.py --days 7 --save")
        print("  python visualize.py --backtest")
        return
    
    print(f"📊 Loaded {len(data.trades)} trades from {data.start_time.date()} to {data.end_time.date()}")
    
    # Create visualization
    if args.chart == 'dashboard':
        create_dashboard(data, title, args.save)
    else:
        create_simple_chart(data, args.chart, args.save)


if __name__ == "__main__":
    main()
