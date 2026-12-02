"""
Gloog synthetic dataset v2 - anchored to real clinical data
=============================================================
Vitals come from REAL patients in the BIDMC PPG and Respiration Dataset (PhysioNet;
Pimentel et al., IEEE TBME 64(8):1914-1923, 2016; extracted from MIMIC-II, Beth Israel
Deaconess ICU). Each Gloog patient = one real BIDMC recording window.

What is REAL (straight from BIDMC):
  - gt_heart_rate_bpm   ECG-derived HR (bedside monitor, 1 Hz)
  - band_heart_rate_bpm pulse rate from the pulse oximeter (stands in for the MAX30102 band)
  - band_spo2_pct       SpO2 from the pulse oximeter
  - gt_breath_rate_bpm  computed from MANUAL breath annotations (annotator 1) on the impedance signal
  - gt_apnea            >=10 s since last annotated breath (AASM apnea duration criterion)
  - PPG waveform (125 Hz) -> per-second PPG pulse amplitude / perfusion trend
  - impedance respiration waveform + PPG waveform -> drive chest displacement in the CSI model

What is MODELLED (physics / literature-calibrated, see README):
  - Raw CSI: static path + chest-reflection path, phase = 2*pi*f_k*(L0 + 2 d(t))/c per subcarrier
    (Fresnel-zone model, Wang et al. UbiComp 2016), 20 MHz ch6 2437 MHz, 312.5 kHz spacing,
    chest displacement 4-12 mm breathing / 0.2-0.5 mm cardiac (radar literature),
    + CFO/STO phase offsets, AGC gain jitter, thermal noise.
  - CSI-derived estimates: error model from Liu et al. MobiHoc 2015 (80% BR errors < 0.5 bpm,
    90% HR errors < 4 bpm) -> sigma_BR = 0.39, sigma_HR = 2.43 bpm, inflated by motion.
  - MAX30102 raw counts: DC counts synthetic; R derived from REAL SpO2 by inverting Maxim's
    reference curve SpO2 = -45.060 R^2 + 30.354 R + 94.845.
  - Alerts: NEWS2 (Royal College of Physicians 2017), partial = HR + RR + SpO2 (scale 1) only.

What is INJECTED (behaviour - no real data source, flagged in `injected_event`):
  - turning, no-movement, restlessness, bed exit / empty bed / band removal.
  - No-movement threshold scaled to 120 s for demo (clinical repositioning ~2 h).

Usage:
  python generate_gloog_data_v2.py --mat bidmc_data.mat --out out [--window 167] [--csi-hz 1] [--waveforms]
"""
import argparse, csv, math, os
from datetime import datetime, timedelta
import numpy as np
import scipy.io as sio

C = 299_792_458.0
F_CENTER = 2.437e9          # Wi-Fi channel 6
SC_SPACING = 312.5e3
N_SC = 64
NULL_SC = {0, 27, 28, 29, 30, 31, 32, 33, 34, 35, 36, 37}  # DC + guard (index 0 = DC in Nexmon FFT order)
FS = 125                    # BIDMC sample rate
SIM_HZ = 10                 # internal CSI simulation rate
SIGMA_BR, SIGMA_HR = 0.39, 2.43
START = datetime(2026, 11, 26, 1, 0, 0)

# pid, bed, band, scenario, BIDMC record (1-based), window selection rule
PATIENTS = [
    ("P001", "BED-01", "BAND-A1", "normal_rest",      36, "start"),
    ("P002", "BED-02", "BAND-A2", "no_movement",      50, "start"),
    ("P003", "BED-03", "BAND-A3", "apnea_episodes",    5, "most_apnea"),
    ("P004", "BED-04", "BAND-A4", "tachycardia",      25, "max_hr"),
    ("P005", "BED-05", "BAND-A5", "hypoxemia",        32, "min_spo2"),
    ("P006", "BED-06", "BAND-A6", "bed_exit",         23, "start"),
]
POS_XY = {"supine": (0.45, 1.00), "left_side": (0.30, 1.00), "right_side": (0.60, 1.00),
          "sitting_edge": (0.85, 0.90), "out_of_bed": (1.60, 0.60)}
POS_REFLECT = {"supine": 0.35, "left_side": 0.25, "right_side": 0.25, "sitting_edge": 0.30, "out_of_bed": 0.0}


def sc_freq(k):  # Nexmon FFT order: 0..31 positive, 32..63 negative
    off = k if k < 32 else k - 64
    return F_CENTER + off * SC_SPACING


