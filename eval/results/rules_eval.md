# Rules evaluation, seed 11 (final reported numbers; clean and noisy)

- **clean**: seed 11, 379 files (0 could not be parsed), 4063 containers in the database, 103 planted errors.
- **noisy**: seed 11, 379 files (3 could not be parsed), 4063 containers in the database, 143 planted errors.

## Rules, clean and noisy side by side

Scoring is by container + rule. FA = false alarms (flagged, but not planted for that rule). FA rate = FA / flagged. FA/1000 = FA per 1,000 containers not planted for the rule.

| Rule | Set | Planted | Caught | Missed | Catch rate | Flagged | FA | FA rate | FA/1000 |
|---|---|--:|--:|--:|--:|--:|--:|--:|--:|
| R1 | clean | 20 | 20 | 0 | 100.0% | 20 | 0 | 0.0% | 0.00 |
| R1 | noisy | 20 | 20 | 0 | 100.0% | 20 | 0 | 0.0% | 0.00 |
| R2 | clean | 20 | 20 | 0 | 100.0% | 20 | 0 | 0.0% | 0.00 |
| R2 | noisy | 20 | 20 | 0 | 100.0% | 20 | 0 | 0.0% | 0.00 |
| R3 | clean | 15 | 15 | 0 | 100.0% | 15 | 0 | 0.0% | 0.00 |
| R3 | noisy | 15 | 15 | 0 | 100.0% | 15 | 0 | 0.0% | 0.00 |
| R4 | clean | 15 | 15 | 0 | 100.0% | 15 | 0 | 0.0% | 0.00 |
| R4 | noisy | 15 | 15 | 0 | 100.0% | 15 | 0 | 0.0% | 0.00 |
| R5 | clean | 13 | 13 | 0 | 100.0% | 13 | 0 | 0.0% | 0.00 |
| R5 | noisy | 13 | 13 | 0 | 100.0% | 33 | 20 | 60.6% | 4.94 |
| R7 | clean | 20 | 20 | 0 | 100.0% | 20 | 0 | 0.0% | 0.00 |
| R7 | noisy | 20 | 20 | 0 | 100.0% | 20 | 0 | 0.0% | 0.00 |
| **all** | clean | 103 | 103 | 0 | 100.0% | 103 | 0 | | |
| **all** | noisy | 103 | 103 | 0 | 100.0% | 123 | 20 | | |

Containers with NO planted error that got any issue: clean 0, noisy 20.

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
- Files with messy formatting: 72; wrongly rejected by the parser: 0.

## Where the noisy false alarms come from

| Cause | Count |
|---|--:|
| planted for another rule | 0 |
| uncovered error type | 0 |
| lost with a damaged file | 20 |
| lost with a messy file the parser rejected | 0 |
| messy formatting | 0 |
| unexplained | 0 |

**lost with a damaged file** (examples):
- R5 on DRFU2303050: Export container DRFU2303050 is on the load list of vessel V007 but has no gate-in, and the export cutoff (2026-01-18 20:35) has passed
- R5 on HJWU0857038: Export container HJWU0857038 is on the load list of vessel V007 but has no gate-in, and the export cutoff (2026-01-18 20:35) has passed
- R5 on KRTU2702111: Export container KRTU2702111 is on the load list of vessel V007 but has no gate-in, and the export cutoff (2026-01-18 20:35) has passed
- R5 on KRTU3826800: Export container KRTU3826800 is on the load list of vessel V007 but has no gate-in, and the export cutoff (2026-01-18 20:35) has passed

## Why planted errors were missed (noisy)

| Cause | Count |
|---|--:|
| file rejected by the parser | 0 |
| no rule can see it | 0 |

Clean set false alarms for comparison: 0.
