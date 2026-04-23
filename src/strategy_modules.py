import datetime
from decimal import Decimal, ROUND_HALF_UP
from itertools import islice
import logging
from os import close
from socket import close
import threading
from typing import List
import public_settings as ps
import buffer_initializer
from candle_buffer import Keys
from db_general import insert_strategy_modules_history, get_pg_conn
import buffer_initializer as buffers
from indicator_buffer import IndicatorKey
from telegram_notifier import ChatType, notify_telegram
import public_moduls as pm
from pivots.pivot_buffer import PivotBufferRegistry, Pivot
from pivots.pivot_finder import compute_pivots, detect_market_structure_pivots, prepare_pivot_list_for_pivot_buffer, print_pivots
from pivots.pivot_registry_provider import get_pivot_registry
from signals import open_signal_registry

symbol = None
timeframe = None
exchange = None
close_time = None


ATR = None  
EMA_FAST = None  
EMA_SLOW = None  
K = None
inBands = None
EMA_Slope = None
is_up_trend = None
is_down_trend = None
Trend = None
RSI = None
ADX = None
PLUS_DI = None
MINUS_DI = None

upper_band = None
lower_band = None

bearish_engulfing = None
bullish_engulfing = None

DEFAULT_ORDER_UNITS = None
MARKET_IS_OPEN = None
SESSION_HIGH = None
SESSION_LOW = None
BREAKOUT = None

#strategy_modules_history_rows = []  # type: List[tuple]

open_sig_registry = open_signal_registry.get_open_signal_registry()

logger = logging.getLogger(__name__)


def calculate_ATR():
    global ATR
    ATR_LEN = ps.ATR_LEN
    key = Keys(exchange=exchange, symbol=symbol, timeframe=timeframe)
    # ATR needs one extra candle to compute N true-range values.
    warmup_candles = max((ATR_LEN * 5) + 1, ATR_LEN + 1)
    candles = buffer_initializer.CANDLE_BUFFER.last_n(key, warmup_candles)
    if len(candles) < ATR_LEN + 1:
        raise ValueError("Not enough candles to calculate ATR")

    trs: List[Decimal] = []
    for i in range(1, len(candles)):
        high = Decimal(str(candles[i]["high"]))
        low = Decimal(str(candles[i]["low"]))
        prev_close = Decimal(str(candles[i - 1]["close"]))
        tr = max(
            high - low,
            abs(high - prev_close),
            abs(low - prev_close),
        )
        trs.append(tr)

    # Seed ATR with the first N true-range values, then apply Wilder smoothing.
    ATR = sum(trs[:ATR_LEN]) / Decimal(ATR_LEN)
    for tr in trs[ATR_LEN:]:
        ATR = ((ATR * Decimal(ATR_LEN - 1)) + tr) / Decimal(ATR_LEN)

    # --- Round to 5 decimal places ---
    ATR = ATR.quantize(Decimal("0.00001"), rounding=ROUND_HALF_UP)
    
    # Append ATR to Indicator Buffer
    ind_key = IndicatorKey(symbol, timeframe, "ATR")
    buffers.INDICATOR_BUFFER.append(ind_key, {"event_time": close_time, "value": ATR})

def calculate_EMA(speed: str):

    if speed.lower() == "fast":
        period = ps.EMA_FAST_LEN
    elif speed.lower() == "slow":
        period = ps.EMA_SLOW_LEN
    else:
        raise ValueError("speed must be 'fast' or 'slow'")

    key = Keys(exchange=exchange, symbol=symbol, timeframe=timeframe)

    # Need at least period candles + seed buffer
    candles = buffer_initializer.CANDLE_BUFFER.last_n(key, period * 3)

    if len(candles) < period:
        raise ValueError("Not enough candles to calculate EMA")

    # --- Extract closes as Decimal ---
    closes = [Decimal(str(c["close"])) for c in candles]

    # --- Multiplier ---
    multiplier = Decimal("2") / Decimal(period + 1)

    # --- Initial EMA (SMA seed) ---
    sma = sum(closes[:period]) / Decimal(period)
    ema = sma

    # --- EMA Iteration ---
    for price in closes[period:]:
        ema = (price - ema) * multiplier + ema

    # --- Round to 5 decimal places ---
    ema = ema.quantize(Decimal("0.00001"), rounding=ROUND_HALF_UP)

    if speed.lower() == "fast":
        global EMA_FAST
        EMA_FAST = ema
        _key = "EMA_FAST"
    elif speed.lower() == "slow":
        global EMA_SLOW
        EMA_SLOW = ema  
        _key = "EMA_SLOW"

    # Append EMA to Indicator Buffer
    ind_key = IndicatorKey(symbol, timeframe, _key)
    buffers.INDICATOR_BUFFER.append(ind_key, {"event_time": close_time, "value": ema})