def num(x, nd=1):
    return "" if x is None or (isinstance(x, float) and math.isnan(x)) else round(float(x), nd)


def news2(hr, rr, spo2):
    s = {}
    if hr is not None and not math.isnan(hr):
        s["hr"] = 3 if hr <= 40 else 1 if hr <= 50 else 0 if hr <= 90 else 1 if hr <= 110 else 2 if hr <= 130 else 3
    if rr is not None and not math.isnan(rr):
        s["rr"] = 3 if rr <= 8 else 1 if rr <= 11 else 0 if rr <= 20 else 2 if rr <= 24 else 3
    if spo2 is not None and not math.isnan(spo2):
        s["spo2"] = 3 if spo2 <= 91 else 2 if spo2 <= 93 else 1 if spo2 <= 95 else 0
    if not s:
        return None, "unscorable"
    tot = sum(s.values())
    risk = "high" if tot >= 7 else "medium" if tot >= 5 else "low-medium" if 3 in s.values() else "low" if tot >= 1 else "none"
    return tot, risk


def spo2_to_R(spo2):
    s = min(spo2, 99.9)
    disc = 30.354 ** 2 - 4 * 45.060 * (s - 94.845)
    return (30.354 + math.sqrt(max(disc, 0))) / (2 * 45.060)


def load(mat):
    return sio.loadmat(mat, squeeze_me=True, struct_as_record=False)["data"]


def breath_series(breaths_s, n):
    """per-second BR (centred 30 s window, clipped at record edges) and seconds-since-last-breath"""
    br, since = np.full(n, np.nan), np.full(n, np.nan)
    for t in range(n):
        past = breaths_s[breaths_s <= t]
        lo, hi = max(0, t - 15), min(n, t + 15)
        lo, hi = (0, min(n, 30)) if lo == 0 else ((max(0, n - 30), n) if hi == n else (lo, hi))
        win = breaths_s[(breaths_s > lo) & (breaths_s <= hi)]
        br[t] = (len(win) - 1) / (win[-1] - win[0]) * 60 if len(win) >= 2 and win[-1] > win[0] else 0.0
        since[t] = t - past[-1] if len(past) else np.nan
    return br, since


def pick_window(rule, hr, spo2, since, W):
    n = len(hr)
    if rule == "start":
        return 0
    starts = range(0, n - W)
    if rule == "max_hr":
        return max(starts, key=lambda s: np.nanmean(hr[s:s + W]))
    if rule == "min_spo2":
        return min(starts, key=lambda s: np.nanmean(spo2[s:s + W]))
    if rule == "most_apnea":
        return max(starts, key=lambda s: np.nansum(since[s:s + W] >= 10))


def behaviour(scen, t, rng):
    """injected behaviour -> (present, position, motion, band_on, label)"""
    out = _behaviour(scen, t, rng)
    # everyone except the no-movement patient makes a small posture adjustment ~every 60 s
    if scen != "no_movement" and out[0] == 1 and out[2] < 0.05 and t % 60 in (30, 31):
        return out[0], out[1], float(rng.uniform(0.08, 0.2)), out[3], (out[4] or "micro_shift")
    return out


