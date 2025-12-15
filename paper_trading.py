#!/usr/bin/env python3
"""
Real-time Paper Trading for Polymarket 15-minute BTC markets.

This connects to LIVE Polymarket data but simulates trades without
executing real orders. Perfect for validating your strategy before
risking real money.

Features:
- Live WebSocket connection to Polymarket orderbook
- Simulated order execution with realistic fills
- Real-time P&L tracking
- Trade logging to database
- Live visualization updates

Usage:
    python paper_trading.py                    # Paper trade all configured markets
    python paper_trading.py --symbols BTC      # Only BTC
    python paper_trading.py --balance 5000     # Custom starting balance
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

load_dotenv(override=True)

# ========================== LOGGING ==========================

import logging

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s.%(msecs)03d | %(levelname)s | %(message)s',
    datefmt='%H:%M:%S'
)
logger = logging.getLogger('paper_trading')

# ========================== CONFIG ==========================

@dataclass
class PaperConfig:
    symbols: List[str] = field(default_factory=lambda: ['BTC'])
    
    # Strategy parameters (must match your live bot!)
    max_combined_price: float = 0.97
    price_buffer: float = 0.02
    
    max_position_usd: float = 100.0
    min_order_usd: float = 5.0
    max_order_usd: float = 25.0
    
    # Paper trading
    initial_balance: float = 1000.0
    
    # Connection
    gamma_url: str = "https://gamma-api.polymarket.com"
    wss_url: str = "wss://ws-subscriptions-clob.polymarket.com/ws/market"
    
    market_refresh_interval: int = 15
    
    @classmethod
    def from_env(cls) -> 'PaperConfig':
        markets = os.getenv('MARKETS', 'BTC')
        return cls(
            symbols=[m.strip().upper() for m in markets.split(',') if m.strip()],
            max_combined_price=float(os.getenv('MAX_COMBINED_PRICE', '0.97')),
            max_position_usd=float(os.getenv('MAX_POSITION_USD', '100')),
            min_order_usd=float(os.getenv('MIN_ORDER_USD', '5')),
            max_order_usd=float(os.getenv('MAX_ORDER_USD', '25')),
            initial_balance=float(os.getenv('PAPER_BALANCE', '1000')),
        )


# ========================== DATA STRUCTURES ==========================

@dataclass
class Position:
    market_id: str
    yes_token_id: str
    no_token_id: str
    symbol: str = ""
    
    yes_shares: float = 0.0
    no_shares: float = 0.0
    yes_cost: float = 0.0
    no_cost: float = 0.0
    
    entry_time: Optional[datetime] = None
    
    @property
    def total_cost(self) -> float:
        return self.yes_cost + self.no_cost
    
    @property
    def paired_shares(self) -> float:
        return min(self.yes_shares, self.no_shares)
    
    @property
    def avg_combined_price(self) -> float:
        if self.paired_shares == 0:
            return 0
        return self.total_cost / self.paired_shares
    
    @property
    def guaranteed_profit(self) -> float:
        if self.paired_shares == 0 or self.avg_combined_price >= 1:
            return 0
        return self.paired_shares * (1.0 - self.avg_combined_price)


@dataclass
class Trade:
    timestamp: datetime
    symbol: str
    side: str
    price: float
    shares: float
    cost: float
    combined_price: float
    market_id: str
    pnl: float = 0.0
    resolved: bool = False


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
    
    def get(self, token_id: str) -> dict:
        return self.books.get(token_id, {'bids': [], 'asks': []})
    
    def get_best_ask(self, token_id: str) -> Optional[float]:
        book = self.get(token_id)
        asks = book.get('asks', [])
        return asks[0]['price'] if asks else None
    
    def get_best_bid(self, token_id: str) -> Optional[float]:
        book = self.get(token_id)
        bids = book.get('bids', [])
        return bids[0]['price'] if bids else None


# ========================== PAPER TRADER ==========================

class PaperTrader:
    def __init__(self, config: PaperConfig):
        self.config = config
        self.start_time = time.time()
        
        # Account state
        self.balance = config.initial_balance
        self.starting_balance = config.initial_balance
        
        # Market state
        self.orderbook = OrderbookCache()
        self.active_markets: Dict[str, dict] = {}
        self.positions: Dict[str, Position] = {}
        self.token_to_market: Dict[str, str] = {}
        
        # History
        self.trades: List[Trade] = []
        self.equity_history: List[tuple] = []
        self.resolved_markets: List[dict] = []
        
        # Connection
        self.running = False
        self.ws = None
        self.force_reconnect = False
        
        # Stats
        self.stats = {
            'wss_messages': 0,
            'opportunities': 0,
            'trades_executed': 0,
            'markets_resolved': 0,
            'total_pnl': 0.0,
        }
        
        # Database
        self._init_db()
        
        logger.info("=" * 70)
        logger.info("📝 PAPER TRADING MODE")
        logger.info("=" * 70)
        logger.info(f"  Starting balance: ${config.initial_balance:,.2f}")
        logger.info(f"  Symbols: {', '.join(config.symbols)}")
        logger.info(f"  Strategy: buy when combined < {config.max_combined_price}")
        logger.info(f"  Limits: ${config.min_order_usd}-${config.max_order_usd}, max ${config.max_position_usd}")
        logger.info("  ⚠️  NO REAL ORDERS - simulation only")
        logger.info("=" * 70)
    
    def _init_db(self):
        self.db = sqlite3.connect('paper_trading.db')
        self.db.execute('''
            CREATE TABLE IF NOT EXISTS paper_trades (
                id INTEGER PRIMARY KEY, 
                timestamp TEXT, 
                symbol TEXT,
                side TEXT, 
                price REAL, 
                shares REAL, 
                cost REAL,
                combined_price REAL,
                market_id TEXT,
                pnl REAL,
                resolved INTEGER
            )
        ''')
        self.db.execute('''
            CREATE TABLE IF NOT EXISTS paper_sessions (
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
                        self.positions[market_id] = Position(
                            market_id=market_id,
                            yes_token_id=yes_t,
                            no_token_id=no_t,
                            symbol=market['symbol']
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
        if not pos or pos.paired_shares == 0:
            return
        
        # Calculate P&L - with paired shares, we always get $1 per pair
        payout = pos.paired_shares * 1.0
        profit = payout - pos.total_cost
        
        self.balance += payout
        self.stats['markets_resolved'] += 1
        self.stats['total_pnl'] += profit
        
        logger.info(f"[{pos.symbol}] 📊 MARKET RESOLVED")
        logger.info(f"  Pairs: {pos.paired_shares:.0f} @ avg {pos.avg_combined_price:.4f}")
        logger.info(f"  Payout: ${payout:.2f} | Cost: ${pos.total_cost:.2f} | Profit: ${profit:.2f}")
        
        self.resolved_markets.append({
            'market_id': market_id,
            'symbol': pos.symbol,
            'timestamp': datetime.now(timezone.utc).isoformat(),
            'pairs': pos.paired_shares,
            'avg_price': pos.avg_combined_price,
            'cost': pos.total_cost,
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
    
    # ==================== STRATEGY ====================
    
    async def analyze(self, market_id: str):
        pos = self.positions.get(market_id)
        if not pos:
            return
        
        yes_ask = self.orderbook.get_best_ask(pos.yes_token_id)
        no_ask = self.orderbook.get_best_ask(pos.no_token_id)
        
        if yes_ask is None or no_ask is None:
            return
        
        combined = yes_ask + no_ask
        
        # Log periodically
        if self.stats['wss_messages'] % 500 == 0:
            arb_status = "✓ ARB" if combined < self.config.max_combined_price else "✗"
            logger.info(f"[{pos.symbol}] YES={yes_ask:.3f} NO={no_ask:.3f} Combined={combined:.3f} [{arb_status}]")
        
        # Check for arbitrage
        price_with_buffer = combined + (self.config.price_buffer * 2)
        
        if price_with_buffer >= self.config.max_combined_price:
            return
        
        # Position limits
        if pos.total_cost >= self.config.max_position_usd:
            return
        
        # Calculate shares
        remaining = self.config.max_position_usd - pos.total_cost
        cost_per_pair = combined
        max_pairs = remaining / cost_per_pair
        max_pairs_by_order = (self.config.max_order_usd * 2) / cost_per_pair
        shares = min(max_pairs, max_pairs_by_order)
        shares = int(shares)
        
        if shares < 1:
            return
        
        # Calculate costs with buffer
        buy_yes_price = round(yes_ask + self.config.price_buffer, 2)
        buy_no_price = round(no_ask + self.config.price_buffer, 2)
        
        yes_cost = shares * buy_yes_price
        no_cost = shares * buy_no_price
        total_cost = yes_cost + no_cost
        
        if total_cost > self.balance:
            return
        
        # ARBITRAGE FOUND!
        self.stats['opportunities'] += 1
        profit_margin = (1.0 - combined) * 100
        
        logger.info(f"[{pos.symbol}] 💰 ARBITRAGE: Combined={combined:.4f} Margin={profit_margin:.2f}%")
        
        # Execute paper trade
        await self.execute_trade(pos, buy_yes_price, buy_no_price, shares)
    
    async def execute_trade(self, pos: Position, yes_price: float, no_price: float, shares: float):
        """Execute simulated trade"""
        
        yes_cost = shares * yes_price
        no_cost = shares * no_price
        total_cost = yes_cost + no_cost
        
        # Deduct from balance
        self.balance -= total_cost
        
        # Update position
        pos.yes_shares += shares
        pos.no_shares += shares
        pos.yes_cost += yes_cost
        pos.no_cost += no_cost
        
        if pos.entry_time is None:
            pos.entry_time = datetime.now(timezone.utc)
        
        self.stats['trades_executed'] += 1
        
        expected_profit = shares * (1.0 - yes_price - no_price)
        
        logger.info(f"[{pos.symbol}] 📝 PAPER TRADE:")
        logger.info(f"  BUY {shares:.0f} YES @ {yes_price:.4f} = ${yes_cost:.2f}")
        logger.info(f"  BUY {shares:.0f} NO  @ {no_price:.4f} = ${no_cost:.2f}")
        logger.info(f"  Total: ${total_cost:.2f} | Expected profit: ${expected_profit:.2f}")
        logger.info(f"  Position: {pos.paired_shares:.0f} pairs @ {pos.avg_combined_price:.4f}")
        logger.info(f"  Balance: ${self.balance:.2f}")
        
        # Record trade
        trade = Trade(
            timestamp=datetime.now(timezone.utc),
            symbol=pos.symbol,
            side='PAIR',
            price=yes_price + no_price,
            shares=shares,
            cost=total_cost,
            combined_price=yes_price + no_price,
            market_id=pos.market_id
        )
        self.trades.append(trade)
        
        # Save to database
        self.db.execute('''
            INSERT INTO paper_trades VALUES (NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ''', (
            trade.timestamp.isoformat(),
            trade.symbol,
            trade.side,
            trade.price,
            trade.shares,
            trade.cost,
            trade.combined_price,
            trade.market_id,
            trade.pnl,
            0
        ))
        self.db.commit()
        
        # Update equity history
        self.equity_history.append((datetime.now(timezone.utc), self.get_equity()))
    
    def get_equity(self) -> float:
        """Calculate current equity (balance + unrealized gains)"""
        unrealized = sum(p.guaranteed_profit for p in self.positions.values())
        return self.balance + unrealized
    
    # ==================== STATUS ====================
    
    def print_status(self):
        uptime = int(time.time() - self.start_time)
        equity = self.get_equity()
        pnl = equity - self.starting_balance
        pnl_pct = (pnl / self.starting_balance) * 100
        
        logger.info("=" * 70)
        logger.info(f"📝 PAPER TRADING | Uptime: {uptime//60}m {uptime%60}s")
        logger.info(f"  Balance: ${self.balance:.2f} | Equity: ${equity:.2f}")
        logger.info(f"  P&L: ${pnl:.2f} ({pnl_pct:+.2f}%)")
        logger.info(f"  Messages: {self.stats['wss_messages']} | Opportunities: {self.stats['opportunities']}")
        logger.info(f"  Trades: {self.stats['trades_executed']} | Markets resolved: {self.stats['markets_resolved']}")
        
        for pos in self.positions.values():
            if pos.paired_shares > 0:
                logger.info(f"  [{pos.symbol}] {pos.paired_shares:.0f} pairs @ {pos.avg_combined_price:.4f} = +${pos.guaranteed_profit:.2f}")
        
        logger.info("=" * 70)
    
    # ==================== MAIN ====================
    
    async def run(self):
        logger.info("🚀 Starting paper trading...")
        self.running = True
        
        # Try to fetch markets with retries
        for attempt in range(3):
            await self.fetch_markets()
            if self.active_markets:
                break
            logger.info(f"Retrying market fetch in 5s... (attempt {attempt + 1}/3)")
            await asyncio.sleep(5)
        
        if not self.active_markets:
            logger.error("No active markets found after retries. Make sure market hours are active.")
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
            
            # Save session
            self._save_session()
            
            logger.info("📝 Paper trading stopped")
    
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
    
    def _save_session(self):
        equity = self.get_equity()
        pnl = equity - self.starting_balance
        
        self.db.execute('''
            INSERT INTO paper_sessions VALUES (NULL, ?, ?, ?, ?, ?, ?)
        ''', (
            datetime.fromtimestamp(self.start_time, tz=timezone.utc).isoformat(),
            datetime.now(timezone.utc).isoformat(),
            self.starting_balance,
            equity,
            self.stats['trades_executed'],
            pnl
        ))
        self.db.commit()


# ========================== MAIN ==========================

def main():
    import argparse
    
    parser = argparse.ArgumentParser(description="Paper trading for Polymarket")
    parser.add_argument('--symbols', type=str, default='BTC', help='Comma-separated symbols')
    parser.add_argument('--balance', type=float, default=1000, help='Starting balance')
    parser.add_argument('--max-combined', type=float, default=0.97, help='Max combined price')
    parser.add_argument('--max-position', type=float, default=100, help='Max position USD')
    
    args = parser.parse_args()
    
    config = PaperConfig(
        symbols=[s.strip().upper() for s in args.symbols.split(',')],
        initial_balance=args.balance,
        max_combined_price=args.max_combined,
        max_position_usd=args.max_position
    )
    
    trader = PaperTrader(config)
    
    try:
        asyncio.run(trader.run())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
