# Rules evaluation: clean and noisy

- **clean**: seed 42, 379 files (0 could not be parsed), 4222 containers in the database, 110 planted errors.
- **noisy**: seed 7, 382 files (3 could not be parsed), 4038 containers in the database, 144 planted errors.

## Rules, clean and noisy side by side

Scoring is by container + rule. FA = false alarms (flagged, but not planted for that rule). FA rate = FA / flagged. FA/1000 = FA per 1,000 containers not planted for the rule.

| Rule | Set | Planted | Caught | Missed | Catch rate | Flagged | FA | FA rate | FA/1000 |
|---|---|--:|--:|--:|--:|--:|--:|--:|--:|
| R1 | clean | 20 | 20 | 0 | 100.0% | 20 | 0 | 0.0% | 0.00 |
| R1 | noisy | 20 | 20 | 0 | 100.0% | 37 | 17 | 45.9% | 4.23 |
| R2 | clean | 20 | 20 | 0 | 100.0% | 20 | 0 | 0.0% | 0.00 |
| R2 | noisy | 20 | 20 | 0 | 100.0% | 20 | 0 | 0.0% | 0.00 |
| R3 | clean | 15 | 15 | 0 | 100.0% | 15 | 0 | 0.0% | 0.00 |
| R3 | noisy | 15 | 15 | 0 | 100.0% | 15 | 0 | 0.0% | 0.00 |
| R4 | clean | 15 | 15 | 0 | 100.0% | 15 | 0 | 0.0% | 0.00 |
| R4 | noisy | 15 | 15 | 0 | 100.0% | 15 | 0 | 0.0% | 0.00 |
| R5 | clean | 20 | 20 | 0 | 100.0% | 20 | 0 | 0.0% | 0.00 |
| R5 | noisy | 14 | 14 | 0 | 100.0% | 31 | 17 | 54.8% | 4.22 |
| R7 | clean | 20 | 20 | 0 | 100.0% | 20 | 0 | 0.0% | 0.00 |
| R7 | noisy | 20 | 20 | 0 | 100.0% | 25 | 5 | 20.0% | 1.24 |
| **all** | clean | 110 | 110 | 0 | 100.0% | 110 | 0 | | |
| **all** | noisy | 104 | 104 | 0 | 100.0% | 143 | 39 | | |

Containers with NO planted error that got any issue: clean 0, noisy 39.

## New error types (no rule is written for them)

| Type | Planted | Flagged by any rule |
|---|--:|--:|
| gate_out_before_discharge | 10 | 0 |
| event_time_after_its_message | 10 | 0 |
| other_vessel_in_load_confirmation | 10 | 0 |
| discharged_in_two_messages | 10 | 0 |

These are misses by design. They are shown apart so they do not hide how the covered rules did.

## Files (noisy set)

- Damaged (truncated) files: 3; logged as PARSE issues: 3.
- Files with messy formatting: 67; wrongly rejected by the parser: 0.

## Where the noisy false alarms come from

| Cause | Count |
|---|--:|
| planted for another rule | 0 |
| uncovered error type | 0 |
| lost with a damaged file | 15 |
| lost with a messy file the parser rejected | 0 |
| messy formatting | 24 |
| unexplained | 0 |

**lost with a damaged file** (examples):
- R5 on DRFU5611040: Export container DRFU5611040 is on the load list of vessel V015 but has no gate-in, and the export cutoff (2026-02-02 14:03) has passed
- R5 on DRFU5937844: Export container DRFU5937844 is on the load list of vessel V015 but has no gate-in, and the export cutoff (2026-02-02 14:03) has passed
- R5 on DRFU7254507: Export container DRFU7254507 is on the load list of vessel V015 but has no gate-in, and the export cutoff (2026-02-02 14:03) has passed
- R5 on HJWU0515420: Export container HJWU0515420 is on the load list of vessel V015 but has no gate-in, and the export cutoff (2026-02-02 14:03) has passed

**messy formatting** (examples):
- R1 on drfu6637477: Container number 'drfu6637477' has the wrong format (need 3 letters + U/J/Z + 7 digits)
- R1 on drfu6876276: Container number 'drfu6876276' has the wrong format (need 3 letters + U/J/Z + 7 digits)
- R1 on drfu8708538: Container number 'drfu8708538' has the wrong format (need 3 letters + U/J/Z + 7 digits)
- R1 on drfu9421861: Container number 'drfu9421861' has the wrong format (need 3 letters + U/J/Z + 7 digits)

## Why planted errors were missed (noisy)

| Cause | Count |
|---|--:|
| file rejected by the parser | 0 |
| no rule can see it | 0 |

Clean set false alarms for comparison: 0.
