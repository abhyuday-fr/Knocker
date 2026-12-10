#!/usr/bin/env python3
"""
Benchmark harness for knocker.
  python3 run_bench.py --target 10.99.0.2 --range 1 999   --scenario closed   --reps 10
  python3 run_bench.py --target 10.99.0.2 --range 1000 1999 --scenario filtered --reps 5
  python3 run_bench.py --target 192.168.1.23 --range 1 2000 --scenario wifi --reps 10
Binaries are expected in --bindir (default ../). Run `ulimit -n 4096` first.

Measures per run: wall time, user+sys CPU, peak RSS, context switches,
and checks the set of open ports against the other variants (correctness).
Variants run round-robin (A B C A B C ...) so wifi drift hits everyone equally.
"""

import argparse, collections, csv, os, re, signal, subprocess, sys, tempfile, time
import statistics as st

# name -> (binary, extra args, supports filtered targets without hanging?)
VARIANTS = {
    "naive": ("knocker", [], False),
    "epoll": ("knocker-epoll", [], False),
    "epoll-timer": ("knocker-epoll-timer", [], True),
    "intrusive": ("knocker-intrusive", [], True),
    "threads-8": ("knocker-threadpool", ["8"], True),
    "threads-64": ("knocker-threadpool", ["64"], True),
    "threads-500": ("knocker-threadpool", ["500"], True),
    "threads-2000": ("knocker-threadpool", ["2000"], True),
    "epoll-timer-2k": ("knocker-epoll-timer-2k", [], True),
    "intrusive-2k": ("knocker-intrusive-2k", [], True),
    "intrusive-deadline": ("knocker-intrusive-deadline", [], True),
}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--target", required=True)
    ap.add_argument("--range", nargs=2, type=int, required=True)
    ap.add_argument("--scenario", required=True)
    ap.add_argument("--reps", type=int, default=10)
    ap.add_argument("--bindir", default="..")
    ap.add_argument("--timeout", type=float, default=120, help="DNF cutoff, seconds")
    ap.add_argument("--variants", nargs="*", default=None)
    ap.add_argument("--outdir", default="results")
    a = ap.parse_args()
    os.makedirs(a.outdir, exist_ok=True)
    names = a.variants or list(VARIANTS)
    rows, ports_seen = [], collections.defaultdict(list)

    for rep in range(a.reps + 1):  # rep 0 = warm-up, discarded
        for name in names:
            binary, extra, _ = VARIANTS[name]
            cmd = [
                os.path.join(a.bindir, binary),
                a.target,
                str(a.range[0]),
                str(a.range[1]),
            ] + extra
            t0 = time.perf_counter()
            with tempfile.TemporaryFile() as tf:
                p = subprocess.Popen(
                    cmd, stdout=tf, stderr=subprocess.DEVNULL, start_new_session=True
                )
                dnf = False
                hwm = vmpeak = 0
                while True:
                    try:  # only trust reads after exec (cmdline == our binary)
                        if (
                            open(f"/proc/{p.pid}/cmdline", "rb")
                            .read()
                            .startswith(cmd[0].encode())
                        ):
                            for line in open(f"/proc/{p.pid}/status"):
                                if line.startswith("VmHWM:"):
                                    hwm = max(hwm, int(line.split()[1]))
                                elif line.startswith("VmPeak:"):
                                    vmpeak = max(vmpeak, int(line.split()[1]))
                    except OSError:
                        pass  # wait4 gives PER-CHILD rusage (incl. real peak RSS)
                    pid, _, ru = os.wait4(p.pid, os.WNOHANG)
                    if pid:
                        break
                    if time.perf_counter() - t0 > a.timeout:
                        os.killpg(p.pid, signal.SIGKILL)
                        _, _, ru = os.wait4(p.pid, 0)
                        dnf = True
                        break
                    time.sleep(0.001)
                wall = time.perf_counter() - t0
                tf.seek(0)
                out = tf.read()
            if rep == 0:
                continue
            ports = frozenset(int(m) for m in re.findall(rb"Port (\d+) answered", out))
            ports_seen[name].append(ports)
            rows.append(
                dict(
                    scenario=a.scenario,
                    variant=name,
                    rep=rep,
                    dnf=int(dnf),
                    wall_s=wall,
                    cpu_s=ru.ru_utime + ru.ru_stime,
                    maxrss_mb=hwm / 1024,
                    vmpeak_mb=vmpeak / 1024,
                    vol_cs=ru.ru_nvcsw,
                    invol_cs=ru.ru_nivcsw,
                    open_ports=len(ports),
                )
            )
            print(
                f"[{rep}/{a.reps}] {name:12s} {'DNF' if dnf else f'{wall:7.2f}s'} "
                f"cpu={rows[-1]['cpu_s']:.2f}s open={len(ports)}",
                flush=True,
            )

    # correctness: every finished run should find the same ports
    allsets = [s for v in ports_seen.values() for s in v]
    ref = collections.Counter(allsets).most_common(1)[0][0]
    bad = {n: sum(s != ref for s in v) for n, v in ports_seen.items()}
    print("\nPort-set mismatches vs majority (should all be 0):", bad)

    path = os.path.join(a.outdir, f"{a.scenario}.csv")
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=rows[0].keys())
        w.writeheader()
        w.writerows(rows)
    print("wrote", path)
    plot(rows, names, a)


def plot(rows, names, a):
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    metrics = [
        ("wall_s", "Wall time (s)"),
        ("cpu_s", "CPU time, user+sys (s)"),
        ("maxrss_mb", "Peak resident memory, VmHWM (MB)"),
        ("vol_cs", "Voluntary context switches"),
    ]
    fig, axes = plt.subplots(2, 2, figsize=(13, 8))
    colors = ["#6c8ebf" if not n.startswith("threads") else "#d79b00" for n in names]
    for ax, (key, label) in zip(axes.flat, metrics):
        data = [
            [r[key] for r in rows if r["variant"] == n and not r["dnf"]] for n in names
        ]
        bp = ax.boxplot(
            [d or [float("nan")] for d in data], patch_artist=True, showmeans=True
        )
        for patch, c in zip(bp["boxes"], colors):
            patch.set_facecolor(c)
        dnf = [sum(r["dnf"] for r in rows if r["variant"] == n) for n in names]
        ax.set_xticks(range(1, len(names) + 1))
        ax.set_xticklabels(
            [f"{n}\n(DNF x{d})" if d else n for n, d in zip(names, dnf)],
            rotation=30,
            ha="right",
            fontsize=8,
        )
        ax.set_title(label)
        ax.grid(axis="y", alpha=0.3)
        if key == "wall_s":
            ax.set_yscale("log")
    fig.suptitle(
        f"knocker: {a.scenario}  |  ports {a.range[0]}-{a.range[1]}  |  "
        f"{a.reps} reps, round-robin  |  blue = event loop, orange = thread pool"
    )
    fig.tight_layout()
    out = os.path.join(a.outdir, f"{a.scenario}.png")
    fig.savefig(out, dpi=150)
    print("wrote", out)


if __name__ == "__main__":
    main()
