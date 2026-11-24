"""
ICT / SMC Quantitative Trading System.

A modular algorithmic framework for institutional order flow,
multi-timeframe market structure analysis, and non-peeking backtesting.
"""

from .data_engine import DataEngine, DailyNarrativeEngine, DailyNarrative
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
from .strategy_signal import StrategySignal
from .continuation_engine import ContinuationStrategyEngine
from .scalping_engine import ScalpingStrategyEngine
from .backtester import SMCBacktester, TradeRecord
from .sample_data import generate_synthetic_ict_data

from .msnr import MSNREngine, MSNRLevel, MSNRType, MSNRStatus
from .telegram_bot import TelegramNotifier, telegram_notifier

__all__ = [
    'DataEngine',
    'DailyNarrativeEngine',
    'DailyNarrative',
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
    'StrategySignal',
    'ContinuationStrategyEngine',
    'ScalpingStrategyEngine',
    'SMCBacktester',
    'TradeRecord',
    'generate_synthetic_ict_data',
    'MSNREngine',
    'MSNRLevel',
    'MSNRType',
    'MSNRStatus',
    'TelegramNotifier',
    'telegram_notifier'
]
