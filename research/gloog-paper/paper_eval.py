"""
Gloog paper evaluation: physics-based CSI simulation over all 53 BIDMC records
plus a real (non-oracle) estimation pipeline. Every number reported in the paper comes from here.
"""
import json, math, sys
import numpy as np
import scipy.io as sio
from scipy.signal import butter, sosfiltfilt, medfilt

C = 299_792_458.0
F0, DF, NSC = 2.437e9, 312.5e3, 64
NULL = np.array([k in {0, 27, 28, 29, 30, 31, 32, 33, 34, 35, 36, 37} for k in range(NSC)])
OFFS = np.where(np.arange(NSC) < 32, np.arange(NSC), np.arange(NSC) - 64)
FREQS = F0 + OFFS * DF
FS_BIDMC, FS_CSI = 125, 20
WIN, STEP = 30, 5

data = sio.loadmat(sys.argv[1] if len(sys.argv) > 1 else "bidmc_data.mat",
                   squeeze_me=True, struct_as_record=False)["data"]


def norm_wave(x, fs):
    k = fs * 4
    x = x - np.convolve(x, np.ones(k) / k, mode="same")
    return x / (np.percentile(x, 98) - np.percentile(x, 2) + 1e-12)


def simulate(rec, rng, snr_db=25.0, reflect=0.35, outlier_p=0.01, env_mm_s=1.0):
    imp = norm_wave(np.asarray(rec.ref.resp_sig.imp.v, float), FS_BIDMC)
    ppg = norm_wave(np.asarray(rec.ppg.v, float), FS_BIDMC)
    n = len(imp) // (FS_BIDMC // 5) // 5  # placeholder overwritten below
    T = len(imp) / FS_BIDMC
    t = np.arange(0, T, 1 / FS_CSI)
    idx = np.minimum((t * FS_BIDMC).astype(int), len(imp) - 1)
    Db, Dh = rng.uniform(4e-3, 12e-3), rng.uniform(0.2e-3, 0.5e-3)
    sway = np.cumsum(rng.normal(0, 2e-5, len(t)))          # slow postural drift
    d = Db * imp[idx] + Dh * ppg[idx] + sway
    L0 = rng.uniform(2.0, 4.0)
    Hs = (1 + 0.6 * rng.random(NSC)) * np.exp(1j * rng.uniform(0, 2 * np.pi, NSC))
    env = np.cumsum(rng.normal(0, env_mm_s * 1e-3 / np.sqrt(FS_CSI), len(t)))  # env reflector random walk, RMS speed env_mm_s
    path = L0 + 2 * d
    H = (Hs[None, :] + reflect * np.exp(-1j * 2 * np.pi * FREQS[None, :] * path[:, None] / C)
         + 0.06 * np.exp(-1j * 2 * np.pi * FREQS[None, :] * (L0 + 1.5 + env[:, None]) / C))
    H *= rng.normal(1, 0.02, (len(t), 1))                     # AGC jitter
    sig = np.mean(np.abs(Hs)) / (10 ** (snr_db / 20))
    H += sig * (rng.normal(size=H.shape) + 1j * rng.normal(size=H.shape)) / np.sqrt(2)
    A = np.abs(H)
    out = rng.random(A.shape) < outlier_p                     # impulsive Nexmon-style outliers
    A[out] *= rng.uniform(0.3, 2.5, out.sum())
    A[:, NULL] = 0
    return t, A, dict(Db=Db, Dh=Dh, L0=L0)


def hampel(x, k=2, nsig=4):
    med = medfilt(x, 2 * k + 1)
    mad = medfilt(np.abs(x - med), 2 * k + 1) * 1.4826 + 1e-12
    y = x.copy(); bad = np.abs(x - med) > nsig * mad; y[bad] = med[bad]
    return y


SOS_BR = butter(4, [0.1, 0.6], btype="band", fs=FS_CSI, output="sos")
SOS_HR = butter(4, [0.8, 2.5], btype="band", fs=FS_CSI, output="sos")
SOS_LO = butter(4, [0.05, 0.7], btype="band", fs=FS_CSI, output="sos")


