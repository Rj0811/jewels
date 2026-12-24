"""Optional local dashboard smoke/viewport check; no external sites."""
import argparse
import json
import os
import tempfile
from pathlib import Path
import shutil
from urllib.parse import urlparse

def check(url,out):
    from playwright.sync_api import sync_playwright
    origin=urlparse(url)
    if origin.scheme!="http" or origin.hostname not in ("127.0.0.1","localhost","::1") or origin.username or origin.password or not origin.port:
        raise ValueError("browser smoke requires a loopback HTTP URL with explicit port")
    root=Path(out);root.mkdir(exist_ok=False)
    executable=shutil.which("chromium") or shutil.which("chromium-browser") or shutil.which("google-chrome")
    results={}
    # Keep browser temporary profiles inside the explicitly chosen output directory.
    original_tmp=os.environ.get("TMPDIR")
    with tempfile.TemporaryDirectory(prefix=".browser-",dir=root.resolve()) as temp:
        os.environ["TMPDIR"]=temp
        try:
            results=_check_browser(sync_playwright,executable,origin,url,root)
        finally:
            if original_tmp is None:os.environ.pop("TMPDIR",None)
            else:os.environ["TMPDIR"]=original_tmp
    return results

def _check_browser(sync_playwright,executable,origin,url,root):
    results={}
    with sync_playwright() as p:
        options=dict(headless=True,args=["--disable-dev-shm-usage"])
        if not Path(p.chromium.executable_path).is_file() and executable:
            options["executable_path"]=executable
        browser=p.chromium.launch(**options)
        try:
            for name,w,h in (("desktop",1440,900),("mobile",390,844)):
                page=browser.new_page(viewport={"width":w,"height":h},device_scale_factor=1)
                errors=[]
                page.on("pageerror",lambda exc:errors.append(str(exc)))
                def local(route):
                    u=urlparse(route.request.url)
                    if u.scheme==origin.scheme and u.hostname==origin.hostname and u.port==origin.port:
                        route.continue_()
                    else:
                        route.abort()
                page.route("**/*",local)
                page.goto(url,wait_until="networkidle",timeout=20000)
                page.wait_for_function("document.querySelector('#health').textContent.includes('SYNTHETIC') || document.querySelector('#health').textContent.includes('unverified')")
                page.locator("#marketView").wait_for(state="visible")
                market_overflow=page.evaluate("document.documentElement.scrollWidth > window.innerWidth+2")
                page.screenshot(path=str(root/(name+"-market.png")),full_page=True)
                page.locator("#researchTab").click()
                page.locator("#researchView").wait_for(state="visible")
                page.wait_for_function("document.querySelector('#opsState').textContent !== 'Not configured'")
                page.wait_for_function("!document.querySelector('#qualDetails').hidden")
                research_overflow=page.evaluate("document.documentElement.scrollWidth > window.innerWidth+2")
                page.screenshot(path=str(root/(name+"-research.png")),full_page=True)
                page.locator("#reloadReports").click()
                page.wait_for_function("!document.querySelector('#reloadReports').disabled")
                page.locator("#productionTab").click()
                page.locator("#productionView").wait_for(state="visible")
                page.wait_for_function("document.querySelector('#productionState').textContent === 'Saved reports'")
                page.locator("#reloadProduction").click()
                page.wait_for_function("!document.querySelector('#reloadProduction').disabled")
                production_overflow=page.evaluate("document.documentElement.scrollWidth > window.innerWidth+2")
                page.screenshot(path=str(root/(name+"-production.png")),full_page=True)
                # The UI must show saved evidence, not an actionable trade.
                if errors or market_overflow or research_overflow or production_overflow:
                    raise RuntimeError(f"{name} viewport failed: JS errors={errors}; market_overflow={market_overflow}; research_overflow={research_overflow}; production_overflow={production_overflow}")
                results[name]=dict(viewport=[w,h],market_overflow=market_overflow,research_overflow=research_overflow,production_overflow=production_overflow,
                                   js_errors=errors,screenshots=[name+"-market.png",name+"-research.png",name+"-production.png"])
                page.close()
        finally:
            browser.close()
    return results

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("--url",required=True);p.add_argument("--out",required=True)
    a=p.parse_args();print(json.dumps(check(a.url,a.out),indent=2))
if __name__=="__main__":
    main()