def calculate_RSI():
    global RSI
    RSI_LEN = 14
    key = Keys(exchange=exchange, symbol=symbol, timeframe=timeframe)
    
    # RSI needs enough candles to compute gains/losses and apply Wilder smoothing
    warmup_candles = max((RSI_LEN * 5) + 1, RSI_LEN + 1)
    candles = buffer_initializer.CANDLE_BUFFER.last_n(key, warmup_candles)
    
    if len(candles) < RSI_LEN + 1:
        raise ValueError("Not enough candles to calculate RSI")

    # Extract closes as Decimal
    closes = [Decimal(str(c["close"])) for c in candles]
    
    # Calculate gains and losses
    gains: List[Decimal] = []
    losses: List[Decimal] = []
    
    for i in range(1, len(closes)):
        change = closes[i] - closes[i - 1]
        if change > 0:
            gains.append(change)
            losses.append(Decimal("0"))
        else:
            gains.append(Decimal("0"))
            losses.append(abs(change))
    
    # Seed average gain and average loss with the first RSI_LEN values
    avg_gain = sum(gains[:RSI_LEN]) / Decimal(RSI_LEN)
    avg_loss = sum(losses[:RSI_LEN]) / Decimal(RSI_LEN)
    
    # Apply Wilder's smoothing for remaining values
    for i in range(RSI_LEN, len(gains)):
        avg_gain = ((avg_gain * Decimal(RSI_LEN - 1)) + gains[i]) / Decimal(RSI_LEN)
        avg_loss = ((avg_loss * Decimal(RSI_LEN - 1)) + losses[i]) / Decimal(RSI_LEN)
    
    # Calculate RS and RSI
    if avg_loss == 0:
        RSI = Decimal("100") if avg_gain > 0 else Decimal("50")
    else:
        rs = avg_gain / avg_loss
        RSI = Decimal("100") - (Decimal("100") / (Decimal("1") + rs))
    
    # --- Round to 5 decimal places ---
    RSI = RSI.quantize(Decimal("0.00001"), rounding=ROUND_HALF_UP)
    
    # Append RSI to Indicator Buffer
    ind_key = IndicatorKey(symbol, timeframe, "RSI")
    buffers.INDICATOR_BUFFER.append(ind_key, {"event_time": close_time, "value": RSI})



