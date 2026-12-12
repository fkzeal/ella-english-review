"""Large-account chest recovery against the local-only D1 browser fixture."""
import json
import os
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
        context = browser.new_context(viewport={"width": 1024, "height": 900})
        seed = json.loads(json.dumps(fixture["seed"]))
        state, bank = seed["state"], seed["bank"]
        day = state["history"][0]["day"]
        state["history"] = [
            {"questionId": q["id"], "pointId": q["pointId"], "selected": q["answer"],
             "correct": True, "help": False, "day": day}
            for q in (bank["questions"] * 2)[:450]
        ]
        state["rewards"] = {
            "version": 1, "balance": 6,
            "settlements": [{"id": "large-group-" + str(i), "total": 10, "correct": 10,
                            "units": 2, "day": day} for i in range(30)],
            "openings": [{"id": "large-opening-" + str(i), "catId": "cat-%03d" % (i + 1),
                          "sessionId": None, "at": day + "T12:00:00.000Z"} for i in range(9)]
        }
        context.add_init_script("if(!localStorage.getItem('lesson-loop-data-v1'))"
                                "localStorage.setItem('lesson-loop-data-v1',%s);" % json.dumps(json.dumps(seed)))
        errors, posts = [], []
        failure = ["none"]

        def intercept(route):
            draw = route.request.url == BASE + "/api/accounts/open" and route.request.method == "POST"
            if draw:
                posts.append(route.request.post_data)
                if failure[0] in ["always", "before"]:
                    if failure[0] == "before":
                        failure[0] = "after"
                    route.fulfill(status=502, content_type="text/html",
                                  body="<!DOCTYPE html><title>Bad gateway</title>")
                    return
            response = route.fetch(url=route.request.url.replace(BASE, LOCAL))
            if draw and failure[0] == "after":
                failure[0] = "none"
                route.fulfill(status=502, content_type="text/html",
                              body="<!DOCTYPE html><title>Response lost</title>")
            else:
                route.fulfill(response=response)

        context.route(BASE + "/**", intercept)
        page = context.new_page()
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(BASE)
        page.wait_for_load_state("networkidle")
        expect(page.locator("#account-form [type=submit]")).to_be_enabled()
        page.locator("#account-choice").select_option(account)
        page.locator("#account-code").fill(fixture["codes"][account])
        page.locator("#account-confirm").fill(fixture["codes"][account])
        page.locator("#account-form [type=submit]").click()
        expect(page.locator("#account-dialog")).not_to_be_visible(timeout=20000)
        page.locator('[data-action="start"]').click()
        qid = page.locator("[data-question-id]").get_attribute("data-question-id")
        q = next(q for q in bank["questions"] if q["id"] == qid)
        page.locator('[data-action="select"][data-option="%s"]' % q["answer"]).click()
        expect(page.locator('[data-action="next"]')).to_be_visible()
        page.locator('[data-action="pause"]').click()
        expect(page.locator('[data-action="open-chest"]')).to_be_visible()
        # Seed the exact full-bank retry shape left by version 0.7.9.
        original_bytes = page.evaluate("""async()=>{
          const auth=JSON.parse(localStorage.getItem('ella-account-v1'));
          const cache=AccountCache.create(localStorage,indexedDB);
          const base=await cache.get('ella-account-v1-base-'+auth.id);
          const bundle=await AccountState.normalize(
            JSON.parse(localStorage.getItem('lesson-loop-data-v1')),
            {accountId:auth.id,deviceId:JSON.parse(localStorage.getItem('ella-account-installation-v1')),crypto});
          const pending={operationId:crypto.randomUUID(),revision:base.revision,bundle};
          await cache.put([['ella-account-v1-open-'+auth.id+'-payload',pending]]);
          localStorage.setItem('ella-account-v1-open-'+auth.id,
            JSON.stringify({cached:true,operationId:pending.operationId}));
          return new TextEncoder().encode(JSON.stringify(pending)).length;
        }""")
        failure[0] = "always"
        page.locator('[data-action="open-chest"]').click()
        expect(page.locator('[data-action="open-chest"]')).to_be_disabled()
        expect(page.locator("#toast")).to_contain_text("领取服务暂时没有正常回应", timeout=15000)
        expect(page.locator('[data-action="open-chest"]')).to_be_enabled()
        before = page.evaluate("JSON.parse(localStorage.getItem('lesson-loop-data-v1')).state")
        assert before["rewards"]["balance"] == 6
        assert len(before["rewards"]["openings"]) == 9
        assert len(before["history"]) == 451
        failure[0] = "before"
        began = time.monotonic()
        page.locator('[data-action="open-chest"]').click()
        expect(page.locator("#cat-dialog")).to_be_visible(timeout=15000)
        elapsed = round((time.monotonic() - began) * 1000)
        after = page.evaluate("JSON.parse(localStorage.getItem('lesson-loop-data-v1')).state")
        assert after["rewards"]["balance"] == 0
        assert len(after["rewards"]["openings"]) == 10
        assert len(after["history"]) == 451
        # A scheduled background recovery can also try the pending operation.
        # Every attempt must retain the same payload and still yield one cat.
        assert len(posts) >= 4 and len(set(posts)) == 1, {
            "message": "retry must retain exactly the same operation", "posts": len(posts),
            "operations": [json.loads(body)["operationId"] for body in posts],
            "bytes": [len(body.encode()) for body in posts]
        }
        body = json.loads(posts[0])
        assert "state" in body and "bundle" not in body
        small_bytes = len(posts[0].encode())
        assert small_bytes < original_bytes * .4
        completed_posts = len(posts)
        page.locator('[data-cat-action="close-reveal"]').click()
        page.reload()
        page.wait_for_load_state("networkidle")
        restored = page.evaluate("JSON.parse(localStorage.getItem('lesson-loop-data-v1')).state")
        assert len(restored["history"]) == 451 and len(restored["rewards"]["openings"]) == 10
        assert restored["rewards"]["balance"] == 0
        assert not errors, errors
        assert len(posts) == completed_posts
        print(json.dumps({"browser": engine.name, "history": 451, "existingCats": 9,
                          "finalCats": 10, "fullRequestBytes": original_bytes,
                          "compactRequestBytes": small_bytes, "recoveryMs": elapsed,
                          "sameOperationAttempts": completed_posts,
                          "htmlErrorChinese": True, "noDoubleDraw": True, "reloadPreserved": True}), flush=True)
        context.close()
        browser.close()
