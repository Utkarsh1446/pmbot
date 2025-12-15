
import requests
import json
import time
from datetime import datetime, timezone
import collections
import statistics

USERS_TO_ANALYZE = [
    "0xecd55daa7c6900683b804d1d4db935fbfabe43f4",
    "0xf247584e41117bbbe4cc06e4d2c95741792a5216"
]

API_URL = "https://data-api.polymarket.com/activity"

def fetch_activity(user_address, limit=1000):
    params = {
        "user": user_address,
        "limit": limit
    }
    try:
        print(f"Fetching data for {user_address}...")
        resp = requests.get(API_URL, params=params)
        resp.raise_for_status()
        data = resp.json()
        if isinstance(data, dict) and 'data' in data:
            return data['data']
        return data
    except Exception as e:
        print(f"Error fetching data for {user_address}: {e}")
        return []

def analyze_user(user_address, activities):
    print(f"\n{'='*20} ANALYSIS FOR {user_address} {'='*20}")
    
    trades = [a for a in activities if a.get('type') == 'TRADE']
    if not trades:
        print("No trades found.")
        return

    # Sort by time
    trades.sort(key=lambda x: x.get('timestamp', 0))
    
    # 1. General Metrics
    total_trades = len(trades)
    print(f"Total Trades Analyzed: {total_trades}")
    
    if total_trades == 0:
        return

    first_trade_ts = trades[0].get('timestamp', 0)
    last_trade_ts = trades[-1].get('timestamp', 0)
    
    # helper for ts conversion
    def to_dt(ts):
        try:
            if ts > 1000000000000: return datetime.fromtimestamp(ts/1000, timezone.utc)
            return datetime.fromtimestamp(ts, timezone.utc)
        except: return datetime.now(timezone.utc)

    start_dt = to_dt(first_trade_ts)
    end_dt = to_dt(last_trade_ts)
    duration_hours = (last_trade_ts - first_trade_ts) / 1000 / 3600 if last_trade_ts > 1000000000000 else (last_trade_ts - first_trade_ts) / 3600
    
    print(f"Time Range: {start_dt} to {end_dt} ({duration_hours:.1f} hours)")
    trades_per_hour = total_trades / duration_hours if duration_hours > 0 else 0
    print(f"Avg Trades/Hour: {trades_per_hour:.1f}")

    # 2. Market Stuff
    markets = collections.Counter()
    sides = collections.Counter()
    sizes = []
    prices = []
    
    market_trades = collections.defaultdict(list)

    for t in trades:
        market = t.get('slug') or t.get('title') or "Unknown"
        side = t.get('side', 'UNKNOWN')
        size = float(t.get('size', 0) or t.get('shares', 0))
        price = float(t.get('price', 0))
        
        markets[market] += 1
        sides[side] += 1
        sizes.append(size)
        prices.append(price)
        
        market_trades[market].append(t)

    print(f"\nTop Markets (by trade count):")
    for m, count in markets.most_common(5):
        print(f"  {m}: {count}")

    print(f"\nSide Distribution: {dict(sides)}")
    if sides['BUY'] + sides['SELL'] > 0:
        buy_ratio = sides['BUY'] / (sides['BUY'] + sides['SELL'])
        print(f"Buy/Sell Ratio: {buy_ratio:.2f} (Higher means more buying)")

    print(f"\nTrade Sizing:")
    if sizes:
        print(f"  Avg Size: {statistics.mean(sizes):.2f}")
        print(f"  Max Size: {max(sizes):.2f}")
    
    # 3. Strategy Hints
    print(f"\n--- STRATEGY INSIGHTS ---")
    
    # Check for rapid buy/sell (Scalping/Arb) in same market
    short_term_flips = 0
    
    for m, mlist in market_trades.items():
        mlist.sort(key=lambda x: x.get('timestamp', 0))
        # Look for Buy then Sell (or vice versa) within short timeframe
        for i in range(len(mlist) - 1):
            t1 = mlist[i]
            t2 = mlist[i+1]
            
            ts1 = t1.get('timestamp', 0)
            ts2 = t2.get('timestamp', 0)
            
            diff = abs(ts1 - ts2)
            # If diff is small (< 60 seconds) and sides are opposite
            if diff < 60000 and t1.get('side') != t2.get('side'):
                short_term_flips += 1
                
    print(f"Short-term Flips (< 1min): {short_term_flips} (High count suggests scalping/arb)")
    
    # Check if they only buy YES or NO
    unique_outcomes = set()
    for t in trades:
        unique_outcomes.add(t.get('outcomeIndex')) # 0 for YES usually? API varies
        
    # Check price sensitivity
    avg_buy_price = 0
    buy_prices = [t.get('price', 0) for t in trades if t.get('side') == 'BUY']
    if buy_prices:
        avg_buy_price = statistics.mean([float(p) for p in buy_prices])
        print(f"Avg Buy Price: {avg_buy_price:.3f}")
        
    # Asymmetric check
    # If they buy YES at low prices and NO at low prices strongly
    cheap_buys = len([p for p in buy_prices if float(p) < 0.10])
    print(f"Cheap Buys (< $0.10): {cheap_buys} ({cheap_buys/len(buy_prices)*100 if buy_prices else 0:.1f}%)")


if __name__ == "__main__":
    for user in USERS_TO_ANALYZE:
        data = fetch_activity(user)
        analyze_user(user, data)