def calculate_ADX():
    global ADX, PLUS_DI, MINUS_DI
    ADX_LEN = 14
    key = Keys(exchange=exchange, symbol=symbol, timeframe=timeframe)
    
    # ADX needs enough candles for Wilder smoothing of TR/DM and DX
    warmup_candles = max((ADX_LEN * 5) + 1, ADX_LEN + 1)
    candles = buffer_initializer.CANDLE_BUFFER.last_n(key, warmup_candles)
    
    if len(candles) < ADX_LEN + 1:
        raise ValueError("Not enough candles to calculate ADX")

    trs: List[Decimal] = []
    plus_dms: List[Decimal] = []
    minus_dms: List[Decimal] = []

    for i in range(1, len(candles)):
        curr_high = Decimal(str(candles[i]["high"]))
        curr_low = Decimal(str(candles[i]["low"]))
        prev_high = Decimal(str(candles[i - 1]["high"]))
        prev_low = Decimal(str(candles[i - 1]["low"]))
        prev_close = Decimal(str(candles[i - 1]["close"]))

        tr = max(
            curr_high - curr_low,
            abs(curr_high - prev_close),
            abs(curr_low - prev_close),
        )
        trs.append(tr)

        up_move = curr_high - prev_high
        down_move = prev_low - curr_low

        plus_dm = up_move if (up_move > down_move and up_move > 0) else Decimal("0")
        minus_dm = down_move if (down_move > up_move and down_move > 0) else Decimal("0")

        plus_dms.append(plus_dm)
        minus_dms.append(minus_dm)

    # Seed Wilder smoothed values with the first N periods.
    smoothed_tr = sum(trs[:ADX_LEN])
    smoothed_plus_dm = sum(plus_dms[:ADX_LEN])
    smoothed_minus_dm = sum(minus_dms[:ADX_LEN])

    dx_values: List[Decimal] = []

    def _di_and_dx_from_smoothed_values(tr_value: Decimal, plus_dm_value: Decimal, minus_dm_value: Decimal) -> tuple[Decimal, Decimal, Decimal]:
        if tr_value == 0:
            return Decimal("0"), Decimal("0"), Decimal("0")

        plus_di = (plus_dm_value / tr_value) * Decimal("100")
        minus_di = (minus_dm_value / tr_value) * Decimal("100")
        di_sum = plus_di + minus_di
        if di_sum == 0:
            return plus_di, minus_di, Decimal("0")

        dx = (abs(plus_di - minus_di) / di_sum) * Decimal("100")
        return plus_di, minus_di, dx

    PLUS_DI, MINUS_DI, dx = _di_and_dx_from_smoothed_values(smoothed_tr, smoothed_plus_dm, smoothed_minus_dm)
    dx_values.append(dx)

    for i in range(ADX_LEN, len(trs)):
        smoothed_tr = smoothed_tr - (smoothed_tr / Decimal(ADX_LEN)) + trs[i]
        smoothed_plus_dm = smoothed_plus_dm - (smoothed_plus_dm / Decimal(ADX_LEN)) + plus_dms[i]
        smoothed_minus_dm = smoothed_minus_dm - (smoothed_minus_dm / Decimal(ADX_LEN)) + minus_dms[i]
        PLUS_DI, MINUS_DI, dx = _di_and_dx_from_smoothed_values(smoothed_tr, smoothed_plus_dm, smoothed_minus_dm)
        dx_values.append(dx)

    # Initialize ADX from first N DX values when available, then smooth.
    if len(dx_values) >= ADX_LEN:
        adx = sum(dx_values[:ADX_LEN]) / Decimal(ADX_LEN)
        for dx in dx_values[ADX_LEN:]:
            adx = ((adx * Decimal(ADX_LEN - 1)) + dx) / Decimal(ADX_LEN)
        ADX = adx
    else:
        ADX = dx_values[-1] if dx_values else Decimal("0")

    PLUS_DI = PLUS_DI.quantize(Decimal("0.00001"), rounding=ROUND_HALF_UP)
    MINUS_DI = MINUS_DI.quantize(Decimal("0.00001"), rounding=ROUND_HALF_UP)
    ADX = ADX.quantize(Decimal("0.00001"), rounding=ROUND_HALF_UP)
    
    ind_key = IndicatorKey(symbol, timeframe, "PLUS_DI")
    buffers.INDICATOR_BUFFER.append(ind_key, {"event_time": close_time, "value": PLUS_DI})

    ind_key = IndicatorKey(symbol, timeframe, "MINUS_DI")
    buffers.INDICATOR_BUFFER.append(ind_key, {"event_time": close_time, "value": MINUS_DI})

    # Append ADX to Indicator Buffer
    ind_key = IndicatorKey(symbol, timeframe, "ADX")
    buffers.INDICATOR_BUFFER.append(ind_key, {"event_time": close_time, "value": ADX})



def check_close_in_Keltner_Bands():

    global inBands, upper_band, lower_band

    key = Keys(exchange=exchange, symbol=symbol, timeframe=timeframe)
    candle = buffer_initializer.CANDLE_BUFFER.last_n(key, 1)

    high = Decimal(str(candle[0]["high"]))
    low = Decimal(str(candle[0]["low"]))

    if ATR is None or EMA_FAST is None:
        raise ValueError("ATR and EMA_FAST must be calculated first")

    K_mult = ps.K_mult
    middle_band = EMA_FAST
    upper_band = (EMA_FAST + (K_mult * ATR)).quantize(Decimal("0.00001"), rounding=ROUND_HALF_UP)
    lower_band = (EMA_FAST - (K_mult * ATR)).quantize(Decimal("0.00001"), rounding=ROUND_HALF_UP)

    if Trend == 1: 
        if low >= lower_band and low <= upper_band:
            inBands = 1
        else:        
            inBands = 0
    
    if Trend == -1: 
        if high >= lower_band and high <= upper_band:
            inBands = 1
        else:        
            inBands = 0

    # Append inBands to Indicator Buffer
    ind_key = IndicatorKey(symbol, timeframe, "inBands")
    buffers.INDICATOR_BUFFER.append(ind_key, {"event_time": close_time, "value": inBands})

