#!/usr/bin/env python3
"""
Dark-themed Trading Dashboard for Asymmetric Paper Trading

A beautiful web interface to monitor and control paper trading in real-time.

Features:
- Live orderbook prices
- Real-time P&L tracking
- Trade history
- Visual charts
- Start/Stop controls

Usage:
    python dashboard.py
    
Then open http://localhost:5000 in your browser.
"""

import os
import json
import asyncio
import threading
import time
import sqlite3
from datetime import datetime, timezone, timedelta
from dataclasses import dataclass, field, asdict
from typing import Dict, List, Optional
from zoneinfo import ZoneInfo
from queue import Queue
import ssl
import certifi

import aiohttp
from flask import Flask, render_template, jsonify, request
from flask_socketio import SocketIO, emit

from asymmetric_strategy import AsymmetricArbitrageStrategy
from delta_neutral_logic import AsymmetricArbitrageStrategy

@dataclass
class MarketContext:
    market_id: str
    yes_token: str
    no_token: str
    strategy: object # Strategy instance
    yes_ask: float = 0
    no_ask: float = 0
    pending_yes_cost: float = 0
    pending_no_cost: float = 0
    expiration: float = 0
    slug: str = ""
    question: str = ""
    last_trade_time: float = 0


# ========================== CONFIG ==========================

app = Flask(__name__, template_folder='templates', static_folder='static')
app.config['SECRET_KEY'] = 'polymarket-paper-trading'
socketio = SocketIO(app, cors_allowed_origins="*", async_mode='threading')

# Global state
trader_state = {
    'running': False,
    'balance': 1000.0,
    'starting_balance': 1000.0,
    'positions': {},
    'trades': [],
    'stats': {
        'messages': 0,
        'total_pnl': 0,
    },
    'markets': {}, # {market_id: MarketContext}
}

# Message queue for thread communication
message_queue = Queue()

# ========================== TRADING LOGIC ==========================