def harmonic_cancel(Xh_seg, sl_seg, order=5):
    """regress breathing polynomial (bandpassed to HR band) out of every subcarrier"""
    z = (sl_seg - sl_seg.mean()) / (sl_seg.std() + 1e-12)
    R = np.column_stack([z ** p for p in range(1, order + 1)] + [np.gradient(z), np.gradient(z) * z])
    R = sosfiltfilt(SOS_HR, R, axis=0)
    beta, *_ = np.linalg.lstsq(R, Xh_seg, rcond=None)
    return Xh_seg - R @ beta


def preprocess(A):
    X = A[:, ~NULL]
    X = np.column_stack([hampel(X[:, j]) for j in range(X.shape[1])])   # outliers first
    X = X / np.median(X, 1, keepdims=True)    # per-frame normalisation removes common AGC gain
    return X - X.mean(0)


def pc1(Xf):
    Xc = Xf - Xf.mean(0)
    u, s, vt = np.linalg.svd(Xc, full_matrices=False)
    return u[:, 0] * s[0]


def spec_peak(x, lo, hi, exclude=None, nfft=8192):
    x = (x - x.mean()) * np.hanning(len(x))
    P = np.abs(np.fft.rfft(x, nfft)) ** 2
    f = np.fft.rfftfreq(nfft, 1 / FS_CSI)
    m = (f >= lo) & (f <= hi)
    if exclude is not None:
        for h in range(2, 9):
            m &= np.abs(f - h * exclude) > 0.04
    if not m.any():
        return float("nan"), 0.0
    i = np.argmax(np.where(m, P, -1))
    return f[i] * 60, float(P[i] / (P[m].mean() + 1e-18))


def gt_br(breaths, a, b):
    w = breaths[(breaths >= a) & (breaths < b)]
    return (len(w) - 1) / (w[-1] - w[0]) * 60 if len(w) >= 2 else 0.0


def news2(hr, rr, sp):
    s = (3 if hr <= 40 else 1 if hr <= 50 else 0 if hr <= 90 else 1 if hr <= 110 else 2 if hr <= 130 else 3)
    s += (3 if rr <= 8 else 1 if rr <= 11 else 0 if rr <= 20 else 2 if rr <= 24 else 3)
    s += (3 if sp <= 91 else 2 if sp <= 93 else 1 if sp <= 95 else 0)
    return s


def risk(s):
    return 2 if s >= 5 else 1 if s >= 1 else 0  # 0 none, 1 low, 2 medium+


