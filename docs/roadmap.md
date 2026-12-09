# Roadmap and open decisions

## Stage

**Now: paper only.** Public market data, simulated fills, play-money equity. The live sender always raises. This is the only stage that is built.

**Next, not built: testnet.** The same decision code against a testnet adapter, still with no mainnet key. The approval queue and the risk manager would stay in front. There is no testnet client in this repository.

**Later, not built: small real money.** A separate execution process with a trade-only key (no permission to withdraw). Every live order would wait for the human approver, expire after 15 minutes, and carry the same idempotency key the paper path already uses. The readers would still have no broker key. The risk manager would still be ordinary code. Nothing in this repository can do that step today, and the checked-in sender will keep raising until a later change adds it on purpose.

## Open decisions

- Which live model to use, if any. `mock` stays the default. Rough costs are in [technical-analyst.md](technical-analyst.md). They are estimates from list prices, not a measured bill.
- Whether the volatility size hint should ever be allowed above 1. It cannot, today.
- The sector map and the class table are hand-maintained and should be reviewed when the venue lists a new market.
- Where earnings dates should come from. `config/earnings.yaml` is empty, so the earnings rule does nothing.
- Where a continuous paper loop should run.
- How a testnet adapter should identify markets, and who holds the `operator` approver role if a later stage sends real orders.
- The business-quality reader and the social-mood reader are interfaces only. Wiring either of them in is a separate change, and neither is allowed to place orders or loosen a limit.
