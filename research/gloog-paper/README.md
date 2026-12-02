# Gloog paper: code, results and linked dataset

Reproducibility package for the paper *"Gloog: A Low-Cost Hybrid Wi-Fi CSI and Wearable PPG System for Contactless Bed Monitoring, Evaluated by Physics-Based Simulation Anchored to Real ICU Recordings"* (T. Bhardwaj, D. Bansal, R. Moriwal).

Every number in the paper's results section comes from the scripts in this folder.

## Contents

| File | What it does |
|---|---|
| `paper_eval.py` | Physics-based CSI simulator over all 53 BIDMC records, plus the non-oracle estimation pipeline (Hampel filter, per-frame normalisation, subcarrier PCA, breathing-harmonic cancellation, spectral estimation), fusion and partial NEWS2. Writes `paper_results.json` (main accuracy, fusion, NEWS2, SNR sweep, ablation, reflection and environmental-motion sweeps). |
| `apnea_cv.py` | Apnea detector grid search and two-fold record-wise cross-validation. Writes `apnea_results.json`. Run it **before** `paper_eval.py`. |
| `generate_gloog_data_v2.py` | Builds the 1,002-row, six-patient linked demonstration dataset (fused vitals, raw CSI frames, band readings). |
| `plot_fig_snr.py` | Redraws the MAE-vs-SNR figure from `paper_results.json`. |
| `paper_results.json`, `apnea_results.json` | Results used in the paper. |
| `dataset/` | The linked dataset: `gloog_vitals_fused.csv`, `gloog_csi_raw.csv`, `gloog_band_ppg.csv`, plus its README. |

## Reproduce

1. Get `bidmc_data.mat` from the BIDMC PPG and Respiration Dataset on PhysioNet (https://physionet.org/content/bidmc/1.0.0/) and put it in this folder. The data are not redistributed here; they keep their original licence.
2. Install requirements: `pip install numpy scipy matplotlib`
3. Run:
   ```
   python apnea_cv.py                       # -> apnea_results.json
   python paper_eval.py bidmc_data.mat      # -> paper_results.json (about 8-10 min)
   python plot_fig_snr.py                   # -> fig_snr.pdf
   python generate_gloog_data_v2.py --mat bidmc_data.mat --out dataset
   ```
All random seeds are fixed, so the outputs match the paper exactly.

## Simulation settings

- Wi-Fi channel 6 (2437 MHz), 20 MHz, 64 subcarriers at 312.5 kHz in Nexmon FFT order. The DC subcarrier and 11 guard subcarriers (12 of 64) are zeroed, leaving **52 occupied subcarriers**.
- CSI frame rate 20 Hz; 30 s windows with a 5 s step (91 windows per record, 4,823 in total).
- Chest displacement from each patient's own impedance-respiration (4-12 mm) and PPG (0.2-0.5 mm) waveforms.
- Default channel: SNR 25 dB, chest reflection 0.35, environmental reflector 0.06 moving at 1 mm/s RMS, AGC jitter N(1, 0.02^2), 1% impulsive outliers.

## Note on the linked dataset

In the linked dataset, the vital-sign ground truth, oximeter pulse rate and SpO2 are real BIDMC values. The raw CSI frames are simulated from the real waveforms. The `csi_breath_rate_bpm` and `csi_heart_rate_bpm` columns are **not** outputs of the paper's pipeline: they are ground truth plus an error model calibrated to Liu et al. (MobiHoc 2015), intended for application and dashboard development. Behavioural events (turning, bed exit, band removal) are injected and flagged in `injected_event`. See `dataset/README_gloog_dataset_v2.md`.

## Data source

M. A. F. Pimentel et al., "Toward a robust estimation of respiratory rate from pulse oximeters," IEEE Trans. Biomed. Eng., vol. 64, no. 8, pp. 1914-1923, 2017. Distributed via PhysioNet (Goldberger et al., Circulation, 2000).
