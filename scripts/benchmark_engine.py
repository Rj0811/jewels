import os,sys,time,importlib.util
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import pandas as pd
from run_xauusd_simulation import load_xauusd_dataset
from ict_smc_system import DataEngine
from ict_smc_system.strategy import MTFICTStrategy
from ict_smc_system.patterns import SMCPatternEngine
def load(name,path):
    spec=importlib.util.spec_from_file_location(name,path)
    mod=importlib.util.module_from_spec(spec)
    sys.modules[name]=mod
    spec.loader.exec_module(mod)
    return mod
oldp=load("ict_smc_system.reference_patterns","scripts/reference_patterns.py")
olds=load("ict_smc_system.reference_strategy","scripts/reference_strategy.py")
# Reference strategy imports the optimized pattern module by default;
# explicitly supply the frozen pattern engine with identical settings.
raw=load_xauusd_dataset("5m").iloc[:12000].copy()
htf=DataEngine.resample_candles(raw,timeframe="1h")
raw.index+=pd.Timedelta(minutes=5)
htf.index+=pd.Timedelta(hours=1)
for profile in ("baseline","macro","qml"):
    os.environ["PROFILE"]=profile
    outputs=[]
    times=[]
    for cls,engine in ((olds.MTFICTStrategy,oldp.SMCPatternEngine),(MTFICTStrategy,SMCPatternEngine)):
        # Reference pattern enum identities must match the strategy module.
        if engine is oldp.SMCPatternEngine:
            for name in ("Direction","SwingType"):
                setattr(oldp,name,getattr(sys.modules["ict_smc_system.patterns"],name))
        t=time.perf_counter()
        model=cls(enforce_macro_bias=profile=="macro",pattern_engine=engine(swing_left_bars=3,swing_right_bars=3,displacement_threshold=1.2,fvg_min_gap_pct=.00015))
        outputs.append(model.generate_signals(raw,htf))
        times.append(time.perf_counter()-t)
    pd.testing.assert_frame_equal(*outputs)
    print("PARITY",profile,"reference_seconds",times[0],"optimized_seconds",times[1],"speedup",times[0]/times[1],flush=True)
