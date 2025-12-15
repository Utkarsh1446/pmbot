#!/usr/bin/env python3
"""
Gabagool-style Trade Visualization

Creates charts matching gabagool's trading visualization:
- Individual trade dots (YES = green circles, NO = pink X's)
- Price annotations on each trade
- Cumulative shares curves
- Cumulative cost curves
- Profit lock indicator

Usage:
    python gabagool_visualizer.py --db paper_trading.db
    python gabagool_visualizer.py --demo  # Generate demo chart
"""

import argparse
import sqlite3
from datetime import datetime, timezone, timedelta
from dataclasses import dataclass
from typing import List, Optional
import random

try:
    import matplotlib.pyplot as plt
    import matplotlib.patches as mpatches
    from matplotlib.lines import Line2D
    import numpy as np
    HAS_MATPLOTLIB = True
except ImportError:
    HAS_MATPLOTLIB = False
    print("⚠️ matplotlib not installed. Install with: pip install matplotlib")


@dataclass
class TradePoint:
    """Single trade for visualization"""
    timestamp: datetime
    side: str  # 'YES' or 'NO'
    price: float
    shares: float
    cost: float


def generate_demo_trades() -> List[TradePoint]:
    """Generate demo trades similar to gabagool's pattern"""
    
    base_time = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
    trades = []
    
    # Simulated gabagool-style trading pattern
    # He buys YES and NO at different times when each becomes cheap
    
    trade_data = [
        # (minute, side, price, shares)
        (1, 'YES', 0.55, 10),
        (1, 'NO', 0.08, 10),
        (2, 'YES', 0.90, 10),
        (2, 'NO', 0.06, 10),
        (3, 'YES', 0.64, 10),
        (3, 'NO', 0.35, 10),
        (4, 'YES', 0.70, 10),
        (4, 'NO', 0.28, 10),
        (5, 'YES', 0.62, 10),
        (5, 'NO', 0.38, 10),
        (6, 'NO', 0.56, 10),
        (6, 'YES', 0.40, 10),
        (7, 'YES', 0.35, 10),
        (7, 'NO', 0.65, 10),
        (8, 'NO', 0.84, 9),
        (9, 'YES', 0.17, 9),
        (9, 'NO', 0.55, 10),
        (9, 'YES', 0.42, 10),
        (10, 'NO', 0.58, 10),
        (10, 'YES', 0.45, 10),
        (11, 'YES', 0.62, 6),
        (11, 'NO', 0.35, 9),
        (12, 'YES', 0.68, 5),
        (12, 'NO', 0.28, 10),
        (13, 'YES', 0.55, 7),
        (13, 'NO', 0.50, 6),
        (14, 'YES', 0.92, 6),
        (14, 'NO', 0.10, 6),
    ]
    
    for minute, side, price, shares in trade_data:
        trades.append(TradePoint(
            timestamp=base_time + timedelta(minutes=minute, seconds=random.randint(0, 59)),
            side=side,
            price=price,
            shares=shares,
            cost=price * shares
        ))
    
    return sorted(trades, key=lambda t: t.timestamp)


def load_trades_from_db(db_path: str) -> List[TradePoint]:
    """Load trades from database"""
    
    conn = sqlite3.connect(db_path)
    cursor = conn.execute('''
        SELECT timestamp, side, price, shares, cost
        FROM paper_trades
        ORDER BY timestamp
    ''')
    
    trades = []
    for row in cursor.fetchall():
        # Handle PAIR trades by splitting into YES and NO
        if row[1] == 'PAIR':
            # Split the pair into YES and NO trades
            price = row[2] / 2  # Approximate
            shares = row[3]
            trades.append(TradePoint(
                timestamp=datetime.fromisoformat(row[0]),
                side='YES',
                price=price,
                shares=shares,
                cost=row[4] / 2
            ))
            trades.append(TradePoint(
                timestamp=datetime.fromisoformat(row[0]),
                side='NO',
                price=price,
                shares=shares,
                cost=row[4] / 2
            ))
        else:
            trades.append(TradePoint(
                timestamp=datetime.fromisoformat(row[0]),
                side=row[1],
                price=row[2],
                shares=row[3],
                cost=row[4]
            ))
    
    conn.close()
    return trades


