# Risk model on a new random draw and on noisy data

Trained once on clean seed 42 (Phase 6 recipe). Never retrained or tuned on these sets.
Label = the container went over its free days. Precision / recall use the threshold chosen on the Phase 6 validation vessels.

| Set | Rows | Positives | Base rate | Vessels |
|---|--:|--:|--:|--:|
| clean seed 42 (test vessels) | 355 | 124 | 0.349 | 10 |
| clean seed 7 (control) | 1484 | 528 | 0.356 | 42 |
| noisy seed 7 | 1485 | 546 | 0.368 | 42 |

### ROC-AUC

| Model | clean seed 42 (test vessels) | clean seed 7 (control) | noisy seed 7 |
|---|--:|--:|--:|
| Majority class (baseline 1) | 0.500 | 0.500 | 0.500 |
| Logistic: occupancy + hour (baseline 2) | 0.553 | 0.526 | 0.523 |
| XGBoost, all features | 0.619 | 0.588 | 0.588 |
| XGBoost, no customer/vessel | 0.603 | 0.604 | 0.603 |

### PR-AUC

| Model | clean seed 42 (test vessels) | clean seed 7 (control) | noisy seed 7 |
|---|--:|--:|--:|
| Majority class (baseline 1) | 0.349 | 0.356 | 0.368 |
| Logistic: occupancy + hour (baseline 2) | 0.370 | 0.379 | 0.391 |
| XGBoost, all features | 0.470 | 0.423 | 0.434 |
| XGBoost, no customer/vessel | 0.446 | 0.464 | 0.473 |

### Precision

| Model | clean seed 42 (test vessels) | clean seed 7 (control) | noisy seed 7 |
|---|--:|--:|--:|
| Majority class (baseline 1) | n/a | n/a | n/a |
| Logistic: occupancy + hour (baseline 2) | 0.407 | 0.374 | 0.384 |
| XGBoost, all features | 0.392 | 0.393 | 0.405 |
| XGBoost, no customer/vessel | 0.377 | 0.381 | 0.393 |

### Recall

| Model | clean seed 42 (test vessels) | clean seed 7 (control) | noisy seed 7 |
|---|--:|--:|--:|
| Majority class (baseline 1) | 0.000 | 0.000 | 0.000 |
| Logistic: occupancy + hour (baseline 2) | 0.726 | 0.591 | 0.586 |
| XGBoost, all features | 0.823 | 0.765 | 0.766 |
| XGBoost, no customer/vessel | 0.863 | 0.814 | 0.815 |

n/a = the model flagged nothing, so precision is undefined (the majority class baseline predicts 'no' for everything).
