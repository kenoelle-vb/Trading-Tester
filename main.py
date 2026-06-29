# streamlit run "C:/Users/keno/OneDrive/Documents/Projects/MT5 Trading Automation/marketsimulator.py"

import streamlit as st
import pandas as pd
import numpy as np
import yfinance as yf
import plotly.graph_objects as go
import time
import io
import datetime
import math
import matplotlib.pyplot as plt
import matplotlib.lines as mlines
import mplfinance as mpf
from reportlab.lib.pagesizes import letter, landscape
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, Image
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib import colors

# ==============================================================================
# 1. STREAMLIT CONFIGURATION & BRANDING REMOVAL CSS
# ==============================================================================
st.set_page_config(page_title="Market Rhythm Simulator", layout="wide", initial_sidebar_state="collapsed")
st.set_option("client.toolbarMode", "viewer")

st.markdown("""
    <style>
        .stAppDeployButton {display:none !important;}
        div[data-testid="stToolbar"] {display:none !important;}
        div[data-testid="stDecoration"] {display:none !important;}
        div[data-testid="stStatusWidget"] {display:none !important;}
        #MainMenu {visibility: hidden;}
        header {visibility: hidden;}
        .block-container { padding-top: 1rem; padding-bottom: 0rem; }
    </style>
""", unsafe_allow_html=True)

if "initialized" not in st.session_state:
    st.session_state.initialized = True
    st.session_state.active_session = False
    st.session_state.balance = 10.0
    st.session_state.initial_balance = 10.0
    st.session_state.leverage = 2000
    st.session_state.candles_pool = []
    st.session_state.tick_index = 0
    st.session_state.total_ticks = 0
    st.session_state.is_paused = False
    st.session_state.time_translation_ratio = 10.0  
    st.session_state.zoom_ratio = 50
    st.session_state.custom_snr = []  
    st.session_state.positions = []   
    st.session_state.trade_history = [] 
    st.session_state.pending_orders = [] 
    st.session_state.session_length_candles = 120
    st.session_state.spawn_date = None
    st.session_state.current_virtual_time = None
    st.session_state.ticker = "XAUUSD"
    st.session_state.context_df = None
    st.session_state.final_chart_df = None

# ==============================================================================
# TICK INTERPOLATION ENGINE (Sub-Candle Liquidity Matrix)
# ==============================================================================
def generate_sub_ticks(open_p, high_p, low_p, close_p, num_ticks=15):
    """
    Interpolates path-dependent 1-minute execution ticks inside a 15-minute boundary
    to test the user's risk-tolerance against intra-bar volatility.
    """
    ticks = np.zeros(num_ticks)
    ticks[0] = open_p
    t_low = max(1, int(num_ticks * 0.3))
    t_high = max(t_low + 1, int(num_ticks * 0.7))
    ticks[t_low] = low_p
    ticks[t_high] = high_p
    ticks[-1] = close_p
    
    for i in range(1, t_low):
        ticks[i] = open_p - (open_p - low_p) * (i / t_low) + np.random.normal(0, (high_p-low_p)*0.03)
    for i in range(t_low + 1, t_high):
        ticks[i] = low_p + (high_p - low_p) * ((i - t_low) / (t_high - t_low)) + np.random.normal(0, (high_p-low_p)*0.03)
    for i in range(t_high + 1, num_ticks - 1):
        ticks[i] = high_p - (high_p - close_p) * ((i - t_high) / (num_ticks - 1 - t_high)) + np.random.normal(0, (high_p-low_p)*0.03)
        
    ticks = np.clip(ticks, low_p, high_p)
    ticks[0], ticks[t_low], ticks[t_high], ticks[-1] = open_p, low_p, high_p, close_p
    return ticks

