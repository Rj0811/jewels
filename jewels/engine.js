/* ══════════════════════════════════════════════════════════════
   JEWELS — Analysis Engine
   Multi-Timeframe | SMC | ICT | Std Dev | MSNR
   ══════════════════════════════════════════════════════════════ */

'use strict';

const JewelsEngine = (() => {

  // ═══════════════════════════════════════════════════════════
  // 1. MULTI-TIMEFRAME SUPPORT & RESISTANCE
  // ═══════════════════════════════════════════════════════════

  /**
   * Detect swing highs and swing lows from OHLCV data.
   * A swing high is a candle whose high is higher than `strength` candles on each side.
   * A swing low is a candle whose low is lower than `strength` candles on each side.
   */
  function detectSwings(candles, strength = 5) {
    const swingHighs = [];
    const swingLows = [];

    for (let i = strength; i < candles.length - strength; i++) {
      let isHigh = true;
      let isLow = true;

      for (let j = 1; j <= strength; j++) {
        if (candles[i].high <= candles[i - j].high || candles[i].high <= candles[i + j].high) {
          isHigh = false;
        }
        if (candles[i].low >= candles[i - j].low || candles[i].low >= candles[i + j].low) {
          isLow = false;
        }
      }

      if (isHigh) swingHighs.push({ index: i, price: candles[i].high, time: candles[i].time });
      if (isLow) swingLows.push({ index: i, price: candles[i].low, time: candles[i].time });
    }

    return { swingHighs, swingLows };
  }

  /**
   * Cluster nearby price levels into support/resistance zones.
   * Groups swing points that are within `tolerance` percentage of each other.
   */
  function clusterLevels(points, tolerance = 0.003) {
    if (!points.length) return [];

    const sorted = [...points].sort((a, b) => a.price - b.price);
    const clusters = [];
    let currentCluster = [sorted[0]];

    for (let i = 1; i < sorted.length; i++) {
      const priceDiff = Math.abs(sorted[i].price - currentCluster[0].price) / currentCluster[0].price;
      if (priceDiff <= tolerance) {
        currentCluster.push(sorted[i]);
      } else {
        clusters.push(currentCluster);
        currentCluster = [sorted[i]];
      }
    }
    clusters.push(currentCluster);

    return clusters.map(cluster => {
      const avgPrice = cluster.reduce((sum, p) => sum + p.price, 0) / cluster.length;
      const touches = cluster.length;
      const lastTouch = cluster[cluster.length - 1].time;
      return { price: avgPrice, touches, lastTouch, strength: touches };
    });
  }

  /**
   * Multi-timeframe S/R detection.
   * Takes candles from multiple timeframes and merges their S/R levels.
   */
  function detectMTFSupportResistance(candlesByTF, currentPrice) {
    const allLevels = [];
    const tfWeights = { '1m': 0.3, '3m': 0.4, '5m': 0.5, '15m': 0.7, '30m': 0.8, '1h': 1.0, '2h': 1.1, '4h': 1.3, '6h': 1.4, '1d': 1.8, '1w': 2.0 };

    for (const [tf, candles] of Object.entries(candlesByTF)) {
      if (!candles || candles.length < 20) continue;

      const strength = tf === '1m' || tf === '3m' ? 3 : tf === '5m' || tf === '15m' ? 5 : 7;
      const { swingHighs, swingLows } = detectSwings(candles, strength);
      const weight = tfWeights[tf] || 1.0;

      const resistanceLevels = clusterLevels(swingHighs);
      const supportLevels = clusterLevels(swingLows);

      resistanceLevels.forEach(level => {
        allLevels.push({
          price: level.price,
          type: level.price >= currentPrice ? 'resistance' : 'support',
          touches: level.touches,
          strength: level.strength * weight,
          timeframe: tf,
          lastTouch: level.lastTouch,
          source: 'sr'
        });
      });

      supportLevels.forEach(level => {
        allLevels.push({
          price: level.price,
          type: level.price >= currentPrice ? 'resistance' : 'support',
          touches: level.touches,
          strength: level.strength * weight,
          timeframe: tf,
          lastTouch: level.lastTouch,
          source: 'sr'
        });
      });
    }

    // Merge across timeframes
    const merged = clusterLevels(allLevels.map(l => ({ price: l.price, time: l.lastTouch })), 0.002);

    return merged.map(m => {
      const matching = allLevels.filter(l => Math.abs(l.price - m.price) / m.price < 0.003);
      const timeframes = [...new Set(matching.map(l => l.timeframe))];
      const totalStrength = matching.reduce((s, l) => s + l.strength, 0);
      return {
        price: m.price,
        type: m.price >= currentPrice ? 'resistance' : 'support',
        touches: m.touches,
        strength: totalStrength,
        timeframes,
        mtfConfluence: timeframes.length,
        source: 'sr'
      };
    }).sort((a, b) => b.strength - a.strength).slice(0, 20);
  }


  // ═══════════════════════════════════════════════════════════
  // 2. SMART MONEY CONCEPTS (SMC)
  // ═══════════════════════════════════════════════════════════

  /**
   * Detect Break of Structure (BOS) and Change of Character (CHoCH).
   * BOS: Price breaks a swing high/low in the direction of the trend.
   * CHoCH: Price breaks a swing high/low against the trend direction.
   */
  function detectMarketStructure(candles, strength = 5) {
    const { swingHighs, swingLows } = detectSwings(candles, strength);
    const events = [];
    let trend = null; // 'bullish' | 'bearish' | null

    // Interleave swing highs and lows by index
    const allSwings = [
      ...swingHighs.map(s => ({ ...s, swingType: 'high' })),
      ...swingLows.map(s => ({ ...s, swingType: 'low' }))
    ].sort((a, b) => a.index - b.index);

    let lastHH = null, lastHL = null, lastLH = null, lastLL = null;

    for (let i = 1; i < allSwings.length; i++) {
      const curr = allSwings[i];
      const prev = allSwings.filter(s => s.swingType === curr.swingType && s.index < curr.index).pop();
      if (!prev) continue;

      if (curr.swingType === 'high') {
        if (curr.price > prev.price) {
          // Break of previous swing high
          lastHH = curr;
          const evType = (trend === 'bearish') ? 'CHoCH' : 'BOS';
          events.push({
            type: evType,
            direction: 'bullish',
            levelPrice: prev.price,
            breakPrice: curr.price,
            price: prev.price,
            startTime: prev.time,
            time: curr.time,
            startIndex: prev.index,
            index: curr.index
          });
          trend = 'bullish';
        } else {
          lastLH = curr;
          if (trend === 'bullish') {
            events.push({
              type: 'CHoCH',
              direction: 'bearish',
              levelPrice: curr.price,
              breakPrice: curr.price,
              price: curr.price,
              startTime: prev.time,
              time: curr.time,
              startIndex: prev.index,
              index: curr.index
            });
            trend = 'bearish';
          }
        }
      } else {
        if (curr.price < prev.price) {
          // Break of previous swing low
          lastLL = curr;
          const evType = (trend === 'bullish') ? 'CHoCH' : 'BOS';
          events.push({
            type: evType,
            direction: 'bearish',
            levelPrice: prev.price,
            breakPrice: curr.price,
            price: prev.price,
            startTime: prev.time,
            time: curr.time,
            startIndex: prev.index,
            index: curr.index
          });
          trend = 'bearish';
        } else {
          lastHL = curr;
          if (trend === 'bearish') {
            events.push({
              type: 'CHoCH',
              direction: 'bullish',
              levelPrice: curr.price,
              breakPrice: curr.price,
              price: curr.price,
              startTime: prev.time,
              time: curr.time,
              startIndex: prev.index,
              index: curr.index
            });
            trend = 'bullish';
          }
        }
      }
    }

    return { events, trend, lastHH, lastHL, lastLH, lastLL };
  }

  /**
   * Detect Order Blocks — aggressive institutional candles before a strong move.
   * Bullish OB: Last bearish candle before a strong bullish move that breaks structure.
   * Bearish OB: Last bullish candle before a strong bearish move that breaks structure.
   */
  function detectOrderBlocks(candles, lookback = 100) {
    const obs = [];
    const breakerBlocks = [];
    const start = Math.max(0, candles.length - lookback);

    for (let i = start + 2; i < candles.length; i++) {
      const prev = candles[i - 1];
      const curr = candles[i];

      // Bullish OB: bearish candle followed by strong bullish move
      if (prev.close < prev.open) { // prev is bearish
        const moveSize = (curr.close - prev.low) / prev.low;
        if (moveSize > 0.002 && curr.close > prev.open) {
          obs.push({
            type: 'bullish',
            high: Math.max(prev.open, prev.close),
            low: prev.low,
            candleHigh: prev.high,
            time: prev.time,
            endTime: curr.time,
            index: i - 1,
            strength: moveSize,
            mitigated: false,
            broken: false
          });
        }
      }

      // Bearish OB: bullish candle followed by strong bearish move
      if (prev.close > prev.open) { // prev is bullish
        const moveSize = (prev.high - curr.close) / prev.high;
        if (moveSize > 0.002 && curr.close < prev.open) {
          obs.push({
            type: 'bearish',
            high: prev.high,
            low: Math.min(prev.open, prev.close),
            candleLow: prev.low,
            time: prev.time,
            endTime: curr.time,
            index: i - 1,
            strength: moveSize,
            mitigated: false,
            broken: false
          });
        }
      }
    }

    // Check if OBs have been mitigated or broken into Breaker Blocks
    obs.forEach(ob => {
      for (let i = ob.index + 2; i < candles.length; i++) {
        const c = candles[i];

        // Bullish OB
        if (ob.type === 'bullish') {
          // If price closes below ob.low, this Bullish OB has FAILED -> converts to Bearish Breaker!
          if (c.close < ob.low) {
            ob.broken = true;
            breakerBlocks.push({
              type: 'bearish_breaker',
              high: ob.high,
              low: ob.low,
              time: ob.time,
              brokenTime: c.time,
              index: ob.index,
              brokenIndex: i,
              mitigated: false
            });
            break;
          } else if (c.low <= ob.high && c.low >= ob.low) {
            ob.mitigated = true;
          }
        }

        // Bearish OB
        if (ob.type === 'bearish') {
          // If price closes above ob.high, this Bearish OB has FAILED -> converts to Bullish Breaker!
          if (c.close > ob.high) {
            ob.broken = true;
            breakerBlocks.push({
              type: 'bullish_breaker',
              high: ob.high,
              low: ob.low,
              time: ob.time,
              brokenTime: c.time,
              index: ob.index,
              brokenIndex: i,
              mitigated: false
            });
            break;
          } else if (c.high >= ob.low && c.high <= ob.high) {
            ob.mitigated = true;
          }
        }
      }
    });

    // Check breaker block mitigation on subsequent candles
    breakerBlocks.forEach(bb => {
      for (let i = bb.brokenIndex + 1; i < candles.length; i++) {
        const c = candles[i];
        if (bb.type === 'bearish_breaker' && c.high >= bb.low && c.high <= bb.high) {
          bb.mitigated = true;
          break;
        }
        if (bb.type === 'bullish_breaker' && c.low <= bb.high && c.low >= bb.low) {
          bb.mitigated = true;
          break;
        }
      }
    });

    const activeOBs = obs.filter(ob => !ob.mitigated && !ob.broken).slice(-8);
    const activeBreakers = breakerBlocks.filter(bb => !bb.mitigated).slice(-6);

    // Return array with property attachments for backwards compatibility
    const result = activeOBs;
    result.orderBlocks = activeOBs;
    result.breakerBlocks = activeBreakers;
    return result;
  }

  /**
   * Detect Fair Value Gaps (FVG) — imbalances in price where a gap exists
   * between candle wicks, suggesting unfinished institutional business.
   */
  function detectFVG(candles, lookback = 80) {
    const fvgs = [];
    const start = Math.max(0, candles.length - lookback);

    for (let i = start + 2; i < candles.length; i++) {
      const c1 = candles[i - 2];
      const c2 = candles[i - 1];
      const c3 = candles[i];

      // Bullish FVG: gap between c1 high and c3 low
      if (c3.low > c1.high) {
        const gapSize = (c3.low - c1.high) / c1.high;
        if (gapSize > 0.0005) {
          fvgs.push({
            type: 'bullish',
            high: c3.low,
            low: c1.high,
            time: c2.time,
            index: i - 1,
            gapSize,
            filled: false
          });
        }
      }

      // Bearish FVG: gap between c3 high and c1 low
      if (c1.low > c3.high) {
        const gapSize = (c1.low - c3.high) / c3.high;
        if (gapSize > 0.0005) {
          fvgs.push({
            type: 'bearish',
            high: c1.low,
            low: c3.high,
            time: c2.time,
            index: i - 1,
            gapSize,
            filled: false
          });
        }
      }
    }

    // Check fill status
    fvgs.forEach(fvg => {
      for (let i = fvg.index + 2; i < candles.length; i++) {
        if (fvg.type === 'bullish' && candles[i].low <= fvg.low) { fvg.filled = true; break; }
        if (fvg.type === 'bearish' && candles[i].high >= fvg.high) { fvg.filled = true; break; }
      }
    });

    return fvgs.filter(f => !f.filled).slice(-8);
  }

  /**
   * Detect Liquidity Pools — clusters of equal highs/lows where stop losses accumulate.
   */
  function detectLiquidityPools(candles, lookback = 100, tolerance = 0.001) {
    const pools = [];
    const start = Math.max(0, candles.length - lookback);
    const subset = candles.slice(start);

    // Equal Highs (sell-side liquidity above)
    for (let i = 0; i < subset.length; i++) {
      let equalHighCount = 0;
      for (let j = i + 1; j < subset.length && j < i + 20; j++) {
        if (Math.abs(subset[j].high - subset[i].high) / subset[i].high < tolerance) {
          equalHighCount++;
        }
      }
      if (equalHighCount >= 2) {
        pools.push({
          type: 'sell_side',
          price: subset[i].high,
          time: subset[i].time,
          touches: equalHighCount + 1,
          swept: false
        });
      }
    }

    // Equal Lows (buy-side liquidity below)
    for (let i = 0; i < subset.length; i++) {
      let equalLowCount = 0;
      for (let j = i + 1; j < subset.length && j < i + 20; j++) {
        if (Math.abs(subset[j].low - subset[i].low) / subset[i].low < tolerance) {
          equalLowCount++;
        }
      }
      if (equalLowCount >= 2) {
        pools.push({
          type: 'buy_side',
          price: subset[i].low,
          time: subset[i].time,
          touches: equalLowCount + 1,
          swept: false
        });
      }
    }

    // Cluster nearby pools
    const clustered = clusterLevels(pools.map(p => ({ price: p.price, time: p.time })), tolerance);
    return clustered.map(c => {
      const matching = pools.filter(p => Math.abs(p.price - c.price) / c.price < tolerance * 2);
      return {
        type: matching[0]?.type || 'unknown',
        price: c.price,
        touches: c.touches,
        swept: false,
        source: 'liquidity'
      };
    }).slice(0, 10);
  }

  // ═══════════════════════════════════════════════════════════
  // 2b. MULTI-TIMEFRAME SMC & BREAKER BLOCKS
  // ═══════════════════════════════════════════════════════════

  const TF_WEIGHT = { '1m': 1, '3m': 2, '5m': 3, '15m': 4, '30m': 5, '1h': 6, '2h': 7, '4h': 8, '6h': 9, '1d': 10, '1w': 11 };
  const TF_COLORS = {
    '1d': { primary: '#ab47bc', bg: 'rgba(171,71,188,0.25)', label: '1D' },
    '4h': { primary: '#ff9800', bg: 'rgba(255,152,0,0.25)', label: '4H' },
    '1h': { primary: '#00e5ff', bg: 'rgba(0,229,255,0.25)', label: '1H' },
    '15m': { primary: '#00e676', bg: 'rgba(0,230,118,0.25)', label: '15m' },
    '5m': { primary: '#e040fb', bg: 'rgba(224,64,251,0.25)', label: '5m' },
    '1m': { primary: '#00f5ff', bg: 'rgba(0,245,255,0.25)', label: '1m' }
  };

  /**
   * Multi-Timeframe SMC Extraction Engine.
   * Extracts Order Blocks, Breaker Blocks, FVGs, and Liquidity Pools across 1D, 4H, 1H, 15m, 5m.
   */
  function detectMTFSMC(candlesByTF, currentTF = '5m', currentPrice = 0, lookback = 100) {
    const result = {
      orderBlocks: [],
      breakerBlocks: [],
      fvg: [],
      liquidityPools: []
    };

    const currentWeight = TF_WEIGHT[currentTF] || 3;
    const sortedTFs = Object.keys(candlesByTF).sort((a, b) => (TF_WEIGHT[b] || 0) - (TF_WEIGHT[a] || 0));

    sortedTFs.forEach(tf => {
      const candles = candlesByTF[tf];
      if (!candles || candles.length < 15) return;

      const tfWeight = TF_WEIGHT[tf] || 4;
      const isHTF = tfWeight > currentWeight;
      const tfMeta = TF_COLORS[tf] || { primary: '#ff9800', bg: 'rgba(255,152,0,0.25)', label: tf.toUpperCase() };

      // 1. Order Blocks & Breakers
      const obData = detectOrderBlocks(candles, lookback);
      const obs = obData.orderBlocks || obData;
      const breakers = obData.breakerBlocks || [];

      obs.forEach(ob => {
        result.orderBlocks.push({
          ...ob,
          tf,
          tfWeight,
          isHTF,
          label: `[${tfMeta.label} ${ob.type === 'bullish' ? 'Bullish' : 'Bearish'} OB]`,
          color: tfMeta.primary,
          bgColor: tfMeta.bg
        });
      });

      breakers.forEach(bb => {
        result.breakerBlocks.push({
          ...bb,
          tf,
          tfWeight,
          isHTF,
          label: `[${tfMeta.label} ${bb.type === 'bullish_breaker' ? 'Bullish' : 'Bearish'} Breaker]`,
          color: bb.type === 'bullish_breaker' ? '#00e676' : '#ff5252',
          bgColor: bb.type === 'bullish_breaker' ? 'rgba(0,230,118,0.2)' : 'rgba(255,82,82,0.2)'
        });
      });

      // 2. FVGs
      const fvgs = detectFVG(candles, lookback);
      fvgs.forEach(f => {
        result.fvg.push({
          ...f,
          tf,
          tfWeight,
          isHTF,
          label: `[${tfMeta.label} ${f.type === 'bullish' ? 'Bull' : 'Bear'} FVG]`,
          color: tfMeta.primary,
          midPrice: (f.high + f.low) / 2
        });
      });

      // 3. Liquidity Pools
      const pools = detectLiquidityPools(candles, lookback);
      pools.forEach(p => {
        result.liquidityPools.push({
          ...p,
          tf,
          tfWeight,
          isHTF,
          label: `[${tfMeta.label} ${p.type === 'buy_side' ? 'BSL (Equal Highs)' : 'SSL (Equal Lows)'}]`,
          color: p.type === 'buy_side' ? '#00e676' : '#ff1744'
        });
      });
    });

    return result;
  }

  /**
   * Top-Down Institutional Execution Planning Engine.
   * Connects HTF POIs (4H/1D OB, Breaker, FVG) with LTF (1m/5m) confirmation to formulate
   * a precision Entry, Invalidation Stop Loss, and Take Profit targets with exact R:R.
   */
  function detectExecutionPlan(currentPrice, ltfCandles, mtfSMC, ictAnalysis, currentTF = '5m') {
    if (!currentPrice || !ltfCandles || ltfCandles.length < 10) return null;

    // Look for active HTF POIs near current price (within 1.2% range)
    const htfOBs = (mtfSMC?.orderBlocks || []).filter(o => o.isHTF);
    const htfBreakers = (mtfSMC?.breakerBlocks || []).filter(b => b.isHTF);
    const htfFVGs = (mtfSMC?.fvg || []).filter(f => f.isHTF);
    const htfPools = (mtfSMC?.liquidityPools || []).filter(p => p.isHTF);

    // Find engaged HTF POI
    let engagedPOI = null;
    for (const ob of htfOBs) {
      if (currentPrice >= ob.low * 0.998 && currentPrice <= ob.high * 1.002) {
        engagedPOI = { type: 'OB', obj: ob, direction: ob.type };
        break;
      }
    }
    if (!engagedPOI) {
      for (const bb of htfBreakers) {
        if (currentPrice >= bb.low * 0.998 && currentPrice <= bb.high * 1.002) {
          engagedPOI = { type: 'BREAKER', obj: bb, direction: bb.type.includes('bullish') ? 'bullish' : 'bearish' };
          break;
        }
      }
    }
    if (!engagedPOI) {
      for (const f of htfFVGs) {
        if (currentPrice >= f.low * 0.998 && currentPrice <= f.high * 1.002) {
          engagedPOI = { type: 'FVG', obj: f, direction: f.type };
          break;
        }
      }
    }

    // Recent LTF Swings for invalidation
    const ltfSwings = detectSwings(ltfCandles, 3);
    const recentHighs = ltfSwings.swingHighs;
    const recentLows = ltfSwings.swingLows;

    // Check localized MSS / CHoCH on LTF
    const ltfStructure = detectMarketStructure(ltfCandles, 3);
    const lastEvent = ltfStructure.events?.slice(-1)[0];
    const ltfFVGs = detectFVG(ltfCandles, currentTF).filter(f => !f.broken && !f.mitigated);
    const tfLower = String(currentTF || '5m').toLowerCase();
    const maxPct = (tfLower === '1m' || tfLower === '3m') ? 0.0018 : (tfLower === '5m' ? 0.0025 : (tfLower === '15m' ? 0.0035 : 0.0060));
    const minStop = currentPrice * 0.0003;
    const maxScalpSL = currentPrice * maxPct;
    const estScalpSL = currentPrice * (maxPct * 0.65);

    if (engagedPOI) {
      const isBullish = engagedPOI.direction === 'bullish';
      const matchingFVG = [...ltfFVGs].reverse().find(f => f.type === (isBullish ? 'bullish' : 'bearish'));
      let entry = currentPrice;
      let sl;
      if (matchingFVG) {
        if (isBullish && matchingFVG.high < currentPrice) entry = matchingFVG.midPrice || ((matchingFVG.low + matchingFVG.high) / 2);
        else if (!isBullish && matchingFVG.low > currentPrice) entry = matchingFVG.midPrice || ((matchingFVG.low + matchingFVG.high) / 2);
        sl = isBullish ? (matchingFVG.low - minStop) : (matchingFVG.high + minStop);
      } else if (isBullish) {
        const lastLow = recentLows.length > 0 ? recentLows[recentLows.length - 1].price : (entry - estScalpSL);
        sl = lastLow * 0.9997;
      } else {
        const lastHigh = recentHighs.length > 0 ? recentHighs[recentHighs.length - 1].price : (entry + estScalpSL);
        sl = lastHigh * 1.0003;
      }

      let risk = Math.abs(entry - sl);
      if (risk < minStop) { sl = isBullish ? (entry - minStop) : (entry + minStop); risk = minStop; }
      if (risk > maxScalpSL) { sl = isBullish ? (entry - maxScalpSL) : (entry + maxScalpSL); risk = maxScalpSL; }

      const minTP = Math.max(risk * 1.8, currentPrice * 0.0008);
      const maxTP = risk * 3.5;
      const pool = isBullish
        ? htfPools.find(p => p.type === 'buy_side' && p.price >= entry + minTP && p.price <= entry + maxTP)
        : htfPools.find(p => p.type === 'sell_side' && p.price <= entry - minTP && p.price >= entry - maxTP);
      const tp = pool ? pool.price : (isBullish ? (entry + risk * 2.5) : (entry - risk * 2.5));
      const rr = (Math.abs(tp - entry) / risk).toFixed(2);

      const isConfirmedCHoCH = lastEvent?.type === 'CHoCH' && lastEvent?.direction === (isBullish ? 'bullish' : 'bearish');
      const isAplus = isConfirmedCHoCH && matchingFVG && Number(rr) >= 2.0;

      return {
        setupType: isBullish ? 'LONG' : 'SHORT',
        status: isAplus ? 'TRIGGERED (MSS Confirmed)' : 'WAITING_TRIGGER',
        htfZone: `${engagedPOI.obj.label}`,
        tf: engagedPOI.obj.tf,
        entryPrice: entry,
        stopLoss: sl,
        takeProfit: tp,
        riskReward: `${rr} R`,
        rationale: isAplus
          ? `Retest of ${engagedPOI.obj.label} -> Confirmed ${currentTF.toUpperCase()} CHoCH + FVG`
          : `Inside ${engagedPOI.obj.label} -> Awaiting ${currentTF.toUpperCase()} CHoCH in ${isBullish ? 'Discount' : 'Premium'}`,
        timestamp: ltfCandles[ltfCandles.length - 1].time
      };
    }

    // Default institutional setup based on nearest prominent HTF POI (projected tight scalp SL)
    const nearestOB = htfOBs[0] || htfBreakers[0];
    if (nearestOB) {
      const isBull = nearestOB.type.includes('bullish');
      const entry = isBull ? nearestOB.high : nearestOB.low;
      const sl = isBull ? (entry - estScalpSL) : (entry + estScalpSL);
      const risk = Math.abs(entry - sl);
      const tp = isBull ? (entry + risk * 2.5) : (entry - risk * 2.5);
      return {
        setupType: isBull ? 'LONG' : 'SHORT',
        status: 'MONITORING_POI',
        htfZone: `${nearestOB.label}`,
        tf: nearestOB.tf,
        entryPrice: entry,
        stopLoss: sl,
        takeProfit: tp,
        riskReward: '2.50 R',
        rationale: `Monitoring price approach towards ${nearestOB.label} for LTF ${currentTF} scalp entry`,
        timestamp: ltfCandles[ltfCandles.length - 1].time
      };
    }

    return null;
  }


  // ═══════════════════════════════════════════════════════════
  // 3. ICT CONCEPTS
  // ═══════════════════════════════════════════════════════════

  /**
   * Determine Optimal Trade Entry (OTE) zones using Fibonacci levels.
   * OTE is the 61.8%-79% retracement zone of the most recent swing.
   */
  function detectOTE(candles, trend) {
    const { swingHighs, swingLows } = detectSwings(candles, 5);
    if (swingHighs.length < 1 || swingLows.length < 1) return null;

    const lastHigh = swingHighs[swingHighs.length - 1];
    const lastLow = swingLows[swingLows.length - 1];

    if (trend === 'bullish' && lastLow.index > lastHigh.index - 10) {
      // Bullish trend — OTE on pullback
      const range = lastHigh.price - lastLow.price;
      return {
        direction: 'long',
        high: lastHigh.price,
        low: lastLow.price,
        ote618: lastHigh.price - range * 0.618,
        ote705: lastHigh.price - range * 0.705,
        ote786: lastHigh.price - range * 0.786,
        swingHigh: lastHigh,
        swingLow: lastLow
      };
    } else if (trend === 'bearish' && lastHigh.index > lastLow.index - 10) {
      const range = lastHigh.price - lastLow.price;
      return {
        direction: 'short',
        high: lastHigh.price,
        low: lastLow.price,
        ote618: lastLow.price + range * 0.618,
        ote705: lastLow.price + range * 0.705,
        ote786: lastLow.price + range * 0.786,
        swingHigh: lastHigh,
        swingLow: lastLow
      };
    }

    return null;
  }

  /**
   * Identify Kill Zones — specific time windows where institutional activity is highest.
   * For crypto, adapted from forex kill zones to 24/7 market.
   * - Asian Session:  00:00 - 08:00 UTC (accumulation)
   * - London Session: 08:00 - 12:00 UTC (distribution)
   * - NY Session:    13:00 - 17:00 UTC (distribution)
   * - London Close:  15:00 - 17:00 UTC (reversal zone)
   */
  function getKillZoneStatus() {
    const now = new Date();
    const utcH = now.getUTCHours();
    const utcM = now.getUTCMinutes();
    const minutesSinceMidnight = utcH * 60 + utcM;

    const killZones = [
      { name: 'Asian Kill Zone', start: 0, end: 240, type: 'accumulation', color: '#448aff' },   // 00:00-04:00 UTC
      { name: 'London Open', start: 420, end: 600, type: 'distribution', color: '#ff6b35' },     // 07:00-10:00 UTC
      { name: 'NY Open', start: 720, end: 900, type: 'distribution', color: '#e040fb' },         // 12:00-15:00 UTC
      { name: 'London Close', start: 900, end: 1020, type: 'reversal', color: '#ff1744' }        // 15:00-17:00 UTC
    ];

    const active = killZones.filter(kz => minutesSinceMidnight >= kz.start && minutesSinceMidnight < kz.end);
    return {
      activeZones: active,
      currentSession: active.length > 0 ? active[active.length - 1].name : 'Off-Session',
      isKillZone: active.length > 0
    };
  }

  /**
   * Detect Premium & Discount zones (ICT concept).
   * Above 50% of range = Premium (sell zone), Below 50% = Discount (buy zone).
   */
  function detectPremiumDiscount(candles, lookback = 50) {
    const subset = candles.slice(-lookback);
    const high = Math.max(...subset.map(c => c.high));
    const low = Math.min(...subset.map(c => c.low));
    const range = high - low;
    const equilibrium = low + range * 0.5;
    const currentPrice = subset[subset.length - 1].close;

    const position = (currentPrice - low) / range;

    return {
      high,
      low,
      equilibrium,
      currentPrice,
      position: position, // 0 = at low, 1 = at high
      zone: position > 0.5 ? 'premium' : 'discount',
      percentage: (position * 100).toFixed(1),
      fibLevels: {
        '0': low,
        '0.236': low + range * 0.236,
        '0.382': low + range * 0.382,
        '0.5': equilibrium,
        '0.618': low + range * 0.618,
        '0.705': low + range * 0.705,
        '0.786': low + range * 0.786,
        '1': high
      }
    };
  }

  /**
   * Detect Market Structure Shift (MSS) — a key ICT concept.
   * MSS is confirmed when price displaces through a recent swing point with momentum.
   */
  function detectMSS(candles) {
    const { events, trend } = detectMarketStructure(candles, 3);
    const recentEvents = events.slice(-5);
    const mssEvents = recentEvents.filter(e => e.type === 'CHoCH');
    return {
      shifts: mssEvents,
      lastShift: mssEvents.length > 0 ? mssEvents[mssEvents.length - 1] : null,
      currentTrend: trend
    };
  }


  // ═══════════════════════════════════════════════════════════
  // 4. STANDARD DEVIATION ANALYSIS
  // ═══════════════════════════════════════════════════════════

  /**
   * Calculate standard deviation bands around a mean (similar to Bollinger Bands
   * but purely statistical).
   */
  function calculateStdDevBands(candles, period = 20) {
    if (candles.length < period) return null;

    const closes = candles.map(c => c.close);
    const bands = {
      mean: [],
      plus1: [],
      plus2: [],
      plus3: [],
      minus1: [],
      minus2: [],
      minus3: []
    };

    for (let i = period - 1; i < closes.length; i++) {
      const slice = closes.slice(i - period + 1, i + 1);
      const mean = slice.reduce((s, v) => s + v, 0) / period;
      const variance = slice.reduce((s, v) => s + Math.pow(v - mean, 2), 0) / period;
      const stdDev = Math.sqrt(variance);

      const time = candles[i].time;
      bands.mean.push({ time, value: mean });
      bands.plus1.push({ time, value: mean + stdDev });
      bands.plus2.push({ time, value: mean + 2 * stdDev });
      bands.plus3.push({ time, value: mean + 3 * stdDev });
      bands.minus1.push({ time, value: mean - stdDev });
      bands.minus2.push({ time, value: mean - 2 * stdDev });
      bands.minus3.push({ time, value: mean - 3 * stdDev });
    }

    // Current values
    const last = bands.mean.length - 1;
    return {
      series: bands,
      current: {
        mean: bands.mean[last]?.value,
        plus1: bands.plus1[last]?.value,
        plus2: bands.plus2[last]?.value,
        plus3: bands.plus3[last]?.value,
        minus1: bands.minus1[last]?.value,
        minus2: bands.minus2[last]?.value,
        minus3: bands.minus3[last]?.value
      }
    };
  }

  /**
   * Determine price position relative to standard deviation bands.
   */
  function getStdDevPosition(price, bands) {
    if (!bands) return null;
    const { current } = bands;
    if (price > current.plus2) return { position: 'extreme_overbought', sigma: '+2σ+', signal: 'SELL' };
    if (price > current.plus1) return { position: 'overbought', sigma: '+1σ to +2σ', signal: 'CAUTION' };
    if (price > current.mean) return { position: 'above_mean', sigma: 'Mean to +1σ', signal: 'NEUTRAL' };
    if (price > current.minus1) return { position: 'below_mean', sigma: '-1σ to Mean', signal: 'NEUTRAL' };
    if (price > current.minus2) return { position: 'oversold', sigma: '-2σ to -1σ', signal: 'CAUTION' };
    return { position: 'extreme_oversold', sigma: '-2σ-', signal: 'BUY' };
  }

  /**
   * Detect AOX / ICT Manipulation-Leg Standard Deviation Projections (-1, -1.5, -2, -2.5, -4).
   */
  function detectManipulationSD(candles, structure) {
    if (!candles || candles.length < 15) return null;
    const { swingHighs, swingLows } = detectSwings(candles, 3);
    if (!swingHighs.length || !swingLows.length) return null;

    const lastClose = candles[candles.length - 1].close;
    const minSpan = lastClose * 0.0005;
    const events = (structure?.events || []).slice().reverse();

    const build = (dir, mLow, mHigh, startT, endT, extIdx, mssIdx, mssT, evLabel, swept) => {
      const span = mHigh - mLow;
      if (span <= minSpan) return null;
      const checkFrom = (mssIdx != null && mssIdx >= 0) ? mssIdx + 1 : extIdx + 1;
      const ratios = [1.0, 1.5, 2.0, 2.5, 4.0];
      const levels = {};
      const hitLevels = {};
      let sniperOteZone;
      let invalidated = false;
      if (dir === 'bearish') {
        levels['1.0'] = mHigh;
        levels['0.5'] = mLow + 0.5 * span;
        levels['0.0'] = mLow;
        ratios.forEach(r => { levels[`-${r}`] = mLow - r * span; });
        sniperOteZone = [mLow + 0.618 * span, mLow + 0.786 * span];
        let postLow = lastClose;
        for (let i = extIdx + 1; i < candles.length; i++) postLow = Math.min(postLow, candles[i].low);
        ratios.forEach(r => { hitLevels[`-${r}`] = postLow <= levels[`-${r}`]; });
        for (let i = checkFrom; i < candles.length; i++) {
          if (candles[i].high > mHigh) { invalidated = true; break; }
        }
      } else {
        levels['1.0'] = mLow;
        levels['0.5'] = mHigh - 0.5 * span;
        levels['0.0'] = mHigh;
        ratios.forEach(r => { levels[`-${r}`] = mHigh + r * span; });
        sniperOteZone = [mHigh - 0.786 * span, mHigh - 0.618 * span];
        let postHigh = lastClose;
        for (let i = extIdx + 1; i < candles.length; i++) postHigh = Math.max(postHigh, candles[i].high);
        ratios.forEach(r => { hitLevels[`-${r}`] = postHigh >= levels[`-${r}`]; });
        for (let i = checkFrom; i < candles.length; i++) {
          if (candles[i].low < mLow) { invalidated = true; break; }
        }
      }
      let currentZone = 'Inside Leg (0.0 – 1.0)';
      const [oteLo, oteHi] = sniperOteZone;
      if ((dir === 'bearish' && lastClose > levels['1.0']) || (dir === 'bullish' && lastClose < levels['1.0'])) {
        currentZone = 'Invalidated (>1.0 Leg)';
      } else if (lastClose >= oteLo && lastClose <= oteHi) {
        currentZone = 'AOX OTE Sniper Zone (61.8–78.6%)';
      } else if ((dir === 'bearish' && lastClose < levels['0.0']) || (dir === 'bullish' && lastClose > levels['0.0'])) {
        const bands = [
          ['0.0 to -1.0 SD', levels['0.0'], levels['-1']],
          ['-1.0 to -1.5 SD', levels['-1'], levels['-1.5']],
          ['-1.5 to -2.0 SD', levels['-1.5'], levels['-2']],
          ['-2.0 to -2.5 SD (Sweet Spot)', levels['-2'], levels['-2.5']],
          ['-2.5 to -4.0 SD', levels['-2.5'], levels['-4']]
        ];
        currentZone = 'Beyond -4.0 SD (Exhausted)';
        for (const [label, b0, b1] of bands) {
          if ((dir === 'bearish' && b0 >= lastClose && lastClose >= b1) || (dir === 'bullish' && b0 <= lastClose && lastClose <= b1)) {
            currentZone = label;
            break;
          }
        }
      }
      return {
        sd: {
          direction: dir,
          legStartTime: startT,
          legEndTime: endT,
          mssTime: mssT,
          legHigh: mHigh,
          legLow: mLow,
          legSize: span,
          sweptLiquidity: swept,
          mssType: evLabel,
          levels,
          hitLevels,
          sniperOteZone,
          confluence: {},
          currentZone
        },
        invalidated
      };
    };

    let fallback = null;
    for (const ev of events) {
      const evIdx = candles.findIndex(c => c.time >= ev.time);
      if (evIdx <= 2) continue;
      if (ev.direction === 'bearish') {
        const peak = swingHighs.filter(h => h.index < evIdx).slice(-1)[0];
        if (!peak) continue;
        const origin = swingLows.filter(l => l.index < peak.index).slice(-1)[0];
        if (!origin) continue;
        const swept = swingHighs.some(h => h.index < origin.index && origin.index - h.index <= 40 && h.price < peak.price);
        const res = build('bearish', origin.price, peak.price, origin.time, peak.time, peak.index, evIdx, ev.time, ev.type, swept);
        if (res) {
          if (!fallback) fallback = res.sd;
          if (!res.invalidated) return res.sd;
        }
      } else {
        const trough = swingLows.filter(l => l.index < evIdx).slice(-1)[0];
        if (!trough) continue;
        const origin = swingHighs.filter(h => h.index < trough.index).slice(-1)[0];
        if (!origin) continue;
        const swept = swingLows.some(l => l.index < origin.index && origin.index - l.index <= 40 && l.price > trough.price);
        const res = build('bullish', trough.price, origin.price, origin.time, trough.time, trough.index, evIdx, ev.time, ev.type, swept);
        if (res) {
          if (!fallback) fallback = res.sd;
          if (!res.invalidated) return res.sd;
        }
      }
    }
    if (fallback) return fallback;

    const h = swingHighs[swingHighs.length - 1];
    const l = swingLows[swingLows.length - 1];
    if (h.index > l.index && h.price > l.price) {
      return build('bearish', l.price, h.price, l.time, h.time, h.index, null, null, 'SWING', false)?.sd || null;
    }
    if (l.index > h.index && h.price > l.price) {
      return build('bullish', l.price, h.price, h.time, l.time, l.index, null, null, 'SWING', false)?.sd || null;
    }
    return null;
  }


  // ═══════════════════════════════════════════════════════════
  // 5. MSNR ANALYSIS (Mean, Standard deviation, Normal distribution, Regression)
  // ═══════════════════════════════════════════════════════════

  /**
   * Full MSNR analysis suite.
   * M = Mean analysis (weighted moving averages, price position)
   * S = Standard deviation (volatility bands)
   * N = Normal distribution (skewness, kurtosis of returns)
   * R = Regression (linear regression channel with projection)
   */
  function calculateMSNR(candles, period = 50) {
    if (candles.length < period) return null;

    const closes = candles.map(c => c.close);
    const subset = closes.slice(-period);
    const returns = [];
    for (let i = 1; i < subset.length; i++) {
      returns.push((subset[i] - subset[i - 1]) / subset[i - 1]);
    }

    // === M: Mean ===
    const mean = subset.reduce((s, v) => s + v, 0) / subset.length;
    const returnMean = returns.reduce((s, v) => s + v, 0) / returns.length;

    // === S: Standard Deviation ===
    const variance = subset.reduce((s, v) => s + Math.pow(v - mean, 2), 0) / subset.length;
    const stdDev = Math.sqrt(variance);
    const returnVariance = returns.reduce((s, v) => s + Math.pow(v - returnMean, 2), 0) / returns.length;
    const returnStdDev = Math.sqrt(returnVariance);

    // === N: Normal Distribution (Skewness & Kurtosis) ===
    const n = returns.length;
    let skewSum = 0, kurtSum = 0;
    for (const r of returns) {
      const z = (r - returnMean) / returnStdDev;
      skewSum += Math.pow(z, 3);
      kurtSum += Math.pow(z, 4);
    }
    const skewness = (n / ((n - 1) * (n - 2))) * skewSum;
    const kurtosis = ((n * (n + 1)) / ((n - 1) * (n - 2) * (n - 3))) * kurtSum
                     - (3 * Math.pow(n - 1, 2)) / ((n - 2) * (n - 3));

    // === R: Regression (Linear) ===
    const xMean = (subset.length - 1) / 2;
    let numerator = 0, denominator = 0;
    for (let i = 0; i < subset.length; i++) {
      numerator += (i - xMean) * (subset[i] - mean);
      denominator += Math.pow(i - xMean, 2);
    }
    const slope = numerator / denominator;
    const intercept = mean - slope * xMean;

    // R²
    let ssRes = 0, ssTot = 0;
    for (let i = 0; i < subset.length; i++) {
      const predicted = intercept + slope * i;
      ssRes += Math.pow(subset[i] - predicted, 2);
      ssTot += Math.pow(subset[i] - mean, 2);
    }
    const rSquared = 1 - (ssRes / ssTot);

    // Regression channel lines
    const regressionLine = [];
    const regressionUpper = [];
    const regressionLower = [];
    const startIdx = candles.length - period;

    for (let i = 0; i < subset.length; i++) {
      const predicted = intercept + slope * i;
      const time = candles[startIdx + i].time;
      regressionLine.push({ time, value: predicted });
      regressionUpper.push({ time, value: predicted + 2 * stdDev });
      regressionLower.push({ time, value: predicted - 2 * stdDev });
    }

    // MSNR composite signal
    const currentPrice = subset[subset.length - 1];
    const lastPredicted = intercept + slope * (subset.length - 1);
    const deviation = (currentPrice - lastPredicted) / stdDev;

    let signal = 'NEUTRAL';
    if (slope > 0 && deviation < -1) signal = 'STRONG_BUY';
    else if (slope > 0 && deviation < 0) signal = 'BUY';
    else if (slope < 0 && deviation > 1) signal = 'STRONG_SELL';
    else if (slope < 0 && deviation > 0) signal = 'SELL';
    else if (Math.abs(deviation) > 2) signal = deviation > 0 ? 'OVERBOUGHT' : 'OVERSOLD';

    return {
      mean,
      stdDev,
      skewness,
      kurtosis,
      slope,
      intercept,
      rSquared,
      signal,
      deviation,
      returnMean,
      returnStdDev,
      series: {
        regression: regressionLine,
        upper: regressionUpper,
        lower: regressionLower
      },
      isNormal: Math.abs(skewness) < 0.5 && Math.abs(kurtosis) < 1
    };
  }


  // ═══════════════════════════════════════════════════════════
  // 6. FULL ANALYSIS ORCHESTRATOR
  // ═══════════════════════════════════════════════════════════

  function runFullAnalysis(candles, candlesByTF = {}, settings = {}) {
    if (!candles || candles.length < 30) {
      return { error: 'Insufficient data (need at least 30 candles)' };
    }

    const currentPrice = candles[candles.length - 1].close;
    const currentTF = settings.currentTF || '15m';
    const srLookback = settings.srLookback || 100;
    const sdPeriod = settings.sdPeriod || 20;
    const msnrPeriod = settings.msnrPeriod || 50;

    // Market Structure
    const structure = detectMarketStructure(candles, 5);

    // Multi-TF S/R
    const allTFData = { ...candlesByTF };
    allTFData[currentTF] = candles;
    const mtfSR = detectMTFSupportResistance(allTFData, currentPrice);

    // SMC (Current TF)
    const obData = detectOrderBlocks(candles, srLookback);
    const orderBlocks = obData.orderBlocks || obData;
    const breakerBlocks = obData.breakerBlocks || [];
    const fvg = detectFVG(candles, srLookback);
    const liquidityPools = detectLiquidityPools(candles, srLookback);

    // Cascading Multi-Timeframe SMC (1D, 4H, 1H, 15m, 5m)
    const mtfSMC = detectMTFSMC(allTFData, currentTF, currentPrice, srLookback);

    // ICT Concepts
    const ote = detectOTE(candles, structure.trend);
    const killZones = getKillZoneStatus();
    const mss = detectMSS(candles);
    const premiumDiscount = detectPremiumDiscount(candles);

    // Top-Down Execution Plan (Entry, SL, TP with Strict LTF Sweep SL)
    const executionPlan = detectExecutionPlan(currentPrice, candles, mtfSMC, { ote, mss, premiumDiscount }, currentTF);

    // Standard Deviation (Statistical Bands + AOX Manipulation-Leg SD)
    const stdDevBands = calculateStdDevBands(candles, sdPeriod);
    const stdDevPosition = getStdDevPosition(currentPrice, stdDevBands);
    const manipulationSD = detectManipulationSD(candles, structure);

    // MSNR
    const msnr = calculateMSNR(candles, msnrPeriod);

    // Generate signals
    const signals = generateSignals({
      structure, mtfSR, orderBlocks, breakerBlocks, fvg, liquidityPools,
      ote, killZones, mss, premiumDiscount, stdDevPosition, msnr, currentPrice,
      executionPlan
    });

    return {
      currentPrice,
      currentTF,
      structure,
      mtfSR,
      smc: {
        orderBlocks,
        breakerBlocks,
        fvg,
        liquidityPools,
        mtf: mtfSMC
      },
      executionPlan,
      ict: { ote, killZones, mss, premiumDiscount },
      stdDev: { bands: stdDevBands, position: stdDevPosition, manipulation: manipulationSD },
      msnr,
      signals
    };
  }

  /**
   * Generate trading signals based on confluence of multiple analysis methods.
   */
  function generateSignals(analysis) {
    const signals = [];
    const { structure, mtfSR, orderBlocks, fvg, ote, killZones, mss, premiumDiscount, stdDevPosition, msnr, currentPrice } = analysis;

    // 1. OTE + Order Block confluence
    if (ote && orderBlocks.length > 0) {
      const oteLow = Math.min(ote.ote618, ote.ote786);
      const oteHigh = Math.max(ote.ote618, ote.ote786);
      const obInOTE = orderBlocks.find(ob =>
        (ob.high >= oteLow && ob.low <= oteHigh)
      );
      if (obInOTE) {
        signals.push({
          type: ote.direction === 'long' ? 'bullish' : 'bearish',
          title: `OTE + Order Block Confluence`,
          description: `${ote.direction.toUpperCase()} setup: OTE zone (${oteLow.toFixed(2)}–${oteHigh.toFixed(2)}) confluences with ${obInOTE.type} OB.`,
          confidence: 'high',
          time: new Date().toISOString()
        });
      }
    }

    // 2. S/R + FVG confluence
    if (mtfSR.length > 0 && fvg.length > 0) {
      for (const gap of fvg) {
        const nearLevel = mtfSR.find(l => Math.abs(l.price - (gap.high + gap.low) / 2) / l.price < 0.005);
        if (nearLevel) {
          signals.push({
            type: gap.type === 'bullish' ? 'bullish' : 'bearish',
            title: `FVG at MTF S/R Level`,
            description: `${gap.type} FVG near ${nearLevel.type} at ${nearLevel.price.toFixed(2)} (${nearLevel.timeframes.join(', ')})`,
            confidence: 'medium',
            time: new Date().toISOString()
          });
        }
      }
    }

    // 3. Structure + Kill Zone
    if (killZones.isKillZone && mss.lastShift) {
      signals.push({
        type: mss.lastShift.direction === 'bullish' ? 'bullish' : 'bearish',
        title: `MSS in ${killZones.currentSession}`,
        description: `Market Structure Shift (${mss.lastShift.direction}) detected during ${killZones.currentSession}. High probability move.`,
        confidence: 'high',
        time: new Date().toISOString()
      });
    }

    // 4. MSNR signal
    if (msnr && (msnr.signal === 'STRONG_BUY' || msnr.signal === 'STRONG_SELL')) {
      signals.push({
        type: msnr.signal === 'STRONG_BUY' ? 'bullish' : 'bearish',
        title: `MSNR ${msnr.signal.replace('_', ' ')}`,
        description: `Regression slope: ${msnr.slope.toFixed(4)}, Deviation: ${msnr.deviation.toFixed(2)}σ, R²: ${msnr.rSquared.toFixed(3)}`,
        confidence: 'medium',
        time: new Date().toISOString()
      });
    }

    // 5. Standard Deviation extremes
    if (stdDevPosition && (stdDevPosition.signal === 'BUY' || stdDevPosition.signal === 'SELL')) {
      signals.push({
        type: stdDevPosition.signal === 'BUY' ? 'bullish' : 'bearish',
        title: `Std Dev ${stdDevPosition.position.replace('_', ' ').toUpperCase()}`,
        description: `Price at ${stdDevPosition.sigma} zone. Mean reversion likely.`,
        confidence: 'medium',
        time: new Date().toISOString()
      });
    }

    // 6. Premium/Discount + Trend
    if (premiumDiscount && structure.trend) {
      if (structure.trend === 'bullish' && premiumDiscount.zone === 'discount') {
        signals.push({
          type: 'bullish',
          title: 'Discount Zone in Uptrend',
          description: `Price at ${premiumDiscount.percentage}% of range in bullish structure. Potential long entry.`,
          confidence: 'medium',
          time: new Date().toISOString()
        });
      }
      if (structure.trend === 'bearish' && premiumDiscount.zone === 'premium') {
        signals.push({
          type: 'bearish',
          title: 'Premium Zone in Downtrend',
          description: `Price at ${premiumDiscount.percentage}% of range in bearish structure. Potential short entry.`,
          confidence: 'medium',
          time: new Date().toISOString()
        });
      }
    }

    return signals;
  }


  // ═══════════════════════════════════════════════════════════
  // PUBLIC API
  // ═══════════════════════════════════════════════════════════
  return {
    detectSwings,
    clusterLevels,
    detectMTFSupportResistance,
    detectMarketStructure,
    detectOrderBlocks,
    detectFVG,
    detectLiquidityPools,
    detectMTFSMC,
    detectExecutionPlan,
    detectOTE,
    getKillZoneStatus,
    detectPremiumDiscount,
    detectMSS,
    calculateStdDevBands,
    getStdDevPosition,
    calculateMSNR,
    runFullAnalysis,
    generateSignals
  };

})();
