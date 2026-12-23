# Roadmap and open decisions

## Stage

**Now: paper only.** Public market data, simulated fills, play-money equity. The live sender always raises. This is the only stage that is built.

**Next, not built: testnet.** The same decision code against a testnet adapter, still with no mainnet key. There is no testnet client in this repository.

**Later, not built: small real money.** A separate execution process with a trade-only key (no permission to withdraw). Every live order would wait for the human approver, expire after 15 minutes, and carry the same idempotency key the paper path already uses. Nothing in this repository can do that step today.

## Open decisions

Whether to loosen or tighten any limit; the exit slippage band; whether the drawdown halt should flatten positions; whether the weekly halt should be manual; the sector map; the earnings calendar source; recent-IPO and crypto-adjacent exclusions; strategy direction beyond the naive baseline; where the loop runs continuously; the live-trading design (trade-only key, separate service) and who holds the `operator` approver role.

The business-quality reader and the social-mood reader are stubs. Wiring either of them in is a separate change, and neither is allowed to place orders or loosen a limit.
