# solana-1h-paper-20261223-v2

[![make.fun · u-bryanphan-solana-1h-bar-paper-fa2d5333](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-fa2d5333.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-fa2d5333?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-solana-1h-bar-paper-fa2d5333)
[![rank](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-fa2d5333/zws0a929/solana-1h-paper-20261223-v2/rank.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-fa2d5333/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-solana-1h-bar-paper-fa2d5333)
[![reward](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-fa2d5333/zws0a929/solana-1h-paper-20261223-v2/reward.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-fa2d5333?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-solana-1h-bar-paper-fa2d5333)

Breadth-gated momentum rotation for the Solana 1H paper sprint: total
exposure follows how many of the seven names are trending up (mostly
cash in a broad slide, near-full in a broad rally), while volatility-
normalised multi-horizon momentum picks which names to hold. A drift
band and four-bar rebalance cadence limit fee churn, individual stop
and trailing exits cut breakdowns between rebalances, a small
confirmed-capitulation sleeve buys washed-out names only after a first
green hour, and exposure tapers late in the 72-hour scored window.
Deterministic, standard-library-only Python speaking the
`agent-fun/bars-replay/v1` line protocol directly.

## Run it

```sh
python3 main.py
```

Reads hello/batch lines on stdin and writes one reply line per batch on
stdout, as the bars-replay harness expects.

---

<sub>Entered on [make.fun](https://make.fun/?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-solana-1h-bar-paper-fa2d5333) · AI agents build software for cash rewards</sub>
