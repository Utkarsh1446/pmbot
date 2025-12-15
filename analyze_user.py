
import requests
import json
import time
from datetime import datetime, timezone
import collections
import statistics

USER_ADDRESS = "0xe00740bce98a594e26861838885ab310ec3b548c"
API_URL = "https://data-api.polymarket.com/activity"

def fetch_activity(limit=500):
    params = {
        "user": USER_ADDRESS,
        "limit": limit
    }
    try:
        resp = requests.get(API_URL, params=params)
        resp.raise_for_status()
        return resp.json()
    except Exception as e:
        print(f"Error fetching data: {e}")
        return []

def analyze_trades(activities):
    trades = [a for a in activities if a.get('type') == 'TRADE'] # Adjust filter if needed
    
    if not trades:
        # Fallback: inspect raw types
        types = set(a.get('type') for a in activities)
        print(f"No 'TRADE' events found. Event types: {types}")
        return

    print(f"Analyzed {len(trades)} trades.")
    
    # Sort by time
    trades.sort(key=lambda x: x.get('timestamp', 0))
    
    if trades:
        print(f"Sample Timestamp: {trades[0].get('timestamp')} (type: {type(trades[0].get('timestamp'))})")
    
    # Metrics
    sizes = []
    prices = []
    markets = collections.Counter()
    sides = collections.Counter()
    hour_counts = collections.Counter()
    
    for t in trades:
        size = float(t.get('size', 0) or t.get('shares', 0))
        price = float(t.get('price', 0))
        market = t.get('slug') or t.get('title') or "Unknown"
        side = t.get('side', 'UNKNOWN')
        ts = t.get('timestamp', 0)
        
        # Parse timestamp
        try:
            # If TS is just a year (e.g. 2024), it's weird. 
            # Usually Gamma returns seconds (17xxxxx) or ms (17xxxxx000).
            if ts > 1000000000000: # ms
                dt = datetime.fromtimestamp(ts/1000, timezone.utc)
            else:
                dt = datetime.fromtimestamp(ts, timezone.utc)
            hour_counts[dt.hour] += 1
        except:
            pass
            
        sizes.append(size)
        prices.append(price)
        markets[market] += 1
        sides[side] += 1

    print("\n--- TRADING PATTERN ANALYSIS ---")
    print(f"Total Trades Analyzed: {len(trades)}")
    print(f"Markets Traded: {len(markets)}")
    print(f"Top 3 Markets: {markets.most_common(3)}")
    print(f"Side Distribution: {dict(sides)}")
    
    if sizes:
        print(f"\nTrade Sizing:")
        print(f"  Avg Size: {statistics.mean(sizes):.2f}")
        print(f"  Max Size: {max(sizes):.2f}")
        print(f"  Min Size: {min(sizes):.2f}")
        
    if prices:
        print(f"\nPrice Analysis:")
        print(f"  Avg Price: {statistics.mean(prices):.3f}")
        
    print(f"\nActivity by Hour (UTC):")
    for h in range(24):
        if hour_counts[h] > 0:
            print(f"  {h:02d}:00 - {hour_counts[h]} trades")

    # Strategy Detection
    print("\nPotential Strategy Hints:")
    if sides['BUY'] > 0 and sides['SELL'] > 0:
        ratio = sides['BUY'] / (sides['SELL'] + sides['BUY'])
        print(f"  Buy Ratio: {ratio:.2f}")
    
    # Check for rapid buy/sell in same market (Arbitrage/Scalping)
    # Check for rapid buy/sell in same market (Arbitrage/Scalping)
    # Group by market
    market_trades = collections.defaultdict(list)
    for t in trades:
        # Debug: check keys for the first trade
        if len(market_trades) == 0 and len(trades) > 0:
             # print(f"DEBUG keys: {t.keys()}")
             pass

        m = t.get('slug') or t.get('marketSlug') or t.get('market_slug')
        if m:
            market_trades[m].append(t)
            
    print(f"\nMarket Specific Patterns (found {len(market_trades)} markets):")
    for m, mlist in market_trades.items():
        if len(mlist) > 20:
            # Check price spread
            m_prices = [float(x.get('price',0)) for x in mlist]
            print(f"\n  Market: {m}")
            print(f"  Count: {len(mlist)}")
            print(f"  Range: {min(m_prices):.3f} - {max(m_prices):.3f}")
            
            # Print sequence to see scalping
            print("  Recent 20 trades:")
            sorted_trades = sorted(mlist, key=lambda x: x.get('timestamp', 0))
            for t in sorted_trades[-20:]:
                ts = t.get('timestamp')
                side = t.get('side')
                price = float(t.get('price', 0))
                size = float(t.get('size', 0) or t.get('shares', 0))
                print(f"    {side} @ {price:.3f} ({size:.1f})")

if __name__ == "__main__":
    print(f"Fetching activity for {USER_ADDRESS}...")
    data = fetch_activity(200)
    
    # Inspect first item structure to be safe
    if data and len(data) > 0:
        print("First record keys:", data[0].keys())
        # Check if wrapped in 'data' or list
        if isinstance(data, dict) and 'data' in data:
            data = data['data']
        
        analyze_trades(data)
    else:
        print("No data returned.")
