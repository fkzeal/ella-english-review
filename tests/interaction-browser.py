"""Loading feedback and group-only uploads against the local D1 fixture."""
import json
import os
import time
import urllib.request
from playwright.sync_api import sync_playwright, expect

BASE = "https://ella-english-review.pages.dev"
LOCAL = "http://127.0.0.1:4187"
with urllib.request.urlopen(LOCAL + "/__test__/bootstrap") as response:
    fixture = json.load(response)
os.makedirs("/tmp/ella-loading-evidence", exist_ok=True)

with sync_playwright() as p:
    for engine, account in [(p.chromium, "test-2"), (p.webkit, "test-3")]:
        if os.environ.get("ELLA_BROWSER") and os.environ["ELLA_BROWSER"] != engine.name:
            continue
        browser = engine.launch(headless=True)
        context = browser.new_context(viewport={"width": 390, "height": 844}, has_touch=True)
        context.route(BASE + "/**", lambda route: route.fulfill(
            response=route.fetch(url=route.request.url.replace(BASE, LOCAL))))
        context.add_init_script("""if(!localStorage.getItem('lesson-loop-data-v1'))
          localStorage.setItem('lesson-loop-data-v1',%s);""" % json.dumps(json.dumps(fixture["seed"])))
        context.add_init_script("""(()=>{
          const fetch=window.fetch.bind(window),lock=navigator.locks.request.bind(navigator.locks);
          window.__requests=[];window.__blocked=null;window.__failWrite=false;
          window.fetch=async(url,options={})=>{
            const path=String(url);window.__requests.push({path,method:options.method||'GET',body:options.body});
            if(window.__holdNetwork&&path==='/api/accounts/state'){
              window.__networkWaiting=true;
              await new Promise((resolve,reject)=>{
                window.__releaseNetwork=resolve;
                options.signal?.addEventListener('abort',()=>reject(new DOMException('aborted','AbortError')),{once:true});
              });window.__networkWaiting=false;
            }
            return fetch(url,options);
          };
          navigator.locks.request=(key,callback)=>lock(key,async()=>{
            if(window.__holdLock===key){
              window.__blocked=key;await new Promise(resolve=>window.__releaseLock=resolve);
              window.__blocked=null;window.__holdLock=null;
              if(window.__failWrite){window.__failWrite=false;throw new Error('模拟保存失败，请重试');}
            }
            return callback();
          });
          const interval=window.setInterval.bind(window);
          window.setInterval=(fn,delay,...args)=>{
            if(delay===120000)window.__backgroundTick=fn;
            return interval(fn,delay,...args);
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
        page.evaluate("window.__holdNetwork=true")
        page.locator("#account-form [type=submit]").click()
        page.wait_for_function("window.__networkWaiting")
        expect(page.locator("#account-form [type=submit]")).to_have_attribute("aria-busy", "true")
        page.evaluate("window.__holdNetwork=false;window.__releaseNetwork()")
        expect(page.locator("#account-dialog")).not_to_be_visible(timeout=15000)
        page.locator('[data-action="start"]').click()
        expect(page.locator("[data-question-id]")).to_be_visible()
        page.evaluate("window.__requests=[]")

        def answer():
            qid = page.locator("[data-question-id]").get_attribute("data-question-id")
            q = next(q for q in fixture["seed"]["bank"]["questions"] if q["id"] == qid)
            return qid, page.locator('[data-action="select"][data-option="%s"]' % q["answer"])

        qid, option = answer()
        label = option.inner_text()
        page.evaluate("window.__holdLock='lesson-loop-data-v1'")
        option.click()
        expect(option).to_have_attribute("aria-busy", "true")
        expect(option).to_be_disabled()
        expect(page.locator("#action-status")).to_be_visible()
        expect(page.locator("#action-status")).to_contain_text("正在保存答案")
        assert option.inner_text() == label
        page.wait_for_function("window.__blocked==='lesson-loop-data-v1'")
        assert page.evaluate("JSON.parse(localStorage.getItem('lesson-loop-data-v1')).state.history.length") == 6
        assert option.evaluate("(el)=>getComputedStyle(el,'::after').animationName") == "pending-spin"
        page.screenshot(path="/tmp/ella-loading-evidence/" + engine.name + "-answer.png")
        option.evaluate("(el)=>el.click()")
        page.evaluate("window.__releaseLock()")
        expect(page.locator('[data-action="next"]')).to_be_visible()
        expect(page.locator("#action-status")).not_to_be_visible()

        page.evaluate("window.__holdLock='ella-account-operation'")
        next_button = page.locator('[data-action="next"]')
        next_button.click()
        expect(next_button).to_be_disabled()
        expect(next_button).to_have_attribute("aria-busy", "true")
        expect(next_button).to_contain_text("正在准备下一题")
        expect(page.locator("#action-status")).to_contain_text("正在准备下一题")
        page.wait_for_function("window.__blocked==='ella-account-operation'")
        page.screenshot(path="/tmp/ella-loading-evidence/" + engine.name + "-next.png")
        next_button.evaluate("(el)=>el.click()")
        page.evaluate("window.__releaseLock()")
        page.wait_for_function("(old)=>document.querySelector('[data-question-id]').dataset.questionId!==old", arg=qid)
        expect(page.locator("#action-status")).not_to_be_visible()
        for i in range(9):
            _, option = answer()
            option.click()
            expect(page.locator('[data-action="next"]')).to_be_visible()
            page.evaluate("window.__backgroundTick();window.dispatchEvent(new Event('online'))")
            if i < 8:
                old = page.locator("[data-question-id]").get_attribute("data-question-id")
                page.locator('[data-action="next"]').click()
                page.wait_for_function("(old)=>document.querySelector('[data-question-id]').dataset.questionId!==old", arg=old)
        assert page.evaluate("window.__requests.filter(r=>r.path==='/api/accounts/state').length") == 0
        assert page.evaluate("window.__requests.filter(r=>r.path.includes('question-bank.json')).length") == 0
        page.locator('[data-action="next"]').click()
        expect(page.locator(".club-summary")).to_be_visible()

        def wait_uploaded(count):
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                uploaded = page.evaluate("""async()=>{
              const auth=JSON.parse(localStorage.getItem('ella-account-v1'));
              const base=await AccountCache.create(localStorage,indexedDB).get('ella-account-v1-base-'+auth.id);
              return base?.bundle.state.history.length;
            }""")
                if uploaded == count:
                    return
                page.wait_for_timeout(100)
            raise AssertionError("group upload did not complete: expected " + str(count))

        wait_uploaded(16)
        writes = page.evaluate("window.__requests.filter(r=>r.path==='/api/accounts/state'&&r.method==='POST')")
        assert len(writes) == 1, {
            "writes": [{"revision": json.loads(r["body"])["revision"],
                        "history": len(json.loads(r["body"])["bundle"]["state"]["history"])} for r in writes],
            "requests": page.evaluate("window.__requests.map(r=>({path:r.path,method:r.method}))")
        }
        assert len(json.loads(writes[0]["body"])["bundle"]["state"]["history"]) == 16
        page.locator('[data-action="start"]').click()
        _, option = answer()
        option.click()
        expect(page.locator('[data-action="next"]')).to_be_visible()
        assert page.evaluate("window.__requests.filter(r=>r.path==='/api/accounts/state'&&r.method==='POST').length") == 1
        page.locator('[data-action="pause"]').click()
        wait_uploaded(17)
        assert page.evaluate("window.__requests.filter(r=>r.path==='/api/accounts/state'&&r.method==='POST').length") == 2
        page.locator('[data-parent-entry]').click()
        expect(page.locator("#account-status")).to_contain_text("云端已同步")
        page.evaluate("window.__holdNetwork=true;window.__requests=[]")
        page.locator('[data-action="sync-records"]').click()
        page.wait_for_function("window.__networkWaiting")
        sync_button = page.locator('[data-action="sync-records"]')
        expect(sync_button).to_be_disabled()
        expect(sync_button).to_have_attribute("aria-busy", "true")
        expect(sync_button).to_contain_text("正在同步学习进度")
        expect(page.locator("#action-status")).to_be_visible()
        sync_button.evaluate("(el)=>el.click()")
        assert page.evaluate("window.__requests.filter(r=>r.path==='/api/accounts/state').length") == 1
        page.screenshot(path="/tmp/ella-loading-evidence/" + engine.name + "-sync.png")
        page.evaluate("window.__holdNetwork=false;window.__releaseNetwork()")
        expect(sync_button).to_be_enabled(timeout=15000)
        expect(sync_button).to_contain_text("立即同步")
        expect(page.locator("#action-status")).not_to_be_visible()
        page.locator('header [data-page="today"]').click()
        page.locator('[data-action="resume"]').click()
        page.evaluate("window.__holdLock='lesson-loop-data-v1';window.__failWrite=true")
        _, option = answer()
        option.click()
        page.wait_for_function("window.__blocked==='lesson-loop-data-v1'")
        page.evaluate("window.__releaseLock()")
        expect(page.locator("#toast")).to_contain_text("模拟保存失败")
        expect(page.locator("#action-status")).not_to_be_visible()
        assert page.evaluate("JSON.parse(localStorage.getItem('lesson-loop-data-v1')).state.history.length") == 17
        assert not errors, errors
        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
        print(json.dumps({"browser": engine.name, "immediateAnswerFeedback": True,
                          "nextLoading": True, "writesDuringTenAnswers": 0,
                          "completedGroupWrites": 1, "pausedGroupWrites": 1,
                          "redrawnSyncButtonProtected": True, "failurePreservedAnswers": True}), flush=True)
        context.close()
        browser.close()
