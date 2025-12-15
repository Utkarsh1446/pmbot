import os
import json
import requests
from datetime import datetime
from dotenv import load_dotenv
from py_clob_client.client import ClobClient
from py_clob_client.clob_types import ApiCreds

# Load env variables
load_dotenv(override=True)

USER_ADDRESS = "0x6031b6eed1c97e853c6e0f03ad3ce3529351f96d"
MARKET_SLUG = "btc-updown-15m-1765562400"

def setup_client():
    pk = os.getenv("POLYMARKET_PRIVATE_KEY")
    if not pk:
        print("ERROR: POLYMARKET_PRIVATE_KEY not found in .env")
        return None
        
    print("Initializing ClobClient...")
    client = ClobClient(
        host="https://clob.polymarket.com",
        key=pk,
        chain_id=137,
        signature_type=2
    )
    
    # Setup API Creds (needed for some endpoints)
    api_key = os.getenv('API_KEY')
    if api_key:
        creds = ApiCreds(
            api_key=os.getenv('API_KEY'),
            api_secret=os.getenv('API_SECRET'),
            api_passphrase=os.getenv('API_PASSPHRASE')
        )
        client.set_api_creds(creds)
    else:
        print("Deriving API Creds...")
        try:
            creds = client.create_or_derive_api_creds()
            client.set_api_creds(creds)
        except Exception as e:
            print(f"Creds Error: {e}")
            
    return client

def fetch_trades_authenticated(client, market_slug):
    # 1. Get Market Token IDs via Gamma API (Public) to know what to ask for
    print(f"Looking up tokens for {market_slug}...")
    url = f"https://gamma-api.polymarket.com/markets?slug={market_slug}"
    resp = requests.get(url)
    if resp.status_code != 200 or not resp.json():
        print("Market lookup failed.")
        return []
    
    m = resp.json()[0]
    condition_id = m.get('conditionId')
    clob_ids = json.loads(m.get('clobTokenIds', '[]'))
    
    print(f"Condition ID: {condition_id}")
    print(f"Asset IDs: {clob_ids}")
    
    all_trades = []
    
    # Try fetching trades using the Client
    # We don't know the exact method signature for 'get_trades', assuming it mirrors API.
    # Usually client.get_trades(market_id=...)
    # But let's check dir() first to be safe in the logs.
    print(f"Client Methods: {[m for m in dir(client) if 'trade' in m]}")
    
    for asset_id in clob_ids:
        print(f"Fetching trades for Asset {asset_id}...")
        try:
            # TRY STRING (Decimal)
            trades = client.get_trades(market=asset_id, maker_address=USER_ADDRESS)
            print(f"Got {len(trades)} trades (Maker, Dec ID)")
            all_trades.extend(trades)
            
            # TRY HEX
            hex_id = hex(int(asset_id))
            trades = client.get_trades(market=hex_id, maker_address=USER_ADDRESS)
            print(f"Got {len(trades)} trades (Maker, Hex ID)")
            all_trades.extend(trades)
            
        except Exception as e:
            print(f"Error fetching ({asset_id}): {e}")
            
    return all_trades

def save_report(trades):
    filename = "btc_trades.txt"
    with open(filename, "w") as f:
        f.write(f"Trades for User: {USER_ADDRESS}\n")
        f.write(f"Market: {MARKET_SLUG}\n")
        f.write(f"Total Trades: {len(trades)}\n")
        f.write("-" * 50 + "\n")
        
        # Deduplicate
        seen = set()
        unique = []
        for t in trades:
            # t might be dict or object
            tid = t.get('timestamp') if isinstance(t, dict) else t.timestamp
            if tid not in seen:
                seen.add(tid)
                unique.append(t)
                
        # Sort
        # Assuming object or dict
        def get_ts(x):
            return int(x.get('timestamp', 0)) if isinstance(x, dict) else int(x.timestamp)
            
        unique.sort(key=get_ts)
        
        for t in unique:
            if isinstance(t, dict):
                ts = int(t.get('timestamp', 0))
                side = t.get('side', '?')
                size = t.get('size', 0)
                price = t.get('price', 0)
            else:
                ts = int(t.timestamp)
                side = t.side
                size = t.size
                price = t.price
                
            dt = datetime.fromtimestamp(ts/1000 if ts > 10000000000 else ts).strftime('%Y-%m-%d %H:%M:%S')
            f.write(f"[{dt}] {side} {size} @ {price}\n")
            
    print(f"Saved {len(unique)} trades to {filename}")

if __name__ == "__main__":
    client = setup_client()
    if client:
        trades = fetch_trades_authenticated(client, MARKET_SLUG)
        save_report(trades)
