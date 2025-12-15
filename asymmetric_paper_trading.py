#!/usr/bin/env python3
"""
Asymmetric Paper Trading - Gabagool's Strategy

This connects to LIVE Polymarket data and uses the asymmetric arbitrage
strategy that buys YES and NO at DIFFERENT times when each becomes cheap.

Key differences from basic paper trading:
- Buys each side independently
- Tracks running averages across the 15-min window
- Locks profit when avg_YES + avg_NO < target

Usage:
    python asymmetric_paper_trading.py --symbols BTC --balance 1000
"""

import os
import json
import asyncio
import time
import sqlite3
import ssl
import certifi
from datetime import datetime, timezone
from dataclasses import dataclass, field
from typing import Dict, List, Optional
from zoneinfo import ZoneInfo

import aiohttp
from dotenv import load_dotenv

from asymmetric_strategy import AsymmetricArbitrageStrategy, Trade

load_dotenv(override=True)

# ========================== LOGGING ==========================

import logging

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s.%(msecs)03d | %(levelname)s | %(message)s',
    datefmt='%H:%M:%S'
)
logger = logging.getLogger('asymmetric_paper')

# ========================== CONFIG ==========================

@dataclass
class PaperConfig:
    symbols: List[str] = field(default_factory=lambda: ['BTC'])
    
    # Strategy parameters
    target_pair_cost: float = 0.96
    cheap_threshold: float = 0.48
    max_imbalance_ratio: float = 1.5
    
    max_position_usd: float = 100.0
    min_order_usd: float = 5.0
    max_order_usd: float = 25.0
    
    # Paper trading
    initial_balance: float = 1000.0
    
    # Connection
    gamma_url: str = "https://gamma-api.polymarket.com"
    wss_url: str = "wss://ws-subscriptions-clob.polymarket.com/ws/market"
    
    market_refresh_interval: int = 15


# ========================== ORDERBOOK ==========================

class OrderbookCache:
    def __init__(self):
        self.books: Dict[str, dict] = {}
        self.timestamps: Dict[str, float] = {}
    
    def update(self, token_id: str, bids: list, asks: list):
        self.books[token_id] = {
            'bids': sorted(
                [{'price': float(b.get('price', 0)), 'size': float(b.get('size', 0))} for b in bids if b],
                key=lambda x: x['price'], reverse=True
            ),
            'asks': sorted(
                [{'price': float(a.get('price', 0)), 'size': float(a.get('size', 0))} for a in asks if a],
                key=lambda x: x['price']
            )
        }
        self.timestamps[token_id] = time.time()
    
    def get_best_ask(self, token_id: str) -> Optional[float]:
        book = self.books.get(token_id, {'asks': []})
        asks = book.get('asks', [])
        return asks[0]['price'] if asks else None
    
    def get_best_bid(self, token_id: str) -> Optional[float]:
        book = self.books.get(token_id, {'bids': []})
        bids = book.get('bids', [])
        return bids[0]['price'] if bids else None


# ========================== MARKET POSITION ==========================

@dataclass
class MarketPosition:
    market_id: str
    yes_token_id: str
    no_token_id: str
    symbol: str = ""
    strategy: Optional[AsymmetricArbitrageStrategy] = None


# ========================== PAPER TRADER ==========================