# ==============================================================================
# MAIN PAGE: PRE-FLIGHT MENU CONFIGURATOR
# ==============================================================================
if not st.session_state.active_session and len(st.session_state.candles_pool) == 0:
    st.title("🦅 Market Rhythm Flight Simulator")
    st.write("Train structural intuition and muscle memory inside a blind, randomized historical data horizon.")
    
    col1, col2 = st.columns(2)
    
    with col1:
        st.subheader("⚙️ Simulation Settings")
        # XAUUSD maps to Gold Futures behind the scenes for optimal free API volume data
        ticker_display = st.selectbox("Asset Class Specifier", ["XAUUSD (Gold)", "EURUSD=X", "GBPUSD=X", "BTC-USD"], index=0)
        st.session_state.ticker = "XAUUSD" if "XAUUSD" in ticker_display else ticker_display
        
        session_len = st.number_input("Session Length (In 15-Minute Candle Units)", min_value=20, max_value=1000, value=120, step=10)
        st.session_state.session_length_candles = session_len
        context_len = st.number_input("Pre-Session Historical Context (Candles)", min_value=50, max_value=500, value=150, step=50)
        
        hours_est = session_len * 15 / 60
        st.info(f"⏳ Time Translation Scale: {session_len} units ~ {hours_est:.1f} Hours | {hours_est/4:.2f} 4H Blocks | {hours_est/24:.2f} Days")
        leverage = st.slider("Broker Leverage Constraint (1:X)", min_value=1, max_value=2000, value=2000, step=50)
        st.session_state.leverage = leverage

    with col2:
        st.subheader("⏱️ Speed & Matrix Translation")
        sec_per_candle = st.slider("Time Translation Ratio (Seconds per full 15m Candle)", min_value=2, max_value=60, value=10)
        st.session_state.time_translation_ratio = sec_per_candle
        st.write(f"Each individual 1-minute tick updates automatically every **{sec_per_candle/15:.2f} seconds**.")

    if st.button("🚀 Launch Randomized Blind Session", use_container_width=True):
        with st.spinner("Downloading matrix data and seeding random spawn point..."):
            try:
                # Map XAUUSD to GC=F to fetch the actual reliable historical liquidity data from yfinance
                fetch_symbol = "GC=F" if st.session_state.ticker == "XAUUSD" else st.session_state.ticker
                df_download = yf.download(fetch_symbol, period="60d", interval="15m", progress=False)
                if isinstance(df_download.columns, pd.MultiIndex):
                    df_download.columns = df_download.columns.get_level_values(0)
                df_download.dropna(inplace=True)
                
                max_allowable_start = len(df_download) - (session_len + 10)
                if max_allowable_start <= context_len:
                    st.error("Historical pool too narrow for selected window. Reduce session length or context length.")
                else:
                    start_idx = np.random.randint(context_len, max_allowable_start)
                    context_df = df_download.iloc[start_idx - context_len : start_idx].copy()
                    st.session_state.context_df = context_df[['Open', 'High', 'Low', 'Close', 'Volume']].copy()
                    
                    session_df = df_download.iloc[start_idx : start_idx + session_len].copy()
                    processed_pool = []
                    for row in session_df.itertuples():
                        ticks_array = generate_sub_ticks(row.Open, row.High, row.Low, row.Close, num_ticks=15)
                        processed_pool.append({
                            'timestamp': row.Index, 'open': row.Open, 'high': row.High, 'low': row.Low, 
                            'close': row.Close, 'volume': row.Volume, 'ticks': ticks_array
                        })
                    
                    st.session_state.candles_pool = processed_pool
                    st.session_state.tick_index = 0
                    st.session_state.balance = 10.0
                    st.session_state.initial_balance = 10.0
                    st.session_state.positions = []
                    st.session_state.trade_history = []
                    st.session_state.pending_orders = []
                    st.session_state.custom_snr = []
                    st.session_state.is_paused = False
                    st.session_state.active_session = True
                    st.session_state.spawn_date = processed_pool[0]['timestamp'].strftime('%Y-%m-%d %H:%M')
                    st.rerun()
            except Exception as e:
                st.error(f"Failed to securely pull ticker asset framework: {e}")

