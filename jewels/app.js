/* ══════════════════════════════════════════════════════════════
   JEWELS — Main Application Controller
   Delta Exchange Integration | Chart Rendering | UI Orchestration
   ══════════════════════════════════════════════════════════════ */

'use strict';

const JewelsApp = (() => {

  // ═══════════════════════════════════════════════════════════
  // STATE
  // ═══════════════════════════════════════════════════════════
  const state = {
    symbol: 'XAUTUSD',
    priceSource: 'mark',           // 'mark' (Delta App default: MARK:XAUTUSD) or 'last' (XAUTUSD)
    activeTimeframe: '15m',
    mtfTimeframes: ['5m', '15m', '1h', '4h', '1d'],
    candles: [],                   // Current TF candles
    candlesByTF: {},               // Multi-TF candle cache
    priceLines: [],                // Active annotated price lines
    analysis: null,                // Latest analysis result
    settings: {
      apiUrl: 'https://api.india.delta.exchange',
      wsUrl: 'wss://public-socket.india.delta.exchange',
      apiKey: '',
      apiSecret: '',
      srLookback: 100,
      sdPeriod: 20,
      msnrPeriod: 50,
      chartStyle: 'candlestick'
    },
    activeAnalysis: {
      sr: true,
      smc: true,
      ict: true,
      sd: true,
      msnr: true
    },
    smcFilters: {
      ob: true,
      breakers: true,
      fvg: true,
      structure: true,
      liquidity: true
    },
    ws: null,
    wsReconnectTimer: null,
    wsPingInterval: null,
    lastWsTickAt: 0,
    lastWsOpenAt: 0,
    isLoading: false,
    chartSeries: {},               // Track chart overlay series for cleanup
    lastPrice: null,
    ticker24hChangePct: null,
    tickerOpen24h: null,
  };

  // ═══════════════════════════════════════════════════════════
  // CHART SETUP (TradingView Lightweight Charts & Canvas Overlay)
  // ═══════════════════════════════════════════════════════════
  let chart = null;
  let candleSeries = null;
  let volumeSeries = null;
  let overlayCanvas = null;
  let overlayCtx = null;
  let redrawAnimationId = null;

  function initChart() {
    const container = document.getElementById('chartMain');
    chart = LightweightCharts.createChart(container, {
      layout: {
        background: { type: 'solid', color: '#0a0e18' },
        textColor: '#8892a8',
        fontFamily: "'Inter', sans-serif",
        fontSize: 11
      },
      localization: {
        locale: 'en-IN',
        timeFormatter: (time) => {
          if (!time) return '';
          const d = new Date(time * 1000);
          const datePart = d.toLocaleDateString('en-IN', { timeZone: 'Asia/Kolkata', day: '2-digit', month: 'short' });
          const timePart = d.toLocaleTimeString('en-IN', { timeZone: 'Asia/Kolkata', hour: '2-digit', minute: '2-digit', hour12: false });
          return `${datePart} ${timePart} (IST)`;
        }
      },
      grid: {
        vertLines: { color: 'rgba(255,255,255,0.03)' },
        horzLines: { color: 'rgba(255,255,255,0.03)' }
      },
      crosshair: {
        mode: LightweightCharts.CrosshairMode.Normal,
        vertLine: { color: 'rgba(0,229,255,0.3)', width: 1, style: 2, labelBackgroundColor: '#0a0e18' },
        horzLine: { color: 'rgba(0,229,255,0.3)', width: 1, style: 2, labelBackgroundColor: '#0a0e18' }
      },
      rightPriceScale: {
        borderColor: 'rgba(255,255,255,0.06)',
        scaleMargins: { top: 0.08, bottom: 0.15 }
      },
      timeScale: {
        borderColor: 'rgba(255,255,255,0.06)',
        timeVisible: true,
        secondsVisible: false,
        barSpacing: 8,
        tickMarkFormatter: (time, tickMarkType) => {
          const d = new Date(time * 1000);
          if (tickMarkType === 0) {
            return d.toLocaleDateString('en-IN', { timeZone: 'Asia/Kolkata', year: 'numeric' });
          } else if (tickMarkType === 1) {
            return d.toLocaleDateString('en-IN', { timeZone: 'Asia/Kolkata', month: 'short' });
          } else if (tickMarkType === 2) {
            return d.toLocaleDateString('en-IN', { timeZone: 'Asia/Kolkata', day: 'numeric' });
          } else {
            return d.toLocaleTimeString('en-IN', { timeZone: 'Asia/Kolkata', hour: '2-digit', minute: '2-digit', hour12: false });
          }
        }
      },
      handleScroll: { mouseWheel: true, pressedMouseMove: true },
      handleScale: { axisPressedMouseMove: true, mouseWheel: true, pinch: true }
    });

    candleSeries = chart.addCandlestickSeries({
      upColor: '#00e676',
      downColor: '#ff5252',
      borderUpColor: '#00e676',
      borderDownColor: '#ff5252',
      wickUpColor: '#00e676',
      wickDownColor: '#ff5252'
    });

    volumeSeries = chart.addHistogramSeries({
      priceFormat: { type: 'volume' },
      priceScaleId: 'volume',
      lastValueVisible: false,
      priceLineVisible: false,
      scaleMargins: { top: 0.85, bottom: 0 }
    });

    chart.priceScale('volume').applyOptions({
      scaleMargins: { top: 0.85, bottom: 0 },
      borderVisible: false
    });

    // Resize handler
    const resizeObserver = new ResizeObserver(() => {
      chart.applyOptions({
        width: container.clientWidth,
        height: container.clientHeight
      });
      resizeOverlayCanvas();
    });
    resizeObserver.observe(container);

    // Crosshair data display
    chart.subscribeCrosshairMove(param => {
      if (!param.time || !param.seriesData) return;
      const data = param.seriesData.get(candleSeries);
      if (data) {
        updatePriceDisplay(data.close, state.lastPrice);
      }
    });

    // Time scale pan & zoom synchronization for clean overlay canvas
    chart.timeScale().subscribeVisibleTimeRangeChange(() => scheduleOverlayRedraw());
    chart.timeScale().subscribeVisibleLogicalRangeChange(() => scheduleOverlayRedraw());

    // Initialize the canvas overlay
    initOverlayCanvas();
  }

  function initOverlayCanvas() {
    overlayCanvas = document.getElementById('smcOverlayCanvas');
    if (!overlayCanvas) return;
    overlayCtx = overlayCanvas.getContext('2d');
    resizeOverlayCanvas();
  }

  function resizeOverlayCanvas() {
    if (!overlayCanvas || !chart) return;
    const container = document.getElementById('chartContainer') || document.getElementById('chartMain');
    const dpr = window.devicePixelRatio || 1;
    const rect = container.getBoundingClientRect();
    if (rect.width === 0 || rect.height === 0) return;

    overlayCanvas.width = Math.round(rect.width * dpr);
    overlayCanvas.height = Math.round(rect.height * dpr);
    overlayCanvas.style.width = `${rect.width}px`;
    overlayCanvas.style.height = `${rect.height}px`;

    scheduleOverlayRedraw();
  }

  function scheduleOverlayRedraw() {
    if (redrawAnimationId) cancelAnimationFrame(redrawAnimationId);
    redrawAnimationId = requestAnimationFrame(() => {
      drawSMCOverlay();
    });
  }

  function getXCoordinate(time) {
    if (!time || !chart) return null;
    try {
      const x = chart.timeScale().timeToCoordinate(time);
      if (x !== null && !isNaN(x)) return x;
    } catch(e) {}

    // Closest candle timestamp fallback
    if (state.candles && state.candles.length > 0) {
      let closest = state.candles[0];
      let minDiff = Math.abs(time - closest.time);
      for (let i = 1; i < state.candles.length; i++) {
        const diff = Math.abs(time - state.candles[i].time);
        if (diff < minDiff) {
          minDiff = diff;
          closest = state.candles[i];
        }
      }
      try {
        const x = chart.timeScale().timeToCoordinate(closest.time);
        if (x !== null && !isNaN(x)) return x;
      } catch(e) {}
    }
    return null;
  }

  function getYCoordinate(price) {
    if (price === undefined || price === null || !candleSeries) return null;
    try {
      const y = candleSeries.priceToCoordinate(price);
      if (y !== null && !isNaN(y)) return y;
    } catch(e) {}
    return null;
  }


  // ═══════════════════════════════════════════════════════════
  // DELTA EXCHANGE API
  // ═══════════════════════════════════════════════════════════

  const TF_TO_MINUTES = {
    '1m': 1, '3m': 3, '5m': 5, '15m': 15, '30m': 30,
    '1h': 60, '2h': 120, '4h': 240, '6h': 360, '12h': 720,
    '1d': 1440, '1w': 10080
  };

  function parseTfMinutes(tf) {
    if (!tf) return 0;
    return TF_TO_MINUTES[tf.toString().toLowerCase().trim()] || 0;
  }

  const RESOLUTION_MAP = {
    '1m': '1m', '3m': '3m', '5m': '5m', '15m': '15m', '30m': '30m',
    '1h': '1h', '2h': '2h', '4h': '4h', '6h': '6h', '1d': '1d', '1w': '1w'
  };

  function getFeedSymbol(symbol) {
    if (!symbol) return symbol;
    if (state.priceSource === 'mark' && !symbol.startsWith('MARK:')) {
      return `MARK:${symbol}`;
    }
    return symbol;
  }

  function getTickerPrice(tickerObj) {
    if (!tickerObj) return 0;
    const raw = state.priceSource === 'mark'
      ? (tickerObj.mark_price || tickerObj.close || tickerObj.last_price)
      : (tickerObj.close || tickerObj.last_price || tickerObj.mark_price);
    return parseFloat(raw || 0);
  }

  function applyTicker24hStats(tickerObj) {
    if (!tickerObj) return;
    const openVal = parseFloat(tickerObj.open || 0);
    if (openVal > 0) state.tickerOpen24h = openVal;
    const rawChange = state.priceSource === 'mark'
      ? (tickerObj.mark_change_24h ?? tickerObj.ltp_change_24h)
      : (tickerObj.ltp_change_24h ?? tickerObj.mark_change_24h);
    if (rawChange !== undefined && rawChange !== null && !isNaN(parseFloat(rawChange))) {
      state.ticker24hChangePct = parseFloat(rawChange);
    }
  }

  async function fetchCandles(symbol, resolution, limit = 1000, forceRawSymbol = false) {
    const endTime = Math.floor(Date.now() / 1000);
    // Estimate start time based on resolution
    const secondsPerCandle = {
      '1m': 60, '3m': 180, '5m': 300, '15m': 900, '30m': 1800,
      '1h': 3600, '2h': 7200, '4h': 14400, '6h': 21600, '1d': 86400, '1w': 604800
    };
    const resKey = (resolution || '15m').toLowerCase();
    const mappedRes = RESOLUTION_MAP[resKey] || resKey;
    const spc = secondsPerCandle[resKey] || 900;
    const startTime = endTime - (spc * limit);
    const feedSym = forceRawSymbol ? symbol : getFeedSymbol(symbol);

    const targetUrl = `${state.settings.apiUrl}/v2/history/candles?resolution=${mappedRes}&symbol=${encodeURIComponent(feedSym)}&start=${startTime}&end=${endTime}`;
    const proxyUrl = `/api/proxy?url=${encodeURIComponent(targetUrl)}`;

    try {
      let resp = null;
      // Try local backend proxy first (bypasses browser CORS), fallback to direct fetch
      try {
        resp = await fetch(proxyUrl);
      } catch (e) {}

      if (!resp || !resp.ok) {
        resp = await fetch(targetUrl);
      }

      if (!resp.ok) throw new Error(`HTTP ${resp.status}: ${resp.statusText}`);
      const json = await resp.json();

      if (!json.result || !Array.isArray(json.result) || json.result.length === 0) {
        if (!forceRawSymbol && feedSym !== symbol) {
          return fetchCandles(symbol, resolution, limit, true);
        }
        if (!json.result || !Array.isArray(json.result)) {
          console.warn('Unexpected API response format:', json);
        }
        return [];
      }

      // Delta Exchange returns: [{time, open, high, low, close, volume}, ...] or array of arrays
      const rawCandles = json.result.map(c => {
        let t = c.time || c.t || c[0];
        if (t > 1e14) t = Math.floor(t / 1000000);
        else if (t > 1e11) t = Math.floor(t / 1000);
        return {
          time: Number(t),
          open: parseFloat(c.open || c.o || c[1]),
          high: parseFloat(c.high || c.h || c[2]),
          low: parseFloat(c.low || c.l || c[3]),
          close: parseFloat(c.close || c.c || c[4]),
          volume: parseFloat(c.volume || c.v || c[5] || 0)
        };
      }).filter(c => c.time && !isNaN(c.close)).sort((a, b) => a.time - b.time);

      // Deduplicate timestamps strictly for Lightweight Charts
      const deduped = [];
      let lastT = null;
      for (const c of rawCandles) {
        if (c.time !== lastT) {
          deduped.push(c);
          lastT = c.time;
        }
      }

      return deduped;
    } catch (err) {
      console.error(`Failed to fetch candles for ${symbol}@${resolution}:`, err);
      showNotification(`API Notice: ${err.message}`, 'warning');
      return [];
    }
  }

  /**
   * Fetch candles for all selected MTF timeframes (only higher than current active timeframe).
   */
  async function fetchMTFData() {
    const activeMins = parseTfMinutes(state.activeTimeframe);
    // Chart overlays use higher timeframes, while the Python execution model
    // always needs dedicated 4H context and 5M entry candles regardless of the
    // currently selected chart timeframe.
    const higherTfs = state.mtfTimeframes.filter(tf => parseTfMinutes(tf) > activeMins);
    const requiredExecutionTfs = ['4h', '15m', '5m', '3m', '1m'];
    const fetchTfs = [...new Set([...higherTfs, ...requiredExecutionTfs])];
    const promises = fetchTfs.map(async tf => {
      if (!state.candlesByTF[tf] || state.candlesByTF[tf].length === 0) {
        const candles = await fetchCandles(state.symbol, tf, 500);
        state.candlesByTF[tf] = candles;
      }
    });
    await Promise.all(promises);
  }

  /**
   * Fetch ticker data for live price, 24h high/low/volume.
   */
  async function fetchTicker() {
    try {
      const targetUrl = `${state.settings.apiUrl}/v2/tickers/${state.symbol}`;
      const proxyUrl = `/api/proxy?url=${encodeURIComponent(targetUrl)}`;
      let resp = null;
      try {
        resp = await fetch(proxyUrl);
      } catch (e) {}
      if (!resp || !resp.ok) {
        resp = await fetch(targetUrl);
      }
      if (!resp.ok) return null;
      const json = await resp.json();
      return json.result || null;
    } catch (err) {
      console.warn('Ticker fetch failed:', err);
      return null;
    }
  }


  // ═══════════════════════════════════════════════════════════
  // WEBSOCKET (Live Data)
  // ═══════════════════════════════════════════════════════════

  function connectWebSocket() {
    if (state.ws) {
      try { state.ws.close(); } catch (e) {}
      state.ws = null;
    }
    if (state.wsPingInterval) {
      clearInterval(state.wsPingInterval);
      state.wsPingInterval = null;
    }

    try {
      state.ws = new WebSocket(state.settings.wsUrl);

      state.ws.onopen = () => {
        console.log('WebSocket connected to', state.settings.wsUrl);
        state.lastWsOpenAt = Date.now();
        state.lastWsTickAt = 0;
        setConnectionStatus(true);

        const tfKey = (state.activeTimeframe || '15m').toLowerCase();
        const res = RESOLUTION_MAP[tfKey] || tfKey;

        const feedSym = getFeedSymbol(state.symbol);

        // Subscribe to candlestick & ticker channels
        const payload = {
          type: 'subscribe',
          payload: {
            channels: [
              { name: `candlestick_${res}`, symbols: [feedSym] },
              { name: 'v2/ticker', symbols: [state.symbol] },
            ]
          }
        };
        state.ws.send(JSON.stringify(payload));

        // Heartbeat keepalive every 25s (Delta drops connection if idle for 60s)
        state.wsPingInterval = setInterval(() => {
          if (state.ws && state.ws.readyState === WebSocket.OPEN) {
            state.ws.send(JSON.stringify({ type: 'ping' }));
          }
        }, 25000);
      };

      state.ws.onmessage = (event) => {
        try {
          const data = JSON.parse(event.data);
          handleWSMessage(data);
        } catch (e) {
          // Non-JSON message, ignore
        }
      };

      state.ws.onclose = () => {
        console.log('WebSocket disconnected');
        setConnectionStatus(false);
        if (state.wsPingInterval) {
          clearInterval(state.wsPingInterval);
          state.wsPingInterval = null;
        }
        // Auto-reconnect after 4s
        if (!state.wsReconnectTimer) {
          state.wsReconnectTimer = setTimeout(() => {
            state.wsReconnectTimer = null;
            connectWebSocket();
          }, 4000);
        }
      };

      state.ws.onerror = (err) => {
        console.warn('WebSocket error:', err);
        setConnectionStatus(false);
      };

    } catch (e) {
      console.warn('WebSocket connection failed:', e);
      setConnectionStatus(false);
    }
  }

  function handleWSMessage(data) {
    if (!data) return;

    // 1. Candlestick feed (type e.g. "candlestick_15m", "candlestick_1m", or channel includes candlestick)
    const isCandle = (typeof data.type === 'string' && data.type.startsWith('candlestick')) ||
                     (typeof data.channel === 'string' && data.channel.includes('candlestick')) ||
                     data.candle_start_time !== undefined ||
                     data.cst !== undefined;

    if (isCandle) {
      const expectedFeedSym = getFeedSymbol(state.symbol);
      if (data.symbol && data.symbol !== expectedFeedSym && data.symbol !== state.symbol) return;
      const candle = data.candle || data;
      const rawOpen = candle.open !== undefined ? candle.open : candle.o;
      const rawClose = candle.close !== undefined ? candle.close : candle.c;

      if (rawOpen !== undefined && rawClose !== undefined) {
        const rawTime = candle.candle_start_time || candle.cst || candle.time || candle.t || candle.timestamp;
        let timeInSec = null;
        if (rawTime) {
          const num = Number(rawTime);
          if (num > 1e14) timeInSec = Math.floor(num / 1000000); // Microseconds to seconds
          else if (num > 1e11) timeInSec = Math.floor(num / 1000); // Milliseconds to seconds
          else timeInSec = Math.floor(num);
        }

        const newCandle = {
          time: timeInSec,
          open: parseFloat(rawOpen),
          high: parseFloat(candle.high !== undefined ? candle.high : (candle.h !== undefined ? candle.h : Math.max(rawOpen, rawClose))),
          low: parseFloat(candle.low !== undefined ? candle.low : (candle.l !== undefined ? candle.l : Math.min(rawOpen, rawClose))),
          close: parseFloat(rawClose),
          volume: parseFloat(candle.volume || candle.v || 0)
        };
        updateLiveCandle(newCandle);
        state.lastWsTickAt = Date.now();
      }
    }

    // 2. Ticker feed (real-time mark/last price ticks — skip if already handled as candlestick)
    const isTicker = !isCandle && (
      data.type === 'ticker' ||
      data.type === 'v2/ticker' ||
      data.channel === 'v2/ticker' ||
      data.channel === 'ticker' ||
      (data.symbol && (data.mark_price || data.last_price || data.close))
    );

    if (isTicker) {
      const tickerObj = data.ticker || data;
      if (tickerObj.symbol && tickerObj.symbol !== state.symbol) return;
      applyTicker24hStats(tickerObj);
      updateTickerStats(tickerObj);
      const price = getTickerPrice(tickerObj);
      if (price > 0) {
        state.lastWsTickAt = Date.now();
        updatePriceDisplay(price, state.lastPrice);
        state.lastPrice = price;

        // Keep active forming candle updated using Delta server timestamp when available
        if (state.candles && state.candles.length > 0 && candleSeries) {
          const tfSec = (parseTfMinutes(state.activeTimeframe) || 15) * 60;
          let srvSec = Math.floor(Date.now() / 1000);
          if (tickerObj.timestamp) {
            const num = Number(tickerObj.timestamp);
            srvSec = num > 1e14 ? Math.floor(num / 1e6) : (num > 1e11 ? Math.floor(num / 1e3) : Math.floor(num));
          }
          const bucketTime = Math.floor(srvSec / tfSec) * tfSec;
          const lastCandle = state.candles[state.candles.length - 1];

          if (lastCandle && bucketTime === lastCandle.time) {
            lastCandle.close = price;
            if (price > lastCandle.high) lastCandle.high = price;
            if (price < lastCandle.low) lastCandle.low = price;
            candleSeries.update({
              time: lastCandle.time,
              open: lastCandle.open,
              high: lastCandle.high,
              low: lastCandle.low,
              close: lastCandle.close
            });
          } else if (lastCandle && bucketTime > lastCandle.time) {
            const newBar = {
              time: bucketTime,
              open: lastCandle.close,
              high: Math.max(lastCandle.close, price),
              low: Math.min(lastCandle.close, price),
              close: price,
              volume: 0
            };
            state.candles.push(newBar);
            candleSeries.update(newBar);
          }

          const lastUpEl = document.getElementById('statusLastUpdate');
          if (lastUpEl) lastUpEl.textContent = `Last update: ${new Date().toLocaleTimeString()}`;
        }
      }
    }
  }

  function updateLiveCandle(candle) {
    if (!candleSeries || !candle.time) return;

    if (!state.candles || state.candles.length === 0) {
      state.candles = [candle];
      candleSeries.update(candle);
      return;
    }

    const lastCandle = state.candles[state.candles.length - 1];
    if (candle.time === lastCandle.time) {
      state.candles[state.candles.length - 1] = candle;
      candleSeries.update(candle);
    } else if (candle.time > lastCandle.time) {
      state.candles.push(candle);
      candleSeries.update(candle);
    } else {
      // Ignore stale/out-of-order candle messages so latest candle is never corrupted
      return;
    }

    if (volumeSeries && candle.volume) {
      volumeSeries.update({
        time: candle.time,
        value: candle.volume,
        color: candle.close >= candle.open ? 'rgba(0,230,118,0.2)' : 'rgba(255,82,82,0.2)'
      });
    }

    updatePriceDisplay(candle.close, state.lastPrice);
    state.lastPrice = candle.close;

    const lastUpEl = document.getElementById('statusLastUpdate');
    if (lastUpEl) lastUpEl.textContent = `Last update: ${new Date().toLocaleTimeString()}`;
  }


  // ═══════════════════════════════════════════════════════════
  // CHART RENDERING — OVERLAYS
  // ═══════════════════════════════════════════════════════════

  function clearOverlays() {
    // Remove any remaining chart series
    Object.values(state.chartSeries).forEach(seriesArr => {
      if (Array.isArray(seriesArr)) {
        seriesArr.forEach(s => { try { chart.removeSeries(s); } catch(e) {} });
      } else {
        try { chart.removeSeries(seriesArr); } catch(e) {}
      }
    });
    state.chartSeries = {};

    // Remove annotated price lines
    if (candleSeries && state.priceLines) {
      state.priceLines.forEach(pl => {
        try { candleSeries.removePriceLine(pl); } catch(e) {}
      });
    }
    state.priceLines = [];

    // Clear markers
    if (candleSeries) {
      candleSeries.setMarkers([]);
    }

    // Trigger overlay redraw
    scheduleOverlayRedraw();
  }

  function renderOverlays(analysis) {
    if (!analysis || !chart) return;
    clearOverlays();

    // 1. ICT overlays (OTE and Premium/Discount if toggled)
    if (state.activeAnalysis.ict && analysis.ict) {
      renderOTE(analysis.ict.ote);
      renderPremiumDiscount(analysis.ict.premiumDiscount);
    }

    // 2. Standard Deviation chart overlay is rendered on canvas via AOX Manipulation-Leg SD in drawSMCOverlay
    //    (statistical rolling ±1σ/±2σ values remain in the Std Deviation side panel card)

    // 3. MSNR regression channel (if toggled)
    if (state.activeAnalysis.msnr && analysis.msnr?.series) {
      renderMSNRChannel(analysis.msnr);
    }

    // 4. Redraw high-performance clean canvas overlay (OBs, Breakers, FVGs, BOS/CHoCH, Execution Plan)
    scheduleOverlayRedraw();
  }

  /**
   * High-Performance Canvas Overlay: TradingView Smart Money Concepts style.
   * Renders shaded rectangular zones with timeframe pills on right edge,
   * and localized horizontal BOS / CHoCH lines with end ticks and centered labels.
   */
  function drawSMCOverlay() {
    if (!overlayCanvas || !overlayCtx || !chart || !candleSeries) return;
    const dpr = window.devicePixelRatio || 1;
    const width = overlayCanvas.width / dpr;
    const height = overlayCanvas.height / dpr;

    overlayCtx.save();
    overlayCtx.scale(dpr, dpr);
    overlayCtx.clearRect(0, 0, width, height);

    const analysis = state.analysis;
    if (!analysis || !state.candles || state.candles.length === 0) {
      overlayCtx.restore();
      return;
    }

    const plotWidth = Math.max(100, (chart.timeScale().width ? chart.timeScale().width() : width - 65));

    // Helper: Format readable timeframe badge text (e.g. "15m OB", "1H OB", "4H Breaker", "15m FVG")
    function formatTfBadge(tf, type) {
      let t = (tf || state.activeTimeframe || '15m').toString().trim();
      if (/[hdw]$/i.test(t)) {
        t = t.toUpperCase();
      } else {
        t = t.toLowerCase();
      }
      return `${t} ${type}`;
    }

    // Helper: Draw crisp, dynamically measured zone pill badge
    function drawZoneBadge(text, rightX, centerY, boxHeight, bgColor, textColor = '#ffffff') {
      overlayCtx.save();
      overlayCtx.font = '600 10px -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif';
      const textW = overlayCtx.measureText(text).width;
      const badgeW = Math.round(textW + 12);
      const badgeH = Math.max(14, Math.min(18, boxHeight));
      const badgeX = Math.round(rightX - badgeW);
      const badgeY = Math.round(centerY - badgeH / 2);

      // Rounded pill background
      const r = 3;
      overlayCtx.beginPath();
      overlayCtx.moveTo(badgeX + r, badgeY);
      overlayCtx.lineTo(badgeX + badgeW - r, badgeY);
      overlayCtx.quadraticCurveTo(badgeX + badgeW, badgeY, badgeX + badgeW, badgeY + r);
      overlayCtx.lineTo(badgeX + badgeW, badgeY + badgeH - r);
      overlayCtx.quadraticCurveTo(badgeX + badgeW, badgeY + badgeH, badgeX + badgeW - r, badgeY + badgeH);
      overlayCtx.lineTo(badgeX + r, badgeY + badgeH);
      overlayCtx.quadraticCurveTo(badgeX, badgeY + badgeH, badgeX, badgeY + badgeH - r);
      overlayCtx.lineTo(badgeX, badgeY + r);
      overlayCtx.quadraticCurveTo(badgeX, badgeY, badgeX + r, badgeY);
      overlayCtx.closePath();

      overlayCtx.fillStyle = bgColor;
      overlayCtx.fill();

      // Subtle border for sharp contrast
      overlayCtx.strokeStyle = 'rgba(255, 255, 255, 0.22)';
      overlayCtx.lineWidth = 1;
      overlayCtx.stroke();

      // Centered label text
      overlayCtx.fillStyle = textColor;
      overlayCtx.textAlign = 'center';
      overlayCtx.textBaseline = 'middle';
      overlayCtx.fillText(text, badgeX + badgeW / 2, badgeY + badgeH / 2);
      overlayCtx.restore();
    }

    const currentPrice = state.lastPrice || (state.candles.length ? state.candles[state.candles.length - 1].close : 0);

    const TF_TO_MINUTES = {
      '1m': 1, '3m': 3, '5m': 5, '15m': 15, '30m': 30,
      '1h': 60, '2h': 120, '4h': 240, '6h': 360, '12h': 720,
      '1d': 1440, '1w': 10080
    };

    function parseTfMinutes(tf) {
      if (!tf) return 0;
      return TF_TO_MINUTES[tf.toString().toLowerCase().trim()] || 0;
    }

    // 0. Draw ICT Kill Zone session bands (UTC intraday windows on <= 1H charts)
    const activeTfMins = parseTfMinutes(state.activeTimeframe);
    if (state.activeAnalysis.ict && activeTfMins > 0 && activeTfMins <= 60 && state.candles.length > 2) {
      const KILL_ZONES = [
        { tag: 'ASIA', startMin: 0, endMin: 240, fill: 'rgba(124, 77, 255, 0.055)', stroke: 'rgba(124, 77, 255, 0.22)', text: 'rgba(179, 136, 255, 0.72)' },
        { tag: 'LDN', startMin: 420, endMin: 600, fill: 'rgba(0, 229, 255, 0.055)', stroke: 'rgba(0, 229, 255, 0.22)', text: 'rgba(0, 229, 255, 0.75)' },
        { tag: 'NY', startMin: 720, endMin: 900, fill: 'rgba(0, 230, 118, 0.055)', stroke: 'rgba(0, 230, 118, 0.22)', text: 'rgba(0, 230, 118, 0.75)' },
        { tag: 'LC', startMin: 900, endMin: 1020, fill: 'rgba(255, 179, 0, 0.05)', stroke: 'rgba(255, 179, 0, 0.22)', text: 'rgba(255, 193, 7, 0.72)' }
      ];

      const segments = [];
      let curSeg = null;
      const startIdx = Math.max(0, state.candles.length - 400);
      for (let i = startIdx; i < state.candles.length; i++) {
        const c = state.candles[i];
        const d = new Date(c.time * 1000);
        const mins = d.getUTCHours() * 60 + d.getUTCMinutes();
        const kz = KILL_ZONES.find(k => mins >= k.startMin && mins < k.endMin) || null;
        if (!kz) {
          curSeg = null;
          continue;
        }
        const dayKey = `${d.getUTCFullYear()}-${d.getUTCMonth()}-${d.getUTCDate()}-${kz.tag}`;
        if (!curSeg || curSeg.key !== dayKey) {
          curSeg = { key: dayKey, kz, startTime: c.time, endTime: c.time };
          segments.push(curSeg);
        } else {
          curSeg.endTime = c.time;
        }
      }

      // Estimate candle pixel width for clean session edges
      const lastC = state.candles[state.candles.length - 1];
      const prevC = state.candles[state.candles.length - 2];
      const xLast = getXCoordinate(lastC.time);
      const xPrev = getXCoordinate(prevC.time);
      const barPx = (xLast !== null && xPrev !== null && Math.abs(xLast - xPrev) > 1) ? Math.abs(xLast - xPrev) : 6;

      overlayCtx.save();
      overlayCtx.beginPath();
      overlayCtx.rect(0, 0, plotWidth, height);
      overlayCtx.clip();

      segments.forEach(seg => {
        const x1Raw = getXCoordinate(seg.startTime);
        const x2Raw = getXCoordinate(seg.endTime);
        if (x1Raw === null || x2Raw === null) return;
        const x1 = x1Raw - barPx * 0.5;
        const x2 = x2Raw + barPx * 0.5;
        if (x2 <= 0 || x1 >= plotWidth) return;

        const drawX = Math.max(0, x1);
        const drawEnd = Math.min(plotWidth, x2);
        const boxW = drawEnd - drawX;
        if (boxW < 2) return;

        overlayCtx.fillStyle = seg.kz.fill;
        overlayCtx.fillRect(drawX, 0, boxW, height);

        if (x1 >= 0 && x1 <= plotWidth) {
          overlayCtx.save();
          overlayCtx.setLineDash([3, 3]);
          overlayCtx.strokeStyle = seg.kz.stroke;
          overlayCtx.lineWidth = 1;
          overlayCtx.beginPath();
          overlayCtx.moveTo(x1, 0);
          overlayCtx.lineTo(x1, height);
          overlayCtx.stroke();
          overlayCtx.restore();
        }

        if (boxW >= 26) {
          const labelY = drawX < 210 ? 36 : 14;
          overlayCtx.font = '600 9px Inter, system-ui, sans-serif';
          overlayCtx.fillStyle = seg.kz.text;
          overlayCtx.fillText(seg.kz.tag, drawX + 4, labelY);
        }
      });

      overlayCtx.restore();
    }

    // Smart Multi-Timeframe & Spatial Zone Selector:
    // Ensures both Demand (below price) and Supply (above price) are always visible across historical & current ranges,
    // prioritizing Higher Timeframe macro zones and removing micro duplicates.
    // STRICT RULE: Lower timeframe zones must NEVER be visible on a higher timeframe chart.
    function selectRelevantZones(allZones, curPrice, maxDemand = 5, maxSupply = 5, maxHTF = 4) {
      if (!allZones || !allZones.length) return [];

      const activeMins = parseTfMinutes(state.activeTimeframe);
      const htf = [];
      const ctf = [];

      allZones.forEach(z => {
        if (z.broken) return;
        const zoneMins = parseTfMinutes(z.tf);

        // Discard any zone from a lower timeframe than the active chart
        if (zoneMins > 0 && activeMins > 0 && zoneMins < activeMins) {
          return;
        }

        const isHigher = zoneMins > activeMins || (z.isHTF && (zoneMins === 0 || zoneMins >= activeMins));
        if (isHigher) {
          htf.push(z);
        } else {
          ctf.push(z);
        }
      });

      // Deduplicate micro-overlapping zones of same timeframe and type
      function dedupe(list) {
        const out = [];
        list.forEach(z => {
          const zMid = (z.high + z.low) / 2;
          const isDupe = out.some(ex => {
            const exMid = (ex.high + ex.low) / 2;
            const diffPct = Math.abs(zMid - exMid) / Math.max(zMid, 1);
            return diffPct < 0.003 && ex.type === z.type && ex.tf === z.tf;
          });
          if (!isDupe) out.push(z);
        });
        return out;
      }

      const isDemandZone = (z) => (z.type || '').includes('bullish') && ((z.high + z.low) / 2 <= curPrice * 1.003);
      const isSupplyZone = (z) => (z.type || '').includes('bearish') && ((z.high + z.low) / 2 >= curPrice * 0.997);

      // HTF: nearest demand below price and nearest supply above price
      const htfDemand = htf.filter(isDemandZone)
                           .sort((a, b) => Math.abs(curPrice - (a.high + a.low) / 2) - Math.abs(curPrice - (b.high + b.low) / 2))
                           .slice(0, Math.ceil(maxHTF / 2));

      const htfSupply = htf.filter(isSupplyZone)
                           .sort((a, b) => Math.abs(curPrice - (a.high + a.low) / 2) - Math.abs(curPrice - (b.high + b.low) / 2))
                           .slice(0, Math.ceil(maxHTF / 2));

      // Current TF: deduplicate first, then find nearest historical demand and supply
      const cleanCTF = dedupe(ctf);

      // Demand zones below current price
      const ctfDemand = cleanCTF.filter(isDemandZone)
                                .sort((a, b) => Math.abs(curPrice - (a.high + a.low) / 2) - Math.abs(curPrice - (b.high + b.low) / 2))
                                .slice(0, maxDemand);

      // Supply zones above current price
      const ctfSupply = cleanCTF.filter(isSupplyZone)
                                .sort((a, b) => Math.abs(curPrice - (a.high + a.low) / 2) - Math.abs(curPrice - (b.high + b.low) / 2))
                                .slice(0, maxSupply);

      return [...htfDemand, ...htfSupply, ...ctfDemand, ...ctfSupply];
    }

    // Smart Liquidity Pool Selector:
    // Selects nearest Buy-Side Liquidity (above price) and Sell-Side Liquidity (below price),
    // strictly omitting lower timeframe pools when on higher timeframes.
    // Uses percentage-based threshold (0.10%) to merge overlapping micro/macro levels universally across BTC, Gold, ETH, etc.
    function selectRelevantLiquidity(allPools, curPrice, maxAbove = 3, maxBelow = 3, maxHTF = 3) {
      if (!allPools || !allPools.length) return [];

      const activeMins = parseTfMinutes(state.activeTimeframe);
      const htf = [];
      const ctf = [];

      allPools.forEach(p => {
        const poolMins = parseTfMinutes(p.tf);

        // Lower timeframe liquidity must NEVER be visible when on a higher timeframe chart
        if (poolMins > 0 && activeMins > 0 && poolMins < activeMins) {
          return;
        }

        const isHigher = poolMins > activeMins || (p.isHTF && (poolMins === 0 || poolMins >= activeMins));
        if (isHigher) {
          htf.push(p);
        } else {
          ctf.push(p);
        }
      });

      // Relative percentage threshold for merging: 0.10% (0.0010)
      // Scales dynamically for any asset: BTC (~$75), Gold (~$2.60), ETH (~$3), SOL (~$0.18)
      const REL_TOLERANCE = 0.0010;

      // Deduplicate pools that are within relative percentage difference on same TF
      function dedupePools(list) {
        const out = [];
        list.forEach(p => {
          const isDupe = out.some(ex => {
            const diffPct = Math.abs(p.price - ex.price) / Math.max(p.price, 1);
            return diffPct < REL_TOLERANCE && ex.type === p.type && (ex.tf || '') === (p.tf || '');
          });
          if (!isDupe) out.push(p);
        });
        return out;
      }

      const cleanHTF = dedupePools(htf);
      const cleanCTF = dedupePools(ctf);
      const isBSLPool = (p) => (p.type === 'buy_side' || p.type === 'BSL') && p.price >= curPrice && !p.swept;
      const isSSLPool = (p) => (p.type === 'sell_side' || p.type === 'SSL') && p.price <= curPrice && !p.swept;

      // Select active HTF pools (BSL above price, SSL below price)
      const htfBSL = cleanHTF.filter(isBSLPool)
                             .sort((a, b) => Math.abs(curPrice - a.price) - Math.abs(curPrice - b.price))
                             .slice(0, Math.ceil(maxHTF / 2));
      const htfSSL = cleanHTF.filter(isSSLPool)
                             .sort((a, b) => Math.abs(curPrice - a.price) - Math.abs(curPrice - b.price))
                             .slice(0, Math.ceil(maxHTF / 2));

      const selectedHTF = [...htfBSL, ...htfSSL];

      // Cross-timeframe deduplication: If a CTF level is within REL_TOLERANCE of an HTF level,
      // the Higher Timeframe anchor takes precedence, removing redundant stacked lines.
      const candidateCTF_BSL = cleanCTF.filter(isBSLPool)
                                        .filter(cp => !selectedHTF.some(hp => Math.abs(cp.price - hp.price) / Math.max(cp.price, 1) < REL_TOLERANCE && hp.type === cp.type))
                                        .sort((a, b) => Math.abs(curPrice - a.price) - Math.abs(curPrice - b.price))
                                        .slice(0, maxAbove);

      const candidateCTF_SSL = cleanCTF.filter(isSSLPool)
                                        .filter(cp => !selectedHTF.some(hp => Math.abs(cp.price - hp.price) / Math.max(cp.price, 1) < REL_TOLERANCE && hp.type === cp.type))
                                        .sort((a, b) => Math.abs(curPrice - a.price) - Math.abs(curPrice - b.price))
                                        .slice(0, maxBelow);

      const activeList = [...selectedHTF, ...candidateCTF_BSL, ...candidateCTF_SSL];

      // Ensure ultimate visible range extremes (highest unswept swing high and lowest unswept swing low) are present
      const recentCandles = (state.candles || []).slice(-180);
      const visHigh = recentCandles.length ? Math.max(...recentCandles.map(c => c.high)) : curPrice * 1.02;
      const visLow = recentCandles.length ? Math.min(...recentCandles.map(c => c.low)) : curPrice * 0.98;

      const allActiveCandles = cleanHTF.concat(cleanCTF);
      const macroHigh = allActiveCandles.filter(p => isBSLPool(p) && p.price <= visHigh * 1.005)
                                        .sort((a, b) => b.price - a.price)[0];
      if (macroHigh && !activeList.some(p => Math.abs(p.price - macroHigh.price) / Math.max(p.price, 1) < REL_TOLERANCE)) {
        activeList.push(macroHigh);
      }

      const macroLow = allActiveCandles.filter(p => isSSLPool(p) && p.price >= visLow * 0.995)
                                       .sort((a, b) => a.price - b.price)[0];
      if (macroLow && !activeList.some(p => Math.abs(p.price - macroLow.price) / Math.max(p.price, 1) < REL_TOLERANCE)) {
        activeList.push(macroLow);
      }

      return activeList;
    }

    // Smart Malaysian Support & Resistance (MSNR) Key Levels Selector:
    // Selects nearest Fresh/Tested A-Shape Resistance and V-Shape Support,
    // prioritizing Fresh levels, omitting lower timeframes on higher charts,
    // and merging overlaps using relative tolerance.
    function selectRelevantMSNR(allLevels, curPrice, maxRes = 3, maxSup = 3, maxHTF = 3) {
      if (!allLevels || !allLevels.length) return [];

      const activeMins = parseTfMinutes(state.activeTimeframe);
      const htf = [];
      const ctf = [];

      allLevels.forEach(lvl => {
        if (lvl.broken) return;
        const lvlMins = parseTfMinutes(lvl.tf);

        // Lower timeframe MSNR must NEVER be visible when on higher timeframe chart
        if (lvlMins > 0 && activeMins > 0 && lvlMins < activeMins) {
          return;
        }

        const isHigher = lvlMins > activeMins || (lvl.isHTF && (lvlMins === 0 || lvlMins >= activeMins));
        if (isHigher) {
          htf.push(lvl);
        } else {
          ctf.push(lvl);
        }
      });

      const REL_TOLERANCE = 0.0010;
      const isResType = (lvl) => (lvl.type || '').includes('RESISTANCE') || lvl.type === 'SBR';
      const isSupType = (lvl) => (lvl.type || '').includes('SUPPORT') || lvl.type === 'RBS';

      // Sort HTF highest timeframe first (1d -> 4h -> 1h), and Fresh before Tested
      htf.sort((a, b) => {
        const tfDiff = parseTfMinutes(b.tf) - parseTfMinutes(a.tf);
        if (tfDiff !== 0) return tfDiff;
        if (a.status === 'FRESH' && b.status !== 'FRESH') return -1;
        if (b.status === 'FRESH' && a.status !== 'FRESH') return 1;
        return 0;
      });

      function dedupeMSNR(list) {
        const out = [];
        list.forEach(lvl => {
          const isDupe = out.some(ex => {
            const diffPct = Math.abs(lvl.price - ex.price) / Math.max(lvl.price, 1);
            return diffPct < REL_TOLERANCE && isResType(ex) === isResType(lvl);
          });
          if (!isDupe) out.push(lvl);
        });
        return out;
      }

      const cleanHTF = dedupeMSNR(htf);
      const cleanCTF = dedupeMSNR(ctf);

      // HTF Res (above price) and Sup (below price, including active support zones slightly above wick)
      const htfRes = cleanHTF.filter(lvl => isResType(lvl) && lvl.price >= curPrice * 0.9985)
                             .sort((a, b) => Math.abs(curPrice - a.price) - Math.abs(curPrice - b.price))
                             .slice(0, Math.ceil(maxHTF / 2));
      const htfSup = cleanHTF.filter(lvl => isSupType(lvl) && lvl.price <= curPrice * 1.0015)
                             .sort((a, b) => Math.abs(curPrice - a.price) - Math.abs(curPrice - b.price))
                             .slice(0, Math.ceil(maxHTF / 2));

      const selectedHTF = [...htfRes, ...htfSup];

      const candidateCTF_Res = cleanCTF.filter(lvl => isResType(lvl) && lvl.price >= curPrice * 0.9985)
                                       .filter(cp => !selectedHTF.some(hp => isResType(hp) && Math.abs(cp.price - hp.price) / Math.max(cp.price, 1) < REL_TOLERANCE))
                                       .sort((a, b) => Math.abs(curPrice - a.price) - Math.abs(curPrice - b.price))
                                       .slice(0, maxRes);

      const candidateCTF_Sup = cleanCTF.filter(lvl => isSupType(lvl) && lvl.price <= curPrice * 1.0015)
                                       .filter(cp => !selectedHTF.some(hp => isSupType(hp) && Math.abs(cp.price - hp.price) / Math.max(cp.price, 1) < REL_TOLERANCE))
                                       .sort((a, b) => Math.abs(curPrice - a.price) - Math.abs(curPrice - b.price))
                                       .slice(0, maxSup);

      const allActiveRes = [...htfRes, ...candidateCTF_Res];
      const allActiveSup = [...htfSup, ...candidateCTF_Sup];

      // Determine visible candle range so macro ceiling/floor stay on-screen
      const recentCandles = (state.candles || []).slice(-180);
      const visHigh = recentCandles.length ? Math.max(...recentCandles.map(c => c.high)) : curPrice * 1.02;
      const visLow = recentCandles.length ? Math.min(...recentCandles.map(c => c.low)) : curPrice * 0.98;

      // Always guarantee the major visible structural peak (macro ceiling) is plotted
      const macroPeak = cleanHTF.concat(cleanCTF)
                                .filter(lvl => isResType(lvl) && lvl.price >= curPrice && lvl.price <= visHigh * 1.005)
                                .sort((a, b) => b.price - a.price)[0];
      if (macroPeak && !allActiveRes.some(p => Math.abs(p.price - macroPeak.price) / Math.max(p.price, 1) < REL_TOLERANCE)) {
        allActiveRes.push(macroPeak);
      }

      // Always guarantee the major visible structural valley (macro floor) is plotted
      const macroValley = cleanHTF.concat(cleanCTF)
                                  .filter(lvl => isSupType(lvl) && lvl.price <= curPrice && lvl.price >= visLow * 0.995)
                                  .sort((a, b) => a.price - b.price)[0];
      if (macroValley && !allActiveSup.some(p => Math.abs(p.price - macroValley.price) / Math.max(p.price, 1) < REL_TOLERANCE)) {
        allActiveSup.push(macroValley);
      }

      return [...allActiveRes, ...allActiveSup];
    }

    // 1. ORDER BLOCKS (OB) - Multi-Timeframe & Current TF with clear readable badges (e.g. "15m OB", "1H OB")
    if (state.activeAnalysis.smc && analysis.smc) {
      if (state.smcFilters.ob) {
        const allOBs = [
          ...(analysis.smc.mtf?.orderBlocks || []),
          ...(analysis.smc.orderBlocks || [])
        ];

        // Spatially distributed unmitigated blocks across previous & current ranges (Demand below + Supply above + HTF)
        const activeOBs = selectRelevantZones(allOBs, currentPrice, 5, 5, 4);

        activeOBs.forEach(ob => {
          const yTop = getYCoordinate(ob.high);
          const yBot = getYCoordinate(ob.low);
          if (yTop === null || yBot === null) return;

          const y = Math.min(yTop, yBot);
          const h = Math.max(Math.abs(yBot - yTop), 4);

          let x1 = getXCoordinate(ob.time);
          if (x1 === null) x1 = 0;
          x1 = Math.max(0, Math.min(plotWidth - 25, x1));
          const x2 = plotWidth;

          const isBull = ob.type === 'bullish';
          const badgeText = formatTfBadge(ob.tf, 'OB');

          const fillColor = isBull ? 'rgba(16, 185, 129, 0.20)' : 'rgba(244, 63, 94, 0.24)';
          const borderColor = isBull ? 'rgba(16, 185, 129, 0.55)' : 'rgba(244, 63, 94, 0.55)';
          const badgeBg = isBull ? 'rgba(16, 185, 129, 0.92)' : 'rgba(244, 63, 94, 0.92)';

          // Draw shaded box
          overlayCtx.fillStyle = fillColor;
          overlayCtx.fillRect(x1, y, x2 - x1, h);

          // Draw subtle top/bottom borders
          overlayCtx.strokeStyle = borderColor;
          overlayCtx.lineWidth = 1;
          overlayCtx.beginPath();
          overlayCtx.moveTo(x1, y);
          overlayCtx.lineTo(x2, y);
          overlayCtx.moveTo(x1, y + h);
          overlayCtx.lineTo(x2, y + h);
          overlayCtx.stroke();

          // Right-aligned readable badge pill (e.g. "15m OB", "1H OB", "4H OB")
          drawZoneBadge(badgeText, x2, y + h / 2, h, badgeBg);
        });
      }

      // 2. BREAKER BLOCKS - Multi-Timeframe & Current TF with clear readable badges (e.g. "15m Breaker", "1H Breaker")
      if (state.smcFilters.breakers) {
        const allBreakers = [
          ...(analysis.smc.mtf?.breakerBlocks || []),
          ...(analysis.smc.breakerBlocks || [])
        ];
        const activeBreakers = selectRelevantZones(allBreakers, currentPrice, 3, 3, 3);

        activeBreakers.forEach(bb => {
          const yTop = getYCoordinate(bb.high);
          const yBot = getYCoordinate(bb.low);
          if (yTop === null || yBot === null) return;

          const y = Math.min(yTop, yBot);
          const h = Math.max(Math.abs(yBot - yTop), 5);

          let x1 = getXCoordinate(bb.brokenTime || bb.time);
          if (x1 === null) x1 = 0;
          x1 = Math.max(0, Math.min(plotWidth - 40, x1));
          const x2 = plotWidth;

          const badgeText = formatTfBadge(bb.tf, 'Breaker');

          overlayCtx.fillStyle = 'rgba(148, 163, 184, 0.22)';
          overlayCtx.fillRect(x1, y, x2 - x1, h);

          overlayCtx.strokeStyle = 'rgba(148, 163, 184, 0.55)';
          overlayCtx.lineWidth = 1;
          overlayCtx.beginPath();
          overlayCtx.moveTo(x1, y);
          overlayCtx.lineTo(x2, y);
          overlayCtx.moveTo(x1, y + h);
          overlayCtx.lineTo(x2, y + h);
          overlayCtx.stroke();

          // Right-aligned readable badge pill (e.g. "15m Breaker", "1H Breaker")
          drawZoneBadge(badgeText, x2, y + h / 2, h, 'rgba(100, 116, 139, 0.92)');
        });
      }

      // 3. FAIR VALUE GAPS (FVG) - Multi-Timeframe & Current TF with clear readable badges (e.g. "15m FVG", "1H FVG")
      if (state.smcFilters.fvg) {
        const allFVGs = [
          ...(analysis.smc.mtf?.fvg || []),
          ...(analysis.smc.fvg || [])
        ];
        const activeFVGs = selectRelevantZones(allFVGs, currentPrice, 4, 4, 3);

        activeFVGs.forEach(fvg => {
          const yTop = getYCoordinate(fvg.high);
          const yBot = getYCoordinate(fvg.low);
          if (yTop === null || yBot === null) return;

          const y = Math.min(yTop, yBot);
          const h = Math.max(Math.abs(yBot - yTop), 3);

          let x1 = getXCoordinate(fvg.time);
          if (x1 === null) x1 = 0;
          x1 = Math.max(0, Math.min(plotWidth - 25, x1));
          const x2 = plotWidth;

          const isBull = fvg.type === 'bullish';
          const badgeText = formatTfBadge(fvg.tf, 'FVG');
          const badgeBg = isBull ? 'rgba(5, 150, 105, 0.90)' : 'rgba(225, 29, 72, 0.90)';

          overlayCtx.fillStyle = isBull ? 'rgba(16, 185, 129, 0.12)' : 'rgba(244, 63, 94, 0.14)';
          overlayCtx.fillRect(x1, y, x2 - x1, h);

          const midY = y + h / 2;
          overlayCtx.setLineDash([3, 3]);
          overlayCtx.strokeStyle = isBull ? 'rgba(16, 185, 129, 0.45)' : 'rgba(244, 63, 94, 0.45)';
          overlayCtx.lineWidth = 1;
          overlayCtx.beginPath();
          overlayCtx.moveTo(x1, midY);
          overlayCtx.lineTo(x2, midY);
          overlayCtx.stroke();
          overlayCtx.setLineDash([]);

          // Right-aligned readable badge pill (e.g. "15m FVG", "1H FVG")
          drawZoneBadge(badgeText, x2, y + h / 2, h, badgeBg);
        });
      }

      // 4. STRUCTURE BREAKS (BOS & CHoCH) - Localized segments with end ticks & centered text
      if (state.smcFilters.structure && analysis.structure && analysis.structure.events) {
        const events = analysis.structure.events.slice(-12);

        events.forEach(ev => {
          const price = ev.levelPrice || ev.price;
          const y = getYCoordinate(price);
          if (y === null) return;

          let x1 = getXCoordinate(ev.startTime);
          let x2 = getXCoordinate(ev.time);

          if (x1 === null && x2 === null) return;
          if (x1 === null) x1 = 0;
          if (x2 === null) x2 = plotWidth;

          let leftX = Math.min(x1, x2);
          let rightX = Math.max(x1, x2);

          // Clamp cleanly within chart plot area so it never bleeds into price scale
          leftX = Math.max(0, Math.min(plotWidth, leftX));
          rightX = Math.max(0, Math.min(plotWidth, rightX));

          if (rightX - leftX < 8) return;

          const isChoch = ev.type === 'CHoCH';
          const lineColor = isChoch ? '#fbbf24' : '#94a3b8';

          overlayCtx.save();
          overlayCtx.strokeStyle = lineColor;
          overlayCtx.lineWidth = isChoch ? 1.5 : 1.2;
          overlayCtx.beginPath();
          overlayCtx.moveTo(leftX, y);
          overlayCtx.lineTo(rightX, y);

          // Vertical tick at start
          overlayCtx.moveTo(leftX, y - 5);
          overlayCtx.lineTo(leftX, y + 5);

          // Vertical tick at end
          overlayCtx.moveTo(rightX, y - 5);
          overlayCtx.lineTo(rightX, y + 5);
          overlayCtx.stroke();

          // Centered label text above the line
          overlayCtx.font = '600 10px -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif';
          overlayCtx.textAlign = 'center';
          overlayCtx.textBaseline = 'bottom';
          overlayCtx.fillStyle = lineColor;
          overlayCtx.fillText(ev.type, (leftX + rightX) / 2, y - 3);

          overlayCtx.restore();
        });
      }

      // 5. LIQUIDITY LEVELS (BSL & SSL / Equal Highs & Equal Lows)
      if (state.smcFilters.liquidity) {
        const allPools = [
          ...(analysis.smc.mtf?.liquidityPools || []),
          ...(analysis.smc.liquidityPools || [])
        ];

        const activePools = selectRelevantLiquidity(allPools, currentPrice, 3, 3, 3);

        activePools.forEach(pool => {
          const y = getYCoordinate(pool.price);
          if (y === null) return;

          let x1 = getXCoordinate(pool.time);
          if (x1 === null) x1 = Math.max(0, plotWidth - 160);
          x1 = Math.max(0, Math.min(plotWidth - 40, x1));
          const x2 = plotWidth;

          const isBSL = pool.type === 'buy_side' || pool.type === 'BSL';
          const isCluster = (pool.touches || 1) >= 2;
          const tfTag = pool.tf || state.activeTimeframe;

          // Determine label: EQH (Equal Highs) vs BSL, EQL (Equal Lows) vs SSL
          const typeName = isBSL ? (isCluster ? 'EQH' : 'BSL') : (isCluster ? 'EQL' : 'SSL');
          const badgeText = `${formatTfBadge(tfTag, typeName)} $$$`;

          // BSL (Buy Stops above) = Amber / Gold (#f59e0b)
          // SSL (Sell Stops below) = Cyan / Ice (#06b6d4)
          const color = isBSL ? '#f59e0b' : '#06b6d4';
          const badgeBg = isBSL ? 'rgba(217, 119, 6, 0.92)' : 'rgba(8, 145, 178, 0.92)';

          overlayCtx.save();

          // Dashed liquidity line extending across to price scale
          overlayCtx.setLineDash([4, 4]);
          overlayCtx.strokeStyle = color;
          overlayCtx.lineWidth = 1.3;
          overlayCtx.beginPath();
          overlayCtx.moveTo(x1, y);
          overlayCtx.lineTo(x2, y);
          overlayCtx.stroke();

          // Clean circular origin dot at the swing point
          overlayCtx.setLineDash([]);
          overlayCtx.fillStyle = color;
          overlayCtx.beginPath();
          overlayCtx.arc(x1, y, 2.5, 0, Math.PI * 2);
          overlayCtx.fill();

          overlayCtx.restore();

          // Right-aligned readable badge pill with $$$ indicator
          drawZoneBadge(badgeText, x2, y, 16, badgeBg);
        });
      }
    }

    // ═══════════════════════════════════════════════════════════
    // MALAYSIAN SUPPORT & RESISTANCE (MSNR) KEY LEVELS
    // ═══════════════════════════════════════════════════════════
    if (state.activeAnalysis.msnr && analysis.msnr) {
      const allMSNR = [
        ...(analysis.msnr.mtfKeyLevels || []),
        ...(analysis.msnr.keyLevels || [])
      ];

      const activeMSNR = selectRelevantMSNR(allMSNR, currentPrice, 3, 3, 3);

      activeMSNR.forEach(lvl => {
        const yBody = getYCoordinate(lvl.price);
        const yWick = getYCoordinate(lvl.wickPrice);
        if (yBody === null) return;

        let x1 = getXCoordinate(lvl.time);
        if (x1 === null) x1 = Math.max(0, plotWidth - 180);
        x1 = Math.max(0, Math.min(plotWidth - 40, x1));
        const x2 = plotWidth;

        const isRes = lvl.type.includes('RESISTANCE') || lvl.type === 'SBR';
        const isFresh = lvl.status === 'FRESH';
        const tfTag = lvl.tf || state.activeTimeframe;

        let typeShort = 'A-Res';
        if (lvl.type === 'V_SUPPORT') typeShort = 'V-Sup';
        else if (lvl.type === 'RBS') typeShort = 'RBS';
        else if (lvl.type === 'SBR') typeShort = 'SBR';

        const statusTag = isFresh ? 'Fresh' : `${lvl.testCount || 1}x`;
        const badgeText = `${formatTfBadge(tfTag, typeShort)} [${statusTag}]`;

        const lineColor = isRes ? '#c084fc' : '#38bdf8';
        const badgeBg = isFresh
          ? (isRes ? 'rgba(168, 85, 247, 0.95)' : 'rgba(14, 165, 233, 0.95)')
          : (isRes ? 'rgba(107, 33, 168, 0.75)' : 'rgba(3, 105, 161, 0.75)');

        overlayCtx.save();

        // 1. Shaded rejection zone between body level and wick extreme (bounded height & oriented by role)
        if (yWick !== null) {
          const rawH = Math.abs(yWick - yBody);
          const zoneH = Math.min(Math.max(rawH, 3), 14);
          const zoneTop = isRes ? (yBody - zoneH) : yBody;
          overlayCtx.fillStyle = isRes ? 'rgba(168, 85, 247, 0.12)' : 'rgba(56, 189, 248, 0.12)';
          overlayCtx.fillRect(x1, zoneTop, x2 - x1, zoneH);
        }

        // 2. Primary Key Level Line (solid for Fresh, dotted for Tested)
        if (!isFresh) {
          overlayCtx.setLineDash([3, 3]);
        }
        overlayCtx.strokeStyle = lineColor;
        overlayCtx.lineWidth = isFresh ? 1.5 : 1.2;
        overlayCtx.beginPath();
        overlayCtx.moveTo(x1, yBody);
        overlayCtx.lineTo(x2, yBody);
        overlayCtx.stroke();

        // 3. Circular origin dot
        overlayCtx.setLineDash([]);
        overlayCtx.fillStyle = lineColor;
        overlayCtx.beginPath();
        overlayCtx.arc(x1, yBody, 2.5, 0, Math.PI * 2);
        overlayCtx.fill();

        overlayCtx.restore();

        // 4. Right-aligned badge pill
        drawZoneBadge(badgeText, x2, yBody, 16, badgeBg);
      });
    }

    // ═══════════════════════════════════════════════════════════
    // AOX / ICT MANIPULATION-LEG STANDARD DEVIATION PROJECTIONS
    // ═══════════════════════════════════════════════════════════
    if (state.activeAnalysis.sd && analysis.stdDev?.manipulation) {
      const msd = analysis.stdDev.manipulation;
      const lvls = msd.levels || {};
      const hits = msd.hitLevels || {};
      const conf = msd.confluence || {};
      const isBear = msd.direction === 'bearish';

      const yLegHigh = getYCoordinate(msd.legHigh);
      const yLegLow = getYCoordinate(msd.legLow);
      let xStart = getXCoordinate(msd.legStartTime);
      let xEnd = getXCoordinate(msd.legEndTime);
      if (xStart === null) xStart = Math.max(20, plotWidth - 260);
      if (xEnd === null) xEnd = Math.min(plotWidth - 80, xStart + 60);
      if (xEnd <= xStart) xEnd = Math.min(plotWidth - 60, xStart + 36);

      const xLegStart = Math.max(0, Math.min(plotWidth - 50, xStart));
      const xLegEnd = Math.max(xLegStart + 12, Math.min(plotWidth - 30, xEnd));

      overlayCtx.save();
      overlayCtx.beginPath();
      overlayCtx.rect(0, 0, plotWidth, height);
      overlayCtx.clip();

      // 1. Manipulation Leg Box & diagonal swing vector
      if (yLegHigh !== null && yLegLow !== null) {
        const boxTop = Math.min(yLegHigh, yLegLow);
        const boxH = Math.max(Math.abs(yLegLow - yLegHigh), 4);
        overlayCtx.fillStyle = 'rgba(232, 121, 249, 0.08)';
        overlayCtx.fillRect(xLegStart, boxTop, xLegEnd - xLegStart, boxH);

        overlayCtx.save();
        overlayCtx.setLineDash([4, 3]);
        overlayCtx.strokeStyle = 'rgba(232, 121, 249, 0.65)';
        overlayCtx.lineWidth = 1.3;
        overlayCtx.strokeRect(xLegStart, boxTop, xLegEnd - xLegStart, boxH);

        // Diagonal manipulation leg arrow/line (origin -> sweep extreme)
        const yVecStart = isBear ? yLegLow : yLegHigh;
        const yVecEnd = isBear ? yLegHigh : yLegLow;
        overlayCtx.beginPath();
        overlayCtx.moveTo(xLegStart, yVecStart);
        overlayCtx.lineTo(xLegEnd, yVecEnd);
        overlayCtx.stroke();
        overlayCtx.restore();

        // Compact MANIP LEG tag above/below box
        const tagY = Math.max(18, boxTop - 4);
        const legTag = msd.sweptLiquidity ? `MANIP LEG (${msd.mssType} • SWEEP)` : `MANIP LEG (${msd.mssType})`;
        overlayCtx.font = '700 9px Inter, system-ui, sans-serif';
        overlayCtx.fillStyle = 'rgba(240, 171, 252, 0.9)';
        overlayCtx.fillText(legTag, xLegStart + 2, tagY);
      }

      // 2. AOX OTE Sniper Entry Zone inside the Manipulation Leg (0.618 - 0.786)
      if (Array.isArray(msd.sniperOteZone) && msd.sniperOteZone.length === 2) {
        const yOteA = getYCoordinate(msd.sniperOteZone[0]);
        const yOteB = getYCoordinate(msd.sniperOteZone[1]);
        if (yOteA !== null && yOteB !== null) {
          const oTop = Math.min(yOteA, yOteB);
          const oH = Math.max(Math.abs(yOteB - yOteA), 3);
          overlayCtx.fillStyle = 'rgba(232, 121, 249, 0.13)';
          overlayCtx.fillRect(xLegEnd, oTop, Math.min(180, plotWidth - xLegEnd), oH);
          overlayCtx.font = '600 9px Inter, system-ui, sans-serif';
          overlayCtx.fillStyle = 'rgba(240, 171, 252, 0.85)';
          overlayCtx.fillText('AOX OTE', xLegEnd + 6, oTop + Math.min(oH, 12));
        }
      }

      // 3. Shaded -2.0 to -2.5 SD Sweet Spot / Exhaustion Zone
      const ySd20 = getYCoordinate(lvls['-2']);
      const ySd25 = getYCoordinate(lvls['-2.5']);
      if (ySd20 !== null && ySd25 !== null) {
        const ssTop = Math.min(ySd20, ySd25);
        const ssH = Math.max(Math.abs(ySd25 - ySd20), 4);
        overlayCtx.fillStyle = 'rgba(250, 204, 21, 0.10)';
        overlayCtx.fillRect(xLegEnd, ssTop, plotWidth - xLegEnd, ssH);
      }

      // 4. SD Projection Ladder Lines (1.0 SL, 0.0 Break, -1.0, -1.5, -2.0, -2.5, -4.0)
      const sdLines = [
        { key: '1.0', label: '1.0 Leg SL', color: 'rgba(255, 82, 82, 0.5)', dash: [3, 3], width: 1, pill: null },
        { key: '0.0', label: '0.0 Break', color: 'rgba(148, 163, 184, 0.45)', dash: [3, 3], width: 1, pill: null },
        { key: '-1', label: '-1.0 SD', color: 'rgba(192, 132, 252, 0.72)', dash: [5, 3], width: 1.2, pill: 'rgba(126, 34, 206, 0.88)' },
        { key: '-1.5', label: '-1.5 SD', color: 'rgba(167, 139, 250, 0.55)', dash: [3, 4], width: 1, pill: null },
        { key: '-2', label: '-2.0 SD', color: 'rgba(250, 204, 21, 0.92)', dash: [], width: 1.6, pill: 'rgba(202, 138, 4, 0.95)' },
        { key: '-2.5', label: '-2.5 SD', color: 'rgba(250, 204, 21, 0.85)', dash: [5, 3], width: 1.5, pill: 'rgba(161, 98, 7, 0.95)' },
        { key: '-4', label: '-4.0 SD', color: 'rgba(251, 146, 60, 0.72)', dash: [4, 4], width: 1.2, pill: 'rgba(194, 65, 12, 0.88)' }
      ];

      const badgeRequests = [];
      sdLines.forEach(cfg => {
        const val = lvls[cfg.key];
        if (val == null) return;
        const y = getYCoordinate(val);
        if (y === null || y < 8 || y > height - 8) return;

        overlayCtx.save();
        overlayCtx.setLineDash(cfg.dash);
        overlayCtx.strokeStyle = cfg.color;
        overlayCtx.lineWidth = cfg.width;
        overlayCtx.beginPath();
        overlayCtx.moveTo(xLegEnd, y);
        overlayCtx.lineTo(plotWidth, y);
        overlayCtx.stroke();
        overlayCtx.restore();

        // Compact inline label on left start for helper lines (1.0, 0.0, -1.5)
        if (!cfg.pill && plotWidth - xLegEnd > 80) {
          overlayCtx.font = '600 9px Inter, system-ui, sans-serif';
          overlayCtx.fillStyle = cfg.color;
          overlayCtx.fillText(cfg.label, xLegEnd + 6, y - 3);
        }

        if (cfg.pill) {
          const isHit = !!hits[cfg.key];
          const tags = Array.isArray(conf[cfg.key]) && conf[cfg.key].length ? ` [${conf[cfg.key].join('+')}]` : '';
          const txt = `${cfg.label}${isHit ? ' ✓' : ''}${tags}`;
          badgeRequests.push({ txt, y, bg: cfg.pill });
        }
      });

      overlayCtx.restore();

      badgeRequests.forEach(b => {
        drawZoneBadge(b.txt, plotWidth, b.y, 16, b.bg);
      });
    }

    // 5. EXECUTION PLAN (TradingView Position Tool: Green TP & Red Strict-SL Boxes ONLY on confirmed TRIGGERED trades)
    if (analysis.executionPlan && String(analysis.executionPlan.status || '').startsWith('TRIGGERED')) {
      const plan = analysis.executionPlan;
      const isTriggered = true;
      const yEntry = getYCoordinate(plan.entryPrice);
      const yTP = getYCoordinate(plan.takeProfit);
      const ySL = getYCoordinate(plan.stopLoss);

      if (yEntry !== null && yTP !== null && ySL !== null) {
        let x1 = getXCoordinate(plan.triggerTime || plan.timestamp) || Math.max(0, plotWidth - 180);
        x1 = Math.max(0, Math.min(plotWidth - 60, x1));
        const x2 = plotWidth;

        overlayCtx.save();

        // Take Profit Box (Green)
        const tpTop = Math.min(yEntry, yTP);
        const tpH = Math.max(Math.abs(yTP - yEntry), 4);
        overlayCtx.fillStyle = 'rgba(16, 185, 129, 0.16)';
        overlayCtx.fillRect(x1, tpTop, x2 - x1, tpH);
        overlayCtx.strokeStyle = 'rgba(16, 185, 129, 0.7)';
        overlayCtx.strokeRect(x1, tpTop, x2 - x1, tpH);

        // Stop Loss Box (Red)
        const slTop = Math.min(yEntry, ySL);
        const slH = Math.max(Math.abs(ySL - yEntry), 4);
        overlayCtx.fillStyle = 'rgba(239, 68, 68, 0.16)';
        overlayCtx.fillRect(x1, slTop, x2 - x1, slH);
        overlayCtx.strokeStyle = 'rgba(239, 68, 68, 0.7)';
        overlayCtx.strokeRect(x1, slTop, x2 - x1, slH);

        // Labels
        overlayCtx.setLineDash([]);
        overlayCtx.font = '600 10px -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif';
        overlayCtx.fillStyle = '#00e676';
        overlayCtx.textAlign = 'right';
        const tpLbl = `TP (${plan.riskReward || '3.0 R'})`;
        overlayCtx.fillText(tpLbl, x2 - 8, tpTop + 14);

        overlayCtx.fillStyle = '#ff5252';
        overlayCtx.fillText('STRICT SL', x2 - 8, slTop + slH - 4);
        overlayCtx.restore();
      }
    }

    overlayCtx.restore();
  }

  function renderOTE(ote) {
    if (!ote) return;
    const oteSeries = [];

    // Draw the 3 OTE levels (61.8%, 70.5%, 78.6%)
    [
      { val: ote.ote618, label: 'OTE 61.8%', opacity: 0.6 },
      { val: ote.ote705, label: 'OTE 70.5%', opacity: 0.5 },
      { val: ote.ote786, label: 'OTE 78.6%', opacity: 0.4 }
    ].forEach(({ val, label, opacity }) => {
      const line = chart.addLineSeries({
        color: `rgba(118,255,3,${opacity})`,
        lineWidth: 1,
        lineStyle: 2,
        priceLineVisible: false,
        lastValueVisible: true,
        crosshairMarkerVisible: false,
        title: label
      });
      if (state.candles.length > 1) {
        const firstT = state.candles[0].time;
        const end = state.candles[state.candles.length - 1].time;
        const fallbackStart = state.candles[Math.max(0, state.candles.length - 60)].time;
        const start = (ote.anchorTime && ote.anchorTime >= firstT && ote.anchorTime < end) ? ote.anchorTime : fallbackStart;
        line.setData([{ time: start, value: val }, { time: end, value: val }]);
      }
      oteSeries.push(line);
    });
    state.chartSeries.ote = oteSeries;
  }

  function renderPremiumDiscount(pd) {
    if (!pd) return;
    const pdSeries = [];
    const hasCandles = state.candles.length > 1;
    let start = null;
    let end = null;
    if (hasCandles) {
      const firstT = state.candles[0].time;
      end = state.candles[state.candles.length - 1].time;
      const fallbackStart = state.candles[Math.max(0, state.candles.length - 80)].time;
      start = (pd.anchorTime && pd.anchorTime >= firstT && pd.anchorTime < end) ? pd.anchorTime : fallbackStart;
    }

    // Equilibrium line
    const eqLine = chart.addLineSeries({
      color: 'rgba(100,255,218,0.5)',
      lineWidth: 2,
      lineStyle: 1,
      priceLineVisible: false,
      lastValueVisible: true,
      crosshairMarkerVisible: false,
      title: 'EQ (50%)'
    });
    if (hasCandles) {
      eqLine.setData([{ time: start, value: pd.equilibrium }, { time: end, value: pd.equilibrium }]);
    }
    pdSeries.push(eqLine);

    if (pd.rangeHigh != null && pd.rangeLow != null) {
      [
        { val: pd.rangeHigh, label: 'Range High', color: 'rgba(255,82,82,0.35)' },
        { val: pd.rangeLow, label: 'Range Low', color: 'rgba(0,230,118,0.35)' }
      ].forEach(({ val, label, color }) => {
        const boundLine = chart.addLineSeries({
          color,
          lineWidth: 1,
          lineStyle: 3,
          priceLineVisible: false,
          lastValueVisible: false,
          crosshairMarkerVisible: false,
          title: label
        });
        if (hasCandles) {
          boundLine.setData([{ time: start, value: val }, { time: end, value: val }]);
        }
        pdSeries.push(boundLine);
      });
    }

    state.chartSeries.pd = pdSeries;
  }

  function renderMSNRChannel(msnr) {
    if (!msnr?.series) return;
    const msnrSeries = [];

    const channelConfig = [
      { key: 'regression', color: 'rgba(100,255,218,0.8)', width: 2, style: 0, title: 'Regression' },
      { key: 'upper', color: 'rgba(100,255,218,0.3)', width: 1, style: 2, title: 'Reg +2σ' },
      { key: 'lower', color: 'rgba(100,255,218,0.3)', width: 1, style: 2, title: 'Reg -2σ' }
    ];

    channelConfig.forEach(cfg => {
      const data = msnr.series[cfg.key];
      if (!data || !data.length) return;
      const line = chart.addLineSeries({
        color: cfg.color,
        lineWidth: cfg.width,
        lineStyle: cfg.style,
        priceLineVisible: false,
        lastValueVisible: cfg.key === 'regression',
        crosshairMarkerVisible: false,
        title: cfg.title
      });
      line.setData(data);
      msnrSeries.push(line);
    });
    state.chartSeries.msnr = msnrSeries;
  }


  // ═══════════════════════════════════════════════════════════
  // UI UPDATES
  // ═══════════════════════════════════════════════════════════

  function updatePriceDisplay(price, prevPrice) {
    const el = document.getElementById('priceValue');
    const changeEl = document.getElementById('priceChange');
    if (!el) return;

    el.textContent = formatPrice(price);

    let pctChange = null;
    if (state.ticker24hChangePct !== null && !isNaN(state.ticker24hChangePct)) {
      pctChange = state.ticker24hChangePct;
    } else if (state.tickerOpen24h && state.tickerOpen24h > 0) {
      pctChange = ((price - state.tickerOpen24h) / state.tickerOpen24h) * 100;
    } else if (prevPrice && prevPrice > 0) {
      pctChange = ((price - prevPrice) / prevPrice) * 100;
    }

    if (pctChange !== null && changeEl) {
      changeEl.textContent = `${pctChange >= 0 ? '+' : ''}${pctChange.toFixed(2)}%`;
      changeEl.className = `price-change ${pctChange >= 0 ? 'up' : 'down'}`;
    }

    // Instantly close & refresh execution box if live price hits active TP or SL
    const plan = state.analysis?.executionPlan;
    if (plan && String(plan.status || '').startsWith('TRIGGERED') && price > 0) {
      const isLong = plan.setupType === 'LONG';
      const tp = Number(plan.takeProfit);
      const sl = Number(plan.stopLoss);
      const hit = (tp > 0 && sl > 0) && (isLong ? (price >= tp || price <= sl) : (price <= tp || price >= sl));
      const now = Date.now();
      if (hit && !state.isLoading && (!state.lastOutcomeRefreshAt || now - state.lastOutcomeRefreshAt > 5000)) {
        state.lastOutcomeRefreshAt = now;
        runAnalysis();
      }
    }
  }

  function updateTickerStats(ticker) {
    if (!ticker) return;
    const h = document.getElementById('stat24hHigh');
    const l = document.getElementById('stat24hLow');
    const v = document.getElementById('stat24hVol');

    const highVal = state.priceSource === 'mark' ? (ticker.mark_high_24h || ticker.high) : (ticker.high || ticker.mark_high_24h);
    const lowVal = state.priceSource === 'mark' ? (ticker.mark_low_24h || ticker.low) : (ticker.low || ticker.mark_low_24h);

    if (highVal && h) h.textContent = formatPrice(parseFloat(highVal));
    if (lowVal && l) l.textContent = formatPrice(parseFloat(lowVal));
    if (ticker.volume && v) v.textContent = formatVolume(parseFloat(ticker.volume));
  }

  function updateAnalysisPanel(analysis) {
    if (!analysis) return;

    // Market Structure
    const structBadge = document.getElementById('structureBadge');
    if (analysis.structure?.trend) {
      structBadge.textContent = analysis.structure.trend.toUpperCase();
      structBadge.className = `card-badge ${analysis.structure.trend}`;
    }

    const trendHTF = document.getElementById('trendHTF');
    const trendLTF = document.getElementById('trendLTF');
    if (trendHTF) {
      trendHTF.textContent = analysis.structure?.trend?.toUpperCase() || '—';
      trendHTF.className = `struct-value ${analysis.structure?.trend === 'bullish' ? 'up' : 'down'}`;
    }
    if (trendLTF) {
      trendLTF.textContent = analysis.structure?.trend?.toUpperCase() || '—';
      trendLTF.className = `struct-value ${analysis.structure?.trend === 'bullish' ? 'up' : 'down'}`;
    }

    // BOS / CHoCH
    const lastBOS = document.getElementById('lastBOS');
    const lastCHoCH = document.getElementById('lastCHoCH');
    if (analysis.structure?.events) {
      const bosEvents = analysis.structure.events.filter(e => e.type === 'BOS');
      const chochEvents = analysis.structure.events.filter(e => e.type === 'CHoCH');
      if (bosEvents.length > 0 && lastBOS) {
        const last = bosEvents[bosEvents.length - 1];
        lastBOS.textContent = `${last.direction} @ ${formatPrice(last.price)}`;
        lastBOS.className = `struct-value ${last.direction === 'bullish' ? 'up' : 'down'}`;
      }
      if (chochEvents.length > 0 && lastCHoCH) {
        const last = chochEvents[chochEvents.length - 1];
        lastCHoCH.textContent = `${last.direction} @ ${formatPrice(last.price)}`;
        lastCHoCH.className = `struct-value ${last.direction === 'bullish' ? 'up' : 'down'}`;
      }
    }

    // Institutional Execution Model Card (SL / TP)
    if (analysis.executionPlan) {
      const p = analysis.executionPlan;
      const isTriggered = String(p.status || '').startsWith('TRIGGERED');
      const isWaiting = p.status === 'WAITING_LTF_CONFIRM';
      const isLimit = p.status === 'DAILY_LIMIT_REACHED';
      const isCooldown = p.status === 'COOLDOWN_ACTIVE';

      const typeEl = document.getElementById('planType');
      if (typeEl) {
        if (isLimit) {
          typeEl.textContent = '2/2 TRADES DONE';
          typeEl.style.color = 'var(--text-muted)';
        } else if (isCooldown) {
          typeEl.textContent = 'COOLDOWN';
          typeEl.style.color = '#f59e0b';
        } else {
          typeEl.textContent = `${p.setupType} SETUP`;
          typeEl.style.color = p.setupType === 'LONG' ? 'var(--candle-up)' : 'var(--candle-down)';
        }
      }
      setText('planRR', p.riskReward || '—');
      setText('planZone', p.htfZone || 'HTF POI');
      setText('planTrigger', p.ltfTrigger || '—');
      setText('planEntry', (isTriggered && p.entryPrice > 0) ? formatPrice(p.entryPrice) : (isLimit ? '—' : `~${formatPrice(p.entryPrice)}`));
      setText('planSL', (isTriggered && p.stopLoss > 0) ? formatPrice(p.stopLoss) : (isLimit ? '—' : `~${formatPrice(p.stopLoss)}`));
      setText('planTP', (isTriggered && p.takeProfit > 0) ? formatPrice(p.takeProfit) : (isLimit ? '—' : `~${formatPrice(p.takeProfit)}`));
      setText('planRationale', p.rationale || '—');

      const badge = document.getElementById('planBadge');
      if (badge) {
        if (isLimit) {
          badge.textContent = '2/2 DONE';
          badge.className = 'card-badge plan';
        } else if (isCooldown) {
          badge.textContent = 'COOLDOWN';
          badge.className = 'card-badge plan';
        } else if (isTriggered) {
          badge.textContent = 'TRIGGERED ✓';
          badge.className = 'card-badge plan active';
        } else if (isWaiting) {
          badge.textContent = 'STALKING';
          badge.className = 'card-badge plan';
        } else {
          badge.textContent = 'MONITORING';
          badge.className = 'card-badge plan';
        }
      }
    } else {
      setText('planType', 'SCANNING POI…');
      setText('planRR', '—');
      setText('planZone', 'No active zone touch');
      setText('planTrigger', '—');
      setText('planEntry', '—');
      setText('planSL', '—');
      setText('planTP', '—');
      setText('planRationale', 'Monitoring 4H / 1H / 15m institutional zones for LTF (1m) CHoCH confirmation.');
      const badge = document.getElementById('planBadge');
      if (badge) {
        badge.textContent = 'Waiting Setup';
        badge.className = 'card-badge plan';
      }
    }

    // SMC details
    const obDetail = document.getElementById('obDetail');
    const breakerDetail = document.getElementById('breakerDetail');
    const fvgDetail = document.getElementById('fvgDetail');
    const liqDetail = document.getElementById('liqDetail');

    if (analysis.smc) {
      if (obDetail) {
        const obs = analysis.smc.orderBlocks || [];
        const bullOB = obs.filter(o => o.type === 'bullish').length;
        const bearOB = obs.filter(o => o.type === 'bearish').length;
        const mtfCount = (analysis.smc.mtf?.orderBlocks || []).length;
        obDetail.textContent = `${bullOB} Bull, ${bearOB} Bear (${mtfCount} MTF)`;
      }
      if (breakerDetail) {
        const breakers = analysis.smc.breakerBlocks || [];
        const bull = breakers.filter(b => b.type.includes('bullish')).length;
        const bear = breakers.filter(b => b.type.includes('bearish')).length;
        breakerDetail.textContent = `${bull} Bull, ${bear} Bear active`;
      }
      if (fvgDetail) {
        const bullFVG = analysis.smc.fvg.filter(f => f.type === 'bullish').length;
        const bearFVG = analysis.smc.fvg.filter(f => f.type === 'bearish').length;
        fvgDetail.textContent = `${bullFVG} Bullish, ${bearFVG} Bearish unfilled`;
      }
      if (liqDetail) {
        const ssl = analysis.smc.liquidityPools.filter(p => p.type === 'sell_side').length;
        const bsl = analysis.smc.liquidityPools.filter(p => p.type === 'buy_side').length;
        liqDetail.textContent = `${bsl} Buy-side, ${ssl} Sell-side pools`;
      }
    }

    // ICT details
    if (analysis.ict) {
      const oteDetail = document.getElementById('oteDetail');
      if (oteDetail && analysis.ict.ote) {
        const dir = (analysis.ict.ote.direction || 'OTE').toString().toUpperCase();
        oteDetail.textContent = `${dir} @ ${formatPrice(analysis.ict.ote.ote618)}–${formatPrice(analysis.ict.ote.ote786)}`;
      } else if (oteDetail) {
        oteDetail.textContent = 'No active OTE zone';
      }

      const kzDetail = document.getElementById('kzDetail');
      if (kzDetail && analysis.ict.killZones) {
        kzDetail.textContent = analysis.ict.killZones.isKillZone
          ? `Active: ${analysis.ict.killZones.currentSession}`
          : 'Off-session';
      }

      const mssDetail = document.getElementById('mssDetail');
      if (mssDetail && analysis.ict.mss?.lastShift) {
        const s = analysis.ict.mss.lastShift;
        const dir = (s.direction || '').toString().toUpperCase();
        mssDetail.textContent = `${dir} @ ${formatPrice(s.price)}`;
      } else if (mssDetail) {
        mssDetail.textContent = 'No recent shift';
      }

      const pdDetail = document.getElementById('pdDetail');
      if (pdDetail && analysis.ict.premiumDiscount) {
        const pd = analysis.ict.premiumDiscount;
        const zoneName = (pd.currentZone || pd.zone || 'EQ').toString().toUpperCase();
        const pctStr = pd.percentage !== undefined ? ` (${pd.percentage}%)` : '';
        pdDetail.textContent = `${zoneName} zone${pctStr}`;
        pdDetail.className = `smc-detail ${zoneName.includes('DISCOUNT') ? 'up' : 'down'}`;
      }
    }

    // Std Dev (AOX Manipulation-Leg SD + Statistical Rolling σ)
    const manip = analysis.stdDev?.manipulation;
    const manipBadge = document.getElementById('sdManipBadge');
    if (manip && manip.levels) {
      const lvls = manip.levels;
      const hits = manip.hitLevels || {};
      const conf = manip.confluence || {};
      const isBull = manip.direction === 'bullish';
      if (manipBadge) {
        manipBadge.textContent = isBull ? 'BULL SD' : 'BEAR SD';
        manipBadge.className = `card-badge ${isBull ? 'bullish' : 'bearish'}`;
      }
      const sweepTag = manip.sweptLiquidity ? ' • Sweep ✓' : '';
      const dirEl = document.getElementById('sdManipDir');
      if (dirEl) {
        dirEl.textContent = `${manip.direction.toUpperCase()} (${manip.mssType}${sweepTag})`;
        dirEl.className = `struct-value ${isBull ? 'up' : 'down'}`;
      }
      setText('sdManipZone', manip.currentZone || '—');
      setText('sdManipLeg', `${formatPrice(lvls['1.0'])} – ${formatPrice(lvls['0.0'])}`);
      if (Array.isArray(manip.sniperOteZone) && manip.sniperOteZone.length === 2) {
        setText('sdManipOte', `${formatPrice(manip.sniperOteZone[0])} – ${formatPrice(manip.sniperOteZone[1])}`);
      } else {
        setText('sdManipOte', '—');
      }
      const fmtSD = (key) => {
        if (lvls[key] == null) return '—';
        const hitStr = hits[key] ? ' ✓' : '';
        const cTags = Array.isArray(conf[key]) && conf[key].length ? ` [${conf[key].join(', ')}]` : '';
        return `${formatPrice(lvls[key])}${hitStr}${cTags}`;
      };
      setText('sdProj1', fmtSD('-1'));
      setText('sdProj15', fmtSD('-1.5'));
      setText('sdProj2', fmtSD('-2'));
      setText('sdProj25', fmtSD('-2.5'));
      setText('sdProj4', fmtSD('-4'));
    } else {
      if (manipBadge) manipBadge.textContent = 'MANIP SD';
      setText('sdManipDir', 'No valid manipulation leg');
      setText('sdManipZone', '—');
      setText('sdManipLeg', '—');
      setText('sdManipOte', '—');
      setText('sdProj1', '—');
      setText('sdProj15', '—');
      setText('sdProj2', '—');
      setText('sdProj25', '—');
      setText('sdProj4', '—');
    }

    if (analysis.stdDev?.bands?.current) {
      const c = analysis.stdDev.bands.current;
      setText('sdStatSummary', `${formatPrice(c.mean)} (${formatPrice(c.minus2)}–${formatPrice(c.plus2)})`);
    } else {
      setText('sdStatSummary', '—');
    }

    // MSNR (Malaysian Support & Resistance Key Levels)
    if (analysis.msnr) {
      const m = analysis.msnr;
      if (m.nearestResistance) {
        let typeLabel = 'A-Res';
        if (m.nearestResistance.type === 'SBR') typeLabel = 'SBR';
        else if (m.nearestResistance.type === 'QML') typeLabel = 'QML';
        const statusLabel = m.nearestResistance.status === 'FRESH' ? 'Fresh' : 'Tested';
        setText('msnrNearestRes', `${formatPrice(m.nearestResistance.price)} (${typeLabel} ${statusLabel})`);
      } else {
        setText('msnrNearestRes', 'None above');
      }

      if (m.nearestSupport) {
        let typeLabel = 'V-Sup';
        if (m.nearestSupport.type === 'RBS') typeLabel = 'RBS';
        else if (m.nearestSupport.type === 'QML') typeLabel = 'QML';
        const statusLabel = m.nearestSupport.status === 'FRESH' ? 'Fresh' : 'Tested';
        setText('msnrNearestSup', `${formatPrice(m.nearestSupport.price)} (${typeLabel} ${statusLabel})`);
      } else {
        setText('msnrNearestSup', 'None below');
      }

      setText('msnrFreshCount', `${m.freshCount || 0} Fresh`);
      setText('msnrTestedCount', `${m.testedCount || 0} Tested`);
      setText('msnrFlips', `${(m.rbsCount || 0) + (m.sbrCount || 0)} Active`);

      const sigEl = document.getElementById('msnrSignal');
      if (sigEl) {
        const curP = state.lastPrice || 0;
        if (m.nearestSupport && curP > 0 && (curP - m.nearestSupport.price) / curP < 0.005) {
          sigEl.textContent = 'Support Reaction';
          sigEl.className = 'struct-value up';
        } else if (m.nearestResistance && curP > 0 && (m.nearestResistance.price - curP) / curP < 0.005) {
          sigEl.textContent = 'Resistance Test';
          sigEl.className = 'struct-value down';
        } else {
          sigEl.textContent = m.freshCount > 0 ? `${m.freshCount} Fresh Targets` : 'Neutral';
          sigEl.className = 'struct-value';
        }
      }
    }

    // Levels panel
    renderLevelsPanel(analysis);

    // Independent strategy engine panel (paper analysis only; no orders are sent).
    renderStrategyEngines(analysis);

    // Signals panel
    const derivedSignals = (analysis.signals && analysis.signals.length)
      ? analysis.signals
      : (analysis.executionPlan && String(analysis.executionPlan.status || '').startsWith('TRIGGERED')
        ? [{
            type: analysis.executionPlan.setupType === 'LONG' ? 'bullish' : 'bearish',
            title: `${analysis.executionPlan.setupType} @ ${formatPrice(analysis.executionPlan.entryPrice)} (${analysis.executionPlan.riskReward})`,
            description: analysis.executionPlan.rationale,
            time: (analysis.executionPlan.triggerTime || analysis.executionPlan.timestamp) * 1000,
            confidence: 'HIGH'
          }]
        : []);
    renderSignalsPanel(derivedSignals);

    // Trade Log panel
    if (analysis.tradeLog) {
      renderTradeLog(analysis.tradeLog);
    } else {
      refreshTradeLog();
    }
  }

  function renderStrategyEngines(analysis) {
    const container = document.getElementById('strategyEnginesList');
    if (!container) return;

    const engines = ['reversal', 'continuation', 'scalping'];
    const statuses = analysis.strategyEngineStatus || {};
    const signals = Array.isArray(analysis.strategySignals) ? analysis.strategySignals : [];
    const candidates = Array.isArray(analysis.opportunityCandidates) ? analysis.opportunityCandidates : [];
    const labels = { reversal: 'Reversal', continuation: 'Continuation', scalping: 'Scalping' };
    const pick = (obj, keys) => {
      for (const key of keys) {
        const value = obj && obj[key];
        if (value !== undefined && value !== null && value !== '') return value;
      }
      return null;
    };
    const fmt = value => {
      const n = Number(value);
      return Number.isFinite(n) && value !== '' ? formatPrice(n) : (value ?? '—');
    };

    container.innerHTML = engines.map(engine => {
      const signal = signals.find(item => String(pick(item, ['strategy', 'engine', 'strategyName']) || '').toLowerCase() === engine)
        || candidates.find(item => String(pick(item, ['strategy', 'engine', 'strategyName']) || '').toLowerCase() === engine);
      const status = statuses[engine] || (signal ? 'signal_available' : 'no_signal');
      const direction = pick(signal, ['direction', 'setupType', 'side', 'signal']);
      const entry = pick(signal, ['entryPrice', 'entry', 'entry_price']);
      const stop = pick(signal, ['stopLoss', 'stop_loss', 'sl']);
      const target = pick(signal, ['takeProfit', 'take_profit', 'tp']);
      const rr = pick(signal, ['riskReward', 'risk_reward', 'rr']);
      const detail = pick(signal, ['reason', 'rationale', 'description', 'setup']) || 'No qualifying setup at this scan.';
      const statusText = String(status).replaceAll('_', ' ');
      return `
        <article class="strategy-engine-card">
          <div class="strategy-engine-heading">
            <strong>${labels[engine]}</strong>
            <span class="strategy-engine-status">${statusText}</span>
          </div>
          <div class="strategy-engine-direction">${direction ? String(direction).toUpperCase() : '—'}</div>
          <div class="strategy-engine-levels">
            <span>Entry <b>${fmt(entry)}</b></span>
            <span>SL <b>${fmt(stop)}</b></span>
            <span>TP <b>${fmt(target)}</b></span>
            <span>RR <b>${rr ?? '—'}</b></span>
          </div>
          <div class="strategy-engine-detail">${String(detail)}</div>
        </article>`;
    }).join('');
  }

  function renderLevelsPanel(analysis) {
    const container = document.getElementById('levelsList');
    if (!container || !analysis.mtfSR) return;

    container.innerHTML = analysis.mtfSR.slice(0, 15).map(level => `
      <div class="level-item">
        <div class="level-info">
          <span class="level-price" style="color:${level.type === 'resistance' ? '#ff5252' : '#00e5ff'}">${formatPrice(level.price)}</span>
          <span class="level-meta">${level.timeframes?.join(', ') || '—'} · ${level.touches} touches · MTF×${level.mtfConfluence || 1}</span>
        </div>
        <span class="level-type ${level.type}">${level.type}</span>
      </div>
    `).join('');
  }

  function renderSignalsPanel(signals) {
    const container = document.getElementById('signalsList');
    const countEl = document.getElementById('signalCount');
    if (!container) return;

    if (!signals || !signals.length) {
      container.innerHTML = '<div class="signal-item"><div class="signal-title" style="color:var(--text-dim)">No active signals</div><div class="signal-desc">Waiting for confluences…</div></div>';
      if (countEl) countEl.textContent = '0';
      return;
    }

    if (countEl) countEl.textContent = signals.length.toString();

    container.innerHTML = signals.map(sig => `
      <div class="signal-item ${sig.type}">
        <div class="signal-title">${sig.title}</div>
        <div class="signal-desc">${sig.description}</div>
        <div class="signal-time">${new Date(sig.time).toLocaleTimeString()} · Confidence: ${sig.confidence?.toUpperCase() || 'MEDIUM'}</div>
      </div>
    `).join('');
  }

  async function refreshTradeLog() {
    try {
      const resp = await fetch('/api/trades');
      if (resp.ok) {
        const json = await resp.json();
        if (json.status === 'ok') renderTradeLog(json);
      }
    } catch (e) {}
  }

  let tradeLogViewMode = 'all'; // 'all' (all strategies shadow journal) or 'paper' (executed paper account)
  let lastTradeLogPayload = null;

  function renderTradeLog(tradeLog) {
    if (tradeLog) lastTradeLogPayload = tradeLog;
    const payload = lastTradeLogPayload;
    const listEl = document.getElementById('tradeLogList');
    const countEl = document.getElementById('tradeLogCount');
    const statsEl = document.getElementById('tradeLogStats');
    const stratGridEl = document.getElementById('strategyStatsGrid');
    if (!listEl || !payload) return;

    const stats = payload.stats || {};
    const stratStats = Array.isArray(payload.strategyStats) && payload.strategyStats.length
      ? payload.strategyStats
      : (Array.isArray(payload.executedStrategyStats) ? payload.executedStrategyStats : []);
    const allStratTrades = Array.isArray(payload.strategyTrades) ? payload.strategyTrades : [];
    const paperTrades = Array.isArray(payload.trades) ? payload.trades : [];
    const showAllStrats = tradeLogViewMode === 'all' && allStratTrades.length > 0;
    const trades = showAllStrats ? allStratTrades : paperTrades;

    if (countEl) countEl.textContent = String(showAllStrats ? allStratTrades.length : (stats.total || paperTrades.length || 0));
    if (statsEl) {
      const grossR = Number(stats.grossR ?? 0);
      const grossStr = (grossR >= 0 ? '+' : '') + grossR.toFixed(2) + 'R';
      const winPct = (stats.wins || 0) + (stats.losses || 0) > 0 ? `${stats.winRate}%` : '—';
      const grossUsd = Number(stats.grossPnlUsd || 0).toFixed(2);
      statsEl.innerHTML = `<span>W/L: ${stats.wins || 0}/${stats.losses || 0} (Open ${stats.open || 0})</span><span>Win: ${winPct}</span><span style="color:${grossR >= 0 ? 'var(--candle-up)' : 'var(--candle-down)'}">Gross P&L: ${grossStr}</span><span>Simulated P&L: $${grossUsd} · costs excluded</span>`;
    }
    if (stratGridEl) {
      if (stratStats.length) {
        stratGridEl.innerHTML = stratStats.map(s => {
          const rVal = Number(s.grossR || 0);
          const rStr = (rVal >= 0 ? '+' : '') + rVal.toFixed(2) + 'R';
          const rColor = rVal >= 0 ? 'var(--candle-up)' : 'var(--candle-down)';
          const closed = (s.wins || 0) + (s.losses || 0);
          const wr = closed > 0 ? `${s.winRate}%` : '—';
          return `<div class="strategy-stat-row"><span class="strategy-stat-name">${s.strategy}</span><span>W/L ${s.wins || 0}/${s.losses || 0} (O:${s.open || 0}) · ${wr}</span><span style="color:${rColor}; font-weight:700;">${rStr}</span></div>`;
        }).join('');
      } else {
        stratGridEl.innerHTML = '';
      }
    }

    if (!trades.length) {
      listEl.innerHTML = '<div class="signal-item"><div class="signal-title" style="color:var(--text-dim)">No triggered trades yet</div><div class="signal-desc">Triggered LTF setups log automatically to disk.</div></div>';
      return;
    }

    listEl.innerHTML = trades.slice(0, 60).map(t => {
      const st = t.status || 'OPEN';
      const isWin = st === 'TP_HIT' || st === 'PARTIAL_TP1_BE' || st === 'PARTIAL_TP1_TRAIL';
      const cls = isWin ? 'win' : (st === 'SL_HIT' ? 'loss' : 'open');
      const resultR = Number(t.grossPnlR !== undefined ? t.grossPnlR : t.pnlR || 0);
      const winLabel = st === 'TP_HIT' ? 'TP' : (st === 'PARTIAL_TP1_TRAIL' ? 'TRAIL' : 'TP1/CTC');
      const badgeTxt = isWin
        ? `${winLabel} ${resultR >= 0 ? '+' : ''}${resultR.toFixed(2)}R gross`
        : (st === 'SL_HIT' ? `SL ${resultR.toFixed(2)}R gross` : 'OPEN');
      const dirColor = t.direction === 'LONG' ? 'var(--candle-up)' : 'var(--candle-down)';
      const tsMs = (t.openedAt || t.triggerTime || 0) * 1000;
      const timeStr = tsMs > 0 ? new Date(tsMs).toLocaleTimeString('en-IN', { timeZone: 'Asia/Kolkata', hour: '2-digit', minute: '2-digit', hour12: false }) : '—';
      const stratTag = t.strategyTag || t.playbook || t.strategy || 'REVERSAL';
      return `
        <div class="trade-log-item ${cls}">
          <div class="trade-log-top">
            <span style="color:${dirColor}">${t.direction} ${t.symbol} · ${t.timeframe}<span class="strategy-tag-pill">${stratTag}</span></span>
            <span class="trade-status-badge ${cls}">${badgeTxt}</span>
          </div>
          <div class="trade-log-prices">E: ${formatPrice(t.entryPrice)} | SL: ${formatPrice(t.stopLoss)} | TP: ${formatPrice(t.takeProfit)} (${t.riskReward}R)</div>
          <div class="trade-log-meta">${timeStr} IST · ${t.htfZone || 'POI'} → ${t.ltfTrigger || 'MSS'}</div>
        </div>
      `;
    }).join('');
  }


  // ═══════════════════════════════════════════════════════════
  // LEGEND VISIBILITY
  // ═══════════════════════════════════════════════════════════

  function updateLegendVisibility() {
    const map = {
      sr: 'legendSR',
      smc: 'legendSMC',
      ict: 'legendICT',
      sd: 'legendSD',
      msnr: 'legendMSNR'
    };
    for (const [key, id] of Object.entries(map)) {
      const el = document.getElementById(id);
      if (el) el.style.display = state.activeAnalysis[key] ? 'flex' : 'none';
    }
  }


  // ═══════════════════════════════════════════════════════════
  // MAIN DATA FLOW
  // ═══════════════════════════════════════════════════════════

  async function loadData() {
    state.isLoading = true;
    document.getElementById('statusAnalysis').textContent = 'Analysis: Loading…';

    try {
      // 1. Fetch primary TF candles (1000 candles for full historical range coverage)
      const candles = await fetchCandles(state.symbol, state.activeTimeframe, 1000);
      if (!candles.length) {
        // If API fails, generate demo data
        showNotification('Using demo data — could not reach Delta Exchange API', 'warning');
        state.candles = generateDemoData(500);
      } else {
        state.candles = candles;
      }

      // 2. Set candles on chart
      if (candleSeries) {
        candleSeries.setData(state.candles.map(c => ({
          time: c.time,
          open: c.open,
          high: c.high,
          low: c.low,
          close: c.close
        })));
      }
      if (volumeSeries) {
        volumeSeries.setData(state.candles.map(c => ({
          time: c.time,
          value: c.volume,
          color: c.close >= c.open ? 'rgba(0,230,118,0.2)' : 'rgba(255,82,82,0.2)'
        })));
      }

      // Update price
      if (state.candles.length > 0) {
        const lastCandle = state.candles[state.candles.length - 1];
        const prevCandle = state.candles.length > 1 ? state.candles[state.candles.length - 2] : lastCandle;
        updatePriceDisplay(lastCandle.close, prevCandle.close);
        state.lastPrice = lastCandle.close;
      }

      // 3. Fetch MTF data (only higher timeframes than current chart)
      state.candlesByTF = {};
      state.candlesByTF[state.activeTimeframe] = state.candles;
      await fetchMTFData();

      // Only prepare candle data for timeframes strictly higher than active chart
      const activeMins = parseTfMinutes(state.activeTimeframe);
      state.mtfTimeframes.forEach(tf => {
        if (parseTfMinutes(tf) > activeMins) {
          if (!state.candlesByTF[tf] || state.candlesByTF[tf].length === 0) {
            state.candlesByTF[tf] = generateDemoData(300, tf);
          }
        }
      });

      // 4. Fetch ticker & align live price / 24h change immediately with selected source (MARK vs LAST)
      const ticker = await fetchTicker();
      if (ticker) {
        applyTicker24hStats(ticker);
        updateTickerStats(ticker);
        const livePrice = getTickerPrice(ticker);
        if (livePrice > 0) {
          updatePriceDisplay(livePrice, state.lastPrice);
          state.lastPrice = livePrice;
          if (state.candles.length > 0 && candleSeries) {
            const lastCandle = state.candles[state.candles.length - 1];
            lastCandle.close = livePrice;
            if (livePrice > lastCandle.high) lastCandle.high = livePrice;
            if (livePrice < lastCandle.low) lastCandle.low = livePrice;
            candleSeries.update({
              time: lastCandle.time,
              open: lastCandle.open,
              high: lastCandle.high,
              low: lastCandle.low,
              close: lastCandle.close
            });
          }
        }
      }

      // 5. Run analysis (Python Unified Quant Engine)
      await runAnalysis();

      // Update status
      document.getElementById('statusCandles').textContent = `${state.candles.length} candles`;
      document.getElementById('statusLastUpdate').textContent = `Last update: ${new Date().toLocaleTimeString()}`;

    } catch (err) {
      console.error('Data load error:', err);
      showNotification(`Error loading data: ${err.message}`, 'error');
      // Fallback to demo
      state.candles = generateDemoData(500, state.activeTimeframe);
      state.mtfTimeframes.forEach(tf => {
        state.candlesByTF[tf] = generateDemoData(300, tf);
      });
      if (candleSeries) {
        candleSeries.setData(state.candles.map(c => ({
          time: c.time, open: c.open, high: c.high, low: c.low, close: c.close
        })));
      }
      await runAnalysis();
      document.getElementById('statusAnalysis').textContent = 'Analysis: Demo Mode';
    }

    state.isLoading = false;
  }

  async function runAnalysis() {
    if (!state.candles.length) return;

    let analysisResult = null;

    // 1. Try calling the Python Unified Quant Engine (/api/analyze)
    try {
      const resp = await fetch('/api/analyze', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          symbol: state.symbol,
          currentTF: state.activeTimeframe,
          candles: state.candles.slice(-1000),
          candlesByTF: state.candlesByTF
        })
      });

      if (resp.ok) {
        const json = await resp.json();
        if (json.status === 'ok') {
          analysisResult = json;
          const statusEl = document.getElementById('statusAnalysis');
          if (statusEl) statusEl.textContent = 'Analysis: Python Quant Engine ✓';
        }
      }
    } catch (e) {
      // Backend server not answering API endpoint, proceed to client fallback
    }

    // 2. Fallback to client-side JS engine if Python backend API is unreachable
    if (!analysisResult) {
      analysisResult = JewelsEngine.runFullAnalysis(
        state.candles,
        state.candlesByTF,
        {
          currentTF: state.activeTimeframe,
          srLookback: state.settings.srLookback,
          sdPeriod: state.settings.sdPeriod,
          msnrPeriod: state.settings.msnrPeriod
        }
      );
      const statusEl = document.getElementById('statusAnalysis');
      if (statusEl) statusEl.textContent = 'Analysis: JS Fallback ✓';
    }

    state.analysis = analysisResult;

    // Render overlays on chart
    renderOverlays(state.analysis);

    // Update panels
    updateAnalysisPanel(state.analysis);
    updateLegendVisibility();
  }


  // ═══════════════════════════════════════════════════════════
  // DEMO DATA GENERATOR (fallback if API is unreachable)
  // ═══════════════════════════════════════════════════════════

  function generateDemoData(count = 500, tf = state.activeTimeframe) {
    const candles = [];
    const symbolConfigs = {
      'BTCUSD': { base: 84000, vol: 0.0035 },
      'ETHUSD': { base: 3200, vol: 0.0045 },
      'SOLUSD': { base: 180, vol: 0.006 },
      'XAUTUSD': { base: 3950, vol: 0.0015 },
      'XAUUSD': { base: 3950, vol: 0.0015 },
      'PAXGUSD': { base: 3945, vol: 0.0015 },
      'XRPUSD': { base: 0.58, vol: 0.005 },
      'BNBUSD': { base: 585, vol: 0.004 },
      'LINKUSD': { base: 16.5, vol: 0.005 },
      'AVAXUSD': { base: 28.5, vol: 0.006 },
      'DOGEUSD': { base: 0.14, vol: 0.007 }
    };
    const cfg = symbolConfigs[state.symbol] || { base: 2685, vol: 0.002 };
    let price = cfg.base * (0.97 + Math.random() * 0.06);
    const now = Math.floor(Date.now() / 1000);
    const secondsPerCandle = {
      '1m': 60, '3m': 180, '5m': 300, '15m': 900, '30m': 1800,
      '1h': 3600, '2h': 7200, '4h': 14400, '6h': 21600, '1d': 86400, '1w': 604800
    };
    const interval = secondsPerCandle[tf] || 900;

    for (let i = 0; i < count; i++) {
      const time = now - (count - i) * interval;
      const volatility = price * cfg.vol;
      const direction = Math.random() > 0.49 ? 1 : -1;
      const change = (Math.random() * volatility) * direction;

      const open = price;
      price += change;
      const close = price;
      const high = Math.max(open, close) + Math.random() * volatility * 0.4;
      const low = Math.min(open, close) - Math.random() * volatility * 0.4;
      const volume = (cfg.base > 1000 ? 50 : 5000) + Math.random() * (cfg.base > 1000 ? 500 : 20000);

      candles.push({ time, open, high, low, close, volume });
    }

    return candles;
  }


  // ═══════════════════════════════════════════════════════════
  // UI EVENT HANDLERS
  // ═══════════════════════════════════════════════════════════

  function bindEvents() {
    // Timeframe buttons
    document.querySelectorAll('.tf-btn').forEach(btn => {
      btn.addEventListener('click', () => {
        document.querySelectorAll('.tf-btn').forEach(b => b.classList.remove('active'));
        btn.classList.add('active');
        state.activeTimeframe = btn.dataset.tf;
        loadData();
      });
    });

    // Analysis toggles
    document.querySelectorAll('.analysis-toggle').forEach(btn => {
      btn.addEventListener('click', async () => {
        btn.classList.toggle('active');
        state.activeAnalysis[btn.dataset.analysis] = btn.classList.contains('active');
        if (btn.dataset.analysis === 'smc') {
          const group = document.getElementById('smcFilterGroup');
          if (group) group.classList.toggle('disabled', !state.activeAnalysis.smc);
        }
        await runAnalysis();
      });
    });

    // SMC Sub-filter buttons (click to toggle, Alt+Click to isolate/solo)
    document.querySelectorAll('.smc-filter-btn').forEach(btn => {
      btn.addEventListener('click', (e) => {
        const filterKey = btn.dataset.smcFilter;
        if (!filterKey) return;

        if (e.altKey) {
          // Alt+Click: Solo this filter (or restore all if already solo)
          const isSolo = Object.entries(state.smcFilters).every(([k, v]) => k === filterKey ? v : !v);
          if (isSolo) {
            // Restore all to active
            Object.keys(state.smcFilters).forEach(k => { state.smcFilters[k] = true; });
          } else {
            // Solo selected filter
            Object.keys(state.smcFilters).forEach(k => { state.smcFilters[k] = (k === filterKey); });
          }
        } else {
          // Normal click: toggle
          state.smcFilters[filterKey] = !state.smcFilters[filterKey];
        }

        // Update button visual states
        document.querySelectorAll('.smc-filter-btn').forEach(b => {
          const k = b.dataset.smcFilter;
          b.classList.toggle('active', !!state.smcFilters[k]);
        });

        // Persist preference
        try {
          localStorage.setItem('jewels_smc_filters', JSON.stringify(state.smcFilters));
        } catch (err) {}

        // Redraw overlay instantly
        scheduleOverlayRedraw();
      });
    });

    // Symbol selector
    const symbolSelect = document.getElementById('symbolSelect');
    if (symbolSelect) {
      symbolSelect.addEventListener('change', () => {
        state.symbol = symbolSelect.value;
        state.candlesByTF = {};
        updateSymbolIcon(state.symbol);
        loadData();
        // Reconnect WS for new symbol
        connectWebSocket();
      });
    }

    // Mark / Last Price Source Toggle
    document.querySelectorAll('.price-src-btn').forEach(btn => {
      btn.addEventListener('click', () => {
        const src = btn.dataset.source;
        if (!src || src === state.priceSource) return;
        state.priceSource = src;
        document.querySelectorAll('.price-src-btn').forEach(b => b.classList.toggle('active', b.dataset.source === src));
        state.candlesByTF = {};
        loadData();
        connectWebSocket();
      });
    });

    // MTF selector
    const mtfSelect = document.getElementById('mtfSelect');
    if (mtfSelect) {
      mtfSelect.addEventListener('change', () => {
        state.mtfTimeframes = Array.from(mtfSelect.selectedOptions).map(o => o.value);
        state.candlesByTF = {};
        loadData();
      });
    }

    // Panel tabs
    document.querySelectorAll('.panel-tab').forEach(tab => {
      tab.addEventListener('click', () => {
        document.querySelectorAll('.panel-tab').forEach(t => t.classList.remove('active'));
        document.querySelectorAll('.panel-content').forEach(p => p.classList.remove('active'));
        tab.classList.add('active');
        const panelId = `panel${tab.dataset.panel.charAt(0).toUpperCase() + tab.dataset.panel.slice(1)}`;
        document.getElementById(panelId)?.classList.add('active');
      });
    });

    // Collapsible analysis cards (click header to collapse/expand)
    document.querySelectorAll('.analysis-card .card-header').forEach(header => {
      header.addEventListener('click', (e) => {
        if (e.target.closest('.card-badge')) return;
        const card = header.closest('.analysis-card');
        if (card) card.classList.toggle('collapsed');
      });
    });

    // Settings modal & Telegram shortcuts
    document.getElementById('btnSettings')?.addEventListener('click', () => {
      document.getElementById('settingsModal')?.classList.remove('hidden');
      populateSettings();
    });
    document.getElementById('btnTelegram')?.addEventListener('click', () => {
      document.getElementById('settingsModal')?.classList.remove('hidden');
      populateSettings();
      document.getElementById('settingTgBotToken')?.focus();
    });
    document.getElementById('btnTestTelegram')?.addEventListener('click', testTelegramConnection);
    document.getElementById('modalClose')?.addEventListener('click', () => {
      document.getElementById('settingsModal')?.classList.add('hidden');
    });
    document.querySelector('.modal-backdrop')?.addEventListener('click', () => {
      document.getElementById('settingsModal')?.classList.add('hidden');
    });
    document.getElementById('btnSaveSettings')?.addEventListener('click', saveSettings);

    // Tool buttons
    document.querySelectorAll('.tool-btn').forEach(btn => {
      btn.addEventListener('click', () => {
        document.querySelectorAll('.tool-btn').forEach(b => b.classList.remove('active'));
        btn.classList.add('active');
        // Set crosshair mode
        if (btn.dataset.tool === 'crosshair' && chart) {
          chart.applyOptions({ crosshair: { mode: LightweightCharts.CrosshairMode.Normal } });
        }
      });
    });

    // Side panel toggle & Trade Log Clear
    document.getElementById('btnToggleSidePanel')?.addEventListener('click', toggleSidePanel);
    document.getElementById('sidePanelToggleTab')?.addEventListener('click', toggleSidePanel);
    document.getElementById('btnToggleTradeView')?.addEventListener('click', (e) => {
      tradeLogViewMode = tradeLogViewMode === 'all' ? 'paper' : 'all';
      e.currentTarget.textContent = tradeLogViewMode === 'all' ? 'All Strats' : 'Paper Only';
      e.currentTarget.classList.toggle('active', tradeLogViewMode === 'all');
      renderTradeLog();
    });
    document.getElementById('btnClearTradeLog')?.addEventListener('click', async () => {
      try {
        const resp = await fetch('/api/trades/clear', { method: 'POST' });
        if (resp.ok) {
          const json = await resp.json();
          if (json.status === 'ok') renderTradeLog(json);
        }
      } catch (e) {}
    });

    // Keyboard shortcuts
    document.addEventListener('keydown', (e) => {
      if (e.target.tagName === 'INPUT' || e.target.tagName === 'SELECT' || e.target.tagName === 'TEXTAREA') return;
      if ((e.altKey && e.key.toLowerCase() === 's') || e.key === '\\') {
        e.preventDefault();
        toggleSidePanel();
        return;
      }
      const tfMap = { '1': '1m', '2': '3m', '3': '5m', '4': '15m', '5': '30m', '6': '1h', '7': '2h', '8': '4h', '9': '1d' };
      if (tfMap[e.key]) {
        const btn = document.querySelector(`.tf-btn[data-tf="${tfMap[e.key]}"]`);
        if (btn) btn.click();
      }
      if (e.key === 'r' || e.key === 'R') loadData(); // Refresh
    });
  }

  function toggleSidePanel() {
    const rightPanel = document.getElementById('rightPanel');
    const toggleBtn = document.getElementById('btnToggleSidePanel');
    if (!rightPanel) return;

    const isCollapsed = rightPanel.classList.toggle('collapsed');
    document.body.classList.toggle('panel-collapsed', isCollapsed);

    if (toggleBtn) {
      toggleBtn.classList.toggle('active', isCollapsed);
      toggleBtn.setAttribute('title', isCollapsed ? 'Expand Side Panel (Alt+S)' : 'Collapse Side Panel (Alt+S)');
    }

    try {
      localStorage.setItem('jewels_panel_collapsed', isCollapsed ? 'true' : 'false');
    } catch (e) {}

    setTimeout(() => {
      const container = document.getElementById('chartMain') || document.getElementById('chartContainer');
      if (chart && container) {
        chart.applyOptions({
          width: container.clientWidth,
          height: container.clientHeight
        });
        resizeOverlayCanvas();
        scheduleOverlayRedraw();
      }
    }, 50);
  }

  function updateSymbolIcon(symbol) {
    const iconMap = {
      'BTCUSD': '₿',
      'ETHUSD': 'Ξ',
      'SOLUSD': '◎',
      'XAUTUSD': '🪙',
      'XAUUSD': '🪙',
      'PAXGUSD': '🟡',
      'XRPUSD': '✕',
      'BNBUSD': '⬡',
      'LINKUSD': '⬡',
      'AVAXUSD': '▲',
      'DOGEUSD': '🐕'
    };
    const el = document.querySelector('.symbol-icon');
    if (el) el.textContent = iconMap[symbol] || '●';
  }

  function updateTelegramStatusBadges(info) {
    const topBadge = document.getElementById('tgTopBadge');
    const modalBadge = document.getElementById('tgStatusBadge');
    const isAct = info && info.enabled;
    const isCfg = info && info.configured;

    if (topBadge) {
      topBadge.textContent = isAct ? 'Live' : (isCfg ? 'Ready' : 'Bot');
      topBadge.style.color = isAct ? '#4ade80' : (isCfg ? '#38bdf8' : '#94a3b8');
    }
    if (modalBadge) {
      modalBadge.textContent = isAct ? '● Live Alerts' : (isCfg ? '● Configured' : '○ Standby');
      modalBadge.style.color = isAct ? '#4ade80' : (isCfg ? '#38bdf8' : '#94a3b8');
    }
  }

  function populateSettings() {
    setText_input('settingApiUrl', state.settings.apiUrl);
    setText_input('settingApiKey', state.settings.apiKey);
    setText_input('settingApiSecret', state.settings.apiSecret);
    setText_input('settingWsUrl', state.settings.wsUrl);
    setText_input('settingSRLookback', state.settings.srLookback);
    setText_input('settingSDPeriod', state.settings.sdPeriod);
    setText_input('settingMSNRPeriod', state.settings.msnrPeriod);
    const styleSelect = document.getElementById('settingChartStyle');
    if (styleSelect) styleSelect.value = state.settings.chartStyle;

    fetch('/api/telegram/status')
      .then(r => r.json())
      .then(d => {
        if (d.status === 'ok') {
          if (d.hasChatId) setText_input('settingTgChatId', d.chatId);
          if (d.hasToken) setText_input('settingTgBotToken', d.maskedToken);
          updateTelegramStatusBadges(d);
        }
      })
      .catch(() => {});
  }

  async function testTelegramConnection() {
    const statusEl = document.getElementById('tgTestStatus');
    if (statusEl) {
      statusEl.textContent = 'Sending ping…';
      statusEl.style.color = '#38bdf8';
    }
    const tgToken = document.getElementById('settingTgBotToken')?.value?.trim();
    const tgChat = document.getElementById('settingTgChatId')?.value?.trim();
    if (tgToken && tgChat && !tgToken.includes('...')) {
      await fetch('/api/telegram/config', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ bot_token: tgToken, chat_id: tgChat, enabled: true })
      }).catch(() => {});
    }
    try {
      const res = await fetch('/api/telegram/test', { method: 'POST' });
      const json = await res.json();
      if (statusEl) {
        if (json.status === 'ok') {
          statusEl.textContent = '✓ Delivered to Telegram!';
          statusEl.style.color = '#4ade80';
          updateTelegramStatusBadges({ enabled: true, configured: true });
        } else {
          statusEl.textContent = '✗ ' + (json.message || 'Failed');
          statusEl.style.color = '#f87171';
        }
      }
    } catch (err) {
      if (statusEl) {
        statusEl.textContent = '✗ Network error';
        statusEl.style.color = '#f87171';
      }
    }
  }

  function saveSettings() {
    state.settings.apiUrl = document.getElementById('settingApiUrl')?.value || state.settings.apiUrl;
    state.settings.wsUrl = document.getElementById('settingWsUrl')?.value || state.settings.wsUrl;
    state.settings.apiKey = document.getElementById('settingApiKey')?.value || '';
    state.settings.apiSecret = document.getElementById('settingApiSecret')?.value || '';
    state.settings.srLookback = parseInt(document.getElementById('settingSRLookback')?.value) || 100;
    state.settings.sdPeriod = parseInt(document.getElementById('settingSDPeriod')?.value) || 20;
    state.settings.msnrPeriod = parseInt(document.getElementById('settingMSNRPeriod')?.value) || 50;
    state.settings.chartStyle = document.getElementById('settingChartStyle')?.value || 'candlestick';

    const tgToken = document.getElementById('settingTgBotToken')?.value?.trim();
    const tgChat = document.getElementById('settingTgChatId')?.value?.trim();
    if (tgToken && tgChat && !tgToken.includes('...')) {
      fetch('/api/telegram/config', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ bot_token: tgToken, chat_id: tgChat, enabled: true })
      })
      .then(r => r.json())
      .then(d => updateTelegramStatusBadges(d))
      .catch(() => {});
    }

    // Persist to localStorage
    try {
      localStorage.setItem('jewels_settings', JSON.stringify(state.settings));
    } catch (e) {}

    document.getElementById('settingsModal')?.classList.add('hidden');
    showNotification('Settings saved. Reloading data…', 'success');
    loadData();
    connectWebSocket();
  }

  function loadSettings() {
    try {
      const saved = localStorage.getItem('jewels_settings');
      if (saved) {
        Object.assign(state.settings, JSON.parse(saved));
      }
      // Migrate legacy/empty endpoints to Delta India live endpoints
      if (!state.settings.apiUrl || state.settings.apiUrl.includes('api.delta.exchange')) {
        state.settings.apiUrl = 'https://api.india.delta.exchange';
      }
      if (!state.settings.wsUrl || state.settings.wsUrl.includes('socket.delta.exchange')) {
        state.settings.wsUrl = 'wss://socket.india.delta.exchange';
      }
      if (localStorage.getItem('jewels_panel_collapsed') === 'true') {
        const rightPanel = document.getElementById('rightPanel');
        const toggleBtn = document.getElementById('btnToggleSidePanel');
        if (rightPanel) rightPanel.classList.add('collapsed');
        document.body.classList.add('panel-collapsed');
        if (toggleBtn) {
          toggleBtn.classList.add('active');
          toggleBtn.setAttribute('title', 'Expand Side Panel (Alt+S)');
        }
      }
      const savedFilters = localStorage.getItem('jewels_smc_filters');
      if (savedFilters) {
        Object.assign(state.smcFilters, JSON.parse(savedFilters));
        document.querySelectorAll('.smc-filter-btn').forEach(b => {
          const k = b.dataset.smcFilter;
          b.classList.toggle('active', !!state.smcFilters[k]);
        });
      }
      fetch('/api/telegram/status')
        .then(r => r.json())
        .then(d => {
          if (d.status === 'ok') updateTelegramStatusBadges(d);
        })
        .catch(() => {});
    } catch (e) {}
  }

  function setConnectionStatus(connected) {
    const el = document.getElementById('connectionStatus');
    const textEl = el?.querySelector('.conn-text');
    if (el) {
      el.classList.toggle('connected', connected);
    }
    if (textEl) {
      textEl.textContent = connected ? 'Live' : 'Disconnected';
    }
  }


  // ═══════════════════════════════════════════════════════════
  // NOTIFICATIONS
  // ═══════════════════════════════════════════════════════════

  function showNotification(message, type = 'info') {
    // Create a transient toast notification
    const toast = document.createElement('div');
    toast.style.cssText = `
      position: fixed; bottom: 40px; right: 20px; z-index: 10000;
      padding: 12px 20px; border-radius: 10px; font-size: 12px;
      font-family: 'Inter', sans-serif; font-weight: 500;
      color: #e8ecf4; max-width: 360px;
      backdrop-filter: blur(16px); border: 1px solid rgba(255,255,255,0.08);
      box-shadow: 0 8px 32px rgba(0,0,0,0.4);
      animation: fadeInUp 0.3s ease forwards;
      transition: opacity 0.4s, transform 0.4s;
    `;

    const bgMap = {
      info: 'rgba(68,138,255,0.15)',
      success: 'rgba(0,230,118,0.15)',
      warning: 'rgba(255,215,0,0.15)',
      error: 'rgba(255,23,68,0.15)'
    };
    const iconMap = { info: 'ℹ️', success: '✅', warning: '⚠️', error: '❌' };
    toast.style.background = bgMap[type] || bgMap.info;
    toast.innerHTML = `${iconMap[type] || ''} ${message}`;

    document.body.appendChild(toast);
    setTimeout(() => {
      toast.style.opacity = '0';
      toast.style.transform = 'translateY(10px)';
      setTimeout(() => toast.remove(), 400);
    }, 4000);
  }


  // ═══════════════════════════════════════════════════════════
  // UTILITIES
  // ═══════════════════════════════════════════════════════════

  function formatPrice(price) {
    if (!price && price !== 0) return '—';
    const p = parseFloat(price);
    if (p >= 1000) return p.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
    if (p >= 1) return p.toFixed(4);
    return p.toFixed(6);
  }

  function formatVolume(vol) {
    if (!vol) return '—';
    if (vol >= 1e9) return (vol / 1e9).toFixed(2) + 'B';
    if (vol >= 1e6) return (vol / 1e6).toFixed(2) + 'M';
    if (vol >= 1e3) return (vol / 1e3).toFixed(1) + 'K';
    return vol.toFixed(0);
  }

  function setText(id, value) {
    const el = document.getElementById(id);
    if (el) el.textContent = value;
  }

  function setText_input(id, value) {
    const el = document.getElementById(id);
    if (el) el.value = value;
  }


  // ═══════════════════════════════════════════════════════════
  // PERIODIC REFRESH
  // ═══════════════════════════════════════════════════════════

  function startAutoRefresh() {
    // Refresh data every 60 seconds
    setInterval(() => {
      if (!state.isLoading) {
        loadData();
      }
    }, 60000);

    // Live price update fallback if WebSocket is disconnected or silent (>4s without ticks)
    let fallbackBusy = false;
    setInterval(async () => {
      if (fallbackBusy) return;
      const wsOpen = state.ws && state.ws.readyState === WebSocket.OPEN;
      const wsFresh = wsOpen && state.lastWsTickAt > 0 && (Date.now() - state.lastWsTickAt < 4000);

      // Force-reconnect if WS has been open for >15s without delivering any tick
      if (wsOpen && state.lastWsOpenAt > 0 && (Date.now() - Math.max(state.lastWsTickAt, state.lastWsOpenAt) > 15000)) {
        state.lastWsOpenAt = Date.now();
        connectWebSocket();
      }

      if (!wsFresh) {
        fallbackBusy = true;
        try {
          const ticker = await fetchTicker();
          if (ticker) {
            setConnectionStatus(true);
            applyTicker24hStats(ticker);
            updateTickerStats(ticker);
            const price = getTickerPrice(ticker);
            if (price > 0) {
              updatePriceDisplay(price, state.lastPrice);
              state.lastPrice = price;
              if (state.candles && state.candles.length > 0 && candleSeries) {
                const tfSec = (parseTfMinutes(state.activeTimeframe) || 15) * 60;
                let srvSec = Math.floor(Date.now() / 1000);
                if (ticker.timestamp) {
                  const num = Number(ticker.timestamp);
                  srvSec = num > 1e14 ? Math.floor(num / 1e6) : (num > 1e11 ? Math.floor(num / 1e3) : Math.floor(num));
                }
                const bucketTime = Math.floor(srvSec / tfSec) * tfSec;
                const lastCandle = state.candles[state.candles.length - 1];
                if (lastCandle && bucketTime === lastCandle.time) {
                  lastCandle.close = price;
                  if (price > lastCandle.high) lastCandle.high = price;
                  if (price < lastCandle.low) lastCandle.low = price;
                  candleSeries.update({
                    time: lastCandle.time,
                    open: lastCandle.open,
                    high: lastCandle.high,
                    low: lastCandle.low,
                    close: lastCandle.close
                  });
                } else if (lastCandle && bucketTime > lastCandle.time) {
                  const newBar = {
                    time: bucketTime,
                    open: lastCandle.close,
                    high: Math.max(lastCandle.close, price),
                    low: Math.min(lastCandle.close, price),
                    close: price,
                    volume: 0
                  };
                  state.candles.push(newBar);
                  candleSeries.update(newBar);
                }
                const lastUpEl = document.getElementById('statusLastUpdate');
                if (lastUpEl) lastUpEl.textContent = `Last update: ${new Date().toLocaleTimeString()}`;
              }
            }
          }
        } finally {
          fallbackBusy = false;
        }
      }
    }, 2000);

    // Update kill zone status every minute
    setInterval(() => {
      if (state.analysis?.ict) {
        state.analysis.ict.killZones = JewelsEngine.getKillZoneStatus();
        const kzDetail = document.getElementById('kzDetail');
        if (kzDetail) {
          kzDetail.textContent = state.analysis.ict.killZones.isKillZone
            ? `Active: ${state.analysis.ict.killZones.currentSession}`
            : 'Off-session';
        }
      }
    }, 30000);
  }


  // ═══════════════════════════════════════════════════════════
  // BOOT SEQUENCE
  // ═══════════════════════════════════════════════════════════

  async function boot() {
    // 1. Load saved settings
    loadSettings();

    // 2. Initialize chart
    initChart();

    // 3. Bind UI events
    bindEvents();
    updateSymbolIcon(state.symbol);

    // 4. Dismiss splash after min animation time
    setTimeout(async () => {
      const splash = document.getElementById('splash-loader');
      const app = document.getElementById('app');

      if (splash) splash.classList.add('fade-out');
      if (app) app.classList.remove('hidden');

      // 5. Load market data
      await loadData();

      // 6. Connect WebSocket for live updates
      connectWebSocket();

      // 7. Start auto-refresh
      startAutoRefresh();

      // Remove splash from DOM after fade
      setTimeout(() => { if (splash) splash.remove(); }, 600);
    }, 2800);
  }


  // ═══════════════════════════════════════════════════════════
  // PUBLIC API
  // ═══════════════════════════════════════════════════════════
  return { boot, state };

})();


// ── Launch ──
document.addEventListener('DOMContentLoaded', () => {
  JewelsApp.boot();
});
