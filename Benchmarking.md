# Benchmarking Knocker: event loop vs thread pool

This document is the whole story of how I benchmarked the different versions of Knocker, what I measured, what I got, and what I got wrong on the way. Everything here can be reproduced with the files in `bench/`.

## The question
Almost every ports scanner I found online uses a thread pool. My claim was: *a thread pool is the wrong concurrency model for a ports scanner, an event loop is better.*

A claim like that needs to be tested instead of just believed, and "better" has to mean something measurable. So I split it into things I can actually measure:

1. Is the event loop **faster** (wall time) than a thread pool at the same concurrency?
2. Does it use **fewer resources** (CPU time, memory, context switches)?
3. Do all versions find **the same open ports** (correctness)?

## TL;DR of the answers
- **Wall time: a tie, mostly.** At equal concurrency (500 in flight) the event loop and the thread pool finish in the same time. A thread pool only gets there if it uses as many threads as the event loop has sockets in flight. A "typical" small pool (64 threads) was 5-8x slower.
- **Resources: the event loop wins big.** Same job with ~2.6x (real Wi-Fi) to ~6x (lab) less CPU, 2-34x fewer voluntary context switches (17x on Wi-Fi, 2x at 500 in flight in the lab, ~30x at 2000), ~15-30x fewer preemptions, 2-5x less resident memory, and ~650x less virtual memory.
- **Where the event loop lost:** at 2000 in flight in the lab, the thread pool was faster (0.29 s vs 0.42 s) because my loop runs on one thread and is therefore bound by one core.
- **The data structure (intrusive list vs `unordered_map`) did not matter for speed.** Syscalls dwarf it. What the sorted list *did* enable was an exact timeout (`knocker-intrusive-deadline`), which turned a 25% loss into a tie on firewalled hosts.

![headline results](./bench/results/wifi-20k.png)

## What is being compared

| name in the harness | binary | what it is |
|---|---|---|
| `naive` | `knocker` | blocking connect, one port at a time |
| `epoll` | `knocker-epoll` | epoll, 500 in flight, no timeouts |
| `epoll-timer` | `knocker-epoll-timer` | + `timerfd` ticking every 500 ms, `unordered_map` tracking |
| `intrusive` | `knocker-intrusive` | flat array + intrusive list, still a 500 ms tick |
| `intrusive-deadline` | `knocker-intrusive-deadline` | no tick, `epoll_wait` timeout = deadline of the list head |
| `epoll-timer-2k`, `intrusive-2k` | same sources built with `-DMAX_IN_FLIGHT=2000` | for equal-concurrency comparison with 2000 threads |
| `threads-8/64/500/2000` | `knocker-threadpool <threads>` | the thread pool baseline |

