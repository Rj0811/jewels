"""Read-only Delta India contract discovery. No trading credentials."""
import json
import re
from decimal import Decimal
from urllib.request import urlopen

BASE="https://api.india.delta.exchange/v2/products/"

def parse_product(response,symbol):
    if response.get("success") is not True:
        raise ValueError("product lookup failed")
    p=response["result"]
    if p["symbol"]!=symbol or p["state"]!="live":
        raise ValueError("wrong or inactive contract")
    tick=Decimal(str(p["tick_size"]))
    value=Decimal(str(p["contract_value"]))
    if not tick.is_finite() or not value.is_finite() or tick<=0 or value<=0:
        raise ValueError("invalid contract specification")
    return {"symbol":symbol,"id":p["id"],"tick_size":str(tick),
            "contract_value":str(value),"contract_type":p.get("contract_type"),
            "settling_asset":p.get("settling_asset"),
            "quoting_asset":p.get("quoting_asset"),
            "maker_commission_rate":p.get("maker_commission_rate"),
            "taker_commission_rate":p.get("taker_commission_rate")}

def discover(symbol,timeout=10):
    if not re.fullmatch(r"[A-Z0-9-]{1,80}",symbol):
        raise ValueError("invalid symbol")
    with urlopen(BASE+symbol,timeout=timeout) as response:
        return parse_product(json.loads(response.read(1000000)),symbol)