# ==============================================================================
# COCKPIT UI: ACTIVE FLIGHT SIMULATOR ENVIRONMENT
# ==============================================================================
elif st.session_state.active_session:
    current_candle_idx = st.session_state.tick_index // 15
    current_sub_tick = st.session_state.tick_index % 15
    
    if current_candle_idx >= len(st.session_state.candles_pool):
        # Auto-close routine
        st.session_state.active_session = False
        st.rerun()
        
    active_candle_data = st.session_state.candles_pool[current_candle_idx]
    current_tick_price = active_candle_data['ticks'][current_sub_tick]
    base_time = active_candle_data['timestamp']
    st.session_state.current_virtual_time = base_time + datetime.timedelta(minutes=int(current_sub_tick))
    
    historical_candles = []
    for c in range(current_candle_idx):
        pool_item = st.session_state.candles_pool[c]
        historical_candles.append([pool_item['timestamp'], pool_item['open'], pool_item['high'], pool_item['low'], pool_item['close'], pool_item['volume']])
        
    current_open = active_candle_data['open']
    ticks_so_far = active_candle_data['ticks'][:current_sub_tick + 1]
    historical_candles.append([base_time, current_open, float(np.max(ticks_so_far)), float(np.min(ticks_so_far)), current_tick_price, active_candle_data['volume']])
    
    session_chart_df = pd.DataFrame(historical_candles, columns=['Timestamp', 'Open', 'High', 'Low', 'Close', 'Volume'])
    session_chart_df.set_index('Timestamp', inplace=True)
    chart_df = pd.concat([st.session_state.context_df, session_chart_df])
    st.session_state.final_chart_df = chart_df

    # ==============================================================================
    # EXECUTING TRANSACTION ENGINE & ORDER PROCESSING
    # ==============================================================================
    pip_factor = 0.1 if "JPY" in st.session_state.ticker or "USD" in st.session_state.ticker else 0.01
    if st.session_state.ticker == "XAUUSD": pip_factor = 0.1 

    # 1. Enforce Single Trade Tripwire Triggering
    if len(st.session_state.positions) == 0:
        triggered_order = None
        for order in st.session_state.pending_orders:
            if order['type'] == 'BUY_LIMIT' and current_tick_price <= order['trigger_price']: triggered_order = order; break
            elif order['type'] == 'SELL_LIMIT' and current_tick_price >= order['trigger_price']: triggered_order = order; break
            elif order['type'] == 'BUY_STOP' and current_tick_price >= order['trigger_price']: triggered_order = order; break
            elif order['type'] == 'SELL_STOP' and current_tick_price <= order['trigger_price']: triggered_order = order; break
            
        if triggered_order:
            triggered_order['entry_price'] = triggered_order['trigger_price']
            triggered_order['timestamp_open'] = st.session_state.current_virtual_time
            st.session_state.positions.append(triggered_order)
            st.session_state.pending_orders = [] # Annihilate all other tripwires

    # 2. Process Active Drawdowns and Profit Exits
    still_open = []
    for pos in st.session_state.positions:
        closed = False
        exit_price = current_tick_price
        reason = "Manual Close Execution"
        
        if pos['side'] == 'BUY':
            if pos['sl'] and current_tick_price <= pos['sl']: exit_price = pos['sl']; closed = True; reason = "Stop Loss Breached"
            elif pos['tp'] and current_tick_price >= pos['tp']: exit_price = pos['tp']; closed = True; reason = "Take Profit Hit"
        elif pos['side'] == 'SELL':
            if pos['sl'] and current_tick_price >= pos['sl']: exit_price = pos['sl']; closed = True; reason = "Stop Loss Breached"
            elif pos['tp'] and current_tick_price <= pos['tp']: exit_price = pos['tp']; closed = True; reason = "Take Profit Hit"
                
        if closed:
            multiplier = 1 if pos['side'] == 'BUY' else -1
            pip_profit = (exit_price - pos['entry_price']) / pip_factor * multiplier
            cash_profit = (pip_profit * (pos['size'] * 0.1)) * (st.session_state.leverage / 2000.0)
            
            pos['exit_price'] = exit_price
            pos['timestamp_close'] = st.session_state.current_virtual_time
            pos['pips'] = pip_profit
            pos['profit'] = cash_profit
            pos['reason'] = reason
            
            st.session_state.balance += cash_profit
            st.session_state.trade_history.append(pos)
        else:
            still_open.append(pos)
    st.session_state.positions = still_open

    floating_pnl = 0.0
    for pos in st.session_state.positions:
        multiplier = 1 if pos['side'] == 'BUY' else -1
        pips = (current_tick_price - pos['entry_price']) / pip_factor * multiplier
        floating_pnl += (pips * (pos['size'] * 0.1)) * (st.session_state.leverage / 2000.0)
    
    equity = st.session_state.balance + floating_pnl

    # ==============================================================================
    # HEADER METRIC COCKPIT SCREEN
    # ==============================================================================
    hcol1, hcol2, hcol3, hcol4, hcol5 = st.columns(5)
    hcol1.metric("Wallet Balance", f"${st.session_state.balance:.2f}")
    hcol2.metric("Floating Equity", f"${equity:.2f}", delta=f"{floating_pnl:.2f}")
    hcol3.metric("Instrument Focus", st.session_state.ticker)
    hcol4.metric("Spawn Block Anchor", st.session_state.spawn_date)
    hcol5.metric("Virtual Environment Clock", st.session_state.current_virtual_time.strftime('%Y-%m-%d %H:%M'))
    st.markdown("---")

    # ==============================================================================
    # INTERACTIVE ZOOMABLE PLOTLY RENDERING ENGINE
    # ==============================================================================
    col_chart, col_orders = st.columns([3, 1])

    with col_chart:
        # User Controlled Zoom Horizon
        zoom = st.slider("🔍 Zoom Horizon Control (Visible Candles)", min_value=20, max_value=300, value=st.session_state.zoom_ratio)
        st.session_state.zoom_ratio = zoom
        
        fig = go.Figure(data=[go.Candlestick(
            x=chart_df.index, open=chart_df['Open'], high=chart_df['High'], low=chart_df['Low'], close=chart_df['Close'],
            increasing_line_color='#2ebd85', increasing_fillcolor='#2ebd85', # Solid Green
            decreasing_line_color='#e0294a', decreasing_fillcolor='#e0294a', # Solid Red
            line_width=2 
        )])
        
        # Inject drawn custom structural walls
        for wall in st.session_state.custom_snr:
            fig.add_hline(y=wall['price'], line_dash="dash", line_color="#888888", line_width=wall['thickness'], opacity=0.6)
            
        # Draw explicit, color-coded execution brackets for Active Position
        for pos in st.session_state.positions:
            # Active Position Level (Cyan)
            fig.add_hline(y=pos['entry_price'], line_dash="solid", line_color="#00e5ff", line_width=2, annotation_text="OPEN", annotation_position="right")
            # Stop Loss Level (Red)
            if pos['sl']: fig.add_hline(y=pos['sl'], line_dash="dash", line_color="#ff1744", line_width=2, annotation_text="SL", annotation_position="right")
            # Take Profit Level (Green)
            if pos['tp']: fig.add_hline(y=pos['tp'], line_dash="dash", line_color="#00e676", line_width=2, annotation_text="TP", annotation_position="right")

        # Dynamic Range Logic based on user zoom input
        x_min = chart_df.index[-zoom] if len(chart_df) > zoom else chart_df.index[0]
        x_max = chart_df.index[-1]

        fig.update_layout(
            xaxis_rangeslider_visible=False, template="plotly_dark", plot_bgcolor='#1e1f22', paper_bgcolor='#1e1f22',
            xaxis=dict(showgrid=True, gridcolor='#2b2d31', range=[x_min, x_max]),
            yaxis=dict(showgrid=True, gridcolor='#2b2d31'),
            margin=dict(l=10, r=40, t=10, b=10), height=600
        )
        st.plotly_chart(fig, use_container_width=True, config={'displayModeBar': False})
        
        bcol1, bcol2, bcol3 = st.columns(3)
        if st.session_state.is_paused:
            if bcol1.button("▶️ Resume Simulation Run", use_container_width=True): st.session_state.is_paused = False; st.rerun()
        else:
            if bcol1.button("⏸️ Pause Engine Horizon", use_container_width=True): st.session_state.is_paused = True; st.rerun()
                
        if bcol2.button("➡️ Step One Tick Force", use_container_width=True): st.session_state.tick_index += 1; st.rerun()
            
        if bcol3.button("🚨 End Trading Session", use_container_width=True):
            # Forcibly close all active trades at market to finalize the PDF
            for pos in st.session_state.positions:
                multiplier = 1 if pos['side'] == 'BUY' else -1
                pip_profit = (current_tick_price - pos['entry_price']) / pip_factor * multiplier
                cash_profit = (pip_profit * (pos['size'] * 0.1)) * (st.session_state.leverage / 2000.0)
                pos['exit_price'] = current_tick_price
                pos['timestamp_close'] = st.session_state.current_virtual_time
                pos['pips'] = pip_profit
                pos['profit'] = cash_profit
                pos['reason'] = "Session Terminated"
                st.session_state.balance += cash_profit
                st.session_state.trade_history.append(pos)
            st.session_state.positions = []
            st.session_state.active_session = False
            st.rerun()

    # ==============================================================================
    # RIGHT SIDEBAR MENU: EXECUTION TOOLS
    # ==============================================================================
    with col_orders:
        st.subheader("🛠️ Structural Tools")
        snr_price = st.number_input("Target SNR", value=current_tick_price, format="%.4f")
        if st.button("Deploy Level", use_container_width=True):
            st.session_state.custom_snr.append({'price': snr_price, 'thickness': 2})
            st.rerun()
        if st.session_state.custom_snr:
            if st.button("Clear SNR", use_container_width=True): st.session_state.custom_snr = []; st.rerun()

        st.subheader("💼 Execution Matrix")
        
        # SINGLE TRADE STRICT ENFORCEMENT BLOCK
        if len(st.session_state.positions) > 0:
            st.error("🔒 ACTIVE TRADE IN PROGRESS")
            st.write("You must exit your current position before establishing new vectors or tripwires.")
            if st.button("🛑 PULL OUT & CLOSE POSITION", use_container_width=True):
                for pos in st.session_state.positions:
                    multiplier = 1 if pos['side'] == 'BUY' else -1
                    pip_profit = (current_tick_price - pos['entry_price']) / pip_factor * multiplier
                    cash_profit = (pip_profit * (pos['size'] * 0.1)) * (st.session_state.leverage / 2000.0)
                    pos['exit_price'] = current_tick_price
                    pos['timestamp_close'] = st.session_state.current_virtual_time
                    pos['pips'] = pip_profit
                    pos['profit'] = cash_profit
                    pos['reason'] = "Manual Pull-Out"
                    st.session_state.balance += cash_profit
                    st.session_state.trade_history.append(pos)
                st.session_state.positions = []
                st.rerun()
        else:
            trade_mode = st.radio("Execution Vector", ["Market Order", "Pending Tripwire"])
            side = st.radio("Direction Strategy", ["BUY", "SELL"])
            lot_size = st.number_input("Volume Size (Lots)", min_value=0.1, max_value=10.0, value=1.0, step=0.1)
            sl_input = st.number_input("Stop Loss Target Coordinate (0 for None)", value=0.0, format="%.4f")
            tp_input = st.number_input("Take Profit Target Coordinate (0 for None)", value=0.0, format="%.4f")
            
            sl_val = None if sl_input == 0.0 else sl_input
            tp_val = None if tp_input == 0.0 else tp_input

            # Strict Validation Matrix for Brackets
            valid_order = True
            if sl_val or tp_val:
                if side == "BUY":
                    if sl_val and sl_val >= current_tick_price: st.error("BUY Stop Loss must be BELOW current price."); valid_order = False
                    if tp_val and tp_val <= current_tick_price: st.error("BUY Take Profit must be ABOVE current price."); valid_order = False
                elif side == "SELL":
                    if sl_val and sl_val <= current_tick_price: st.error("SELL Stop Loss must be ABOVE current price."); valid_order = False
                    if tp_val and tp_val >= current_tick_price: st.error("SELL Take Profit must be BELOW current price."); valid_order = False

            if trade_mode == "Market Order":
                if valid_order and st.button("⚡ Execute Instantly", use_container_width=True):
                    st.session_state.positions.append({
                        'id': len(st.session_state.trade_history) + 1, 'side': side, 'type': 'MARKET', 
                        'entry_price': current_tick_price, 'size': lot_size, 'sl': sl_val, 'tp': tp_val,
                        'timestamp_open': st.session_state.current_virtual_time
                    })
                    st.session_state.pending_orders = [] # Clear tripwires on active entry
                    st.rerun()
            else:
                p_price = st.number_input("Trigger Bound Target Price", value=current_tick_price, format="%.4f")
                p_type = st.selectbox("Pending Type Matrix", ["BUY_LIMIT", "SELL_LIMIT", "BUY_STOP", "SELL_STOP"])
                
                valid_tripwire = True
                if p_type == 'BUY_LIMIT' and p_price >= current_tick_price: st.error("Buy Limit must be placed BELOW price."); valid_tripwire = False
                if p_type == 'BUY_STOP' and p_price <= current_tick_price: st.error("Buy Stop must be placed ABOVE price."); valid_tripwire = False
                if p_type == 'SELL_LIMIT' and p_price <= current_tick_price: st.error("Sell Limit must be placed ABOVE price."); valid_tripwire = False
                if p_type == 'SELL_STOP' and p_price >= current_tick_price: st.error("Sell Stop must be placed BELOW price."); valid_tripwire = False

                if valid_tripwire and st.button("Set Pending Tripwire", use_container_width=True):
                    st.session_state.pending_orders.append({
                        'id': len(st.session_state.trade_history) + 1, 'side': 'BUY' if "BUY" in p_type else 'SELL', 
                        'type': p_type, 'trigger_price': p_price, 'size': lot_size, 'sl': sl_val, 'tp': tp_val
                    })
                    st.rerun()
                    
            if len(st.session_state.pending_orders) > 0:
                if st.button("Clear All Tripwires", use_container_width=True):
                    st.session_state.pending_orders = []
                    st.rerun()

    # ==============================================================================
    # AUTOMATIC TIME STEPPER ENGINE RUN LOOP
    # ==============================================================================
    if not st.session_state.is_paused:
        st.session_state.tick_index += 1
        time.sleep(st.session_state.time_translation_ratio / 15.0)
        st.rerun()
    else:
        time.sleep(1.0)