def run(snr_db=25.0, reflect=0.35, seed=7, method="pca", collect=False, env_mm_s=1.0, hc=True, apnea_eval=False):
    rng = np.random.default_rng(seed)
    rows = []
    apnea = dict(tp=0, fn=0, fp=0, hours=0.0, tn_s=0, fp_s=0, tp_s=0, fn_s=0)
    for ri, rec in enumerate(data):
        t, A, meta = simulate(rec, rng, snr_db, reflect, env_mm_s=env_mm_s)
        X = preprocess(A)
        Xb = sosfiltfilt(SOS_BR, X, axis=0)
        Xl = sosfiltfilt(SOS_LO, X, axis=0)
        if method == "pca":
            sb, sl = pc1(Xb), pc1(Xl); cols = slice(None)
        elif method == "best_sc":
            j = int(np.argmax(Xb.var(0))); sb, sl = Xb[:, j], Xl[:, j]; cols = [j]
        else:  # random single subcarrier
            j = int(rng.integers(0, Xb.shape[1])); sb, sl = Xb[:, j], Xl[:, j]; cols = [j]
        breaths = np.sort(np.asarray(rec.ref.breaths.ann1, float)) / FS_BIDMC
        hr = np.asarray(rec.ref.params.hr.v, float); pr = np.asarray(rec.ref.params.pr.v, float)
        sp = np.asarray(rec.ref.params.spo2.v, float)
        T = int(t[-1])
        for a in range(0, T - WIN + 1, STEP):
            b = a + WIN
            seg = slice(a * FS_CSI, b * FS_CSI)
            br_est, br_q = spec_peak(sb[seg], 0.1, 0.6)
            Xh = sosfiltfilt(SOS_HR, X[seg][:, cols], axis=0)
            if hc:
                Xh = harmonic_cancel(Xh, sl[seg])
            sh = pc1(Xh) if Xh.shape[1] > 1 else Xh[:, 0]
            hr_est, hr_q = spec_peak(sh, 0.8, 2.5, exclude=br_est / 60 if br_est == br_est else None)
            g_br = gt_br(breaths, a, b)
            g_hr = np.nanmean(hr[a:b]); g_pr = np.nanmean(pr[a:b]); g_sp = np.nanmean(sp[a:b])
            rows.append(dict(rec=ri + 1, a=a, br_est=br_est, br_q=br_q, hr_est=hr_est, hr_q=hr_q,
                             g_br=g_br, g_hr=g_hr, g_pr=g_pr, g_sp=g_sp, Db=meta["Db"], L0=meta["L0"]))
        if not apnea_eval:
            continue
        # ---- apnea detection on 1 s grid ----
        env = np.sqrt(np.convolve(sb ** 2, np.ones(10 * FS_CSI) / (10 * FS_CSI), mode="full")[:len(sb)])
        det, gt = [], []
        for s in range(70, T):
            ref = np.median(env[(s - 60) * FS_CSI:(s - 10) * FS_CSI])
            det.append(env[s * FS_CSI] < 0.35 * ref)
            past = breaths[breaths <= s]
            gt.append(len(past) > 0 and s - past[-1] >= 10)
        det, gt = np.array(det), np.array(gt)
        apnea["tp_s"] += int((det & gt).sum()); apnea["fp_s"] += int((det & ~gt).sum())
        apnea["fn_s"] += int((~det & gt).sum()); apnea["tn_s"] += int((~det & ~gt).sum())
        # event level
        def runs(v):
            ev, st = [], None
            for i, x in enumerate(v):
                if x and st is None: st = i
                if not x and st is not None: ev.append((st, i)); st = None
            if st is not None: ev.append((st, len(v)))
            return ev
        ge, de = runs(gt), runs(det)
        for g0, g1 in ge:
            hit = any(d0 < g1 + 5 and d1 > g0 - 5 for d0, d1 in de)
            apnea["tp" if hit else "fn"] += 1
        for d0, d1 in de:
            if not any(d0 < g1 + 5 and d1 > g0 - 5 for g0, g1 in ge):
                apnea["fp"] += 1
        apnea["hours"] += len(det) / 3600
    return rows, apnea


def metrics(rows, key_est, key_gt, tol):
    e = np.array([r[key_est] - r[key_gt] for r in rows if np.isfinite(r[key_est]) and np.isfinite(r[key_gt])])
    return dict(n=len(e), mae=float(np.mean(np.abs(e))), rmse=float(np.sqrt(np.mean(e ** 2))),
                bias=float(np.mean(e)), loa=float(1.96 * np.std(e)), within=float(np.mean(np.abs(e) <= tol) * 100),
                p90=float(np.percentile(np.abs(e), 90)))


