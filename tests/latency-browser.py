"""Real browser latency checks against the local-only account fixture."""
import json
import time
import urllib.request
from playwright.sync_api import sync_playwright, expect

BASE = "https://ella-english-review.pages.dev"
LOCAL = "http://127.0.0.1:4187"
with urllib.request.urlopen(LOCAL + "/__test__/bootstrap") as response:
    fixture = json.load(response)

with sync_playwright() as p:
    for engine, account in [(p.chromium, "test-2"), (p.webkit, "test-3")]:
        browser = engine.launch(headless=True)
        context = browser.new_context(viewport={"width": 390, "height": 844}, has_touch=True)
        context.route(BASE + "/**", lambda route: route.fulfill(
            response=route.fetch(url=route.request.url.replace(BASE, LOCAL))))
        seed = json.loads(json.dumps(fixture["seed"]))
        questions = seed["bank"]["questions"]
        audio = next(q for q in questions if q["type"] == "listening")
        choice = next(q for q in questions if q["type"] == "choice")
        seed["state"]["session"] = {
            "rewardId": "latency-" + engine.name, "items": [audio["id"], choice["id"]],
            "index": 0, "results": [], "hints": {}, "day": seed["state"]["history"][0]["day"]}
        context.add_init_script("""if(!localStorage.getItem('lesson-loop-data-v1'))
          localStorage.setItem('lesson-loop-data-v1', %s);""" % json.dumps(json.dumps(seed)))
        context.add_init_script("""(()=>{
          const original=window.fetch;
          window.__requests=[];window.__delayed=0;window.__aborted=0;window.__waitingState=false;
          window.fetch=async function(url,options={}){
            const path=String(url);window.__requests.push(path);
            if((window.__delayState&&path==='/api/accounts/state')||
               (window.__delayChest&&path==='/api/accounts/open')){
              window.__delayed++;
              if(path==='/api/accounts/state')window.__waitingState=true;
              try{await new Promise((resolve,reject)=>{
                const timer=setTimeout(resolve,15000);
                const cancel=()=>{clearTimeout(timer);window.__aborted++;
                  reject(new DOMException('cancelled','AbortError'));};
                options.signal?.addEventListener('abort',cancel,{once:true});
                if(options.signal?.aborted)cancel();
                window.__release=()=>{clearTimeout(timer);resolve();};
              });}finally{if(path==='/api/accounts/state')window.__waitingState=false;}
            }
            return original.call(this,url,options);
          };
        })();""")
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(BASE)
        page.wait_for_load_state("networkidle")
        expect(page.locator("#account-form [type=submit]")).to_be_enabled()
        page.locator("#account-choice").select_option(account)
        page.locator("#account-code").fill(fixture["codes"][account])
        page.locator("#account-confirm").fill(fixture["codes"][account])
        page.locator("#account-form [type=submit]").click()
        expect(page.locator("#account-dialog")).not_to_be_visible(timeout=15000)
        page.locator('[data-action="resume"]').click()
        expect(page.locator('[data-action="play"]').first).to_be_visible()

        def background_delay():
            if page.locator("[data-question-id]").count():
                before = page.evaluate("window.__requests.filter(p=>p==='/api/accounts/state').length")
                page.evaluate("window.__delayState=true;window.dispatchEvent(new Event('online'))")
                page.wait_for_timeout(150)
                assert not page.evaluate("window.__waitingState")
                assert page.evaluate("window.__requests.filter(p=>p==='/api/accounts/state').length") == before
                return
            if page.evaluate("window.__waitingState"):
                return
            page.evaluate("window.__delayState=true;window.dispatchEvent(new Event('online'))")
            page.wait_for_function("window.__waitingState")

        background_delay()
        began = time.monotonic()
        page.locator('[data-action="play"]').first.click()
        expect(page.locator("#audio-status")).to_contain_text("正在播放", timeout=2500)
        play_ms = round((time.monotonic() - began) * 1000)
        page.locator('[data-action="stop-audio"]').click()
        expect(page.locator("#audio-status")).to_contain_text("已停止")
        page.locator('[data-action="play"][data-speed="slow"]').click()
        expect(page.locator("#audio-status")).to_contain_text("正在慢速播放", timeout=2500)
        page.locator('[data-action="stop-audio"]').click()
        page.locator(f'[data-action="select"][data-option="{audio["answer"]}"]').click()
        page.locator('[data-action="next"]').click()
        page.locator(f'[data-action="select"][data-option="{choice["answer"]}"]').click()
        expect(page.locator('[data-action="next"]')).to_contain_text("结果")
        background_delay()
        began = time.monotonic()
        page.locator('[data-action="next"]').click()
        expect(page.locator(".club-summary")).to_be_visible(timeout=2500)
        summary_ms = round((time.monotonic() - began) * 1000)

        # A delayed atomic draw shows loading immediately and rejects double taps.
        page.evaluate("window.__delayChest=true;window.__requests=[]")
        page.locator('[data-action="open-chest"]').click()
        expect(page.locator('[data-action="open-chest"]')).to_be_disabled()
        expect(page.locator('[data-action="open-chest"]')).to_contain_text("正在领取")
        page.wait_for_function("window.__requests.includes('/api/accounts/open')")
        page.evaluate("""document.querySelector('[data-action="open-chest"]').click();
          window.__release();window.__delayChest=false;""")
        expect(page.locator("#cat-dialog")).to_be_visible(timeout=8000)
        requests = page.evaluate("window.__requests.filter(p=>p.startsWith('/api/accounts/'))")
        assert requests == ["/api/accounts/open"], requests
        saved = page.evaluate("JSON.parse(localStorage.getItem('lesson-loop-data-v1')).state")
        assert len(saved["history"]) == 8
        assert len(saved["rewards"]["openings"]) == 2
        page.locator('[data-cat-action="close-reveal"]').click()
        page.locator('header [data-page="today"]').click()
        page.locator('[data-action="summary"]').click()
        background_delay()
        began = time.monotonic()
        page.locator('[data-action="finish"]').click()
        expect(page.locator('[data-action="start"]')).to_be_visible(timeout=2500)
        finish_ms = round((time.monotonic() - began) * 1000)
        page.set_viewport_size({"width": 1024, "height": 900})
        background_delay()
        began = time.monotonic()
        page.locator('[data-action="start"]').click()
        expect(page.locator("[data-question-id]")).to_be_visible(timeout=2500)
        start_ms = round((time.monotonic() - began) * 1000)
        assert page.evaluate("window.__aborted") >= 2
        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
        session = page.evaluate("JSON.parse(localStorage.getItem('lesson-loop-data-v1')).state.session")
        assert all(entry["reason"] == "first" for entry in session["plan"])
        page.locator('[data-action="pause"]').click()
        page.reload()
        page.wait_for_load_state("networkidle")
        page.locator('[data-action="resume"]').click()
        restored = page.evaluate("JSON.parse(localStorage.getItem('lesson-loop-data-v1')).state")
        assert restored["session"]["items"] == session["items"]
        assert len(restored["rewards"]["openings"]) == 2
        assert not errors, errors
        print(json.dumps({"browser": engine.name, "injectedNetworkDelayMs": 15000,
                          "playMs": play_ms, "summaryMs": summary_ms,
                          "finishMs": finish_ms, "startMs": start_ms,
                          "chestRequests": requests, "reloadPreserved": True}))
        context.close()
        browser.close()
