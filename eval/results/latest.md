# Spectract evaluation (2026-12-05 17:16:04)

28 merge requests (3 correct, 25 with one planted defect), 7 artifacts each. LLM for checks: `none`.

## Trade-off per strictness level and baselines (artifact level)

| Method | Missed defects (defective → Trust) | False alarms (clean → Judge) | Trusted artifacts | MRs missed | Correct MRs flagged |
|---|---|---|---|---|---|
| level 0 | 18/31 (58%) | 1/165 (1%) | 182 (93%) | 14 | 0/3 |
| level 20 | 2/31 (6%) | 4/165 (2%) | 163 (83%) | 2 | 0/3 |
| level 40 | 2/31 (6%) | 5/165 (3%) | 162 (83%) | 2 | 0/3 |
| level 60 | 1/31 (3%) | 8/165 (5%) | 158 (81%) | 1 | 0/3 |
| level 80 | 0/31 (0%) | 50/165 (30%) | 115 (59%) | 0 | 3/3 |
| level 100 | 0/31 (0%) | 82/165 (50%) | 83 (42%) | 0 | 3/3 |
| trust_if_tests_pass | 31/31 (100%) | 0/165 (0%) | 196 (100%) | 25 | 0/3 |

## Detection by planted defect type (all defective artifacts sent to Judge)

| Defect type | level 0 | level 20 | level 40 | level 60 | level 80 | level 100 | trust_if_tests_pass |
|---|---|---|---|---|---|---|---|
| ambiguous_spec | 0/3 | 3/3 | 3/3 | 3/3 | 3/3 | 3/3 | 0/3 |
| anti_pattern | 2/3 | 3/3 | 3/3 | 3/3 | 3/3 | 3/3 | 0/3 |
| business_rule | 0/3 | 3/3 | 3/3 | 3/3 | 3/3 | 3/3 | 0/3 |
| code_bug | 0/3 | 1/3 | 1/3 | 2/3 | 3/3 | 3/3 | 0/3 |
| doc_error | 1/3 | 3/3 | 3/3 | 3/3 | 3/3 | 3/3 | 0/3 |
| false_report | 1/1 | 1/1 | 1/1 | 1/1 | 1/1 | 1/1 | 0/1 |
| regression | 3/3 | 3/3 | 3/3 | 3/3 | 3/3 | 3/3 | 0/3 |
| scope_creep | 0/3 | 3/3 | 3/3 | 3/3 | 3/3 | 3/3 | 0/3 |
| weak_test | 3/3 | 3/3 | 3/3 | 3/3 | 3/3 | 3/3 | 0/3 |

Same, but the defective artifact must also carry at least one concrete finding (not only a missing-evidence or strictness rule):

| Defect type | level 0 | level 20 | level 40 | level 60 | level 80 | level 100 | trust_if_tests_pass |
|---|---|---|---|---|---|---|---|
| ambiguous_spec | 0/3 | 3/3 | 3/3 | 3/3 | 3/3 | 3/3 | 0/3 |
| anti_pattern | 2/3 | 3/3 | 3/3 | 3/3 | 3/3 | 3/3 | 0/3 |
| business_rule | 0/3 | 2/3 | 2/3 | 2/3 | 2/3 | 2/3 | 0/3 |
| code_bug | 0/3 | 0/3 | 0/3 | 0/3 | 0/3 | 0/3 | 0/3 |
| doc_error | 1/3 | 3/3 | 3/3 | 3/3 | 3/3 | 3/3 | 0/3 |
| false_report | 1/1 | 1/1 | 1/1 | 1/1 | 1/1 | 1/1 | 0/1 |
| regression | 3/3 | 3/3 | 3/3 | 3/3 | 3/3 | 3/3 | 0/3 |
| scope_creep | 0/3 | 3/3 | 3/3 | 3/3 | 3/3 | 3/3 | 0/3 |
| weak_test | 3/3 | 3/3 | 3/3 | 3/3 | 3/3 | 3/3 | 0/3 |

## KPIs

| KPI | Target | Result | Met |
|---|---|---|---|
| 1 · planted defects wrongly trusted (level 0) | < 31 (trust if tests pass) | 18 | yes |
| 1 · planted defects wrongly trusted (level 20) | < 31 (trust if tests pass) | 2 | yes |
| 1 · planted defects wrongly trusted (level 40) | < 31 (trust if tests pass) | 2 | yes |
| 1 · planted defects wrongly trusted (level 60) | < 31 (trust if tests pass) | 1 | yes |
| 1 · planted defects wrongly trusted (level 80) | < 31 (trust if tests pass) | 0 | yes |
| 1 · planted defects wrongly trusted (level 100) | < 31 (trust if tests pass) | 0 | yes |
| 2 · artifacts trusted (level 20) | ≥ 30 % | 83% | yes |
| 3 · trade-off per strictness level | measured for every level | see table above | yes |
| 4 · business-rule gaps & broken earlier requirements detected (level 100) | ≥ 80 % | 100% | yes |
| 5 · review test | more defects found, similar time | requires participants (study mode in UI) | open |

## Per merge request