def create_gabagool_chart(
    trades: List[TradePoint],
    title: str = "Trades for Bitcoin Up or Down",
    save_path: Optional[str] = None
):
    """Create gabagool-style visualization chart"""
    
    if not HAS_MATPLOTLIB:
        print("Cannot create chart without matplotlib")
        return
    
    if not trades:
        print("No trades to visualize")
        return
    
    # Separate YES and NO trades
    yes_trades = [t for t in trades if t.side == 'YES']
    no_trades = [t for t in trades if t.side == 'NO']
    
    # Create figure with subplots
    fig = plt.figure(figsize=(16, 10))
    
    # Main price chart (top 60%)
    ax1 = plt.subplot2grid((10, 1), (0, 0), rowspan=6)
    
    # Cumulative chart (bottom 40%)
    ax2 = plt.subplot2grid((10, 1), (6, 0), rowspan=4)
    
    # ==================== PRICE CHART ====================
    
    # Plot YES trades (green circles)
    for trade in yes_trades:
        # Convert timestamp to minutes from start
        t0 = trades[0].timestamp
        x = (trade.timestamp - t0).total_seconds() / 60
        y = trade.price * 100  # Convert to cents
        
        ax1.scatter(x, y, s=150, c='limegreen', marker='o', 
                   edgecolors='darkgreen', linewidths=1, zorder=5)
        
        # Add annotation
        label = f"{trade.shares:.0f}sh ${trade.cost:.2f} (Up)"
        ax1.annotate(label, (x, y), textcoords="offset points", 
                    xytext=(5, 5), fontsize=6, color='green', alpha=0.8)
    
    # Plot NO trades (pink X's)
    for trade in no_trades:
        t0 = trades[0].timestamp
        x = (trade.timestamp - t0).total_seconds() / 60
        y = trade.price * 100
        
        ax1.scatter(x, y, s=150, c='hotpink', marker='X',
                   edgecolors='darkred', linewidths=1, zorder=5)
        
        label = f"{trade.shares:.0f}sh ${trade.cost:.2f} (Down)"
        ax1.annotate(label, (x, y), textcoords="offset points",
                    xytext=(5, -10), fontsize=6, color='deeppink', alpha=0.8)
    
    # Formatting
    ax1.set_ylabel('Price (cents)', fontsize=10)
    ax1.set_ylim(0, 105)
    ax1.set_xlim(-0.5, 15.5)
    ax1.grid(True, alpha=0.3)
    ax1.set_title(title, fontsize=14, fontweight='bold')
    
    # Legend
    yes_patch = Line2D([0], [0], marker='o', color='w', markerfacecolor='limegreen',
                       markersize=10, label='YES (Up)')
    no_patch = Line2D([0], [0], marker='X', color='w', markerfacecolor='hotpink',
                      markersize=10, label='NO (Down)')
    ax1.legend(handles=[yes_patch, no_patch], loc='upper right')
    
    # ==================== CUMULATIVE CHART ====================
    
    # Calculate cumulative values
    times = []
    cumulative_yes_qty = []
    cumulative_no_qty = []
    cumulative_yes_cost = []
    cumulative_no_cost = []
    
    total_yes_qty = 0
    total_no_qty = 0
    total_yes_cost = 0
    total_no_cost = 0
    
    t0 = trades[0].timestamp
    
    for trade in trades:
        x = (trade.timestamp - t0).total_seconds() / 60
        
        if trade.side == 'YES':
            total_yes_qty += trade.shares
            total_yes_cost += trade.cost
        else:
            total_no_qty += trade.shares
            total_no_cost += trade.cost
        
        times.append(x)
        cumulative_yes_qty.append(total_yes_qty)
        cumulative_no_qty.append(total_no_qty)
        cumulative_yes_cost.append(total_yes_cost)
        cumulative_no_cost.append(total_no_cost)
    
    # Plot cumulative quantities
    ax2.plot(times, cumulative_yes_qty, 'g-', linewidth=2, label='YES Shares')
    ax2.plot(times, cumulative_no_qty, 'm-', linewidth=2, label='NO Shares')
    
    # Plot total cost on secondary axis
    ax3 = ax2.twinx()
    total_cost = [y + n for y, n in zip(cumulative_yes_cost, cumulative_no_cost)]
    ax3.plot(times, total_cost, 'b--', linewidth=2, alpha=0.7, label='Total Cost ($)')
    ax3.set_ylabel('Cost ($)', color='blue')
    ax3.tick_params(axis='y', labelcolor='blue')
    
    # Formatting
    ax2.set_xlabel('Time (minutes)', fontsize=10)
    ax2.set_ylabel('Cumulative Shares', fontsize=10)
    ax2.set_xlim(-0.5, 15.5)
    ax2.grid(True, alpha=0.3)
    ax2.legend(loc='upper left')
    
    # Calculate final stats
    if total_yes_qty > 0 and total_no_qty > 0:
        avg_yes = total_yes_cost / total_yes_qty
        avg_no = total_no_cost / total_no_qty
        pair_cost = avg_yes + avg_no
        min_qty = min(total_yes_qty, total_no_qty)
        profit = min_qty * (1.0 - pair_cost) if pair_cost < 1.0 else 0
        
        stats_text = (
            f"YES: {total_yes_qty:.0f} shares @ ${total_yes_cost:.2f} (avg {avg_yes:.3f})\n"
            f"NO: {total_no_qty:.0f} shares @ ${total_no_cost:.2f} (avg {avg_no:.3f})\n"
            f"Pair Cost: {pair_cost:.4f}\n"
            f"Guaranteed Profit: ${profit:.2f}"
        )
        
        # Add stats box
        props = dict(boxstyle='round', facecolor='lightgreen' if profit > 0 else 'lightyellow', alpha=0.8)
        ax2.text(0.98, 0.98, stats_text, transform=ax2.transAxes, fontsize=9,
                verticalalignment='top', horizontalalignment='right', bbox=props)
    
    plt.tight_layout()
    
    if save_path:
        plt.savefig(save_path, dpi=150, bbox_inches='tight', facecolor='white')
        print(f"💾 Chart saved to {save_path}")
    
    plt.show()


