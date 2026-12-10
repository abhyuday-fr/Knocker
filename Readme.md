# Knocker 🚪‼️ 

A TCP open ports scanner which knocks at each port's door in the specified range of ports defined by the user.
I can hear it say "I am the one who knocks".

Almost every ports scanner I found online uses a thread pool. This project is my attempt to find out if that is really the right concurrency model for the job, or if an event loop is better. So I built the scanner in several versions, each one better than the last, and then benchmarked all of them against a thread pool.

**TL;DR** (real Wi-Fi, laptop scanning my phone, 20,000 ports, 10 runs each)

| | wall time | CPU time | context switches | peak memory |
|---|---|---|---|---|
| event loop (`knocker-intrusive-deadline`, 500 in flight) | 10.3 s | 0.95 s | 1.2 k | 3.8 MB |
| thread pool, 500 threads | 11.5 s | 2.48 s | 20.9 k | 8.0 MB |
| thread pool, 2000 threads | 10.5 s | 2.79 s | 23.3 k | 20.3 MB |

The event loop is **not magically faster**, the wall time is mostly limited by the network. But it does the same job with ~2.6x less CPU, ~17x fewer context switches and a fraction of the memory, and I didn't have to tune a thread count. The full story (setup, every scenario, my mistakes and honest limitations) is in **[benchmarking.md](./benchmarking.md)**.

![headline results](./bench/results/wifi-20k.png)

## What are these different versions and why so many of them?
I've made different versions of the same port scanner, each one imposes some problems and solves the ones introduced by the previous one.

1. `knocker` : A simple and naive ports scanner that is good for the localhost but you will see it lacking behind when you introduce real network latency.
               Made with simple socket programming and no concurrency approach at all.

2. `knocker-epoll` : I didn't use a Thread-pool as many concurrent implementations do because why would you bother yourself with multithreading when you have got I/O bound operations?
                    Used epoll and event loops to fire 500 non-blocking connection attempts and let the kernel notify us when they resolve.

3. `knocker-epoll-timer` : Although I don't advise to use port scanner in any site without their permissions due to some [legal reasons](https://cybernews.com/editorial/port-scanning-legality-explained/), the site's firewall might drop the unexpected packets instead of rejecting them. As a result, the scanner will hang for responses that are never coming. So, I implemented a custom timer handling using `timerfd`.

