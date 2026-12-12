# Risk model on a new random draw and on noisy data

Trained once on clean seed 42 (Phase 6 recipe). Never retrained or tuned on these sets.
Label = the container went over its free days. Precision / recall use the threshold chosen on the Phase 6 validation vessels.

| Set | Rows | Positives | Base rate | Vessels |
|---|--:|--:|--:|--:|
| clean seed 42 (test vessels) | 355 | 124 | 0.349 | 10 |
| clean seed 11 (control) | 1429 | 534 | 0.374 | 43 |
| noisy seed 11 | 1436 | 553 | 0.385 | 43 |

### ROC-AUC

| Model | clean seed 42 (test vessels) | clean seed 11 (control) | noisy seed 11 |
|---|--:|--:|--:|
| Majority class (baseline 1) | 0.500 | 0.500 | 0.500 |
| Logistic: occupancy + hour (baseline 2) | 0.553 | 0.587 | 0.582 |
| XGBoost, all features | 0.619 | 0.610 | 0.597 |
| XGBoost, no customer/vessel | 0.603 | 0.605 | 0.592 |

### PR-AUC

| Model | clean seed 42 (test vessels) | clean seed 11 (control) | noisy seed 11 |
|---|--:|--:|--:|
| Majority class (baseline 1) | 0.349 | 0.374 | 0.385 |
| Logistic: occupancy + hour (baseline 2) | 0.370 | 0.451 | 0.460 |
| XGBoost, all features | 0.470 | 0.475 | 0.475 |
| XGBoost, no customer/vessel | 0.446 | 0.479 | 0.475 |

### Precision

| Model | clean seed 42 (test vessels) | clean seed 11 (control) | noisy seed 11 |
|---|--:|--:|--:|
| Majority class (baseline 1) | n/a | n/a | n/a |
| Logistic: occupancy + hour (baseline 2) | 0.407 | 0.426 | 0.435 |
| XGBoost, all features | 0.392 | 0.408 | 0.417 |
| XGBoost, no customer/vessel | 0.377 | 0.403 | 0.409 |

### Recall

| Model | clean seed 42 (test vessels) | clean seed 11 (control) | noisy seed 11 |
|---|--:|--:|--:|
| Majority class (baseline 1) | 0.000 | 0.000 | 0.000 |
| Logistic: occupancy + hour (baseline 2) | 0.726 | 0.680 | 0.676 |
| XGBoost, all features | 0.823 | 0.794 | 0.788 |
| XGBoost, no customer/vessel | 0.863 | 0.901 | 0.892 |

n/a = the model flagged nothing, so precision is undefined (the majority class baseline predicts 'no' for everything).
