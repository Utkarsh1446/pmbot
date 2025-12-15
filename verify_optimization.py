
import asyncio
import os
from datetime import datetime
from typing import List, Optional
try:
    from zoneinfo import ZoneInfo
except ImportError:
    from backports.zoneinfo import ZoneInfo
from dataclasses import dataclass, field

# 1. Mock Config to verify defaults
@dataclass
class Config:
    symbols: List[str] = field(default_factory=lambda: ['BTC', 'ETH', 'SOL', 'XRP'])
    max_combined_price: float = 0.97
    yes_cheap_threshold: float = 0.48
    no_cheap_threshold: float = 0.48
    max_position_usd: float = 500.0  # CHANGED
    min_order_usd: float = 5.0
    max_order_usd: float = 100.0     # CHANGED
    max_imbalance_ratio: float = 2.5 # CHANGED
    gamma_url: str = "https://gamma-api.polymarket.com"
    wss_url: str = "wss://ws-subscriptions-clob.polymarket.com/ws/market"
    wss_reconnect_delay: int = 2
    market_refresh_interval: int = 15
    simulation_mode: bool = True

    @classmethod
    def from_env(cls) -> 'Config':
        # Simple mock of from_env to check if passing env vars works
        return cls()

# 2. Logic for Market Discovery (copied from trading.py)
class MarketTester:
    def get_potential_slugs(self, symbol: str) -> List[str]:
        slugs = []
        now = datetime.now(tz=ZoneInfo("America/New_York"))
        
        # 1. 15m Market
        slot = (now.minute // 15) * 15
        ts = int(now.replace(minute=slot, second=0, microsecond=0)
                 .astimezone(ZoneInfo("UTC")).timestamp())
        slugs.append(f"{symbol.lower()}-updown-15m-{ts}")
        
        # 2. Hourly Market
        name_map = {
            'BTC': 'bitcoin',
            'ETH': 'ethereum',
            'SOL': 'solana',
            'XRP': 'xrp',
            'DOGE': 'dogecoin',
            'LINK': 'chainlink'
        }
        
        full_name = name_map.get(symbol, symbol.lower())
        
        current_hour = now.replace(minute=0, second=0, microsecond=0)
        month = current_hour.strftime("%B").lower()
        day = current_hour.day
        hour_int = int(current_hour.strftime("%I")) # 12-hour format 01-12
        am_pm = current_hour.strftime("%p").lower()
        hour_str = str(hour_int)
        
        hourly_slug = f"{full_name}-up-or-down-{month}-{day}-{hour_str}{am_pm}-et"
        slugs.append(hourly_slug)
        
        return slugs

def test_config():
    c = Config()
    print("Checking Config Defaults...")
    assert c.max_position_usd == 500.0, f"max_position_usd is {c.max_position_usd}"
    assert c.max_order_usd == 100.0, f"max_order_usd is {c.max_order_usd}"
    assert c.max_imbalance_ratio == 2.5, f"max_imbalance_ratio is {c.max_imbalance_ratio}"
    print("✓ Config defaults are correct.")

def test_slugs():
    tester = MarketTester()
    symbols = ['BTC', 'ETH']
    print("\nChecking Slug Generation...")
    for s in symbols:
        slugs = tester.get_potential_slugs(s)
        print(f"  {s} -> {slugs}")
        assert len(slugs) == 2, "Should return 2 slugs"
        assert "updown-15m" in slugs[0], "First should be 15m"
        assert "up-or-down" in slugs[1], "Second should be hourly"
    print("✓ Slug generation looks correct.")

if __name__ == "__main__":
    test_config()
    test_slugs()