# ==============================================================================
# POST-SESSION DIAGNOSTIC GENERATION: REPORTLAB PDF ENGINE (LIGHT THEME + SCATTER DOTS)
# ==============================================================================
elif not st.session_state.active_session and len(st.session_state.candles_pool) > 0:
    st.header("🏁 Session Performance Diagnostics Compiled")
    st.write("Your active session plot has been permanently stamped into the audit ledger.")
    
    total_trades = len(st.session_state.trade_history)
    wins = sum(1 for t in st.session_state.trade_history if t['profit'] > 0)
    losses = total_trades - wins
    win_rate = (wins / total_trades * 100) if total_trades > 0 else 0.0
    net_profit = st.session_state.balance - st.session_state.initial_balance
    
    col_m1, col_m2, col_m3, col_m4 = st.columns(4)
    col_m1.metric("Executed Trades", total_trades)
    col_m2.metric("Win / Loss Profile", f"{wins} W - {losses} L")
    col_m3.metric("True Model Win Rate", f"{win_rate:.2f}%")
    col_m4.metric("Session Yield Return", f"${net_profit:.2f}")

    # 1. Prepare Data for PDF Chart Generation (Light Theme matches the document)
    final_df = st.session_state.final_chart_df
    plot_df = final_df.tail(150) # Ensure a clean zoomed-in look for the PDF 
    
    # Floor function to map minute ticks to the 15-minute chart index boundary correctly
    def floor_dt_15m(dt):
        minute = (dt.minute // 15) * 15
        return dt.replace(minute=minute, second=0, microsecond=0)

    entries = [np.nan] * len(plot_df)
    exits = [np.nan] * len(plot_df)

    for t in st.session_state.trade_history:
        entry_base = floor_dt_15m(t['timestamp_open'])
        exit_base = floor_dt_15m(t['timestamp_close'])

        if entry_base in plot_df.index:
            idx_entry = plot_df.index.get_loc(entry_base)
            entries[idx_entry] = t['entry_price']

        if exit_base in plot_df.index:
            idx_exit = plot_df.index.get_loc(exit_base)
            exits[idx_exit] = t['exit_price']

    # 2. Build the Scatter Addplots for DOT execution markers
    apds = []
    if not all(math.isnan(x) for x in entries):
        # Green Triangle Pointing Up for Entry
        apds.append(mpf.make_addplot(entries, type='scatter', markersize=140, marker='^', color='#00b050')) 
    if not all(math.isnan(x) for x in exits):
        # Red Triangle Pointing Down for Exit
        apds.append(mpf.make_addplot(exits, type='scatter', markersize=140, marker='v', color='#c00000'))

    # Build the cohesive Light Theme for the document integration
    mc = mpf.make_marketcolors(up='#2ebd85', down='#e0294a', wick='inherit', edge='inherit')
    s = mpf.make_mpf_style(base_mpf_style='yahoo', marketcolors=mc, gridcolor='#e1e1e1', facecolor='#ffffff', figcolor='#ffffff')
    
    img_buffer = io.BytesIO()
    
    # Generate the Matplotlib Figure to append custom proxy artist legends
    fig, axlist = mpf.plot(plot_df, type='candle', style=s, addplot=apds if apds else None, 
                           returnfig=True, figsize=(11, 5), datetime_format='%b %d, %H:%M')
    
    # Construct the Custom Map Legend
    entry_marker = mlines.Line2D([], [], color='#00b050', marker='^', linestyle='None', markersize=10, label='Trade Entry Point')
    exit_marker = mlines.Line2D([], [], color='#c00000', marker='v', linestyle='None', markersize=10, label='Trade Exit Point')
    axlist[0].legend(handles=[entry_marker, exit_marker], loc='best', facecolor='#ffffff', edgecolor='#cccccc', fontsize=10)

    fig.savefig(img_buffer, dpi=150, bbox_inches='tight')
    img_buffer.seek(0)
    
    # 3. Compile the Complete ReportLab PDF Engine Document
    pdf_buffer = io.BytesIO()
    doc = SimpleDocTemplate(pdf_buffer, pagesize=letter, rightMargin=35, leftMargin=35, topMargin=35, bottomMargin=35)
    styles = getSampleStyleSheet()
    
    story = [
        Paragraph("<b>MARKET RHYTHM PERFORMANCE AUDIT</b>", ParagraphStyle('Title', fontSize=22, textColor=colors.HexColor('#222222'), spaceAfter=10)),
        Paragraph(f"Generated on: {datetime.datetime.now().strftime('%Y-%m-%d %H:%M')} | Verification Matrix Engine", styles['Normal']), Spacer(1, 15)
    ]
    
    # Inject the Plot image
    story.append(Paragraph("<b>Section 1: Macroscopic Execution Placements</b>", styles['Heading2']))
    story.append(Image(img_buffer, width=540, height=245))
    story.append(Spacer(1, 20))
    
    # Inject Macro Statistics
    summary_data = [
        ["Asset Class Focus", st.session_state.ticker, "Model Win Ratio", f"{win_rate:.2f}%"],
        ["Initial Account Capital", f"${st.session_state.initial_balance:.2f}", "Total Executed Trades", str(total_trades)],
        ["Closing Account Capital", f"${st.session_state.balance:.2f}", "Net Profit Yield", f"${net_profit:.2f}"]
    ]
    t_summary = Table(summary_data, colWidths=[130, 130, 130, 130])
    t_summary.setStyle(TableStyle([
        ('GRID', (0,0), (-1,-1), 0.5, colors.HexColor('#dddddd')), 
        ('BACKGROUND', (0,0), (-1,-1), colors.whitesmoke),
        ('FONTSIZE', (0,0), (-1,-1), 10),
        ('BOTTOMPADDING', (0,0), (-1,-1), 8)
    ]))
    story.append(t_summary)
    story.append(Spacer(1, 25))
    
    # Inject Ledger Table with specific requested Columns
    story.append(Paragraph("<b>Section 2: Audited Execution Ledger</b>", styles['Heading2']))
    ledger_headers = [["Side", "Size", "Entry Point", "Exit Point", "Datetime", "Pips", "P or L"]]
    
    for t in st.session_state.trade_history:
        dt_formatted = t['timestamp_close'].strftime('%m-%d %H:%M')
        ledger_headers.append([
            t['side'], 
            f"{t['size']:.1f}", 
            f"{t['entry_price']:.2f}", 
            f"{t['exit_price']:.2f}", 
            dt_formatted, 
            f"{t['pips']:.1f}", 
            f"${t['profit']:.2f}"
        ])
        
    # Standardize column widths to equal ~540 for the full letter page width
    t_ledger = Table(ledger_headers, colWidths=[40, 40, 75, 75, 100, 70, 80])
    t_ledger.setStyle(TableStyle([
        ('BACKGROUND', (0,0), (-1,0), colors.HexColor('#222222')), 
        ('TEXTCOLOR', (0,0), (-1,0), colors.white),
        ('GRID', (0,0), (-1,-1), 0.5, colors.HexColor('#cccccc')), 
        ('FONTSIZE', (0,0), (-1,-1), 9), 
        ('ALIGN', (0,0), (-1,-1), 'CENTER'),
        ('BOTTOMPADDING', (0,0), (-1,-1), 6),
        ('ROWBACKGROUNDS', (1, 1), (-1, -1), [colors.white, colors.whitesmoke]) # Alternate shading for legibility
    ]))
    story.append(t_ledger)
    
    doc.build(story)
    
    st.download_button(
        label="📥 Download Certified ReportLab Audit PDF",
        data=pdf_buffer.getvalue(), file_name=f"Flight_Log_Performance_{st.session_state.ticker}.pdf", mime="application/pdf", use_container_width=True
    )
    
    if st.button("🔄 Initialize New Flight Workspace", use_container_width=True):
        st.session_state.candles_pool = []
        st.rerun()
