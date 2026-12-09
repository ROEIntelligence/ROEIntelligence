# Setup, tests, and continuous integration

HL-trader needs Python 3.11 or newer. The distribution name you install is `hl-trader`. After install, import the package as `hltrader` and run the command `hl-trader`.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
pytest
```

`pip install -e ".[dev]"` installs the package and pytest. Runtime dependencies are `requests` and `pyyaml`.

The database, logs, and backtest output go under `data/`, which is git-ignored, along with `.venv/`, `__pycache__/`, `.pytest_cache/`, and `.env`. Do not commit a model key. The chart reader reads it from the environment at runtime and does not store it.

## Tests

`pytest` from the repository root. The suite covers risk limits, halts (including flatten-on-drawdown and the weekly halt that does not self-clear), the paper broker, the journal and the approval queue, the chart reader and its point-in-time rule, the moving-average baseline, the universe filter, the info client, an engine pass on synthetic candles, and static scans that forbid signing code and the exchange endpoint.

No test needs a network or a model key. The chart reader runs on the offline mock.

## Continuous integration

`.github/workflows/pytest.yml` runs on every push and pull request: checkout, Python 3.11, `pip install -e ".[dev]"`, `pytest`.