def _behaviour(scen, t, rng):
    if scen == "normal_rest":
        if 80 <= t < 86:
            return 1, ("left_side" if t >= 84 else "supine"), rng.uniform(0.45, 0.8), 1, "turn_to_left"
        return 1, ("left_side" if t >= 86 else "supine"), rng.uniform(0, 0.04), 1, ""
    if scen == "no_movement":
        return 1, "supine", rng.uniform(0, 0.015), 1, "no_movement"
    if scen == "tachycardia":
        if rng.random() < 0.15:
            return 1, "supine", rng.uniform(0.2, 0.6), 1, "restless"
        return 1, "supine", rng.uniform(0, 0.05), 1, ""
    if scen == "bed_exit":
        if t < 70: return 1, "supine", rng.uniform(0, 0.04), 1, ""
        if t < 78: return 1, "sitting_edge", rng.uniform(0.5, 0.9), 1, "sit_up"
        if t < 82: return 1, "out_of_bed", 1.0, int(t < 80), "stand_remove_band"
        if t < 140: return 0, "out_of_bed", 0.0, 0, "bed_empty"
        if t < 148: return 1, "sitting_edge", rng.uniform(0.5, 0.9), int(t >= 146), "return_to_bed"
        return 1, "supine", rng.uniform(0, 0.04), 1, ""
    return 1, "supine", rng.uniform(0, 0.04), 1, ""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mat", default="bidmc_data.mat")
    ap.add_argument("--out", default="out")
    ap.add_argument("--window", type=int, default=167)
    ap.add_argument("--csi-hz", type=int, default=1, choices=[1, 2, 5, 10])
    ap.add_argument("--waveforms", action="store_true", help="also export real 125 Hz PPG/resp per patient")
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--no-move-limit", type=int, default=120)
    a = ap.parse_args()
    rng = np.random.default_rng(a.seed)
    os.makedirs(a.out, exist_ok=True)
    data = load(a.mat)
    W = a.window

    fv = open(os.path.join(a.out, "gloog_vitals_fused.csv"), "w", newline="")
    fc = open(os.path.join(a.out, "gloog_csi_raw.csv"), "w", newline="")
    fp = open(os.path.join(a.out, "gloog_band_ppg.csv"), "w", newline="")
    vit, csi, ppg = csv.writer(fv), csv.writer(fc), csv.writer(fp)
    vit.writerow(["timestamp", "patient_id", "bed_id", "scenario", "t_s", "bidmc_record", "bidmc_subject",
                  "bidmc_t_s", "icu_unit", "injected_event", "presence", "position", "pos_x_m", "pos_y_m",
                  "motion_index", "still_duration_s",
                  "csi_breath_rate_bpm", "csi_heart_rate_bpm", "csi_quality",
                  "band_contact", "band_heart_rate_bpm", "band_spo2_pct",
                  "fused_heart_rate_bpm", "fused_breath_rate_bpm", "hr_csi_vs_band_diff",
                  "news2_partial", "news2_risk", "alert_level", "alert_flags",
                  "gt_heart_rate_bpm", "gt_breath_rate_bpm", "gt_spo2_pct", "gt_secs_since_breath", "gt_apnea"])
    csi.writerow(["timestamp", "t_ms", "patient_id", "bed_id", "frame_seq", "router", "channel", "center_freq_mhz",
                  "bandwidth_mhz", "rssi_dbm", "noise_floor_dbm", "core", "spatial_stream",
                  "model_chest_disp_mm"] + [f"amp_sc{i}" for i in range(N_SC)] + [f"phase_sc{i}" for i in range(N_SC)])
    ppg.writerow(["timestamp", "patient_id", "band_id", "bidmc_record", "finger_on", "red_dc", "ir_dc",
                  "red_ac", "ir_ac", "ratio_r", "spo2_pct", "heart_rate_bpm", "ppg_pulse_amp_norm",
                  "perfusion_index_pct", "signal_quality", "die_temp_c", "battery_pct", "band_rssi_dbm"])
    wf = None
    if a.waveforms:
        wf = csv.writer(open(os.path.join(a.out, "gloog_real_waveforms_125hz.csv"), "w", newline=""))
        wf.writerow(["patient_id", "bidmc_record", "t_s", "ppg_norm", "resp_impedance_norm"])

    freqs = np.array([sc_freq(k) for k in range(N_SC)])
    null_mask = np.array([k in NULL_SC for k in range(N_SC)])

    for pi_, (pid, bed, band, scen, rec, rule) in enumerate(PATIENTS):
        r = data[rec - 1]
        P = r.ref.params
        hr = np.asarray(P.hr.v, float); pr = np.asarray(P.pr.v, float)
        sp = np.asarray(P.spo2.v, float)
        ppg_w = np.asarray(r.ppg.v, float); imp_w = np.asarray(r.ref.resp_sig.imp.v, float)
        breaths = np.sort(np.asarray(r.ref.breaths.ann1, float)) / FS
        n = len(hr)
        gt_br, since = breath_series(breaths, n)
        s0 = pick_window(rule, hr, sp, since, W)
        subj, unit = str(r.fix.id), str(r.fix.loc)
        print(f"{pid} {scen:15s} <- BIDMC rec {rec:02d} ({subj}, {unit}) seconds {s0}-{s0 + W - 1}")

        # normalised waveforms (zero-mean, unit p-p) for displacement
        def norm(x):
            x = x - np.convolve(x, np.ones(FS * 4) / (FS * 4), mode="same")
            return x / (np.percentile(x, 98) - np.percentile(x, 2) + 1e-9)
        imp_n, ppg_n = norm(imp_w), norm(ppg_w)

        # per-patient static channel + physiology constants
        A_static = 1.0 + 0.6 * rng.random(N_SC) * np.exp(1j * rng.uniform(0, 2 * np.pi, N_SC))
        A_static = np.abs(A_static) * np.exp(1j * rng.uniform(0, 2 * np.pi, N_SC))
        L0 = rng.uniform(2.0, 4.0)                    # Tx-chest-Rx path length (m)
        D_breath = rng.uniform(4e-3, 12e-3)           # breathing chest excursion p-p
        D_heart = rng.uniform(0.2e-3, 0.5e-3)         # cardiac excursion p-p
        rssi0 = rng.uniform(-58, -44)
        battery = rng.uniform(70, 98)
        frame_seq = int(rng.integers(1000, 5000))
        still = 0
        body_shift = 0.0
        env_path = 0.0
        sdnr = 1.0
        hr_base = np.nanmedian(hr); amp_ref = None
        spo2_hist = []

        for t in range(W):
            bt = s0 + t
            ts = START + timedelta(seconds=t)
            tss = ts.strftime("%Y-%m-%d %H:%M:%S")
            present, pos, motion, band_on, inj = behaviour(scen, t, rng)

            # ---------- CSI frames ----------
            reflect = POS_REFLECT[pos] if present else 0.0
            step = max(1, SIM_HZ // a.csi_hz)
            for sub in range(0, SIM_HZ, step):
                tt = bt + sub / SIM_HZ
                idx = min(int(tt * FS), len(imp_n) - 1)
                if present:
                    body_shift += motion * rng.normal(0, 0.02)   # gross body movement (m)
                    d = D_breath * imp_n[idx] + D_heart * ppg_n[idx] + body_shift
                else:
                    d = 0.0
                path = L0 + 2 * d
                env_path = env_path + rng.normal(0, 0.003)      # slow environmental multipath drift (m)
                H = (A_static + reflect * np.exp(-1j * 2 * np.pi * freqs * path / C)
                     + 0.06 * np.exp(-1j * 2 * np.pi * freqs * (L0 + 1.5 + env_path) / C))
                H *= rng.normal(1, 0.02)                         # AGC jitter
                snr_lin = 10 ** ((rssi0 + 92) / 20)
                H += (rng.normal(0, 1, N_SC) + 1j * rng.normal(0, 1, N_SC)) / snr_lin * 0.7
                cfo = rng.uniform(-np.pi, np.pi); sto = rng.uniform(-0.15, 0.15)
                offs = np.where(np.arange(N_SC) < 32, np.arange(N_SC), np.arange(N_SC) - 64)
                H *= np.exp(1j * (cfo + sto * offs))
                H[null_mask] = 0
                amp = np.round(np.abs(H) * 200, 2)
                ph = np.round(np.angle(H), 4); ph[null_mask] = 0
                rssi = rssi0 + rng.normal(0, 1.0) - (3 * motion if present else 0)
                csi.writerow([tss, sub * 1000 // SIM_HZ, pid, bed, frame_seq, "Tenda-N301", 6, 2437, 20,
                              round(rssi, 1), -92 + int(rng.integers(-2, 3)), 0, 0, round(d * 1000, 3)]
                             + amp.tolist() + ph.tolist())
                frame_seq += 1

            # ---------- ground truth (REAL) ----------
            g_hr, g_pr, g_sp = hr[bt], pr[bt], sp[bt]
            g_br, g_since = gt_br[bt], since[bt]
            g_apnea = int(not math.isnan(g_since) and g_since >= 10)

            # ---------- CSI estimates (literature error model) ----------
            infl = 1 + 6 * motion
            if present:
                csi_br = max(0.0, g_br + rng.normal(0, SIGMA_BR * infl)) if not g_apnea else abs(rng.normal(0, 0.5))
                csi_hr = g_hr + rng.normal(0, SIGMA_HR * infl) if not math.isnan(g_hr) else None
                csi_q = float(np.clip(0.95 - 0.8 * motion + rng.normal(0, 0.03), 0.05, 1))
            else:
                csi_br = csi_hr = None; csi_q = 0.0

            # ---------- band (REAL oximeter values + modelled raw counts) ----------
            seg = ppg_w[bt * FS:(bt + 1) * FS]
            pulse_amp = float(np.ptp(seg)) if len(seg) else float("nan")
            if amp_ref is None:
                amp_ref = np.nanmedian([np.ptp(ppg_w[i * FS:(i + 1) * FS]) for i in range(s0, s0 + W)]) or 1.0
            if band_on:
                b_hr = g_pr if not math.isnan(g_pr) else None
                b_sp = g_sp if not math.isnan(g_sp) else None
                pi_pct = float(np.clip(2.0 * pulse_amp / amp_ref - 1.5 * motion, 0.1, 10))
                ir_dc = float(rng.uniform(90000, 130000)); red_dc = ir_dc * rng.uniform(0.75, 0.9)
                ir_ac = ir_dc * pi_pct / 100
                R = spo2_to_R(b_sp) if b_sp is not None else float("nan")
                red_ac = R * red_dc * ir_ac / ir_dc if b_sp is not None else float("nan")
                sq = float(np.clip(0.97 - 0.7 * motion + rng.normal(0, 0.02), 0.05, 1))
                ppg.writerow([tss, pid, band, rec, 1, round(red_dc), round(ir_dc), num(red_ac), num(ir_ac),
                              num(R, 4), num(b_sp), num(b_hr), num(pulse_amp, 4), round(pi_pct, 2), round(sq, 2),
                              round(rng.normal(33.5, 0.3), 2), round(battery, 1), round(-50 + rng.normal(0, 2), 1)])
            else:
                b_hr = b_sp = None
                ppg.writerow([tss, pid, band, rec, 0, int(rng.integers(200, 900)), int(rng.integers(200, 900)),
                              "", "", "", "", "", "", "", 0.0, round(rng.normal(27.0, 0.5), 2),
                              round(battery, 1), round(-50 + rng.normal(0, 2), 1)])
            battery -= 0.004

            # ---------- fusion ----------
            if b_hr is not None and csi_hr is not None:
                w = 0.8 if motion < 0.3 else 0.95
                f_hr = w * b_hr + (1 - w) * csi_hr
            else:
                f_hr = b_hr if b_hr is not None else csi_hr
            f_br = csi_br
            diff = csi_hr - b_hr if (csi_hr is not None and b_hr is not None) else None
            still = still + 1 if (present and motion < 0.05) else 0
            if b_sp is not None:
                spo2_hist.append(b_sp)
            base_sp = max(spo2_hist[-120:]) if spo2_hist else None

            score, risk = news2(f_hr if f_hr is not None else float("nan"),
                                f_br if f_br is not None else float("nan"),
                                b_sp if b_sp is not None else float("nan"))
            flags = []
            if not present: flags.append("BED_EMPTY")
            if present and pos == "sitting_edge": flags.append("BED_EXIT_RISK")
            if present and not band_on: flags.append("BAND_OFF")
            if still >= a.no_move_limit: flags.append("NO_MOVEMENT")
            if present and g_apnea and (csi_br is not None and csi_br < 4): flags.append("APNEA_10S")
            if b_sp is not None and b_sp <= 91: flags.append("LOW_SPO2")
            if b_sp is not None and base_sp is not None and base_sp - b_sp >= 3: flags.append("DESAT_3PCT")
            if f_hr is not None and f_hr >= 111: flags.append("TACHYCARDIA")
            if f_hr is not None and f_hr <= 50: flags.append("BRADYCARDIA")
            if f_br is not None and f_br >= 25: flags.append("TACHYPNOEA")
            if f_br is not None and 0 < f_br <= 8 and not g_apnea: flags.append("BRADYPNOEA")
            if diff is not None and abs(diff) > 10: flags.append("SENSOR_DISAGREE")
            empty_long = scen == "bed_exit" and not present and t >= 82 + 60
            if empty_long: flags.append("PATIENT_AWAY_60S")
            critical = {"APNEA_10S", "NO_MOVEMENT", "PATIENT_AWAY_60S"} & set(flags) or risk == "high"
            if critical: level = "critical"
            elif flags or risk in ("medium", "low-medium"): level = "warn"
            else: level = "none"

            x, y = POS_XY[pos]
            vit.writerow([tss, pid, bed, scen, t, rec, subj, bt, unit, inj, present, pos,
                          round(x + rng.normal(0, 0.03), 2), round(y + rng.normal(0, 0.03), 2),
                          round(motion, 3), still, num(csi_br), num(csi_hr), round(csi_q, 2),
                          int(bool(band_on)), num(b_hr), num(b_sp), num(f_hr), num(f_br), num(diff),
                          "" if score is None else score, risk, level, "|".join(flags),
                          num(g_hr), num(g_br), num(g_sp), num(g_since), g_apnea])

        if wf is not None:
            for i in range(s0 * FS, (s0 + W) * FS):
                wf.writerow([pid, rec, round(i / FS - s0, 3), round(ppg_w[i], 5), round(imp_w[i], 5)])

    fv.close(); fc.close(); fp.close()


if __name__ == "__main__":
    main()