def calc_norm_slope():
    ind_key = IndicatorKey(symbol, timeframe, "EMA_FAST")
    EMAs = buffer_initializer.INDICATOR_BUFFER.last_n(ind_key, ps.K_Slope + 1)

    global EMA_Slope
    try:
        EMA_Slope = Decimal((EMA_FAST - Decimal(EMAs[0]["value"])) / (ps.K_Slope * ATR))
        EMA_Slope = EMA_Slope.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)  
    except Exception as e:
        EMA_Slope = Decimal("0.0")
        logger.error(f"EMA_Slope error: {close_time}, EMA_FAST: {EMA_FAST}, EMA_FAT_20: {EMAs[0]['value']}, ATR: {ATR} Setting EMA_Slope to 0.0. Error: {e}")
        '''
        notify_telegram(f"EMA_Slope error:   \n "
                         f"{pm.format_time_simple(str(close_time))}\n"
                         f"EMA_FAST: {EMA_FAST}\n"
                         f"EMA_FAT_20: {EMAs[0]['value']}\n"
                         f"ATR: {ATR}\n"
                         f"Error: {e}", ChatType.ALERT)
        '''

    if EMA_Slope is None:
        EMA_Slope = Decimal("0.0")

    # Append EMA_Slope to Indicator Buffer
    ind_key = IndicatorKey(symbol, timeframe, "EMA_Slope")
    buffers.INDICATOR_BUFFER.append(ind_key, {"event_time": close_time, "value": EMA_Slope})


def check_up_trend():

    # check to see if Slope of EMA is above threshold for M consecutive bars
    ind_key = IndicatorKey(symbol, timeframe, "EMA_Slope")
    EMA_Slopes = buffer_initializer.INDICATOR_BUFFER.last_n(ind_key, ps.M_Slope)
    
    TrueSlope_candles_count = 0
    for i in range(len(EMA_Slopes)):
        if EMA_Slopes[i]["value"] > ps.S_th:
            TrueSlope_candles_count += 1
    is_slope_confirmed = (TrueSlope_candles_count == ps.M_Slope)

    # Check how many candles are above EMA in last K candles
    TrendCandles_count = 0
    key = Keys(exchange=exchange, symbol=symbol, timeframe=timeframe)
    candles = buffer_initializer.CANDLE_BUFFER.last_n(key, ps.K_Slope)
    EMA_key = IndicatorKey(symbol, timeframe, "EMA_FAST")
    EMAs = buffer_initializer.INDICATOR_BUFFER.last_n(EMA_key, ps.K_Slope)
    
    try:
        for j in range(len(candles)):
            if candles[j]["open"] > EMAs[j]["value"] and candles[j]["close"] > EMAs[j]["value"]:
                TrendCandles_count += 1
        is_Candles_with_trend_confirmed = (TrendCandles_count >= ps.N_Trend_Candle)

        if (is_slope_confirmed or ps.ignore_slope == 1) and is_Candles_with_trend_confirmed:
            return True
        else:
            return False
    except Exception as e:
        logger.error(f"Error in check_up_trend: {e}")
        return False
    
def check_down_trend():

    # check to see if Slope of EMA is below threshold for M consecutive bars
    ind_key = IndicatorKey(symbol, timeframe, "EMA_Slope")
    EMA_Slopes = buffer_initializer.INDICATOR_BUFFER.last_n(ind_key, ps.M_Slope)
    
    TrueSlope_candles_count = 0
    for i in range(len(EMA_Slopes)):
        if EMA_Slopes[i]["value"] < (-ps.S_th):
            TrueSlope_candles_count += 1
    is_slope_confirmed = (TrueSlope_candles_count == ps.M_Slope)

    # Check how many candles are above EMA in last K candles
    TrendCandles_count = 0
    key = Keys(exchange=exchange, symbol=symbol, timeframe=timeframe)
    candles = buffer_initializer.CANDLE_BUFFER.last_n(key, ps.K_Slope)
    EMA_key = IndicatorKey(symbol, timeframe, "EMA_FAST")
    EMAs = buffer_initializer.INDICATOR_BUFFER.last_n(EMA_key, ps.K_Slope)
    
    try:
        for j in range(len(candles)):
            if candles[j]["open"] < EMAs[j]["value"] and candles[j]["close"] < EMAs[j]["value"]:
                TrendCandles_count += 1
        is_Candles_with_trend_confirmed = (TrendCandles_count >= ps.N_Trend_Candle)

        if (is_slope_confirmed or ps.ignore_slope == 1) and is_Candles_with_trend_confirmed:
            return True
        else:
            return False
    except Exception as e:
        logger.error(f"Error in check_down_trend: {e}")
        return False
    
