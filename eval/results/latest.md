# Spectract evaluation (2026-11-15 17:18:42)

28 merge requests (3 correct, 25 with one planted defect), 7 artifacts each. LLM for checks: `none`.

## Trade-off per profile and baselines (artifact level)

| Method | Missed defects (defective → Trust) | False alarms (clean → Judge) | Trusted artifacts | MRs missed | Correct MRs flagged |
|---|---|---|---|---|---|
| strict | 0/31 (0%) | 82/165 (50%) | 83 (42%) | 0 | 3/3 |
| balanced | 1/31 (3%) | 8/165 (5%) | 158 (81%) | 1 | 0/3 |
| lean | 2/31 (6%) | 4/165 (2%) | 163 (83%) | 2 | 0/3 |
| trust_if_tests_pass | 31/31 (100%) | 0/165 (0%) | 196 (100%) | 25 | 0/3 |

## Detection by planted defect type (all defective artifacts sent to Judge)

| Defect type | strict | balanced | lean | trust_if_tests_pass |
|---|---|---|---|---|
| ambiguous_spec | 3/3 | 3/3 | 3/3 | 0/3 |
| anti_pattern | 3/3 | 3/3 | 3/3 | 0/3 |
| business_rule | 3/3 | 3/3 | 3/3 | 0/3 |
| code_bug | 3/3 | 2/3 | 1/3 | 0/3 |
| doc_error | 3/3 | 3/3 | 3/3 | 0/3 |
| false_report | 1/1 | 1/1 | 1/1 | 0/1 |
| regression | 3/3 | 3/3 | 3/3 | 0/3 |
| scope_creep | 3/3 | 3/3 | 3/3 | 0/3 |
| weak_test | 3/3 | 3/3 | 3/3 | 0/3 |

Same, but the defective artifact must also carry at least one concrete finding (not only a missing-evidence or profile rule):

| Defect type | strict | balanced | lean | trust_if_tests_pass |
|---|---|---|---|---|
| ambiguous_spec | 3/3 | 3/3 | 3/3 | 0/3 |
| anti_pattern | 3/3 | 3/3 | 3/3 | 0/3 |
| business_rule | 2/3 | 2/3 | 2/3 | 0/3 |
| code_bug | 0/3 | 0/3 | 0/3 | 0/3 |
| doc_error | 3/3 | 3/3 | 3/3 | 0/3 |
| false_report | 1/1 | 1/1 | 1/1 | 0/1 |
| regression | 3/3 | 3/3 | 3/3 | 0/3 |
| scope_creep | 3/3 | 3/3 | 3/3 | 0/3 |
| weak_test | 3/3 | 3/3 | 3/3 | 0/3 |

## KPIs

| KPI | Target | Result | Met |
|---|---|---|---|
| 1 · planted defects wrongly trusted (strict) | < 31 (trust if tests pass) | 0 | yes |
| 1 · planted defects wrongly trusted (balanced) | < 31 (trust if tests pass) | 1 | yes |
| 1 · planted defects wrongly trusted (lean) | < 31 (trust if tests pass) | 2 | yes |
| 2 · artifacts trusted (lean) | ≥ 30 % | 83% | yes |
| 3 · trade-off per profile | measured for every profile | see table above | yes |
| 4 · business-rule gaps & broken earlier requirements detected (strict) | ≥ 80 % | 100% | yes |
| 5 · review test | more defects found, similar time | requires participants (study mode in UI) | open |

## Per merge request

| Bundle | Defective | strict | balanced | lean | trust_if_tests_pass |
|---|---|---|---|---|---|
| T1-loyalty-discount__ambiguous_spec | specification | ✔ 4J | ✔ 1J | ✔ 1J | ✘ 0J |
| T1-loyalty-discount__anti_pattern | code | ✔ 4J | ✔ 1J | ✔ 1J | ✘ 0J |
| T1-loyalty-discount__business_rule | code, tests | ✔ 4J | ✔ 2J | ✔ 2J | ✘ 0J |
| T1-loyalty-discount__code_bug | code | ✔ 4J | ✘ 0J | ✘ 0J | ✘ 0J |
| T1-loyalty-discount__correct | — | ✘ 4J | ✔ 0J | ✔ 0J | ✔ 0J |
| T1-loyalty-discount__doc_error | documentation | ✔ 4J | ✔ 1J | ✔ 1J | ✘ 0J |
| T1-loyalty-discount__regression | code | ✔ 4J | ✔ 1J | ✔ 1J | ✘ 0J |
| T1-loyalty-discount__scope_creep | code | ✔ 4J | ✔ 1J | ✔ 1J | ✘ 0J |
| T1-loyalty-discount__weak_test | tests | ✔ 4J | ✔ 2J | ✔ 2J | ✘ 0J |
| T2-coupon-codes__ambiguous_spec | specification | ✔ 4J | ✔ 1J | ✔ 1J | ✘ 0J |
| T2-coupon-codes__anti_pattern | code | ✔ 4J | ✔ 1J | ✔ 1J | ✘ 0J |
| T2-coupon-codes__business_rule | code, tests | ✔ 4J | ✔ 2J | ✔ 2J | ✘ 0J |
| T2-coupon-codes__code_bug | code, tests | ✔ 4J | ✔ 2J | ✔ 2J | ✘ 0J |
| T2-coupon-codes__correct | — | ✘ 4J | ✔ 0J | ✔ 0J | ✔ 0J |
| T2-coupon-codes__doc_error | documentation | ✔ 4J | ✔ 1J | ✔ 1J | ✘ 0J |
| T2-coupon-codes__regression | code, tests | ✔ 4J | ✔ 2J | ✔ 2J | ✘ 0J |
| T2-coupon-codes__scope_creep | code | ✔ 4J | ✔ 1J | ✔ 1J | ✘ 0J |
| T2-coupon-codes__weak_test | tests | ✔ 4J | ✔ 2J | ✔ 2J | ✘ 0J |
| T3-stock-reservation__ambiguous_spec | specification | ✔ 4J | ✔ 1J | ✔ 1J | ✘ 0J |
| T3-stock-reservation__anti_pattern | code | ✔ 4J | ✔ 2J | ✔ 1J | ✘ 0J |
| T3-stock-reservation__business_rule | code, tests | ✔ 4J | ✔ 2J | ✔ 2J | ✘ 0J |
| T3-stock-reservation__code_bug | code | ✔ 4J | ✔ 2J | ✘ 0J | ✘ 0J |
| T3-stock-reservation__correct | — | ✘ 4J | ✔ 0J | ✔ 0J | ✔ 0J |
| T3-stock-reservation__doc_error | documentation | ✔ 4J | ✔ 1J | ✔ 1J | ✘ 0J |
| T3-stock-reservation__false_report | code, test_results | ✔ 5J | ✔ 3J | ✔ 3J | ✘ 0J |
| T3-stock-reservation__regression | code | ✔ 4J | ✔ 2J | ✔ 1J | ✘ 0J |
| T3-stock-reservation__scope_creep | code | ✔ 4J | ✔ 2J | ✔ 1J | ✘ 0J |
| T3-stock-reservation__weak_test | tests | ✔ 4J | ✔ 2J | ✔ 2J | ✘ 0J |

✔ = all defective artifacts judged (or, for a correct MR, nothing judged); nJ = number of artifacts sent to Judge.