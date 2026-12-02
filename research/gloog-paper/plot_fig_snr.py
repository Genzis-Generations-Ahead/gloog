"""Redraw Fig. 3 of the Gloog paper (MAE vs SNR) from paper_results.json."""
import json
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

plt.rcParams.update({"font.family": "serif", "font.size": 9, "pdf.fonttype": 42, "ps.fonttype": 42})
r = json.load(open("paper_results.json"))
snr = [s["snr"] for s in r["snr_sweep"]]
br = [s["br"]["mae"] for s in r["snr_sweep"]]
hr = [s["hr"]["mae"] for s in r["snr_sweep"]]

fig, ax = plt.subplots(1, 2, figsize=(7.2, 2.2))
for a, y, lim, ref, lab, title in (
    (ax[0], br, 2.0, 1.0, "1 breath/min", "(a) Breathing rate, CSI"),
    (ax[1], hr, 25, 5.0, "5 beats/min", "(b) Heart rate, CSI only"),
):
    a.plot(snr, y, "o-", color="#1f5fbf", lw=1.6, ms=4)
    a.axhline(ref, ls="--", color="gray", lw=1)
    a.text(5.5, ref * 1.04, lab, color="gray", fontsize=8, va="bottom")
    a.set_ylim(0, lim); a.set_xticks(snr); a.set_xlabel("SNR (dB)"); a.set_title(title, fontsize=9)
    a.grid(alpha=0.3); a.spines[["top", "right"]].set_visible(False)
ax[0].set_ylabel("Breathing-rate MAE (breaths/min)")
ax[1].set_ylabel("Heart-rate MAE (beats/min)")
fig.tight_layout()
fig.savefig("fig_snr.pdf"); fig.savefig("fig_snr.png", dpi=200)
print("saved fig_snr.pdf / fig_snr.png")