def create_text_visualization(trades: List[TradePoint]):
    """Create text-based visualization (for when matplotlib unavailable)"""
    
    if not trades:
        print("No trades to visualize")
        return
    
    print("=" * 70)
    print("GABAGOOL-STYLE TRADE VISUALIZATION (Text Mode)")
    print("=" * 70)
    print()
    
    # Separate YES and NO trades
    yes_trades = [t for t in trades if t.side == 'YES']
    no_trades = [t for t in trades if t.side == 'NO']
    
    # Print trade timeline
    print("TRADE TIMELINE:")
    print("-" * 50)
    
    total_yes_qty = 0
    total_no_qty = 0
    total_yes_cost = 0
    total_no_cost = 0
    
    for trade in trades:
        marker = "🟢" if trade.side == 'YES' else "🔴"
        
        if trade.side == 'YES':
            total_yes_qty += trade.shares
            total_yes_cost += trade.cost
        else:
            total_no_qty += trade.shares
            total_no_cost += trade.cost
        
        time_str = trade.timestamp.strftime("%H:%M:%S")
        print(f"  {marker} {time_str} | {trade.side:3s} | "
              f"{trade.shares:6.0f} @ {trade.price:.3f} = ${trade.cost:6.2f}")
    
    print()
    print("SUMMARY:")
    print("-" * 50)
    
    avg_yes = total_yes_cost / total_yes_qty if total_yes_qty > 0 else 0
    avg_no = total_no_cost / total_no_qty if total_no_qty > 0 else 0
    pair_cost = avg_yes + avg_no
    min_qty = min(total_yes_qty, total_no_qty)
    profit = min_qty * (1.0 - pair_cost) if pair_cost < 1.0 else 0
    
    print(f"  YES: {total_yes_qty:,.0f} shares @ avg ${avg_yes:.4f} = ${total_yes_cost:.2f}")
    print(f"  NO:  {total_no_qty:,.0f} shares @ avg ${avg_no:.4f} = ${total_no_cost:.2f}")
    print()
    print(f"  Pair Cost: {pair_cost:.4f}")
    print(f"  Min Qty:   {min_qty:,.0f}")
    print(f"  Profit:    ${profit:.2f}")
    print()
    
    if profit > 0:
        print("  ✅ PROFIT LOCKED! Market outcome irrelevant.")
    else:
        print("  ⚠️ No profit locked yet. Need pair_cost < 1.00")
    
    print()
    print("=" * 70)


# ==================== MAIN ====================

def main():
    parser = argparse.ArgumentParser(description="Gabagool-style trade visualization")
    
    parser.add_argument('--db', type=str, help='Path to trades database')
    parser.add_argument('--demo', action='store_true', help='Generate demo chart')
    parser.add_argument('--save', type=str, help='Save chart to file')
    parser.add_argument('--text', action='store_true', help='Text-only visualization')
    
    args = parser.parse_args()
    
    # Load or generate trades
    if args.demo:
        trades = generate_demo_trades()
        title = "Demo: Asymmetric Arbitrage Trading"
    elif args.db:
        trades = load_trades_from_db(args.db)
        title = f"Trades from {args.db}"
    else:
        # Default to demo
        trades = generate_demo_trades()
        title = "Demo: Asymmetric Arbitrage Trading"
    
    if not trades:
        print("No trades to visualize")
        return
    
    print(f"Loaded {len(trades)} trades")
    
    # Create visualization
    if args.text or not HAS_MATPLOTLIB:
        create_text_visualization(trades)
    else:
        create_gabagool_chart(trades, title, args.save)


if __name__ == "__main__":
    main()