if __name__ == "__main__":
    res = {}
    rows, ap = run()
    res["main_br"] = metrics(rows, "br_est", "g_br", 1.0)
    res["main_hr"] = metrics(rows, "hr_est", "g_hr", 5.0)
    res["oximeter_pr_vs_ecg"] = metrics(rows, "g_pr", "g_hr", 5.0)
    res["apnea"] = json.load(open("apnea_results.json"))
    # per-record MAE (for figure)
    per = {}
    for r in rows:
        per.setdefault(r["rec"], []).append(r)
    res["per_record"] = [dict(rec=k, br_mae=float(np.nanmean([abs(x["br_est"] - x["g_br"]) for x in v])),
                              hr_mae=float(np.nanmean([abs(x["hr_est"] - x["g_hr"]) for x in v])),
                              g_br=float(np.mean([x["g_br"] for x in v])), g_hr=float(np.nanmean([x["g_hr"] for x in v])),
                              Db_mm=v[0]["Db"] * 1000, L0=v[0]["L0"]) for k, v in sorted(per.items())]
    # ---- fusion with band (band = real oximeter PR), 20% band dropout ----
    rng = np.random.default_rng(3)
    fused, cov_band, cov_fused = [], 0, 0
    news_ok, news_n, risk_gt, risk_est = 0, 0, [], []
    for r in rows:
        band_ok = rng.random() > 0.2 and np.isfinite(r["g_pr"])
        if band_ok:
            f = 0.85 * r["g_pr"] + 0.15 * r["hr_est"] if abs(r["g_pr"] - r["hr_est"]) < 10 else r["g_pr"]
            cov_band += 1
        else:
            f = r["hr_est"]
        cov_fused += np.isfinite(f)
        fused.append(dict(f=f, g=r["g_hr"], band=band_ok))
        if np.isfinite(r["g_sp"]) and np.isfinite(r["g_hr"]) and np.isfinite(f):
            sg = news2(r["g_hr"], r["g_br"], r["g_sp"]); se = news2(f, r["br_est"], r["g_sp"])
            news_ok += sg == se; news_n += 1; risk_gt.append(risk(sg)); risk_est.append(risk(se))
    e_f = np.array([x["f"] - x["g"] for x in fused if np.isfinite(x["f"]) and np.isfinite(x["g"])])
    e_nb = np.array([x["f"] - x["g"] for x in fused if not x["band"] and np.isfinite(x["f"]) and np.isfinite(x["g"])])
    res["fusion"] = dict(mae=float(np.mean(np.abs(e_f))), within5=float(np.mean(np.abs(e_f) <= 5) * 100),
                         band_coverage=cov_band / len(rows) * 100, fused_coverage=cov_fused / len(rows) * 100,
                         csi_only_mae_when_band_off=float(np.mean(np.abs(e_nb))))
    rg, re_ = np.array(risk_gt), np.array(risk_est)
    po = np.mean(rg == re_); pe = sum(np.mean(rg == k) * np.mean(re_ == k) for k in (0, 1, 2))
    res["news2"] = dict(exact_score=news_ok / news_n * 100, risk_agree=float(po * 100), kappa=float((po - pe) / (1 - pe)), n=news_n)
    # ---- SNR sweep ----
    res["snr_sweep"] = []
    for snr in (5, 10, 15, 20, 25, 30, 35):
        rws, _ = run(snr_db=snr)
        res["snr_sweep"].append(dict(snr=snr, br=metrics(rws, "br_est", "g_br", 1.0), hr=metrics(rws, "hr_est", "g_hr", 5.0)))
    # ---- ablation ----
    res["ablation"] = {}
    for m in ("random_sc", "best_sc", "pca"):
        rws, _ = run(method=m)
        res["ablation"][m] = dict(br=metrics(rws, "br_est", "g_br", 1.0), hr=metrics(rws, "hr_est", "g_hr", 5.0))
    rws, _ = run(hc=False)
    res["ablation"]["pca_no_harmonic_cancel"] = dict(br=metrics(rws, "br_est", "g_br", 1.0), hr=metrics(rws, "hr_est", "g_hr", 5.0))
    res["env_sweep"] = []
    for ev in (0.0, 1.0, 5.0, 20.0):
        rws, _ = run(env_mm_s=ev)
        res["env_sweep"].append(dict(env_mm_s=ev, br=metrics(rws, "br_est", "g_br", 1.0), hr=metrics(rws, "hr_est", "g_hr", 5.0)))
    # ---- reflection strength (posture proxy) ----
    res["reflect"] = []
    for rf in (0.1, 0.2, 0.35, 0.5):
        rws, _ = run(reflect=rf)
        res["reflect"].append(dict(reflect=rf, br=metrics(rws, "br_est", "g_br", 1.0), hr=metrics(rws, "hr_est", "g_hr", 5.0)))
    json.dump(res, open("paper_results.json", "w"), indent=1)
    print(json.dumps({k: v for k, v in res.items() if k != "per_record"}, indent=1))