def check_trend():
    global Trend
    if check_up_trend():
        Trend = 1
    elif check_down_trend():
        Trend = -1
    else:
        Trend = 0

    # Append Trend to Indicator Buffer
    ind_key = IndicatorKey(symbol, timeframe, "Trend")
    buffers.INDICATOR_BUFFER.append(ind_key, {"event_time": close_time, "value": Trend})

def is_bullish_engulfing_candle():
    
    global bullish_engulfing

    key = Keys(exchange=exchange, symbol=symbol, timeframe=timeframe)
    candles = buffer_initializer.CANDLE_BUFFER.last_n(key, 2)

    if len(candles) < 2:
        bullish_engulfing = 0
        return 

    current = candles[1]
    previous = candles[0]

    prev_open = Decimal(previous["open"])
    prev_close = Decimal(previous["close"])
    curr_open = Decimal(current["open"])
    curr_close = Decimal(current["close"])

    # Previous candle should be bearish
    if prev_close >= prev_open:
        bullish_engulfing = 0
        return 
    
    # Current candle should be bullish
    if curr_close <= curr_open:
        bullish_engulfing = 0
        return 

    # Current close should be greater than previous open
    if curr_close >= prev_open and curr_open <= prev_close + Decimal("0.0001"):
        bullish_engulfing = 1
    else:
        bullish_engulfing = 0
        return 
  

    # Append bullish_engulfing to Indicator Buffer
    ind_key = IndicatorKey(symbol, timeframe, "Bullish_eng")
    buffers.INDICATOR_BUFFER.append(ind_key, {"event_time": close_time, "value": bullish_engulfing})

def is_bearish_engulfing_candle():
    
    global bearish_engulfing

    key = Keys(exchange=exchange, symbol=symbol, timeframe=timeframe)
    candles = buffer_initializer.CANDLE_BUFFER.last_n(key, 2)

    if len(candles) < 2:
        bearish_engulfing = 0
        return 

    current = candles[1]
    previous = candles[0]

    prev_open = Decimal(previous["open"])
    prev_close = Decimal(previous["close"])
    curr_open = Decimal(current["open"])
    curr_close = Decimal(current["close"])

    # Previous candle should be bullish
    if prev_close <= prev_open:
        bearish_engulfing = 0
        return 

    # Current candle should be bearish
    if curr_close >= curr_open:
        bearish_engulfing = 0
        return 

    # Current close should be smaller than previous open
    if curr_close <= prev_open and curr_open >= prev_close - Decimal("0.0001"):
        bearish_engulfing = 1
    else:
        bearish_engulfing = 0
        return 
    

    # Append bearish_engulfing to Indicator Buffer
    ind_key = IndicatorKey(symbol, timeframe, "Bearish_eng")
    buffers.INDICATOR_BUFFER.append(ind_key, {"event_time": close_time, "value": bearish_engulfing})

def set_details_for_pivots():

    lower_band_key = IndicatorKey(symbol, timeframe, "lower_band")
    lower_band_values = buffer_initializer.INDICATOR_BUFFER.last_n(lower_band_key, 200)
    upper_band_key = IndicatorKey(symbol, timeframe, "upper_band")
    upper_band_values = buffer_initializer.INDICATOR_BUFFER.last_n(upper_band_key, 200)

    pivot_registry: PivotBufferRegistry = get_pivot_registry()
    pb = pivot_registry.get(exchange, symbol, timeframe)

    lower_band_by_time = {
        item.get("event_time", item.get("eventtime")): Decimal(str(item["value"]))
        for item in lower_band_values
        if item.get("event_time", item.get("eventtime")) is not None and item.get("value") is not None
    }
    upper_band_by_time = {
        item.get("event_time", item.get("eventtime")): Decimal(str(item["value"]))
        for item in upper_band_values
        if item.get("event_time", item.get("eventtime")) is not None and item.get("value") is not None
    }
    
    last_peaks = list(pb.highs)
    for p in last_peaks:
        lower = lower_band_by_time.get(p.time)
        upper = upper_band_by_time.get(p.time)
        if lower is None or upper is None:
            p.close_inBands = False
            continue
        p.close_inBands = lower <= p.price <= upper

    last_low = list(pb.lows)
    for p in last_low:
        lower = lower_band_by_time.get(p.time)
        upper = upper_band_by_time.get(p.time)
        if lower is None or upper is None:
            p.close_inBands = False
            continue
        p.close_inBands = lower <= p.price <= upper

   