class DashboardTrader:
    """Trader that emits updates to the web dashboard"""
    
    def __init__(self, config: dict):
        self.config = config
        self.running = False
        self.loop = None
        self.ws = None
        
        # State
        self.balance = config.get('balance', 1000)
        self.active_markets: Dict[str, MarketContext] = {}
        self.pending_resolution: Dict[str, MarketContext] = {}
        self.resolved_markets: list = []
        
        # Strategy selection
        self.strategy_type = config.get('strategy_type', 'delta_neutral') # Defaults to Hybrid logic
        
    def create_strategy(self):
        # We always use the DeltaNeutral logic now
        from delta_neutral_logic import AsymmetricArbitrageStrategy 
        return AsymmetricArbitrageStrategy({
             'max_position': self.config.get('max_position_usd', 100.0),
             'min_order_size_usd': self.config.get('min_order_size_usd', 10.0)
        })
        
    def save_state(self):
        """Save active market positions to file."""
        state = {}
        for mid, ctx in self.active_markets.items():
            state[mid] = {
                'yes_shares': ctx.strategy.qty_yes,
                'no_shares': ctx.strategy.qty_no,
                'yes_cost': ctx.strategy.cost_yes,
                'no_cost': ctx.strategy.cost_no
            }
        try:
            with open('bot_state.json', 'w') as f:
                json.dump(state, f)
        except Exception as e:
            print(f"Save State Error: {e}")

    def load_state(self):
        """Load positions from file."""
        try:
            if os.path.exists('bot_state.json'):
                with open('bot_state.json', 'r') as f:
                    state = json.load(f)
                self.saved_state = state
                print(f"Loaded state for {len(state)} markets.")
                
        except Exception as e:
            print(f"Load State Error: {e}")        
    def get_potential_slugs(self, symbol: str = 'BTC') -> List[str]:
        slugs = []
        now = datetime.now(tz=ZoneInfo("America/New_York"))
        
        # --- 15m Markets (Current & Next) ---
        # Current Slot
        slot_mins = (now.minute // 15) * 15
        current_15m = now.replace(minute=slot_mins, second=0, microsecond=0)
        
        # Next Slot
        next_15m = current_15m + timedelta(minutes=15)
        
        # Generate 4 consecutive 15m slots (Current + 3 upcoming)
        slots = []
        for i in range(4):
            t = current_15m + timedelta(minutes=15 * i)
            slots.append(t)
        
        for t in slots:
             ts = int(t.astimezone(ZoneInfo("UTC")).timestamp())
             slugs.append(f"{symbol.lower()}-updown-15m-{ts}")
             
        # Hourly Markets REMOVED per user request
        # only focusing on 15m markets now
        return slugs
            
        return slugs
    
    async def fetch_active_slugs_from_api(self, symbol='BTC'):
        """Robustly fetch active slugs from API instead of guessing."""
        # Use ascending=true to get the SOONEST markets (Current + Next), not furthest future.
        # Removing active=true because it might filter out Upcoming markets that haven't started yet.
        url = f"https://gamma-api.polymarket.com/markets?limit=10&closed=false&order=startDate&ascending=true&question={symbol}"
        slugs = []
        try:
            ssl_context = ssl.create_default_context(cafile=certifi.where())
            connector = aiohttp.TCPConnector(ssl=ssl_context)
            async with aiohttp.ClientSession(connector=connector) as session:
                 async with session.get(url, timeout=5) as resp:
                     if resp.status == 200:
                         data = await resp.json()
                         for m in data:
                             s = m.get('slug', '')
                             if '15m' in s and symbol.lower() in s:
                                 slugs.append(s)
        except Exception as e:
            print(f"API Scan Error: {e}")
        return slugs
    
    async def emit_global_stats(self):
        """Calculate and emit aggregated stats"""
        total_pnl = 0.0
        invested = 0.0
        
        for ctx in self.active_markets.values():
            if hasattr(ctx.strategy, 'guaranteed_profit'):
                total_pnl += ctx.strategy.guaranteed_profit
            # approximte invested
            total_cost = getattr(ctx.strategy, 'cost_yes', 0) + getattr(ctx.strategy, 'cost_no', 0)
            invested += total_cost
            
        emit_update('global_stats', {
            'net_pnl': round(total_pnl, 2),
            'invested': round(invested, 2),
            'balance': round(self.balance, 2)
        })

    async def scan_markets(self):
        ssl_context = ssl.create_default_context(cafile=certifi.where())
        connector = aiohttp.TCPConnector(ssl=ssl_context)
        
        async with aiohttp.ClientSession(connector=connector) as session:
            # User request: Only BTC, 4 markets active/upcoming
            guessed_slugs = self.get_potential_slugs('BTC')
            api_slugs = await self.fetch_active_slugs_from_api('BTC')
            
            all_slugs = guessed_slugs + api_slugs
            
            
            # Remove duplicates from the target list itself
            all_slugs = list(set(all_slugs))
            
            # Sort by timestamp (found in slug) to ensure we pick the SOONEST markets
            def extract_ts(s):
                try: 
                    parts = s.split('-')
                    # Usually last part is timestamp 
                    # slug: btc-updown-15m-17654...
                    return float(parts[-1])
                except: 
                    return 9999999999 # Push invalid/weird slugs to end
            
            all_slugs.sort(key=extract_ts)
                
            found_any = False
            
            for slug in all_slugs:
                # 1. Check Limits (Max 4 Active Markets)
                if len(self.active_markets) >= 4:
                    print("[DEBUG] Market limit (4) reached. Stopping scan.")
                    break

                # Don't re-add existing
                if any(m.slug == slug for m in self.active_markets.values()):
                    found_any = True
                    continue

                url = f"https://gamma-api.polymarket.com/events/slug/{slug}"
                try:
                    async with session.get(url, timeout=5) as resp:
                        market_data = None
                        if resp.status == 200:
                            data = await resp.json()
                            if 'markets' in data and len(data['markets']) > 0:
                                market_data = data['markets'][0]
                        elif resp.status == 404:
                            # Try market API
                             url2 = f"https://gamma-api.polymarket.com/markets/slug/{slug}"
                             async with session.get(url2, timeout=5) as resp2:
                                 if resp2.status == 200:
                                     market_data = await resp2.json()
                        
                        if market_data:
                            clob_ids = market_data.get("clobTokenIds") or market_data.get("clob_token_ids")
                            if isinstance(clob_ids, str):
                                try: clob_ids = json.loads(clob_ids)
                                except: pass
                            
                            if clob_ids and len(clob_ids) == 2:
                                # ROBUST DUPLICATE CHECK:
                                # Check if these tokens are already being tracked
                                yes_tok = str(clob_ids[0])
                                is_dup_token = False
                                for existing_mid, existing_ctx in self.active_markets.items():
                                    if str(existing_ctx.yes_token) == yes_tok:
                                        is_dup_token = True
                                        print(f"[DEBUG] Skipping duplicate token {yes_tok} (already in {existing_mid})")
                                        break
                                
                                if is_dup_token:
                                    # Already tracking this market logic
                                    found_any = True # Treat as found so we don't think we found nothing
                                    continue

                                m_id = market_data.get('slug') or slug
                                
                                deadline = time.time() + 3600
                            if 'endDate' in market_data:
                                try:
                                    # API usually returns ISO string "2023-12-11T20:00:00Z"
                                    # or similar. We need to parse it.
                                    # A simple way if we trust format is datetime.fromisoformat
                                    end_str = market_data['endDate'].replace("Z", "+00:00")
                                    dt = datetime.fromisoformat(end_str)
                                    deadline = dt.timestamp()
                                except:
                                    pass
                                    
                            # Fallback: Parse from slug if "15m" in slug (ALWAYS RUN THIS CHECK)
                            # We trust the slug timestamp more than the API fallback
                            if "-15m-" in slug:
                                 try:
                                      parts = slug.split('-')
                                      ts_str = parts[-1]
                                      slug_ts = float(ts_str)
                                      # If reasonable timestamp
                                      if slug_ts > 1700000000:
                                           deadline = slug_ts + 900 # Slug is Start Time! Expiration is +15m
                                 except:
                                   print(f"[DEBUG] Found new market: {slug}")
                            
                            strategy = self.create_strategy()
                            
                            # Restore State if available
                            if hasattr(self, 'saved_state') and slug in self.saved_state:
                                saved = self.saved_state[slug]
                                strategy.qty_yes = saved.get('yes_shares', 0)
                                strategy.qty_no = saved.get('no_shares', 0)
                                strategy.cost_yes = saved.get('yes_cost', 0)
                                strategy.cost_no = saved.get('no_cost', 0)
                                print(f"Start Restore {slug}: {strategy.qty_yes} YES / {strategy.qty_no} NO")
                                
                            ctx = MarketContext(
                                market_id=m_id,
                                yes_token=clob_ids[0],
                                no_token=clob_ids[1],
                                strategy=strategy,
                                expiration=deadline,
                                slug=slug,
                                question=market_data.get('question', slug)
                            )
                            self.active_markets[m_id] = ctx
                            
                            # Emit rich initialization event
                            emit_update('market_init', {
                                'market_id': m_id,
                                'question': ctx.question,
                                'slug': ctx.slug,
                                'expiration': ctx.expiration,
                                'yes_token': ctx.yes_token,
                                'no_token': ctx.no_token
                            })
                            emit_update('status', f'Joined fleet: {m_id}')
                            found_any = True
                            emit_update('status', f'Joined fleet: {m_id}')
                            
                            # Dynamic Subscription
                            await self.subscribe_to_market(ctx)
                            
                            found_any = True
                except Exception as e:
                    print(f"Error checking {slug}: {e}")
            
            print(f"[DEBUG] Scan finished. Found any? {found_any}. Active: {len(self.active_markets)}")
            return found_any

    async def subscribe_to_market(self, ctx: MarketContext):
        """Dynamically subscribe to a new market's tokens"""
        if self.ws and not self.ws.closed:
            try:
                print(f"Subscribing to {ctx.slug} tokens...")
                await self.ws.send_json({
                    "assets_ids": [ctx.yes_token, ctx.no_token],
                    "type": "market"
                })
            except Exception as e:
                print(f"Failed to subscribe to {ctx.slug}: {e}")

    def cleanup_active_markets(self):
        """Remove markets that have expired"""
        now = time.time()
        to_remove = []
        for mid, ctx in self.active_markets.items():
            # Buffer: 2 minutes after expiration
            if now > (ctx.expiration + 120):
                to_remove.append(mid)
        
        for mid in to_remove:
            print(f"Moving expired market to pending: {mid}")
            # Move to Pending Resolution
            market = self.active_markets.pop(mid)
            self.pending_resolution[mid] = market
            emit_update('market_ended', {'market_id': mid})
        
        return len(to_remove) > 0

    async def check_resolutions(self):
        """Check status of pending markets"""
        if not self.pending_resolution:
            return

        print(f"[DEBUG] Checking resolutions for {len(self.pending_resolution)} markets...")
        
        ssl_context = ssl.create_default_context(cafile=certifi.where())
        connector = aiohttp.TCPConnector(ssl=ssl_context)
        
        resolved_ids = []
        
        async with aiohttp.ClientSession(connector=connector) as session:
            for mid, ctx in self.pending_resolution.items():
                # Check API for resolution
                # Usually GET /events/slug/{slug} or /markets/{id}
                # We use the event slug we have.
                url = f"https://gamma-api.polymarket.com/events/slug/{ctx.slug}"
                try:
                    async with session.get(url, timeout=5) as resp:
                        if resp.status == 200:
                            data = await resp.json()
                            if 'markets' in data:
                                # Find our specific market in the event
                                m_data = next((m for m in data['markets'] if m.get('slug') == mid or m.get('question') == ctx.question), None)
                                if not m_data and len(data['markets']) > 0:
                                     # Fallback: assume first market if unique
                                     m_data = data['markets'][0]
                                
                                # Check for winner
                                # Polymarket API: 'closed' is bool, but 'volume' etc.
                                # Look for 'ready' or check tokens.
                                # Actually, simpler: check market specifically
                                pass

                            # Alternative: GET /markets/{token_id} or just assume if we can find winner info
                            # Let's try /markets?slug={mid} if possible or just use the event data if it has 'winner'
                            
                            # Real Check:
                            # If market is resolved, it often has 'winningOutcome' or similar.
                            # For binary, it might be "YES" or "NO".
                            
                            # Let's assume we get a 'winner' field or similar from a more direct endpoint if needed.
                            # But often event data has it.
                            pass
                except:
                    pass
                
                # SIMULATION LOGIC FOR NOW (Since API resolving might be complex without live keys/full docs)
                # If much time passed > 10 mins after exp, auto-resolve (Simulation Hack for testing)
                # OR if we can parse it.
                
                # Let's try to fetch market directly
                try:
                     
                     url2 = f"https://gamma-api.polymarket.com/markets/{ctx.yes_token}" 
                     # This might not work. Let's use the slug endpoint again but look deeper.
                     
                     # FOR THIS IMPLEMENTATION:
                     # We will use a Mock/Heuristic or direct API if simpler.
                     # Gamma API /markets returns 'question', 'end_date', 'closed', 'active', 'winningOutcome'
                     
                     url_m = f"https://gamma-api.polymarket.com/markets?slug={mid}"
                     async with session.get(url_m, timeout=5) as resp_m:
                         if resp_m.status == 200:
                             d = await resp_m.json()
                             if isinstance(d, list) and len(d) > 0:
                                 m_info = d[0]
                                 winning_outcome = m_info.get('winningOutcome') # e.g. "YES" or "NO"
                                 if winning_outcome:
                                     print(f"Market {mid} resolved to {winning_outcome}!")
                                     self.finalize_market(mid, winning_outcome)
                                     resolved_ids.append(mid)
                except Exception as e:
                     print(f"Res check error {mid}: {e}")

        for rid in resolved_ids:
            self.pending_resolution.pop(rid, None)

    def finalize_market(self, mid, winner):
        """Calculate final PnL and update balance"""
        ctx = self.pending_resolution.get(mid)
        if not ctx: return

        qty_yes = getattr(ctx.strategy, 'qty_yes', 0)
        qty_no = getattr(ctx.strategy, 'qty_no', 0)
        cost_basis = getattr(ctx.strategy, 'total_cost', 0)
        
        payout = 0.0
        if winner == "YES":
            payout = qty_yes  # Each YES share pays $1
        elif winner == "NO":
            payout = qty_no   # Each NO share pays $1
            
        final_pnl = payout - cost_basis
        self.balance += payout # Add Payout to Balance (Cost was already deducted)
        
        # Record
        result = {
            'market_id': mid,
            'question': ctx.question,
            'winner': winner,
            'pnl': final_pnl,
            'payout': payout,
            'cost': cost_basis,
            'timestamp': time.time()
        }
        self.resolved_markets.insert(0, result)
        
        print(f"FINALIZED {mid}: Winner={winner}, PnL={final_pnl:.2f}, NewBal={self.balance:.2f}")
        emit_update('market_resolved', result)
        
        # Update global stats to reflect new balance
        self.emit_global_stats()

    async def connect_websocket(self):
        print("[DEBUG] Connecting to WebSocket...")
        ssl_context = ssl.create_default_context(cafile=certifi.where())
        connector = aiohttp.TCPConnector(ssl=ssl_context)
        
        async with aiohttp.ClientSession(connector=connector) as session:
            async with session.ws_connect(
                "wss://ws-subscriptions-clob.polymarket.com/ws/market",
                heartbeat=30
            ) as ws:
                self.ws = ws
                
                # Subscribe to all tokens
                tokens = []
                for ctx in self.active_markets.values():
                    tokens.extend([ctx.yes_token, ctx.no_token])
                
                if tokens:
                    await ws.send_json({
                        "assets_ids": tokens,
                        "type": "market"
                    })
                
                emit_update('status', f'Connected (Monitoring {len(self.active_markets)} markets)')
                
                async for msg in ws:
                    if not self.running:
                        break
                    
                    if msg.type == aiohttp.WSMsgType.TEXT:
                        try:
                            data = json.loads(msg.data)
                            await self.handle_message(data)
                        except:
                            pass
    
    async def handle_message(self, data):
        if isinstance(data, list):
            for event in data:
                await self.process_event(event)
        else:
            await self.process_event(data)
    
    async def process_event(self, event):
        if not isinstance(event, dict):
            return
        
        if event.get('event_type') == 'book':
            token_id = event.get('asset_id')
            asks = event.get('asks') or event.get('sells', [])
            
            if asks:
                best_ask = min(float(a.get('price', 1)) for a in asks if a)
                
                # Identify market
                ctx = None
                for c in self.active_markets.values():
                    if token_id == c.yes_token:
                        c.yes_ask = best_ask
                        ctx = c
                        break
                    elif token_id == c.no_token:
                        c.no_ask = best_ask
                        ctx = c
                        break
                
                if ctx and ctx.yes_ask and ctx.no_ask:
                    # Update strategy prices
                    ctx.strategy.update_prices(ctx.yes_ask, ctx.no_ask)
                    
                    # Assuming 'combined' is intended to be yes_ask + no_ask for display
                    combined = ctx.yes_ask + ctx.no_ask
                    emit_update('prices', {
                        'market_id': ctx.market_id,
                        'yes': round(ctx.yes_ask, 3),
                        'no': round(ctx.no_ask, 3),
                        'combined': round(combined, 3),
                    })
                    
                    # Analyze specifically this market
                    await self.analyze(ctx)
    
    async def analyze(self, ctx: MarketContext):
        try:
            print(f"Analyzing market: {ctx.slug} (Yes: {ctx.yes_ask}, No: {ctx.no_ask})")
            
            if self.balance < 5: 
                return
            
            # Cooldown check
            if (time.time() - ctx.last_trade_time) < 10.0:
                 return
                
            remaining_mins = max(0, (ctx.expiration - time.time()) / 60)
            
            # Check YES
            should_buy_yes, yes_shares, yes_reason = ctx.strategy.should_buy_yes(
                ctx.yes_ask, 
                self.balance,
                remaining_mins, 
                pending_cost=ctx.pending_yes_cost
            )
            if should_buy_yes and yes_shares > 0:
                print(f"[TRADE SIGNAL] YES {yes_shares} @ {ctx.yes_ask} | {yes_reason}")
                # Immediate lockout to prevent race conditions
                ctx.last_trade_time = time.time()
                
                est_cost = yes_shares * ctx.yes_ask
                ctx.pending_yes_cost += est_cost
                asyncio.create_task(self.execute_trade_with_latency(ctx, 'YES', yes_shares, ctx.yes_ask, yes_reason))
                return # Stop processing this tick
            else:
                # Debug why rejected
                if "Cooldown" not in yes_reason and "Price" not in yes_reason:
                     print(f"[REJECT YES] {ctx.slug} | {yes_reason}")
            
            # Check NO
            should_buy_no, no_shares, no_reason = ctx.strategy.should_buy_no(
                ctx.no_ask, 
                self.balance,
                remaining_mins,
                pending_cost=ctx.pending_no_cost
            )
            if should_buy_no and no_shares > 0:
                print(f"[TRADE SIGNAL] NO {no_shares} @ {ctx.no_ask} | {no_reason}")
                # Immediate lockout
                ctx.last_trade_time = time.time()
                
                est_cost = no_shares * ctx.no_ask
                ctx.pending_no_cost += est_cost
                asyncio.create_task(self.execute_trade_with_latency(ctx, 'NO', no_shares, ctx.no_ask, no_reason))
            else:
                if "Cooldown" not in no_reason and "Price" not in no_reason:
                    print(f"[REJECT NO] {ctx.slug} | {no_reason}")
            return
        except Exception as e:
            import traceback
            print(f"Error in analyze: {e}")
            print(traceback.format_exc())

    async def execute_trade_with_latency(self, ctx: MarketContext, side, shares, original_price, reason):
        try:
            await asyncio.sleep(0.75)
            
            # Re-check
            current_price = ctx.yes_ask if side == 'YES' else ctx.no_ask
            if current_price > (original_price + 0.01):
                return
                
            cost = shares * current_price
            if cost > self.balance: return
            
            # Execute
            self.balance -= cost
            trade = ctx.strategy.record_buy(side, current_price, shares)
            
            trade_data = {
                'side': side,
                'price': round(current_price, 4),
                'shares': int(shares),
                'cost': round(cost, 2),
                'reason': reason + f" (Lat: {original_price}->{current_price})",
                'market_id': ctx.market_id,
                'pair_cost': round(ctx.strategy.pair_cost, 4),
                'profit': 0
            }
            save_trade(trade_data)
            emit_update('trade', trade_data)
            ctx.last_trade_time = time.time()
            
            # Emit position update immediately
            status = ctx.strategy.get_status()
            emit_update('position', {
                'market_id': ctx.market_id,
                'qty_yes': status['qty_yes'],
                'qty_no': status['qty_no'],
                'total_cost': status['cost_yes'] + status['cost_no'],
                'pair_cost': status['pair_cost'],
                'guaranteed_profit': status['guaranteed_profit'],
                'is_locked': status['is_profit_locked'],
                'balance': self.balance
            })
            
            asyncio.create_task(self.emit_global_stats())
            
        finally:
            reserved = shares * original_price
            if side == 'YES': ctx.pending_yes_cost = max(0, ctx.pending_yes_cost - reserved)
            else: ctx.pending_no_cost = max(0, ctx.pending_no_cost - reserved)
    
    async def run(self):
        self.running = True
        emit_update('status', 'Starting service...')
        
        # Load previous positions
        self.load_state()
        
        while self.running:
            # 1. Cleanup expired
            if self.cleanup_active_markets():
                 # If space opened, scan immediately
                 pass
            
            # 2. Check for new markets (if < 4)
            await self.scan_markets()
            
            # 3. Check Resolutions
            await self.check_resolutions()

            # Save state (Persist positions)
            self.save_state()
            
            # 4. Maintain connection
            if self.active_markets:
                if not self.ws or self.ws.closed:
                     try:
                        await self.connect_websocket()
                     except Exception as e:
                        emit_update('error', f"WS Error: {e}")
            else:
                emit_update('status', "Scanning...")
                await asyncio.sleep(2)
                
            await asyncio.sleep(2)
            
        emit_update('status', 'Stopped')

# Global trader instance
trader = None
trader_thread = None


def emit_update(event_type: str, data):
    """Thread-safe emit to all connected clients"""
    # Log important events to terminal
    if event_type in ['status', 'error', 'trade', 'market']:
        timestamp = datetime.now().strftime("%H:%M:%S")
        if event_type == 'trade':
            print(f"[{timestamp}] 💸 TRADE: {data['side']} {data['shares']}x @ {data['price']} (Cost: ${data['cost']}) | Pair: {data['pair_cost']}")
        elif event_type == 'status':
            print(f"[{timestamp}] ℹ️ STATUS: {data}")
        elif event_type == 'error':
            print(f"[{timestamp}] ❌ ERROR: {data}")
        elif event_type == 'market':
            print(f"[{timestamp}] 🏪 MARKET: {data['question']} ({data['slug']})")
            
    socketio.emit('update', {'type': event_type, 'data': data})


def run_trader(config):
    global trader
    
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    
    trader = DashboardTrader(config)
    
    try:
        loop.run_until_complete(trader.run())
    finally:
        loop.close()


# ========================== DATABASE ==========================

def init_db():
    conn = sqlite3.connect('dashboard.db')
    conn.execute('''
        CREATE TABLE IF NOT EXISTS trades (
            id INTEGER PRIMARY KEY,
            timestamp TEXT,
            side TEXT,
            price REAL,
            shares REAL,
            cost REAL,
            pair_cost REAL,
            profit REAL,
            market_id TEXT
        )
    ''')
    conn.commit()
    conn.close()

def save_trade(trade_data: dict):
    conn = sqlite3.connect('dashboard.db')
    conn.execute('''
        INSERT INTO trades 
        (timestamp, side, price, shares, cost, pair_cost, profit, market_id)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
    ''', (
        datetime.now(timezone.utc).isoformat(),
        trade_data['side'],
        trade_data['price'],
        trade_data['shares'],
        trade_data['cost'],
        trade_data['pair_cost'],
        trade_data['profit'],
        trade_data.get('market_id', '')
    ))
    conn.commit()
    conn.close()

def get_trades(limit: int = 100):
    conn = sqlite3.connect('dashboard.db')
    conn.row_factory = sqlite3.Row
    cursor = conn.execute('SELECT * FROM trades ORDER BY id DESC LIMIT ?', (limit,))
    trades = [dict(row) for row in cursor.fetchall()]
    conn.close()
    return trades

# ========================== ROUTES ==========================

@app.route('/')
def index():
    return render_template('dashboard.html')


@app.route('/api/trades')
def api_trades():
    return jsonify(get_trades())


@app.route('/api/market_history')
def get_market_history():
    conn = sqlite3.connect('dashboard.db')
    conn.row_factory = sqlite3.Row
    
    # Aggregate stats per market
    # Profit is stored as 'running total' in each trade, so MAX(profit) gives the final locked profit.
    cursor = conn.execute('''
        SELECT 
            market_id,
            COUNT(*) as trade_count,
            SUM(shares) as total_shares,
            SUM(cost) as total_volume,
            MAX(profit) as total_profit,
            MIN(timestamp) as start_time,
            MAX(timestamp) as last_trade_time
        FROM trades 
        WHERE market_id IS NOT NULL
        GROUP BY market_id
        ORDER BY start_time DESC
        LIMIT 50
    ''')
    
    stats = [dict(row) for row in cursor.fetchall()]
    conn.close()
    return jsonify(stats)

@app.route('/api/reset', methods=['POST'])
def reset_data():
    conn = sqlite3.connect('dashboard.db')
    conn.execute('DELETE FROM trades')
    conn.commit()
    conn.close()
    
    # Also reset in-memory state if needed, though mostly handled by trader.strategy.reset()
    # But global stats might need refresh.
    return jsonify({'status': 'reset'})

@app.route('/api/start', methods=['POST'])
def start_trading():
    global trader_thread, trader
    
    if trader and trader.running:
        return jsonify({'error': 'Already running'}), 400
    
    try:
        config = request.get_json(force=True) or {}
    except Exception as e:
        print(f"Error parsing JSON: {e}")
        return jsonify({'error': 'Invalid JSON'}), 400
        
    print(f"[DEBUG] Start Config: {config}")
    
    config.setdefault('balance', 1000)
    config.setdefault('target_pair_cost', 0.98)
    config.setdefault('cheap_threshold', 0.49) # Safer for 750ms latency

    config.setdefault('max_position', 100)
    config.setdefault('risk_coefficient', 0.5)
    
    trader_thread = threading.Thread(target=run_trader, args=(config,))
    trader_thread.start()
    
    return jsonify({'status': 'started'})


@app.route('/api/stop', methods=['POST'])
def stop_trading():
    global trader
    
    if trader:
        trader.running = False
    
    return jsonify({'status': 'stopped'})


@app.route('/api/status')
def get_status():
    if trader:
        return jsonify({
            'running': trader.running,
            'balance': trader.balance,
            'markets': [
                {
                    'id': m.market_id,
                    'question': m.question,
                    'strategy_status': m.strategy.get_status() if hasattr(m.strategy, 'get_status') else {}
                } for m in trader.active_markets.values()
            ] if trader.active_markets else []
        })
    return jsonify({'running': False})


# ========================== MAIN ==========================

if __name__ == '__main__':
    # Create templates directory if needed
    os.makedirs('templates', exist_ok=True)
    os.makedirs('static', exist_ok=True)
    
    # Initialize DB
    init_db()
    
    print("=" * 60)
    print("🎯 ASYMMETRIC TRADING DASHBOARD")
    print("=" * 60)
    print("Open http://localhost:8080 in your browser")
    print("=" * 60)
    
    socketio.run(app, host='0.0.0.0', port=8080, debug=False)
