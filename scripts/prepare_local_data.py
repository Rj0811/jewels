import pandas as pd
from pathlib import Path
for tf in ('1m','5m'):
    new = pd.concat([pd.read_csv(p) for p in Path(f'data/xauusd/extended/{tf}').glob('*.csv')])
    assert len(new) == {'1m':128961,'5m':25892}[tf]
    ts = pd.to_datetime(new.timestamp,utc=True)
    assert ts.is_unique and ts.min() >= pd.Timestamp('2026-01-01',tz='UTC') and ts.max() < pd.Timestamp('2026-05-16',tz='UTC')
    assert ((new.high >= new[['open','close','low']].max(axis=1)) & (new.low <= new[['open','close','high']].min(axis=1))).all()
    middle = pd.concat([pd.read_csv(p) for p in Path(f'historical-source/data/xauusd/tickerlayer/{tf}').glob('*.csv')])
    late = pd.concat([pd.read_csv(p) for p in Path(f'data/xauusd/unseen/{tf}').glob('*.csv')])
    assert len(middle) == {'1m':178125,'5m':35767}[tf]
    assert len(late) == {'1m':28494,'5m':5723}[tf]
    merged = pd.concat([new,middle,late],ignore_index=True)
    merged['timestamp'] = pd.to_datetime(merged.timestamp,utc=True)
    assert merged.timestamp.is_unique
    assert ((merged.high >= merged[['open','close','low']].max(axis=1)) & (merged.low <= merged[['open','close','high']].min(axis=1))).all()
    merged.sort_values('timestamp').to_csv(f'model/data/xauusd/tickerlayer/{tf}/merged.csv',index=False)
    print(tf,len(merged),merged.timestamp.min(),merged.timestamp.max())
