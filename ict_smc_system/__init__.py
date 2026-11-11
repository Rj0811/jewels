"""
ICT / SMC Quantitative Trading System.

A modular algorithmic framework for institutional order flow,
multi-timeframe market structure analysis, and non-peeking backtesting.
"""

from .data_engine import DataEngine
from .patterns import (
    DealingRange,
    Direction,
    FVG,
    LiquidityPool,
    MSS,
    OrderBlock,
    SMCPatternEngine,
    SwingPoint,
    SwingType,
)
from .strategy import MTFICTStrategy, TradeSignal
from .backtester import SMCBacktester, TradeRecord
from .sample_data import generate_synthetic_ict_data

from .msnr import MSNREngine, MSNRLevel, MSNRType, MSNRStatus

__all__ = [
    'DataEngine',
    'SMCPatternEngine',
    'SwingPoint',
    'SwingType',
    'Direction',
    'FVG',
    'OrderBlock',
    'MSS',
    'DealingRange',
    'LiquidityPool',
    'MTFICTStrategy',
    'TradeSignal',
    'SMCBacktester',
    'TradeRecord',
    'generate_synthetic_ict_data',
    'MSNREngine',
    'MSNRLevel',
    'MSNRType',
    'MSNRStatus'
]