class AsymmetricPaperTrader:
    def __init__(self, config: PaperConfig):
        self.config = config
        self.start_time = time.time()
        
        # Account state
        self.balance = config.initial_balance
        self.starting_balance = config.initial_balance
        
        # Market state
        self.orderbook = OrderbookCache()
        self.active_markets: Dict[str, dict] = {}
        self.positions: Dict[str, MarketPosition] = {}
        self.token_to_market: Dict[str, str] = {}
        
        # History
        self.all_trades: List[Trade] = []
        self.resolved_markets: List[dict] = []
        
        # Connection
        self.running = False
        self.ws = None
        self.force_reconnect = False
        
        # Stats
        self.stats = {
            'wss_messages': 0,
            'yes_buys': 0,
            'no_buys': 0,
            'markets_resolved': 0,
            'total_pnl': 0.0,
        }
        
        # Database
        self._init_db()
        
        logger.info("=" * 70)
        logger.info("🎯 ASYMMETRIC PAPER TRADING (Gabagool Strategy)")
        logger.info("=" * 70)
        logger.info(f"  Starting balance: ${config.initial_balance:,.2f}")
        logger.info(f"  Symbols: {', '.join(config.symbols)}")
        logger.info(f"  Target pair cost: {config.target_pair_cost}")
        logger.info(f"  Cheap threshold: {config.cheap_threshold}")
        logger.info(f"  ⚠️  NO REAL ORDERS - simulation only")
        logger.info("=" * 70)
    
    def _init_db(self):
        self.db = sqlite3.connect('asymmetric_paper.db')
        self.db.execute('''
            CREATE TABLE IF NOT EXISTS asymmetric_trades (
                id INTEGER PRIMARY KEY, 
                timestamp TEXT, 
                symbol TEXT,
                side TEXT, 
                price REAL, 
                shares REAL, 
                cost REAL,
                pair_cost REAL,
                market_id TEXT
            )
        ''')
        self.db.execute('''
            CREATE TABLE IF NOT EXISTS asymmetric_sessions (
                id INTEGER PRIMARY KEY,
                start_time TEXT,
                end_time TEXT,
                starting_balance REAL,
                ending_balance REAL,
                total_trades INTEGER,
                total_pnl REAL
            )
        ''')
        self.db.commit()
    
    # ==================== MARKET DISCOVERY ====================
    
    def get_slug(self, symbol: str) -> str:
        now = datetime.now(tz=ZoneInfo("America/New_York"))
        slot = (now.minute // 15) * 15
        ts = int(now.replace(minute=slot, second=0, microsecond=0)
                 .astimezone(ZoneInfo("UTC")).timestamp())
        return f"{symbol.lower()}-updown-15m-{ts}"
    
    async def fetch_markets(self):
        ssl_context = ssl.create_default_context(cafile=certifi.where())
        connector = aiohttp.TCPConnector(ssl=ssl_context)
        async with aiohttp.ClientSession(connector=connector) as session:
            tasks = [self._fetch_market(session, s) for s in self.config.symbols]
            results = await asyncio.gather(*tasks, return_exceptions=True)
            
            new_markets = {}
            for result in results:
                if isinstance(result, dict) and 'slug' in result:
                    market_id = result['slug']
                    new_markets[market_id] = result
            
            old_market_ids = set(self.active_markets.keys())
            new_market_ids = set(new_markets.keys())
            
            markets_changed = old_market_ids != new_market_ids
            
            if markets_changed:
                # Resolve old positions before switching
                for old_id in old_market_ids - new_market_ids:
                    await self._resolve_market(old_id)
                
                logger.info(f"🔄 Markets changed: {list(old_market_ids)} -> {list(new_market_ids)}")
                
                self.active_markets = new_markets
                self.token_to_market.clear()
                
                for market_id, market in new_markets.items():
                    yes_t = market['yes_token_id']
                    no_t = market['no_token_id']
                    
                    self.token_to_market[yes_t] = market_id
                    self.token_to_market[no_t] = market_id
                    
                    if market_id not in self.positions:
                        # Create new position with fresh strategy
                        strategy = AsymmetricArbitrageStrategy(
                            target_pair_cost=self.config.target_pair_cost,
                            cheap_threshold=self.config.cheap_threshold,
                            max_imbalance_ratio=self.config.max_imbalance_ratio,
                            min_order_usd=self.config.min_order_usd,
                            max_order_usd=self.config.max_order_usd,
                            max_position_usd=self.config.max_position_usd
                        )
                        self.positions[market_id] = MarketPosition(
                            market_id=market_id,
                            yes_token_id=yes_t,
                            no_token_id=no_t,
                            symbol=market['symbol'],
                            strategy=strategy
                        )
            
            return markets_changed
    
    async def _fetch_market(self, session, symbol: str) -> Optional[dict]:
        slug = self.get_slug(symbol)
        url = f"{self.config.gamma_url}/markets/slug/{slug}"
        
        try:
            async with session.get(url, timeout=5) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    clob_ids = data.get("clobTokenIds") or data.get("clob_token_ids")
                    
                    if isinstance(clob_ids, str):
                        try:
                            clob_ids = json.loads(clob_ids)
                        except:
                            clob_ids = [x.strip().strip('"') for x in clob_ids.strip("[]").split(",")]
                    
                    if isinstance(clob_ids, list) and len(clob_ids) >= 2:
                        data['symbol'] = symbol
                        data['slug'] = slug
                        data['yes_token_id'] = clob_ids[0]
                        data['no_token_id'] = clob_ids[1]
                        logger.info(f"[{symbol}] Active market: {slug}")
                        return data
        except Exception as e:
            logger.debug(f"[{symbol}] fetch error: {e}")
        return None
    
    async def _resolve_market(self, market_id: str):
        """Resolve a market that has ended"""
        pos = self.positions.get(market_id)
        if not pos or not pos.strategy:
            return
        
        strategy = pos.strategy
        
        if strategy.min_quantity == 0:
            return
        
        # Calculate P&L - with paired shares, we always get $1 per pair
        payout = strategy.min_quantity * 1.0
        profit = strategy.guaranteed_profit
        
        self.balance += payout
        self.stats['markets_resolved'] += 1
        self.stats['total_pnl'] += profit
        
        logger.info(f"[{pos.symbol}] 📊 MARKET RESOLVED")
        logger.info(f"  YES: {strategy.qty_yes:.0f} @ avg {strategy.avg_yes:.4f}")
        logger.info(f"  NO:  {strategy.qty_no:.0f} @ avg {strategy.avg_no:.4f}")
        logger.info(f"  Pair Cost: {strategy.pair_cost:.4f}")
        logger.info(f"  Payout: ${payout:.2f} | Profit: ${profit:.2f}")
        
        # Save all trades from this market
        for trade in strategy.trades:
            self.all_trades.append(trade)
        
        self.resolved_markets.append({
            'market_id': market_id,
            'symbol': pos.symbol,
            'timestamp': datetime.now(timezone.utc).isoformat(),
            'qty_yes': strategy.qty_yes,
            'qty_no': strategy.qty_no,
            'pair_cost': strategy.pair_cost,
            'cost': strategy.total_cost,
            'payout': payout,
            'profit': profit
        })
        
        # Clear position
        del self.positions[market_id]
    
    # ==================== WEBSOCKET ====================
    
    async def subscribe(self, token_ids: List[str]):
        if not self.ws or not token_ids:
            return
        try:
            await self.ws.send_json({"assets_ids": token_ids, "type": "market"})
            logger.info(f"📡 Subscribed to {len(token_ids)} tokens")
        except Exception as e:
            logger.error(f"Subscribe error: {e}")
    
    async def handle_message(self, data: dict):
        self.stats['wss_messages'] += 1
        
        event = data.get('event_type')
        
        if event == 'book':
            token_id = data.get('asset_id')
            bids = data.get('bids') or data.get('buys', [])
            asks = data.get('asks') or data.get('sells', [])
            
            if token_id:
                self.orderbook.update(token_id, bids, asks)
                market_id = self.token_to_market.get(token_id)
                if market_id:
                    await self.analyze(market_id)
        
        elif event == 'price_change':
            for change in data.get('price_changes', []):
                token_id = change.get('asset_id')
                if token_id:
                    market_id = self.token_to_market.get(token_id)
                    if market_id:
                        await self.analyze(market_id)
    
    async def wss_loop(self):
        while self.running:
            try:
                ssl_context = ssl.create_default_context(cafile=certifi.where())
                connector = aiohttp.TCPConnector(ssl=ssl_context)
                async with aiohttp.ClientSession(connector=connector) as session:
                    async with session.ws_connect(
                        self.config.wss_url,
                        heartbeat=30,
                        receive_timeout=60
                    ) as ws:
                        self.ws = ws
                        logger.info("📡 WebSocket connected")
                        
                        tokens = []
                        for m in self.active_markets.values():
                            tokens.extend([m.get('yes_token_id'), m.get('no_token_id')])
                        tokens = [t for t in tokens if t]
                        if tokens:
                            await self.subscribe(tokens)
                        
                        async for msg in ws:
                            if not self.running:
                                break
                            
                            if self.force_reconnect:
                                self.force_reconnect = False
                                break
                            
                            if msg.type == aiohttp.WSMsgType.TEXT:
                                try:
                                    data = json.loads(msg.data)
                                    if isinstance(data, list):
                                        for event in data:
                                            if isinstance(event, dict):
                                                await self.handle_message(event)
                                    elif isinstance(data, dict):
                                        await self.handle_message(data)
                                except:
                                    pass
                            
                            elif msg.type in (aiohttp.WSMsgType.ERROR, aiohttp.WSMsgType.CLOSED):
                                break
            
            except Exception as e:
                logger.error(f"WSS error: {e}")
            
            self.ws = None
            if self.running:
                logger.info("📡 Reconnecting...")
                await asyncio.sleep(2)
    
    # ==================== ASYMMETRIC STRATEGY ====================
    
    async def analyze(self, market_id: str):
        pos = self.positions.get(market_id)
        if not pos or not pos.strategy:
            return
        
        strategy = pos.strategy
        
        yes_ask = self.orderbook.get_best_ask(pos.yes_token_id)
        no_ask = self.orderbook.get_best_ask(pos.no_token_id)
        
        if yes_ask is None or no_ask is None:
            return
        
        # Update price history for dynamic thresholds
        strategy.update_prices(yes_ask, no_ask)
        
        combined = yes_ask + no_ask
        
        # Log periodically
        if self.stats['wss_messages'] % 500 == 0:
            status = "🔒" if strategy.is_profit_locked else "⏳"
            logger.info(f"[{pos.symbol}] YES={yes_ask:.3f} NO={no_ask:.3f} Combined={combined:.3f} "
                       f"Pair={strategy.pair_cost:.4f} {status}")
        
        # Check if already at position limit
        if strategy.total_cost >= self.config.max_position_usd:
            return
        
        # Check balance
        if self.balance < self.config.min_order_usd:
            return
        
        # Check if YES is cheap enough to buy
        should_buy_yes, yes_shares, yes_reason = strategy.should_buy_yes(yes_ask)
        
        if should_buy_yes:
            await self.execute_buy(pos, 'YES', yes_ask, yes_shares, yes_reason)
        
        # Check if NO is cheap enough to buy
        should_buy_no, no_shares, no_reason = strategy.should_buy_no(no_ask)
        
        if should_buy_no:
            await self.execute_buy(pos, 'NO', no_ask, no_shares, no_reason)
    
    async def execute_buy(self, pos: MarketPosition, side: str, price: float, shares: float, reason: str):
        """Execute simulated trade"""
        
        strategy = pos.strategy
        cost = price * shares
        
        # Deduct from balance
        self.balance -= cost
        
        # Record in strategy
        trade = strategy.record_buy(side, price, shares)
        
        # Update stats
        if side == 'YES':
            self.stats['yes_buys'] += 1
        else:
            self.stats['no_buys'] += 1
        
        marker = "🟢" if side == 'YES' else "🔴"
        logger.info(f"[{pos.symbol}] {marker} BUY {shares:.0f} {side} @ {price:.4f} = ${cost:.2f}")
        logger.info(f"  Reason: {reason}")
        logger.info(f"  Pair Cost: {strategy.pair_cost:.4f} | "
                   f"Profit: ${strategy.guaranteed_profit:.2f} | "
                   f"{'🔒 LOCKED' if strategy.is_profit_locked else '⏳ building'}")
        
        # Save to database
        self.db.execute('''
            INSERT INTO asymmetric_trades VALUES (NULL, ?, ?, ?, ?, ?, ?, ?, ?)
        ''', (
            trade.timestamp.isoformat(),
            pos.symbol,
            side,
            price,
            shares,
            cost,
            strategy.pair_cost,
            pos.market_id
        ))
        self.db.commit()
    
    def get_equity(self) -> float:
        """Calculate current equity (balance + unrealized gains)"""
        unrealized = sum(p.strategy.guaranteed_profit for p in self.positions.values() if p.strategy)
        return self.balance + unrealized
    
    # ==================== STATUS ====================
    
    def print_status(self):
        uptime = int(time.time() - self.start_time)
        equity = self.get_equity()
        pnl = equity - self.starting_balance
        pnl_pct = (pnl / self.starting_balance) * 100
        
        logger.info("=" * 70)
        logger.info(f"🎯 ASYMMETRIC PAPER TRADING | Uptime: {uptime//60}m {uptime%60}s")
        logger.info(f"  Balance: ${self.balance:.2f} | Equity: ${equity:.2f}")
        logger.info(f"  P&L: ${pnl:.2f} ({pnl_pct:+.2f}%)")
        logger.info(f"  Messages: {self.stats['wss_messages']} | YES buys: {self.stats['yes_buys']} | NO buys: {self.stats['no_buys']}")
        
        for pos in self.positions.values():
            if pos.strategy and (pos.strategy.qty_yes > 0 or pos.strategy.qty_no > 0):
                s = pos.strategy
                status = "🔒 LOCKED" if s.is_profit_locked else f"⏳ pair={s.pair_cost:.4f}"
                logger.info(f"  [{pos.symbol}] YES:{s.qty_yes:.0f}@{s.avg_yes:.3f} NO:{s.qty_no:.0f}@{s.avg_no:.3f} {status}")
        
        logger.info("=" * 70)
    
    # ==================== MAIN ====================
    
    async def run(self):
        logger.info("🚀 Starting asymmetric paper trading...")
        self.running = True
        
        # Try to fetch markets with retries
        for attempt in range(3):
            await self.fetch_markets()
            if self.active_markets:
                break
            logger.info(f"Retrying market fetch in 5s... (attempt {attempt + 1}/3)")
            await asyncio.sleep(5)
        
        if not self.active_markets:
            logger.error("No active markets found after retries.")
            return
        
        tasks = [
            asyncio.create_task(self.wss_loop()),
            asyncio.create_task(self._market_loop()),
            asyncio.create_task(self._status_loop()),
        ]
        
        try:
            await asyncio.gather(*tasks)
        except asyncio.CancelledError:
            pass
        finally:
            self.running = False
            for t in tasks:
                t.cancel()
            
            # Final status
            self.print_status()
            
            logger.info("📝 Asymmetric paper trading stopped")
    
    async def _market_loop(self):
        while self.running:
            await asyncio.sleep(self.config.market_refresh_interval)
            markets_changed = await self.fetch_markets()
            
            if markets_changed and self.ws:
                self.force_reconnect = True
                try:
                    await self.ws.close()
                except:
                    pass
    
    async def _status_loop(self):
        while self.running:
            await asyncio.sleep(60)
            self.print_status()


# ========================== MAIN ==========================

def main():
    import argparse
    
    parser = argparse.ArgumentParser(description="Asymmetric paper trading (Gabagool strategy)")
    parser.add_argument('--symbols', type=str, default='BTC', help='Comma-separated symbols')
    parser.add_argument('--balance', type=float, default=1000, help='Starting balance')
    parser.add_argument('--target', type=float, default=0.96, help='Target pair cost')
    parser.add_argument('--threshold', type=float, default=0.48, help='Cheap threshold')
    parser.add_argument('--max-position', type=float, default=100, help='Max position USD')
    
    args = parser.parse_args()
    
    config = PaperConfig(
        symbols=[s.strip().upper() for s in args.symbols.split(',')],
        initial_balance=args.balance,
        target_pair_cost=args.target,
        cheap_threshold=args.threshold,
        max_position_usd=args.max_position
    )
    
    trader = AsymmetricPaperTrader(config)
    
    try:
        asyncio.run(trader.run())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