#### Some really cool and important thinking on this one
But, what's wrong in the 3rd implementation?
STL's unordered hashmap is not a bad structure but thinking about some Data Oriented Design, this might not be the perfect one for file descriptors and time stamps. That said, an unordered_map hashes the int (a wasted no-op, since the int is already a good index), deals with bucket chains, causes pointer-chasing on every lookup, and allocates nodes on the heap that are scattered in memory, which is hostile to the cache. We're paying hashmap overhead to simulate what an array gives us natively.<br>
The sweep in previous version takes O(N) for single timer tick, checking sockets that have no chance of having timed out yet (a socket that connected 50ms ago obviously isn't past a 2000ms timeout). The new idea is that: *if every connection has the same fixed timeout duration, and we insert connections in the order they arrive, then the list is automatically sorted by expiration time.*

4. `knocker-intrusive` : Uses an intrusive data structure of Connection's struct. The "intrusive" part is just that next/prev live inside Connection rather than in some side structure. The whole array and Connections structure follow these two principles: **insert at tail** and **unlink from anywhere**. To see the whole engineering it took for me, check out the implementation's code. If you have some other better optimizations and suggestions then you're most welcome to point them out and even contribute to this :>

#### Some more really cool and important thinking (this one came from the benchmarks)
But, what's wrong in the 4th implementation?
Surprisingly, the data structure was not the problem. When I benchmarked it, `knocker-intrusive` and `knocker-epoll-timer` turned out to be a **tie**. A single probe costs ~15µs of CPU, almost all of it syscalls, while an `unordered_map` insert and erase costs ~100ns. The hashmap overhead was real but invisible next to the syscalls.<br>
The actual problem was the timer. `timerfd` pulses every 500ms, so a socket that expires at 2.000s is only cleaned up at the 2.5s tick. On a firewalled host (all packets dropped) that costs 0.5s per wave of 500 sockets, and the event loop finished in 5.0s while the thread pool, which wakes exactly on time, finished in 4.0s. My "optimized" scanner was 25% slower than the thing I was trying to beat. 😅<br>
But the list from the 4th version is sorted by expiry time, so the oldest socket (the head) always has the *earliest deadline*, and we get it in O(1). So we don't need a periodic timer at all. We just tell `epoll_wait` to sleep for exactly `head.start_time + 2000ms - now`, and it wakes up right when the oldest socket should be killed.

5. `knocker-intrusive-deadline` : The 4th version with the `timerfd` thrown away. `epoll_wait`'s timeout is computed from the head of the intrusive list, so timeouts fire exactly on time (5.0s -> 4.02s on the firewalled scenario, equal to the thread pool at ~6x less CPU). The expiry sweep also runs *after* the ready events are handled in each iteration, so a closed fd can never show up again in the same `epoll_wait` batch (in the 4th version that could, in theory, corrupt the list). Also fixed an off-by-one in the fd bounds check and zeroed `sockaddr_in`.

6. `knocker-io_uring` : (to be implemented)

### The baseline: `knocker-threadpool`
This is the baseline that almost everyone writes. N worker threads, each doing ONE blocking-style connect at a time. I made it as strong as I could so the comparison is fair: lock-free work distribution (an atomic port counter, no mutex-protected queue), the same 2000ms timeout (non-blocking connect + `poll`), and 500 threads by default so it has the same concurrency as the event loops. If you beat a weak baseline you've proven nothing, so I tried not to give you one.

## Building
`make` builds everything, or build one version at a time like below. Everything is compiled with `-O2`.

For the benchmarks I also build the event loops with 2000 connections in flight (to compare with a 2000 threads pool at equal concurrency). `MAX_IN_FLIGHT` can be overridden at compile time:
```
make knocker-epoll-timer-2k knocker-intrusive-2k
```
Since every in-flight connection is a file descriptor, raise the limit first if you go above 500: `ulimit -n 4096`.

## Usage of knocker
1. run `make knocker`
2. run `./knocker <ip-address> <port-start> <port-end>`

for eg. `./knocker 127.0.0.1 1 1000` will scan for ports from 1 to 1000 in the local host.

## Usage of knocker-epoll
1. run `make knocker-epoll`
2. run `./knocker-epoll <ip-address> <port-start> <port-end>`

## Usage of knocker-epoll-timer
1. run `make knocker-epoll-timer`
2. run `./knocker-epoll-timer <ip-address> <port-start> <port-end>`

## Usage of knocker-intrusive and knocker-intrusive-deadline
1. run `make knocker-intrusive` (or `make knocker-intrusive-deadline`)
2. run `./knocker-intrusive-deadline <ip-address> <port-start> <port-end>`

## Usage of knocker-threadpool
1. run `make knocker-threadpool`
2. run `./knocker-threadpool <ip-address> <port-start> <port-end> [threads]`

`threads` is optional and defaults to 500.

### Note for the epoll one (and all those which are not the simple and naive implementations)
If you try to compare the simple and epoll ones on local-host then you will definitely see that simple one out-performs epoll one.
To see the real power of epoll one, use and compare them for an actual network latency.
The easiest way to introduce that is by connecting your PC and phone to the same Wi-Fi network and then putting the ip-address of that network.
To see the ip address of the network in your android phone, refer [this](https://www.pttrns.com/what-is-my-wifi-ip-address-on-android/).

This is how it turned out for me in the very first try...
![epoll's performance](./screenshots/epoll-perf.png)

That first try was just me eyeballing `time` outputs, which turned out to be too noisy to conclude anything. So I wrote a proper benchmark harness (repeated runs, interleaved, correctness-checked, measuring CPU, memory and context switches too) and a reproducible lab network. All of it is in `bench/`, and the whole process, results and what I learned are in **[benchmarking.md](./benchmarking.md)**. You can reproduce everything on your own machine in a few commands.

## Disclaimer
Only scan hosts that you own or have explicit permission to scan.