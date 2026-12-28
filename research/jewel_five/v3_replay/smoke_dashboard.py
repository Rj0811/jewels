"""Optional real-browser smoke test. python test_dashboard.py --bundle ..."""
import argparse,json,datetime
from pathlib import Path
from playwright.sync_api import sync_playwright

def main():
    p=argparse.ArgumentParser();p.add_argument('--bundle',type=Path,required=True);p.add_argument('--chromium');p.add_argument('--screenshot',type=Path);a=p.parse_args()
    bundle=json.loads(a.bundle.read_text());ev=bundle['variants']['confirmed_flow']['events']
    en=next(e for e in ev if e['kind']=='entry');ex=next(e for e in ev if e['kind']=='exit' and e['id']==en['id'])
    def stamp(i):return datetime.datetime.fromtimestamp(bundle['start']+(i+1)*60,datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M')
    with sync_playwright() as w:
        browser=w.chromium.launch(executable_path=a.chromium,headless=True,args=['--no-sandbox'])
        page=browser.new_page(viewport={'width':1440,'height':900})
        errors=[];page.on('pageerror',lambda e:errors.append(str(e)))
        page.goto((Path(__file__).resolve().parent/'dashboard/index.html').as_uri())
        page.locator('#file').set_input_files(str(a.bundle.resolve()))
        page.wait_for_function("document.querySelector('#progress').textContent.includes('Candle')")
        assert page.locator('#count').inner_text()=='0'
        page.locator('#next').click()
        assert page.locator('#events .event').count()>0
        page.locator('#tf').select_option('5')
        page.locator('#step').click()
        page.locator('#tf').select_option('1')
        page.locator('#date').fill(stamp(en['i']-1));page.locator('#jump').click()
        # At this timestamp the November primary trade is not yet known.
        assert page.locator('#count').inner_text()=='0'
        assert page.locator('#position').inner_text()=='Flat'
        page.locator('#date').fill(stamp(en['i']));page.locator('#jump').click()
        page.locator('#draw').click()
        page.locator('#chart').click(position={'x':200,'y':200})
        page.locator('#trend').click()
        page.locator('#chart').click(position={'x':160,'y':220})
        page.locator('#chart').click(position={'x':260,'y':180})
        with page.expect_download() as dl:page.locator('#export').click()
        assert dl.value.suggested_filename.endswith('drawings.json')
        page.locator('#undo').click()
        page.locator('#date').fill(stamp(ex['i']));page.locator('#jump').click()
        assert int(page.locator('#count').inner_text())>=1
        page.locator('#variant').select_option('confirmed_no_flow')
        page.locator('#variant').select_option('confirmed_flow')
        if a.screenshot:page.screenshot(path=str(a.screenshot))
        page.locator('#seek').evaluate("el => {el.value='0';el.dispatchEvent(new Event('input'));}")
        assert page.locator('#count').inner_text()=='0'
        assert page.locator('#events .event').count()==0
        assert not errors,errors
        browser.close();print('Dashboard browser smoke passed')
if __name__=='__main__':main()
