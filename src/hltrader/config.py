"""Config loading. Refuses anything that would loosen the hard rules (live mode, optional stop-loss, non-isolated margin, ...)."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[2]


class ConfigError(ValueError):
    pass


@dataclass
class SessionRiskConfig:
    block_new_entries_when_external_closed: bool = True
    lookahead_hours: float = 4.0
    long_closure_min_hours: float = 24.0
    weekend_exposure_factor: Optional[float] = 0.5
    max_gross_exposure_outside_rth_pct_equity: Optional[float] = None
    assumed_gap_pct_over_closure: float = 5.0
    derisk_lead_minutes: float = 60.0
    fail_closed_if_calendar_stale: bool = True


@dataclass
class EarningsConfig:
    policy: str = "half_size"            # half_size | flat
    lookahead_hours: float = 36.0
    derisk_lead_minutes: float = 60.0
    calendar_file: str = "config/earnings.yaml"


@dataclass
class RiskConfig:
    starting_equity_usd: float = 2_000.0
    asset_whitelist: list = field(default_factory=list)
    asset_whitelist_file: Optional[str] = None
    max_risk_per_trade_pct: float = 1.0
    require_stop_loss: bool = True
    max_position_pct_equity: float = 25.0
    max_order_pct_equity: float = 25.0
    max_open_positions: int = 4
    max_positions_per_sector: int = 2
    max_gross_exposure_x: float = 1.0
    margin_mode: str = "isolated"
    isolated_leverage: float = 2.0
    long_only: bool = True
    per_market_max_leverage_override: dict = field(default_factory=dict)
    daily_loss_kill_pct: float = 3.0
    weekly_loss_halt_pct: float = 6.0
    max_drawdown_halt_pct: float = 15.0
    funding_max_apr_pct: float = 30.0
    max_new_trades_per_day: int = 3
    limit_only: bool = True
    max_slippage_pct: float = 0.3
    exit_max_slippage_pct: float = 1.0
    min_depth_multiple: float = 10.0
    max_book_age_ms: int = 20_000
    earnings: EarningsConfig = field(default_factory=EarningsConfig)
    sessions: SessionRiskConfig = field(default_factory=SessionRiskConfig)
    # --- filled from universe.yaml / earnings.yaml by load_risk (not set in risk.yaml) ---
    benchmark_symbol: str = ""
    allowed_market_classes: list = field(default_factory=lambda: ["single_stock"])
    market_classes: dict = field(default_factory=dict)       # symbol -> [class, listing, session]
    market_sectors: dict = field(default_factory=dict)       # symbol -> sector
    earnings_events: dict = field(default_factory=dict)      # symbol -> [epoch ms, ...]


@dataclass
class Settings:
    mode: str
    dex: str
    interval: str
    db_path: Path
    strategy: dict
    pm: dict
    fees: dict
    api: dict
    approvals: dict
    run: dict
    backtest: dict
    analyst: dict = field(default_factory=dict)
    root: Path = PROJECT_ROOT


def _path(p) -> Path:
    p = Path(p)
    return p if p.is_absolute() else PROJECT_ROOT / p


def _read(path) -> dict:
    with open(_path(path)) as f:
        data = yaml.safe_load(f)
    if not isinstance(data, dict):
        raise ConfigError(f"{path}: expected a mapping")
    return data


def load_universe_cfg(path: Optional[Path] = None) -> dict:
    return _read(path or "config/universe.yaml")


def parse_utc(s: str) -> int:
    try:
        d = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except ValueError as e:
        raise ConfigError(f"bad timestamp {s!r}") from e
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return int(d.timestamp() * 1000)


def load_risk(path: Optional[Path] = None, universe_path: Optional[Path] = None) -> RiskConfig:
    raw = _read(path or "config/risk.yaml")
    sess = SessionRiskConfig(**(raw.pop("sessions", None) or {}))
    earn = EarningsConfig(**(raw.pop("earnings", None) or {}))
    try:
        cfg = RiskConfig(sessions=sess, earnings=earn, **raw)
    except TypeError as e:
        raise ConfigError(f"risk.yaml: {e}") from e
    ucfg = load_universe_cfg(universe_path)
    cfg.benchmark_symbol = ucfg.get("benchmark", "")
    cfg.allowed_market_classes = list(ucfg.get("filter", {}).get("allowed_classes", ["single_stock"]))
    cfg.market_classes = dict(ucfg.get("classes", {}))
    cfg.market_sectors = dict(ucfg.get("sectors", {}))
    if cfg.asset_whitelist_file and not cfg.asset_whitelist:
        wl = _path(cfg.asset_whitelist_file)
        if not wl.exists():
            raise ConfigError(f"{wl} not found: run 'hl-trader universe --write' to generate the whitelist")
        cfg.asset_whitelist = list(_read(wl).get("symbols", []))
    ec = _path(cfg.earnings.calendar_file)
    if ec.exists():
        ev = _read(ec).get("events") or {}
        cfg.earnings_events = {s: sorted(parse_utc(t) for t in ts) for s, ts in ev.items()}
    validate_risk(cfg)
    return cfg


def validate_risk(cfg: RiskConfig) -> None:
    if cfg.require_stop_loss is not True:
        raise ConfigError("require_stop_loss must be true: stop-losses are mandatory and cannot be disabled")
    if cfg.margin_mode != "isolated":
        raise ConfigError("margin_mode must be 'isolated'; cross margin is not supported")
    if cfg.limit_only is not True:
        raise ConfigError("limit_only must be true: market orders are not allowed")
    if cfg.earnings.policy not in ("half_size", "flat"):
        raise ConfigError("earnings.policy must be 'half_size' or 'flat'")
    if not cfg.asset_whitelist:
        raise ConfigError("asset_whitelist must not be empty")
    if cfg.benchmark_symbol and cfg.benchmark_symbol in cfg.asset_whitelist:
        raise ConfigError(f"benchmark {cfg.benchmark_symbol} must never be in the tradable whitelist")
    for name in ("starting_equity_usd", "max_position_pct_equity", "max_order_pct_equity", "max_gross_exposure_x",
                 "max_risk_per_trade_pct", "daily_loss_kill_pct", "weekly_loss_halt_pct", "max_drawdown_halt_pct",
                 "isolated_leverage", "max_slippage_pct", "exit_max_slippage_pct", "min_depth_multiple",
                 "max_open_positions", "max_positions_per_sector", "max_new_trades_per_day"):
        if not isinstance(getattr(cfg, name), (int, float)) or getattr(cfg, name) <= 0:
            raise ConfigError(f"{name} must be a positive number")
    for name in ("daily_loss_kill_pct", "weekly_loss_halt_pct", "max_drawdown_halt_pct", "max_risk_per_trade_pct"):
        if getattr(cfg, name) >= 100:
            raise ConfigError(f"{name} must be < 100")


def load_settings(path: Optional[Path] = None) -> Settings:
    raw = _read(path or "config/settings.yaml")
    if raw.get("mode") != "paper":
        raise ConfigError("mode must be 'paper': live trading is hard-disabled in this build")
    try:
        return Settings(mode="paper", dex=raw["dex"], interval=raw["interval"], db_path=_path(raw["db_path"]),
                        strategy=raw["strategy"], pm=raw["pm"], fees=raw["fees"], api=raw["api"],
                        approvals=raw["approvals"], run=raw["run"], backtest=raw["backtest"],
                        analyst=dict(raw.get("analyst") or {}))
    except KeyError as e:
        raise ConfigError(f"settings.yaml missing key {e}") from e


def load_calendar(path: Optional[Path] = None) -> dict:
    return _read(path or "config/calendar.yaml")
