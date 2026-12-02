# Gloog Dataset v2: Real Clinical Vitals + Physics-Modelled CSI

6 patients × 167 s = **1002 rows per file**, all linked by `timestamp` + `patient_id`.

| File | Rows | What |
|---|---|---|
| `gloog_vitals_fused.csv` | 1002 | Fused per-second output: CSI + band estimates, position, NEWS2, alerts, real ground truth |
| `gloog_csi_raw.csv` | 1002 | Nexmon-style CSI frame per second: 64 subcarriers, amplitude + phase |
| `gloog_band_ppg.csv` | 1002 | MAX30102 band per second: red/IR DC/AC, R, SpO2, HR, PI |

Add `--waveforms` when regenerating to also export the real 125 Hz PPG and impedance respiration for the same windows.

## Patient ↔ real record mapping

| Gloog | Scenario | BIDMC record | Subject | Unit | Window (s) |
|---|---|---|---|---|---|
| P001 | normal_rest | 36 | s22348 | MICU | 0–166 |
| P002 | no_movement | 50 | s31141 | CCU | 0–166 |
| P003 | apnea_episodes | 5 | s01995 | MICU | 157–323 |
| P004 | tachycardia | 25 | s12589 | MICU | 0–166 |
| P005 | hypoxemia | 32 | s17756 | MICU | 303–469 |
| P006 | bed_exit | 23 | s11342 | MICU | 0–166 |

## Column provenance

**Real (BIDMC, unchanged):** `gt_heart_rate_bpm` (ECG heart rate), `band_heart_rate_bpm` (oximeter pulse rate, standing in for the MAX30102), `band_spo2_pct` / `gt_spo2_pct` (oximeter SpO2), `gt_breath_rate_bpm` (from manual breath annotations, centred 30 s window), `gt_secs_since_breath` and `gt_apnea` (≥10 s since the last annotated breath, AASM duration criterion), `ppg_pulse_amp_norm`.

**Modelled:**
- Raw CSI: static multipath + chest reflection + a weak drifting environmental path, with AGC jitter, CFO/STO phase offsets and thermal noise; channel 6, 20 MHz, Nexmon FFT order, DC and guard subcarriers zeroed. Chest displacement is driven by the real impedance-respiration (4–12 mm) and PPG (0.2–0.5 mm) waveforms; `model_chest_disp_mm` holds the value used.
- `csi_breath_rate_bpm`, `csi_heart_rate_bpm`: ground truth plus an error model calibrated to Liu et al. (MobiHoc 2015), σ_BR = 0.39 and σ_HR = 2.43, inflated with motion (MAE 0.48 and 2.54). These are **not** outputs of the paper's estimation pipeline.
- MAX30102 counts: DC counts synthetic; R is the real SpO2 inverted through Maxim's reference curve SpO2 = −45.060R² + 30.354R + 94.845.
- Partial NEWS2 from HR, RR and SpO2 (Scale 1).

**Injected (flagged in `injected_event`):** turning, ~60 s micro-shifts, restlessness, sitting up, bed exit, empty bed, band removal. `NO_MOVEMENT` triggers after 120 s for the demo (configurable with `--no-move-limit`).

## Limitations
- BIDMC patients are ICU patients, not a sleep-lab or home population.
- The CSI is simulated from real physiology, not captured from a router.
- CSI and band files are 1 Hz snapshots (`--csi-hz 10` for 10 frames per second).

## Regenerate
```
python generate_gloog_data_v2.py --mat bidmc_data.mat --out dataset
```
