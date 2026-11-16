/* XAUUSD paper-trading bridge.
 * Loaded after app.js and before DOMContentLoaded. It observes only successful
 * public candle-history responses and submits completed OHLC bars to the local
 * paper ledger. It never touches credentials or broker order endpoints.
 */
(() => {
  'use strict';

  const app = JewelsApp;
  const state = app && app.state;
  if (!state) return;

  // The strategy requires 5m, 15m and 1h context while the chart is on 1m.
  if (!state.mtfTimeframes.includes('5m')) state.mtfTimeframes.unshift('5m');
  const mtfSelect = document.getElementById('mtfSelect');
  const fiveMinuteOption = mtfSelect && Array.from(mtfSelect.options).find(o => o.value === '5m');
  if (fiveMinuteOption) fiveMinuteOption.selected = true;

  const originalFetch = window.fetch.bind(window);
  const candleFeedStatus = new Map();
  let lastPaperUpdateKey = '';
  let paperStatusNode;

  function ensureStatusNode() {
    if (paperStatusNode) return paperStatusNode;
    paperStatusNode = document.createElement('div');
    paperStatusNode.id = 'paperTradingStatus';
    paperStatusNode.style.cssText = [
      'position:fixed','left:12px','bottom:48px','z-index:9998',
      'max-width:340px','padding:9px 12px','border-radius:8px',
      'background:rgba(12,18,28,.94)','border:1px solid rgba(148,163,184,.35)',
      'color:#e2e8f0','font:11px/1.45 Inter,system-ui,sans-serif',
      'box-shadow:0 4px 18px rgba(0,0,0,.28)'
    ].join(';');
    paperStatusNode.innerHTML = '<strong>Paper trading · SIMULATION ONLY</strong><div id="paperTradingDetail">Waiting for XAUUSD 1m feed</div><a href="/api/paper-trading.csv" target="_blank" rel="noopener" style="color:#7dd3fc">Trade log CSV</a> · <a href="/api/paper-trading" target="_blank" rel="noopener" style="color:#7dd3fc">Ledger JSON</a>';
    document.body.appendChild(paperStatusNode);
    return paperStatusNode;
  }

  function setStatus(message) {
    ensureStatusNode();
    const detail = document.getElementById('paperTradingDetail');
    if (detail) detail.textContent = message;
  }

  function resolveTarget(input) {
    try {
      const raw = typeof input === 'string' ? input : input && input.url;
      const url = new URL(raw, window.location.href);
      if (url.pathname === '/api/proxy') {
        const nested = url.searchParams.get('url');
        if (nested) return new URL(nested);
      }
      return url;
    } catch (_) {
      return null;
    }
  }

  function completedBars(rows, timeframe, nowSeconds) {
    const seconds = { '1m': 60, '5m': 300, '15m': 900, '1h': 3600 }[timeframe];
    if (!Array.isArray(rows) || !seconds) return [];
    return rows.filter(bar => bar && Number.isFinite(Number(bar.time)) &&
      Number(bar.time) + seconds <= nowSeconds &&
      ['open','high','low','close'].every(key => Number.isFinite(Number(bar[key]))));
  }

  async function refreshLedger() {
    try {
      const response = await originalFetch('/api/paper-trading', { cache: 'no-store' });
      if (!response.ok) throw new Error('Ledger endpoint unavailable');
      const summary = await response.json();
      setStatus(`${summary.total_trades} logged · ${summary.open_trades} open · ${summary.closed_trades} closed · net ${summary.net_points_after_assumed_spread} pts (assumed costs)`);
    } catch (_) {
      setStatus('Local paper ledger unavailable — start python server.py');
    }
  }

  async function maybeUpdatePaperLedger(analysisPayload, analysisResponse) {
    if (analysisPayload.symbol !== 'XAUUSD' || analysisPayload.currentTF !== '1m') {
      setStatus('Select XAUUSD and the 1m chart to collect paper trades');
      return;
    }
    if (!analysisResponse || !analysisResponse.ok) {
      setStatus('Python analysis server unavailable; no paper update');
      return;
    }

    const required = ['1m','5m','15m','1h'];
    const missing = required.filter(tf => candleFeedStatus.get(tf) !== true);
    if (missing.length) {
      setStatus(`Waiting for real Delta candles: ${missing.join(', ')}. Demo fallback is blocked.`);
      return;
    }

    const now = Math.floor(Date.now() / 1000);
    const candles = completedBars(analysisPayload.candles, '1m', now);
    const candlesByTF = {};
    for (const tf of ['5m','15m','1h']) {
      candlesByTF[tf] = completedBars(analysisPayload.candlesByTF && analysisPayload.candlesByTF[tf], tf, now);
    }
    if (candles.length < 60 || required.slice(1).some(tf => candlesByTF[tf].length < 60)) {
      setStatus('Waiting for at least 60 completed real bars on each required timeframe');
      return;
    }
    const freshnessSeconds = { '1m': 180, '5m': 600, '15m': 1800, '1h': 7200 };
    const stale = required.filter(tf => {
      const rows = tf === '1m' ? candles : candlesByTF[tf];
      const last = rows[rows.length - 1];
      const barCloseTime = Number(last.time) + ({ '1m': 60, '5m': 300, '15m': 900, '1h': 3600 }[tf]);
      return now - barCloseTime > freshnessSeconds[tf];
    });
    if (stale.length) {
      setStatus(`Stale market data on ${stale.join(', ')}; paper update skipped`);
      return;
    }

    const newest = candles[candles.length - 1].time;
    const updateKey = `${analysisPayload.symbol}:${newest}`;
    if (updateKey === lastPaperUpdateKey) return;
    lastPaperUpdateKey = updateKey;

    try {
      const response = await originalFetch('/api/paper-trading', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          paper_only: true,
          symbol: 'XAUUSD',
          currentTF: '1m',
          candles,
          candlesByTF
        })
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.message || 'Paper update rejected');
      setStatus(`${result.total_trades} logged · ${result.open_trades} open · ${result.closed_trades} closed · net ${result.net_points_after_assumed_spread} pts (assumed costs)`);
    } catch (error) {
      setStatus(`Paper update error: ${error.message}`);
    }
  }

  window.fetch = async function(input, init) {
    const target = resolveTarget(input);
    const isCandleRequest = !!(target && target.pathname.includes('/history/candles'));
    const resolution = isCandleRequest ? target.searchParams.get('resolution') : null;
    if (isCandleRequest && resolution === '1m' && state.symbol === 'XAUUSD' && state.activeTimeframe === '1m') {
      candleFeedStatus.clear();
    }

    let response;
    try {
      response = await originalFetch(input, init);
    } catch (error) {
      if (isCandleRequest && resolution) candleFeedStatus.set(resolution, false);
      throw error;
    }

    if (isCandleRequest && resolution) {
      try {
        const body = await response.clone().json();
        candleFeedStatus.set(resolution, response.ok && Array.isArray(body.result) && body.result.length > 0);
      } catch (_) {
        candleFeedStatus.set(resolution, false);
      }
      return response;
    }

    const requestUrl = typeof input === 'string' ? input : input && input.url;
    if (requestUrl && new URL(requestUrl, window.location.href).pathname === '/api/analyze') {
      let payload = null;
      try {
        payload = JSON.parse(init && init.body ? init.body : '{}');
      } catch (_) {}
      if (payload) {
        // The paper ledger only updates after the real Python analysis call succeeds.
        response.clone().json().then(() => maybeUpdatePaperLedger(payload, response))
          .catch(() => setStatus('Analysis response could not be verified; no paper update'));
      }
    }
    return response;
  };

  ensureStatusNode();
  refreshLedger();
  setStatus('Select XAUUSD and the 1m chart to collect paper trades');
})();