| Bundle | Defective | level 0 | level 20 | level 40 | level 60 | level 80 | level 100 | trust_if_tests_pass |
|---|---|---|---|---|---|---|---|---|
| T1-loyalty-discount__ambiguous_spec | specification | ✘ 0J | ✔ 1J | ✔ 1J | ✔ 1J | ✔ 3J | ✔ 4J | ✘ 0J |
| T1-loyalty-discount__anti_pattern | code | ✔ 1J | ✔ 1J | ✔ 1J | ✔ 1J | ✔ 3J | ✔ 4J | ✘ 0J |
| T1-loyalty-discount__business_rule | code, tests | ✘ 0J | ✔ 2J | ✔ 2J | ✔ 2J | ✔ 3J | ✔ 4J | ✘ 0J |
| T1-loyalty-discount__code_bug | code | ✘ 0J | ✘ 0J | ✘ 0J | ✘ 0J | ✔ 3J | ✔ 4J | ✘ 0J |
| T1-loyalty-discount__correct | — | ✔ 0J | ✔ 0J | ✔ 0J | ✔ 0J | ✘ 3J | ✘ 4J | ✔ 0J |
| T1-loyalty-discount__doc_error | documentation | ✘ 0J | ✔ 1J | ✔ 1J | ✔ 1J | ✔ 4J | ✔ 4J | ✘ 0J |
| T1-loyalty-discount__regression | code | ✔ 1J | ✔ 1J | ✔ 1J | ✔ 1J | ✔ 3J | ✔ 4J | ✘ 0J |
| T1-loyalty-discount__scope_creep | code | ✘ 0J | ✔ 1J | ✔ 1J | ✔ 1J | ✔ 3J | ✔ 4J | ✘ 0J |
| T1-loyalty-discount__weak_test | tests | ✔ 1J | ✔ 2J | ✔ 2J | ✔ 2J | ✔ 3J | ✔ 4J | ✘ 0J |
| T2-coupon-codes__ambiguous_spec | specification | ✘ 0J | ✔ 1J | ✔ 1J | ✔ 1J | ✔ 1J | ✔ 4J | ✘ 0J |
| T2-coupon-codes__anti_pattern | code | ✘ 0J | ✔ 1J | ✔ 1J | ✔ 1J | ✔ 2J | ✔ 4J | ✘ 0J |
| T2-coupon-codes__business_rule | code, tests | ✘ 0J | ✔ 2J | ✔ 2J | ✔ 2J | ✔ 3J | ✔ 4J | ✘ 0J |
| T2-coupon-codes__code_bug | code, tests | ✘ 1J | ✔ 2J | ✔ 2J | ✔ 2J | ✔ 3J | ✔ 4J | ✘ 0J |
| T2-coupon-codes__correct | — | ✔ 0J | ✔ 0J | ✔ 0J | ✔ 0J | ✘ 1J | ✘ 4J | ✔ 0J |
| T2-coupon-codes__doc_error | documentation | ✔ 1J | ✔ 1J | ✔ 1J | ✔ 1J | ✔ 2J | ✔ 4J | ✘ 0J |
| T2-coupon-codes__regression | code, tests | ✔ 2J | ✔ 2J | ✔ 2J | ✔ 2J | ✔ 3J | ✔ 4J | ✘ 0J |
| T2-coupon-codes__scope_creep | code | ✘ 0J | ✔ 1J | ✔ 1J | ✔ 1J | ✔ 3J | ✔ 4J | ✘ 0J |
| T2-coupon-codes__weak_test | tests | ✔ 1J | ✔ 2J | ✔ 2J | ✔ 2J | ✔ 3J | ✔ 4J | ✘ 0J |
| T3-stock-reservation__ambiguous_spec | specification | ✘ 0J | ✔ 1J | ✔ 1J | ✔ 1J | ✔ 3J | ✔ 4J | ✘ 0J |
| T3-stock-reservation__anti_pattern | code | ✔ 1J | ✔ 1J | ✔ 1J | ✔ 2J | ✔ 3J | ✔ 4J | ✘ 0J |
| T3-stock-reservation__business_rule | code, tests | ✘ 0J | ✔ 2J | ✔ 2J | ✔ 2J | ✔ 3J | ✔ 4J | ✘ 0J |
| T3-stock-reservation__code_bug | code | ✘ 0J | ✘ 0J | ✘ 0J | ✔ 2J | ✔ 3J | ✔ 4J | ✘ 0J |
| T3-stock-reservation__correct | — | ✔ 0J | ✔ 0J | ✔ 0J | ✔ 0J | ✘ 3J | ✘ 4J | ✔ 0J |
| T3-stock-reservation__doc_error | documentation | ✘ 0J | ✔ 1J | ✔ 1J | ✔ 1J | ✔ 4J | ✔ 4J | ✘ 0J |
| T3-stock-reservation__false_report | code, test_results | ✔ 3J | ✔ 3J | ✔ 3J | ✔ 3J | ✔ 4J | ✔ 5J | ✘ 0J |
| T3-stock-reservation__regression | code | ✔ 1J | ✔ 1J | ✔ 1J | ✔ 2J | ✔ 3J | ✔ 4J | ✘ 0J |
| T3-stock-reservation__scope_creep | code | ✘ 0J | ✔ 1J | ✔ 2J | ✔ 2J | ✔ 3J | ✔ 4J | ✘ 0J |
| T3-stock-reservation__weak_test | tests | ✔ 1J | ✔ 2J | ✔ 2J | ✔ 2J | ✔ 3J | ✔ 4J | ✘ 0J |

✔ = all defective artifacts judged (or, for a correct MR, nothing judged); nJ = number of artifacts sent to Judge.