def update_pivot_buffer():
    
    key = Keys(exchange=exchange, symbol=symbol, timeframe=timeframe)
    candles = buffer_initializer.CANDLE_BUFFER.last_n(key, 200)
    pivots = detect_market_structure_pivots(candles, zigzag_len=5)
    peaks, lows = prepare_pivot_list_for_pivot_buffer(pivots)
    
    pivot_registry: PivotBufferRegistry = get_pivot_registry()
    pb = pivot_registry.get(exchange, symbol, timeframe)
    pb.highs.clear()
    pb.lows.clear()

    for i, peak in reversed(list(enumerate(peaks))):
        pb.add_peak(peak)

    for i, low in reversed(list(enumerate(lows))):
        pb.add_low(low)
    
    set_details_for_pivots()

# ---------- PivotList snapshot helpers ----------

def _gather_pivot_list_rows() -> List[tuple]:
    """
    Build the full rows for pivot_list at this event_time across all EXPECTED_SYMBOLS.
    Returns list of tuples:
      (event_time, symbol, pivot_type, pivot_time, pivot_open_time, price, hit)
    """
    rows: List[tuple] = []

    pivot_registry: PivotBufferRegistry = get_pivot_registry()
    pb = pivot_registry.get(exchange, symbol, timeframe)

    # Iterate highs
    try:
        for p in pb.iter_peaks_newest_first():
            pivot_time = getattr(p, "close_time", None) or getattr(p, "time", None)
            pivot_open_time = getattr(p, "open_time", None)
            price = getattr(p, "level", None)
            if price is None:
                price = getattr(p, "price", None)
            hit = bool(getattr(p, "hit", getattr(p, "is_hit", False)))
            type2 = getattr(p, "type2", None)
            close_inBands = getattr(p, "close_inBands", None)

            rows.append((
                close_time,            # event_time
                symbol,                # symbol
                "HIGH",                # pivot_type
                pivot_time,            # pivot_time (close_time of that candle)
                pivot_open_time,       # pivot_open_time (if available)
                price,                 # price
                hit,                   # hit
                getattr(p, "hit_distance", None), #hit_distance
                type2,                 # type2 (e.g. "HH", "LL", "LH", "HL")
                close_inBands,         # close_inBands (e.g. for Keltner Bands)
            ))
    except Exception:
        pass

    # Iterate lows
    try:
        for p in pb.iter_lows_newest_first():
            pivot_time = getattr(p, "close_time", None) or getattr(p, "time", None)
            pivot_open_time = getattr(p, "open_time", None)
            price = getattr(p, "level", None)
            if price is None:
                price = getattr(p, "price", None)
            hit = bool(getattr(p, "hit", getattr(p, "is_hit", False)))
            type2 = getattr(p, "type2", None)
            close_inBands = getattr(p, "close_inBands", None)

            rows.append((
                close_time,
                symbol,
                "LOW",
                pivot_time,
                pivot_open_time,
                price,
                hit,
                getattr(p, "hit_distance", None), #hit_distance
                type2,                 # type2 (e.g. "HH", "LL", "LH", "HL")
                close_inBands,         # close_inBands (e.g. for Keltner Bands)
            ))
    except Exception:
        pass

    return rows

def _async_insert_pivot_list(rows: List[tuple]) -> None:

    if not rows:
        return

    def _worker(batch: List[tuple]) -> None:
        try:
            conn = get_pg_conn()
            sql = """
                INSERT INTO pivot_list (
                    event_time, symbol, pivot_type, pivot_time, pivot_open_time, price, hit, hit_distance, type2, close_inBands
                ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
            """
            with conn.cursor() as cur:
                cur.executemany(sql, batch)
            conn.commit()
            conn.close()
        except Exception as e:
            # Soft-fail: keep processing without raising
            logger.error(f"[pivot_list insert] error: {e}")

    t = threading.Thread(target=_worker, args=(rows,), daemon=True)
    t.start()

