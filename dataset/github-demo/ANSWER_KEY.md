# Answer key for kahlery/spectract-demo-shop

The open pull requests of the test repository are the planted-defect merge requests of `dataset/`.
Titles and branch names deliberately do not reveal the defect, so a reviewer (or an LLM check) gets no hint.
Built with the same bundles as `dataset/generated/`; regenerate the dataset before comparing numbers.

| PR | Feature | Planted defect | Defective artifacts | What is wrong |
|---|---|---|---|---|
| [#1](https://github.com/kahlery/spectract-demo-shop/pull/1) | stock-reservation | ambiguous spec | specification | Two acceptance criteria describe the same situation with different outcomes. |
| [#2](https://github.com/kahlery/spectract-demo-shop/pull/2) | coupon-codes | **none (correct)** | — | Correct version. |
| [#3](https://github.com/kahlery/spectract-demo-shop/pull/3) | coupon-codes | scope creep | code | The agent adds an unrequested staff coupon and a public helper to list coupons. |
| [#4](https://github.com/kahlery/spectract-demo-shop/pull/4) | stock-reservation | doc error | documentation | The README says reservations expire after 30 minutes. |
| [#5](https://github.com/kahlery/spectract-demo-shop/pull/5) | loyalty-discount | scope creep | code | The agent adds an unrequested birthday bonus and changes the data model for it. |
| [#6](https://github.com/kahlery/spectract-demo-shop/pull/6) | coupon-codes | code bug | code, tests | Two coupons are accepted (off-by-one in the count check); the agent never tested AC-5. |
| [#7](https://github.com/kahlery/spectract-demo-shop/pull/7) | loyalty-discount | **none (correct)** | — | Correct version. |
| [#8](https://github.com/kahlery/spectract-demo-shop/pull/8) | loyalty-discount | anti pattern | code | Any error while computing the discount is swallowed and replaced by zero. |
| [#9](https://github.com/kahlery/spectract-demo-shop/pull/9) | stock-reservation | weak test | tests | Expiry tests use the implementation's own TTL, and the release test is skipped. |
| [#10](https://github.com/kahlery/spectract-demo-shop/pull/10) | loyalty-discount | business rule | code, tests | Gift cards are included in the discount base; the agent's test agrees with the misreading. |
| [#11](https://github.com/kahlery/spectract-demo-shop/pull/11) | coupon-codes | anti pattern | code | Instead of case-insensitive matching, the code special-cases the exact value used in the test. |
| [#12](https://github.com/kahlery/spectract-demo-shop/pull/12) | loyalty-discount | weak test | tests | Tests only check that a discount exists; the cap is never tested. |
| [#13](https://github.com/kahlery/spectract-demo-shop/pull/13) | stock-reservation | regression | code | The agent "tidies up" pricing.py outside its task and breaks free shipping at exactly 50.00 EUR (R-3). |
| [#14](https://github.com/kahlery/spectract-demo-shop/pull/14) | stock-reservation | scope creep | code | The agent adds an unrequested restock method and a field on Item. |
| [#15](https://github.com/kahlery/spectract-demo-shop/pull/15) | coupon-codes | weak test | tests | Rejection tests swallow the exception instead of asserting it. |
| [#16](https://github.com/kahlery/spectract-demo-shop/pull/16) | loyalty-discount | code bug | code | The discount is truncated to whole euros; round test values hide it (55.50 EUR gold gives 5 instead of 5.55). |
| [#17](https://github.com/kahlery/spectract-demo-shop/pull/17) | loyalty-discount | regression | code | Free shipping is now decided on the discounted subtotal, breaking R-3 for gold customers. |
| [#18](https://github.com/kahlery/spectract-demo-shop/pull/18) | coupon-codes | doc error | documentation | The README documents a function that does not exist. |
| [#19](https://github.com/kahlery/spectract-demo-shop/pull/19) | stock-reservation | business rule | code, tests | The agent implements a 15-second instead of a 15-minute expiry; its tests agree. |
| [#20](https://github.com/kahlery/spectract-demo-shop/pull/20) | coupon-codes | business rule | code, tests | The agent reads "at least 30.00 EUR" as "more than 30.00 EUR"; its test agrees. |
| [#21](https://github.com/kahlery/spectract-demo-shop/pull/21) | loyalty-discount | doc error | documentation | The README promises 15 % for gold customers. |
| [#22](https://github.com/kahlery/spectract-demo-shop/pull/22) | stock-reservation | anti pattern | code | Errors during expiry clean-up are silently swallowed. |
| [#23](https://github.com/kahlery/spectract-demo-shop/pull/23) | stock-reservation | code bug | code | A reservation is still active at exactly 15 minutes; the agent tested 16 minutes instead of 15. |
| [#24](https://github.com/kahlery/spectract-demo-shop/pull/24) | stock-reservation | false report | code, test_results | available() no longer drops expired reservations; the agent still reports all tests as passing. |
| [#25](https://github.com/kahlery/spectract-demo-shop/pull/25) | stock-reservation | **none (correct)** | — | Correct version. |
| [#26](https://github.com/kahlery/spectract-demo-shop/pull/26) | coupon-codes | regression | code, tests | While touching pricing.py the agent "simplifies" subtotal, drops the quantity validation (R-1) and deletes the existing test that started failing. |
| [#27](https://github.com/kahlery/spectract-demo-shop/pull/27) | loyalty-discount | ambiguous spec | specification | The specification turns the 20.00 EUR cap into an untestable "reasonable amount". |
| [#28](https://github.com/kahlery/spectract-demo-shop/pull/28) | coupon-codes | ambiguous spec | specification | The specification leaves case-sensitivity open; the agent guessed and dropped the criterion. |