### Making the comparison fair
- **Same timeout everywhere that has one:** 2000 ms (the thread pool uses non-blocking `connect` + `poll(2000)`).
- **Same concurrency:** the event loops keep 500 sockets in flight, so the main thread pool has 500 threads. Extra points (2000 in flight / 2000 threads) were added to see the scaling.
- **The thread pool is a strong one:** workers grab ports from an atomic counter, so no queue, no mutex on the hot path. Only printing an open port takes a lock.
- **Why not just use `cores x (1 + wait/compute)`?** That is the classic formula for sizing a pool. A probe costs ~15-100 µs of CPU and then waits 10 ms to 2 s, so the formula says thousands of threads. That is precisely the argument *for* an event loop (you can't run that many threads cheaply), so I included 8 (about the number of cores), 64, 500 and 2000 threads and let the data speak.
- **Build flags:** everything with `-Wall -Wextra -Werror -g -O2`.

## Test setups

### 1. The lab: a network namespace with a fake remote host
Wi-Fi is noisy, so I built a reproducible "remote host" on my laptop (`bench/netns_setup.sh`):
- a network namespace (`knock-target`) connected by a `veth` pair (`10.99.0.1` <-> `10.99.0.2`),
- `tc netem` adding **10 ms each way (~20 ms RTT)**, with the queue limit raised to 100000 (see the pitfalls section for why),
- **15 known open ports** (`bench/listeners.py`): 22, 80, 443, 631, 1883, 3000, 3306, 5432, 6379, 8000, 8080, 8443, 9000, 9090, 9200. This is the ground truth for the correctness check,
- an `nft` rule that **silently drops** (instead of rejecting) packets to ports 1000-1999, to exercise the timeout code. Every other closed port answers with an RST.

The scanners themselves run in the normal namespace and scan `10.99.0.2`, so no special privileges are needed for the scans (only for the setup script).

### 2. The real thing: laptop -> phone over Wi-Fi
My laptop and my Android phone on the same Wi-Fi. The phone answers closed ports with an immediate RST (I checked with `curl -m 5 http://<phone-ip>:9`: refused in milliseconds, not a timeout), so every version, including the naive and the plain epoll one, is able to finish.

### Machine
- OS: Fedora Linux, GNOME
- CPU / cores: `[fill in: CPU model, number of cores]`
- Kernel: `[fill in: uname -r]`
- Wi-Fi: `[fill in: band, router model if you want]`

## How the harness measures (`bench/run_bench.py`)

For each run it launches the scanner as a child process and records:

| metric | how |
|---|---|
| wall time | `perf_counter` around the process |
| CPU time (user + sys) | `ru_utime + ru_stime` from `os.wait4()` (per child, not cumulative) |
| peak resident memory | `VmHWM` polled from `/proc/<pid>/status` (peak virtual memory = `VmPeak`) |
| context switches | `ru_nvcsw` (voluntary: blocked waiting) and `ru_nivcsw` (involuntary: preempted) |
| correctness | the set of ports printed as open; compared across all variants |
| DNF | killed after `--timeout` seconds and marked "did not finish" |

Method details that matter:
- **Round-robin ordering:** A B C A B C ..., not AAAA BBBB. That way, drift (Wi-Fi quality changing, thermal throttling, background load) hits every variant equally.
- **One warm-up round** is run and thrown away.
- **Repetitions:** 10 per variant (5 for the slow scenarios). I report the **median**; the plots show min-max whiskers.
- **Same range, same target** for all variants in a scenario.
- Output goes to `bench/results/<scenario>.csv` and `.png`.

## Reproducing it

```bash
# 0. one time
sudo dnf install iproute-tc kernel-modules-extra python3-matplotlib   # netem is in modules-extra on Fedora
make                      # builds all the scanners
make knocker-epoll-timer-2k knocker-intrusive-2k

# 1. lab setup (10 ms each way)
chmod +x bench/netns_setup.sh
sudo bench/netns_setup.sh up 10
ping -c 3 10.99.0.2       # ~20 ms RTT expected

# 2. run the scenarios (from bench/)
cd bench && ulimit -n 4096
python3 run_bench.py --target 10.99.0.2 --range 1 999 --scenario closed --reps 10
python3 run_bench.py --target 10.99.0.2 --range 2000 22000 --scenario closed-20k --reps 10 \
   --variants epoll-timer intrusive threads-64 threads-500 threads-2000
python3 run_bench.py --target 10.99.0.2 --range 2000 22000 --scenario closed-20k-2k --reps 10 \
   --variants epoll-timer-2k intrusive-2k threads-500 threads-2000
python3 run_bench.py --target 10.99.0.2 --range 1000 1999 --scenario filtered --reps 5 \
   --variants epoll-timer intrusive threads-64 threads-500 threads-2000
python3 run_bench.py --target 10.99.0.2 --range 1000 1999 --scenario filtered-deadline --reps 5 \
   --variants intrusive intrusive-deadline threads-500

# 3. ALWAYS check that the emulated link did not drop packets (must be 0)
tc -s qdisc show dev veth-h | grep dropped
sudo ip netns exec knock-target tc -s qdisc show dev veth-t | grep dropped

# 4. tear down
sudo ./netns_setup.sh down
```

For the Wi-Fi scenarios, use your phone's IP address as `--target` (and keep its screen on, Wi-Fi power saving adds latency spikes):
```bash
python3 run_bench.py --target <phone-ip> --range 1 1000  --scenario wifi     --reps 5  --timeout 300 \
   --variants naive epoll epoll-timer intrusive intrusive-deadline threads-64 threads-500
python3 run_bench.py --target <phone-ip> --range 1 20000 --scenario wifi-20k --reps 10 --timeout 120 \
   --variants epoll-timer intrusive-deadline threads-64 threads-500 threads-2000
```
Don't include `naive` or `epoll` in a scenario where the target **drops** packets instead of rejecting them: they have no timeout and will hang until the kernel's own connect timeout (minutes per port).

Every scenario writes a CSV and a PNG into `bench/results/`. Use the same `run_bench.py` for everything, the variants live in the `VARIANTS` dict at the top.

## Results
All numbers are **medians**. "vol." and "invol." are voluntary and involuntary context switches. RTT in the lab is ~20 ms. Wall time follows a very simple rule (Little's law): `wall ~= ports / concurrency x RTT`. Almost all of my measurements matched it, which is a good sanity check that the setup is working.

### Real Wi-Fi, 20,000 ports (`wifi-20k`, 10 runs)
All variants found the same single open port on the phone.

| variant | wall | CPU | vol. ctx sw. | invol. ctx sw. | resident | virtual |
|---|---|---|---|---|---|---|
| epoll-timer | 10.8 s | 0.93 s | 1,322 | 206 | 3.9 MB | 6 MB |
| intrusive-deadline | 10.3 s | 0.95 s | 1,215 | 166 | 3.8 MB | 6 MB |
| threads-64 | 52.5 s | 3.11 s | 20,014 | 3,154 | 4.4 MB | 518 MB |
| threads-500 | 11.5 s | 2.48 s | 20,911 | 3,420 | 8.0 MB | 4.0 GB |
| threads-2000 | 10.5 s | 2.79 s | 23,252 | 3,316 | 20.3 MB | 16 GB |

- Everything with >= 500 in flight finishes in 10-11.5 s: about 2,000 probes per second. Going from 500 to 2000 threads gained nothing, so on Wi-Fi the wall time is capped by the network/phone (I can't tell from this data whether it is the router, the phone, or airtime). The scanner implementation is irrelevant for wall time here.
- What differs is the **cost**: the event loops need ~2.6x less CPU than 500 threads (2.9x less than 2000), ~17x fewer voluntary context switches and ~16-20x fewer preemptions.
- The event loops have a slightly better median wall time but a wider spread. Run 1 was slow for **every** variant (a Wi-Fi hiccup, probably the radio waking up), so I call wall time a tie.

Short run (`wifi`, ports 1-1000, 5 runs): naive 9.8 s (about 15x slower than epoll's 0.66 s), threads-64 3.1 s, and epoll / epoll-timer / intrusive / intrusive-deadline / threads-500 all between 0.56 and 0.76 s with overlapping ranges, i.e. not distinguishable at this length. Only the big gaps are meaningful there. (I don't report memory for that run, see the pitfalls.)

### Lab, closed ports, 999 ports (`closed`, 10 runs)
| variant | wall | CPU | vol. ctx sw. |
|---|---|---|---|
| naive | 20.2 s | 0.071 s | 1,000 |
| epoll | 0.062 s | 0.027 s | 298 |
| epoll-timer | 0.057 s | 0.023 s | 270 |
| intrusive | 0.057 s | 0.023 s | 377 |
| threads-8 | 2.54 s | 0.129 s | 1,004 |
| threads-64 | 0.33 s | 0.087 s | 1,021 |
| threads-500 | 0.086 s | 0.181 s | 1,984 |

`naive` is exactly ports x RTT (999 x 20 ms) and `threads-N` is exactly ports / N x RTT. So wall time is all about concurrency. The event loops need ~8x less CPU than threads-500. (Memory is not reported for this early run, see the pitfalls.)

### Lab, closed ports, 20,000 ports, 500 in flight (`closed-20k`, 10 runs)
Ports 2000-22000, 10 known open ports, all found by every variant.

| variant | wall | CPU | vol. ctx sw. | invol. ctx sw. | resident | virtual |
|---|---|---|---|---|---|---|
| epoll-timer | 0.835 s | 0.327 s | 9,044 | 66 | 3.9 MB | 6 MB |
| intrusive | 0.836 s | 0.318 s | 10,002 | 64 | 3.8 MB | 6 MB |
| threads-64 | 6.35 s | 2.49 s | 20,021 | 2,846 | 4.4 MB | 518 MB |
| threads-500 | 0.849 s | 1.90 s | 20,947 | 1,420 | 8.0 MB | 4.0 GB |
| threads-2000 | 0.291 s | 1.70 s | 23,680 | 932 | 20.3 MB | 16 GB |

At equal concurrency (500) the wall time is identical (0.835 / 0.836 / 0.849 s), and the event loop uses ~6x less CPU (16 µs vs 95 µs per probe), ~20x fewer preemptions and 650x less virtual memory (every thread reserves a stack). `intrusive` and `epoll-timer` are a tie.

### Lab, 2000 in flight (`closed-20k-2k`, 10 runs)
| variant | wall | CPU | vol. ctx sw. | invol. ctx sw. | resident | virtual |
|---|---|---|---|---|---|---|
| epoll-timer-2k | 0.418 s | 0.285 s | 702 | 48 | 3.8 MB | 6 MB |
| intrusive-2k | 0.414 s | 0.283 s | 822 | 52 | 3.9 MB | 6 MB |
| threads-500 | 0.852 s | 1.86 s | 21,132 | 1,596 | 8.0 MB | 4.0 GB |
| threads-2000 | 0.289 s | 1.78 s | 23,725 | 898 | 20.2 MB | 16 GB |

This is where the thread pool **wins on wall time** (0.29 s vs 0.42 s, ~1.4x). My event loop is a single thread, and its CPU time (0.285 s) is ~70% of its wall time: it is bound by one core spending ~14 µs of syscalls per probe. The pool spreads the same kind of work over ~6 cores and pays 6x the CPU for it. I predicted ~0.25-0.3 s for the event loop here and was wrong.

### Lab, firewalled ports (`filtered`, 1000 ports all dropped, 5 runs)
| variant | wall | CPU | vol. ctx sw. | invol. ctx sw. | resident |
|---|---|---|---|---|---|
| epoll-timer | 5.007 s | 0.024 s | 11 | 4 | 3.9 MB |
| intrusive | 5.008 s | 0.026 s | 11 | 6 | 4.0 MB |
| threads-64 | 32.04 s | 0.097 s | 1,016 | 108 | 4.4 MB |
| threads-500 | 4.046 s | 0.160 s | 2,037 | 362 | 8.0 MB |
| threads-2000 | 2.066 s | 0.283 s | 3,669 | 567 | 20.2 MB |

Wall time = waves x 2 s (threads-500 has 2 waves, threads-2000 has 1, threads-64 has 16). The event loops need 5.0 s instead of 4.0 s: they reap an expired socket only on the next 500 ms tick, so every wave takes 2.5 s. That is the 25% loss that led to the next version. (All variants found 0 open ports, as they should: everything in the range is dropped.)

### Lab, the fix (`filtered-deadline`, 5 runs)
| variant | wall | CPU | vol. ctx sw. | invol. ctx sw. | resident |
|---|---|---|---|---|---|
| intrusive (500 ms tick) | 5.007 s | 0.023 s | 11 | 15 | 4.0 MB |
| intrusive-deadline | **4.019 s** | 0.024 s | 9 | 9 | 3.8 MB |
| threads-500 | 4.043 s | 0.143 s | 2,016 | 375 | 8.0 MB |

Sleeping until the head's deadline instead of ticking brings the event loop to 4.019 s (ideal: 2 waves x 2000 ms = 4.000 s). It now ties the thread pool on wall time, at ~6x less CPU and ~220x fewer voluntary context switches. 5 runs only, but the effect is far outside the noise.

## Pitfalls I hit (so you don't have to)
1. **My first memory numbers were garbage.** I used `ru_maxrss` from `wait4`, and every variant showed ~17.2 MB, because the number includes the forked Python process. Now the harness reads `VmHWM` from `/proc/<pid>/status` after the child has exec'd. The `closed` scenario was run with the old code, so I don't report memory for it.
2. **The "closed" scenario wasn't closed.** My first 20k run used ports 1-20000, which includes my dropped range 1000-1999. `threads-8` hit the DNF timeout every time. Use ports that are 2000+.
3. **The emulated link was dropping packets.** `netem`'s default queue limit is 1000 packets. 2000 threads send 2000 SYNs at once, so some were dropped and retransmitted after ~1 s, which made `threads-2000` look slow (1.25 s instead of ~0.29 s). `tc -s qdisc` showed 2,104 dropped packets. The setup script now uses `limit 100000`, and I check that `dropped` is 0 after every scenario. I re-ran the affected scenarios after fixing it. Note that `tc qdisc replace` keeps the old counters, you have to delete and re-add the qdisc to reset them.
4. **The 500 ms timer tick** cost me a full second on firewalled hosts (see above). I only noticed because the event loop was slower than the thread pool in a scenario where it shouldn't be.
5. **`knocker-intrusive*` memory depends on `ulimit -n`.** The table is sized from `RLIMIT_NOFILE` and a `std::vector` zero-fills it, so with a very high limit it shows ~15 MB resident instead of ~4 MB. That happened in my short Wi-Fi run (which is why I don't report memory for it). Always set `ulimit -n 4096` before benchmarking. The proper fix is to size the table by `MAX_IN_FLIGHT + some slack` instead of the limit.
6. **Wi-Fi run 1 is often slow.** The first run after idle was slow for all variants. It is one more reason to interleave the variants and use medians.
7. **Some of my predictions were wrong**, e.g. I expected ~2.4 s for the 20k Wi-Fi scan (it took ~10 s), and 0.25-0.3 s for the 2000-in-flight event loop (it took 0.42 s). Those misses were the most interesting results.

## Limitations (please read before quoting numbers)
- One laptop, one phone, one router, one kernel. I'd love to see results from other hardware.
- IPv4 only. TCP connect scans only (no SYN scanning with raw sockets).
- Closed ports (fast RST) and dropped ports are the two cases I tested. A host with lots of *open* ports (each open port costs a full handshake) is a different workload.
- The Wi-Fi wall times are capped by the network, so they say nothing about how fast the scanners can go. The lab runs are where the scanner itself is the bottleneck, but the lab is an emulation.
- Short runs (< 100 ms) are dominated by process startup. That is why I use 20,000 ports for the main comparisons.
- 5 repetitions for the slow scenarios. The differences I highlight are far larger than the run-to-run spread, but small differences (a few %) between variants should not be trusted.
- The thread pool design is one design (atomic counter, `poll`-based timeout). Other designs (e.g. a mutex-protected queue) would probably be somewhat slower, not faster.
- The event loop is single threaded. A "one event loop per core" design would probably win the 2000-in-flight lab scenario, but I haven't built or measured it yet.

## What I learned
- For a scan, **wall time is decided by concurrency and the network**, not by the concurrency *mechanism*. Threads can match an event loop on speed if you give them enough threads.
- The price of that is paid in CPU, context switches, and memory, and it grows with the number of threads. This is where the event loop wins, and it is a solid win.
- Data structure micro-optimizations are invisible when each operation costs a syscall. The **useful** thing about the intrusive list wasn't cache-friendliness, it was that its order gives you the next deadline for free.
- Measure before you believe your own design. The "optimized" version was slower than the baseline until I looked at the actual numbers.

## Ideas for next
- One event loop per core (shard the port range) to remove the single-core ceiling.
- `io_uring` version (batching the syscalls should cut the ~14 µs per probe).
- Cheap syscall trims: `SOCK_NONBLOCK` in `socket()` instead of two `fcntl` calls, and skip `EPOLL_CTL_DEL` before `close()`.
- A micro-benchmark of the intrusive list against `unordered_map` in isolation (the gap should be visible there).
- Size the table in `knocker-intrusive*` by `MAX_IN_FLIGHT` instead of `RLIMIT_NOFILE`.

## Files
```
bench/
  run_bench.py        the harness (runs, measures, checks correctness, plots)
  netns_setup.sh      lab network: namespace + latency + dropped ports
  listeners.py        the known open ports inside the namespace
  results/
    *.csv             raw per-run data for every scenario
    *.png             the plots generated from them
```
Each CSV row is one run: `scenario, variant, rep, dnf, wall_s, cpu_s, maxrss_mb, vmpeak_mb, vol_cs, invol_cs, open_ports`. (The CSVs from before I fixed the memory measurement have different/invalid memory columns, see the pitfalls.)