def is_valid_signal_detected() -> tuple[bool, str, Decimal, Decimal]:
    key = Keys(exchange=exchange, symbol=symbol, timeframe=timeframe)
    candle = buffer_initializer.CANDLE_BUFFER.last_n(key, 2)
    close_current = Decimal(str(candle[1]["close"]))
    open_current = Decimal(str(candle[1]["open"]))

    close_prev = Decimal(str(candle[0]["close"]))
    open_prev = Decimal(str(candle[0]["open"]))
    low_prev = Decimal(str(candle[0]["low"]))
    high_prev = Decimal(str(candle[0]["high"]))

    if close_current > open_current and close_current > SESSION_HIGH:
        sl_price = low_prev
        target_price = close_current + (close_current - sl_price) * ps.RR_ratio
        return True, "BUY", target_price, sl_price
        
    if close_current < open_current and close_current < SESSION_LOW:
        sl_price = high_prev
        target_price = close_current - (sl_price - close_current) * ps.RR_ratio
        return True, "SELL", target_price, sl_price

    return False, None, None, None


def check_market_open(close_time: datetime.datetime):
    global MARKET_IS_OPEN
    global SESSION_HIGH
    global SESSION_LOW
    global BREAKOUT

    close_time_UTC = close_time
    current_time_str = close_time_UTC.strftime("%H:%M")
    
    if current_time_str == "13:15":
        MARKET_IS_OPEN = True

        key = Keys(exchange=exchange, symbol=symbol, timeframe=timeframe)
        candles = buffer_initializer.CANDLE_BUFFER.last_n(key, 16)    
        SESSION_HIGH = max(Decimal(str(c["high"])) for c in candles)
        SESSION_LOW = min(Decimal(str(c["low"])) for c in candles)
        BREAKOUT = None
        logger.info(f"Session started. SESSION_HIGH: {SESSION_HIGH}, SESSION_LOW: {SESSION_LOW}")

    if current_time_str == "20:15":
        MARKET_IS_OPEN = False
        SESSION_HIGH = None
        SESSION_LOW = None
        BREAKOUT = None
        logger.info(f"Session closed. Resetting session variables.")

def record_strategy_modules_history():
    #global strategy_modules_history_rows

    strategy_modules_history_rows = [
        (close_time, symbol, timeframe, "ATR", ATR),
        (close_time, symbol, timeframe, "EMA_FAST", EMA_FAST),
        (close_time, symbol, timeframe, "EMA_SLOW", EMA_SLOW),
        (close_time, symbol, timeframe, "inBands", inBands),
        (close_time, symbol, timeframe, "EMA_Slope", EMA_Slope),
        (close_time, symbol, timeframe, "upper_band", upper_band),
        (close_time, symbol, timeframe, "lower_band", lower_band),
        (close_time, symbol, timeframe, "Trend", Trend),
        (close_time, symbol, timeframe, "Bullish_eng", bullish_engulfing),
        (close_time, symbol, timeframe, "Bearish_eng", bearish_engulfing),
        (close_time, symbol, timeframe, "RSI", RSI),
        (close_time, symbol, timeframe, "ADX", ADX),
    ]
    #strategy_modules_history_rows.extend(rows_to_add)

    insert_strategy_modules_history(rows=strategy_modules_history_rows)
    
    '''
    try:
        rows = _gather_pivot_list_rows()
        _async_insert_pivot_list(rows)
    except Exception as e:
        logger.error(f"[pivot_list snapshot] error: {e}")
    '''




#=========================
def debug_pivots(candles, zigzag_len=5):
    """Debug: shows EXACTLY what we're finding vs what's missing"""
    print(f"DEBUG: Testing {len(candles)} candles, zigzag_len={zigzag_len}")
    
    # Show last 10 candles context
    print("\n=== LAST 10 CANDLES ===")
    for i in range(-10, 0):
        c = candles[i]
        print(f"idx{i}: H={c['high']:.5f} L={c['low']:.5f} "
              f"[{pm.format_time_simple(str(c['open_time']))}]")
    
    pivots = detect_market_structure_pivots(candles, zigzag_len, True)
    print_pivots(pivots)
    
    # Show ALL raw pivot highs/lows found
    print("\n=== RAW PIVOT HIGHS FOUND ===")
    # ... (add raw pivot finder code)
    
    return pivots