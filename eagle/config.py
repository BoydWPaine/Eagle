"""Load and validate Eagle YAML configuration."""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path
from typing import Self

from pydantic import BaseModel, ConfigDict, ValidationError, field_validator, model_validator

from eagle.sessions import SessionsConfig, SessionWindow
from eagle.strategy import DEFAULT_PERIOD_LONG, DEFAULT_PERIOD_SHORT

MODES = ("sim", "live")
ORDER_TYPES = ("market", "limit")
DEFAULT_ORDER_WAIT_S = 2.0
DEFAULT_SLIPPAGE_TICKS = 2
DEFAULT_ORDER_RETRY_TIMES = 2
_PLACEHOLDER_MARKERS = ("YOUR_", "CHANGEME", "PLACEHOLDER")


class ConfigError(ValueError):
    """The config file is missing or invalid."""


FEE_MODES = ("fixed", "rate")
# `eagle.__main__._with_mode` rebuilds Config and copies `sessions` by
# reference. It does not take new Config fields, so the schedule hangs off
# this attribute and a live-mode switch keeps it.
_FEES_ATTR = "_eagle_fees"


class InstrumentFees(BaseModel):
    """One instrument: a single mode for the open and both closes."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    mode: str
    lot_size: float
    open: float
    close_today: float
    close_overnight: float

    @field_validator("mode", mode="before")
    @classmethod
    def _mode(cls, value: object) -> str:
        if value not in FEE_MODES:
            allowed = ", ".join(FEE_MODES)
            raise ValueError(f"mode must be one of: {allowed}")
        return str(value)

    @field_validator("lot_size", "open", "close_today", "close_overnight")
    @classmethod
    def _finite(cls, value: object) -> float:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError("must be a finite number")
        number = float(value)
        if not math.isfinite(number):
            raise ValueError("must be a finite number")
        return number

    @model_validator(mode="after")
    def _ranges(self) -> Self:
        if self.lot_size <= 0:
            raise ValueError("lot_size must be greater than 0")
        for name in ("open", "close_today", "close_overnight"):
            if getattr(self, name) < 0:
                raise ValueError(f"{name} must be >= 0")
        return self


class FeesConfig(BaseModel):
    """Exchange fees for the hydroxide and carbonate legs."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    hydroxide: InstrumentFees
    carbonate: InstrumentFees


def example_fees() -> FeesConfig:
    """Rates shipped in config.example.yaml. Carbonate is a placeholder."""
    block = InstrumentFees(
        mode="rate",
        lot_size=1,
        open=0.0004,
        close_today=0.0,
        close_overnight=0.0004,
    )
    return FeesConfig(hydroxide=block, carbonate=block)


def zero_fees() -> FeesConfig:
    """No charge. Used when an engine is built without a fee schedule."""
    block = InstrumentFees(
        mode="fixed",
        lot_size=1,
        open=0,
        close_today=0,
        close_overnight=0,
    )
    return FeesConfig(hydroxide=block, carbonate=block)


def attach_fees(sessions: SessionsConfig, fees: FeesConfig) -> SessionsConfig:
    """Remember `fees` on `sessions` and return the same object."""
    object.__setattr__(sessions, _FEES_ATTR, fees)
    return sessions


def read_fees(sessions: object) -> FeesConfig:
    """Fee schedule attached to `sessions`, or zeros when nothing is attached."""
    found = getattr(sessions, _FEES_ATTR, None)
    if isinstance(found, FeesConfig):
        return found
    return zero_fees()


@dataclass(frozen=True)
class LegFees:
    """One leg: a single mode for the open and both closes. tick_size is stored only."""

    mode: str
    lot_size: float
    tick_size: float
    open: float
    close_today: float
    close_overnight: float


@dataclass(frozen=True)
class ContractLeg:
    symbol: str
    lots: int
    fees: LegFees


@dataclass(frozen=True)
class PriceRatio:
    open_low: float
    open_high: float
    close_target: float
    close_tolerance: float


@dataclass(frozen=True)
class ContractPair:
    name: str
    leading_leg: ContractLeg
    trailing_leg: ContractLeg
    price_ratio: PriceRatio
    sessions: SessionsConfig


@dataclass(frozen=True)
class TqAuthConfig:
    user: str
    password: str


@dataclass(frozen=True)
class BrokerConfig:
    broker_id: str
    account_id: str
    password: str


@dataclass(frozen=True)
class Config:
    tqsdk: TqAuthConfig
    broker: BrokerConfig
    mode: str
    live_trading_confirmed: bool
    poll_interval_seconds: float
    order_type: str
    order_wait_s: float
    slippage_ticks: int
    order_retry_times: int
    db_path: str
    sessions: SessionsConfig
    contract_pairs: tuple[ContractPair, ...]
    period_short: int
    period_long: int


def _builtin_pairs() -> tuple[ContractPair, ...]:
    """The pairs in config.example.yaml, for a run with no config file."""
    lithium_fees_lead = LegFees("rate", 1, 20, 0.0001, 0.0001, 0.0001)
    lithium_fees_trail = LegFees("rate", 1, 20, 0.00008, 0.00008, 0.00008)
    silicon_fees_lead = LegFees("rate", 3, 5, 0.0001, 0.00025, 0.0001)
    silicon_fees_trail = LegFees("rate", 5, 5, 0.00015, 0.00015, 0.00015)
    gold_fees = LegFees("fixed", 1000, 0.02, 20, 20, 20)
    silver_fees = LegFees("rate", 15, 1, 0.00005, 0.00005, 0.00005)
    day = SessionsConfig()
    shfe_windows = (
        SessionWindow(start="09:00:00", end="10:15:00"),
        SessionWindow(start="10:30:00", end="11:30:00"),
        SessionWindow(start="13:30:00", end="15:00:00"),
        SessionWindow(start="21:00:00", end="02:30:00"),
    )

    def shfe_sessions() -> SessionsConfig:
        return SessionsConfig(
            enforce=True,
            timezone="Asia/Shanghai",
            weekdays=("mon", "tue", "wed", "thu", "fri"),
            sessions=shfe_windows,
        )

    return (
        ContractPair(
            name="Lithium(GFEX.li2706/GFEX.lc2705)",
            leading_leg=ContractLeg("GFEX.li2706", 2, lithium_fees_lead),
            trailing_leg=ContractLeg("GFEX.lc2705", 2, lithium_fees_trail),
            price_ratio=PriceRatio(0.8802, 0.9202, 0.9002, 0.0002),
            sessions=day,
        ),
        ContractPair(
            name="Silicon(GFEX.ps2702/GFEX.si2702)",
            leading_leg=ContractLeg("GFEX.ps2702", 5, silicon_fees_lead),
            trailing_leg=ContractLeg("GFEX.si2702", 11, silicon_fees_trail),
            price_ratio=PriceRatio(3.5, 7.5, 5.5, 0.001),
            sessions=day,
        ),
        ContractPair(
            name="Gold(SHFE.au2704/SHFE.au2702)",
            leading_leg=ContractLeg("SHFE.au2704", 1, gold_fees),
            trailing_leg=ContractLeg("SHFE.au2702", 1, gold_fees),
            price_ratio=PriceRatio(0.995, 1.0075, 1.0025, 0.0001),
            sessions=shfe_sessions(),
        ),
        ContractPair(
            name="Silver(SHFE.ag2704/SHFE.ag2702)",
            leading_leg=ContractLeg("SHFE.ag2704", 1, silver_fees),
            trailing_leg=ContractLeg("SHFE.ag2702", 1, silver_fees),
            price_ratio=PriceRatio(0.995, 1.0075, 1.0025, 0.0001),
            sessions=shfe_sessions(),
        ),
    )


def offline_config() -> Config:
    """Defaults for `--mode sim` or `--mode backtest` when no config file exists.

    The credentials are unused. Those modes do not call TqAuth.
    """
    sessions = SessionsConfig()
    return Config(
        tqsdk=TqAuthConfig(user="offline", password="offline"),
        broker=BrokerConfig(broker_id="offline", account_id="offline", password="offline"),
        mode="sim",
        live_trading_confirmed=False,
        poll_interval_seconds=4,
        order_type="limit",
        order_wait_s=DEFAULT_ORDER_WAIT_S,
        slippage_ticks=DEFAULT_SLIPPAGE_TICKS,
        order_retry_times=DEFAULT_ORDER_RETRY_TIMES,
        db_path="data/eagle.sqlite3",
        sessions=sessions,
        contract_pairs=_builtin_pairs(),
        period_short=DEFAULT_PERIOD_SHORT,
        period_long=DEFAULT_PERIOD_LONG,
    )


_ENGINE_KEYS = {
    "tqsdk",
    "broker",
    "mode",
    "live_trading_confirmed",
    "order_type",
    "order_wait_s",
    "slippage_ticks",
    "order_retry_times",
    "market",
    "sessions",
    "storage",
    "dashboard",
    "contract_pairs",
    "period_short",
    "period_long",
}


def load_contract_pairs(path: str | Path) -> tuple[ContractPair, ...]:
    """Read `contract_pairs` from a YAML file.

    Does not require tqsdk or broker credentials. Unknown top-level keys are
    ignored. A present top-level `sessions` block is validated and used when
    a pair omits its own block. Raises ConfigError on a missing or invalid
    pair list.
    """
    data = _read_yaml(path)
    if not isinstance(data, dict):
        raise ConfigError("config must be a mapping")
    top_sessions, top_present = _top_sessions(data)
    return _contract_pairs(data, top_sessions, top_present)


def load_config(path: str | Path) -> Config:
    """Load YAML from `path` and fail with ConfigError on the first problem."""
    loaded = _read_yaml(path)
    data = _require_mapping(loaded, "config", _ENGINE_KEYS)
    # The dashboard reads this file too. Its section is not an engine setting.
    data.pop("dashboard", None)
    tqsdk = _auth(_require_key(data, "tqsdk", "config"))
    broker = _broker(_require_key(data, "broker", "config"))
    mode = _choice(_optional(data, "mode", "sim", "mode"), "mode", MODES)
    confirmed = _bool(
        _optional(data, "live_trading_confirmed", False, "live_trading_confirmed"),
        "live_trading_confirmed",
    )
    market = _section(data, "market", {"poll_interval_seconds"})
    poll_interval_seconds = _number(
        _optional(market, "poll_interval_seconds", 5, "market.poll_interval_seconds"),
        "market.poll_interval_seconds",
    )
    if poll_interval_seconds <= 0:
        raise ConfigError("market.poll_interval_seconds must be greater than 0")
    order_type = _choice(
        _optional(data, "order_type", "limit", "order_type"), "order_type", ORDER_TYPES
    )
    order_wait_s = _number(
        _optional(data, "order_wait_s", DEFAULT_ORDER_WAIT_S, "order_wait_s"),
        "order_wait_s",
    )
    if order_wait_s <= 0:
        raise ConfigError("order_wait_s must be greater than 0")
    slippage_ticks = _integer(
        _optional(data, "slippage_ticks", DEFAULT_SLIPPAGE_TICKS, "slippage_ticks"),
        "slippage_ticks",
    )
    if slippage_ticks < 0:
        raise ConfigError("slippage_ticks must be >= 0")
    order_retry_times = _period(
        _optional(data, "order_retry_times", DEFAULT_ORDER_RETRY_TIMES, "order_retry_times"),
        "order_retry_times",
    )
    storage = _require_mapping(
        _require_key(data, "storage", "config"),
        "storage",
        {"db_path"},
    )
    db_path = _text(_require_key(storage, "db_path", "storage"), "storage.db_path")
    top_sessions, top_present = _top_sessions(data)
    pairs = _contract_pairs(data, top_sessions, top_present)
    period_short = _period(
        _optional(data, "period_short", DEFAULT_PERIOD_SHORT, "period_short"),
        "period_short",
    )
    period_long = _period(
        _optional(data, "period_long", DEFAULT_PERIOD_LONG, "period_long"),
        "period_long",
    )
    config = Config(
        tqsdk=tqsdk,
        broker=broker,
        mode=mode,
        live_trading_confirmed=confirmed,
        poll_interval_seconds=poll_interval_seconds,
        order_type=order_type,
        order_wait_s=order_wait_s,
        slippage_ticks=slippage_ticks,
        order_retry_times=order_retry_times,
        db_path=db_path,
        sessions=top_sessions,
        contract_pairs=pairs,
        period_short=period_short,
        period_long=period_long,
    )
    if config.mode == "live" and config.live_trading_confirmed:
        _reject_placeholders(config)
    return config


def _read_yaml(path: str | Path) -> object:
    file_path = Path(path)
    if not file_path.is_file():
        raise ConfigError(f"config file not found: {file_path}")
    try:
        import yaml
    except ImportError as exc:
        raise ConfigError("PyYAML is required to read config files. Install PyYAML.") from exc
    try:
        return yaml.safe_load(file_path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ConfigError(f"invalid YAML in {file_path}: {exc}") from exc


def _top_sessions(data: dict[str, object]) -> tuple[SessionsConfig, bool]:
    present = "sessions" in data
    return _sessions(data.get("sessions", None), present), present


def _contract_pairs(
    data: dict[str, object],
    top_sessions: SessionsConfig,
    top_present: bool,
) -> tuple[ContractPair, ...]:
    if "contract_pairs" not in data:
        raise ConfigError("missing contract_pairs")
    raw = data["contract_pairs"]
    if not isinstance(raw, list):
        raise ConfigError("contract_pairs must be a list")
    if not raw:
        raise ConfigError("contract_pairs must not be empty")
    fallback = top_sessions if top_present else SessionsConfig()
    pairs: list[ContractPair] = []
    seen_names: set[str] = set()
    seen_symbols: set[str] = set()
    for index, item in enumerate(raw):
        pair = _one_pair(item, index, fallback)
        if pair.name in seen_names:
            raise ConfigError(f"duplicate contract pair name: {pair.name}")
        seen_names.add(pair.name)
        for symbol in (pair.leading_leg.symbol, pair.trailing_leg.symbol):
            if symbol in seen_symbols:
                raise ConfigError(f"duplicate symbol: {symbol}")
            seen_symbols.add(symbol)
        pairs.append(pair)
    return tuple(pairs)


def _one_pair(item: object, index: int, fallback: SessionsConfig) -> ContractPair:
    prefix = f"contract_pairs[{index}]"
    mapping = _require_mapping(
        item,
        prefix,
        {"name", "leading_leg", "trailing_leg", "price_ratio", "sessions"},
    )
    name = _text(_require_key(mapping, "name", prefix), f"{prefix}.name").strip()
    if name == "":
        raise ConfigError(f"{prefix}.name must be a non-empty string")
    path = f"contract_pairs[{name}]"
    leading = _leg(mapping, "leading_leg", path)
    trailing = _leg(mapping, "trailing_leg", path)
    if leading.symbol == trailing.symbol:
        raise ConfigError(f"{path}.leading_leg.symbol and trailing_leg.symbol must be different")
    ratio = _price_ratio(mapping, path)
    if "sessions" not in mapping:
        sessions = fallback
    else:
        value = mapping["sessions"]
        if value is None:
            raise ConfigError(f"{path}.sessions must not be null")
        sessions = _sessions(value, True)
    return ContractPair(
        name=name,
        leading_leg=leading,
        trailing_leg=trailing,
        price_ratio=ratio,
        sessions=sessions,
    )


def _leg(mapping: dict[str, object], key: str, pair_path: str) -> ContractLeg:
    parent = f"{pair_path}.{key}"
    raw = _require_mapping(
        _require_key(mapping, key, pair_path),
        parent,
        {"symbol", "lots", "fees"},
    )
    symbol = _text(_require_key(raw, "symbol", parent), f"{parent}.symbol").strip()
    if symbol == "":
        raise ConfigError(f"{parent}.symbol must be a non-empty string")
    lots = _lots(_require_key(raw, "lots", parent), f"{parent}.lots")
    fees = _leg_fees(_require_key(raw, "fees", parent), f"{parent}.fees")
    return ContractLeg(symbol=symbol, lots=lots, fees=fees)


def _lots(value: object, path: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(f"{path} must be an integer")
    if value < 1:
        raise ConfigError(f"{path} must be >= 1")
    return value


def _leg_fees(value: object, path: str) -> LegFees:
    data = _require_mapping(
        value,
        path,
        {"mode", "lot_size", "tick_size", "open", "close_today", "close_overnight"},
    )
    mode = _choice(_require_key(data, "mode", path), f"{path}.mode", FEE_MODES)
    lot_size = _positive(_require_key(data, "lot_size", path), f"{path}.lot_size")
    tick_size = _positive(_require_key(data, "tick_size", path), f"{path}.tick_size")
    open_fee = _non_negative(_require_key(data, "open", path), f"{path}.open")
    close_today = _non_negative(_require_key(data, "close_today", path), f"{path}.close_today")
    close_overnight = _non_negative(
        _require_key(data, "close_overnight", path), f"{path}.close_overnight"
    )
    return LegFees(mode, lot_size, tick_size, open_fee, close_today, close_overnight)


def _price_ratio(mapping: dict[str, object], pair_path: str) -> PriceRatio:
    parent = f"{pair_path}.price_ratio"
    data = _require_mapping(
        _require_key(mapping, "price_ratio", pair_path),
        parent,
        {"open_low", "open_high", "close_target", "close_tolerance"},
    )
    open_low = _number(_require_key(data, "open_low", parent), f"{parent}.open_low")
    open_high = _number(_require_key(data, "open_high", parent), f"{parent}.open_high")
    close_target = _number(_require_key(data, "close_target", parent), f"{parent}.close_target")
    close_tolerance = _number(
        _require_key(data, "close_tolerance", parent), f"{parent}.close_tolerance"
    )
    if open_low <= 0:
        raise ConfigError(f"{parent}.open_low must be greater than 0")
    if open_high <= open_low:
        raise ConfigError(f"{parent}.open_high must be greater than open_low")
    if close_target <= 0:
        raise ConfigError(f"{parent}.close_target must be greater than 0")
    if close_tolerance < 0:
        raise ConfigError(f"{parent}.close_tolerance must be >= 0")
    return PriceRatio(open_low, open_high, close_target, close_tolerance)


def _positive(value: object, path: str) -> float:
    number = _number(value, path)
    if number <= 0:
        raise ConfigError(f"{path} must be greater than 0")
    return number


def _non_negative(value: object, path: str) -> float:
    number = _number(value, path)
    if number < 0:
        raise ConfigError(f"{path} must be >= 0")
    return number


def _sessions(value: object, present: bool) -> SessionsConfig:
    if not present:
        return SessionsConfig()
    if value is None:
        raise ConfigError("sessions must not be null")
    try:
        return SessionsConfig.model_validate(value)
    except ValidationError as exc:
        parts: list[str] = []
        for err in exc.errors():
            loc = ".".join(str(part) for part in err["loc"])
            msg = str(err["msg"])
            parts.append(f"{loc}: {msg}" if loc else msg)
        detail = "; ".join(parts) if parts else str(exc)
        raise ConfigError(f"sessions: {detail}") from exc


def _auth(value: object) -> TqAuthConfig:
    data = _require_mapping(value, "tqsdk", {"user", "password"})
    return TqAuthConfig(
        user=_text(_require_key(data, "user", "tqsdk"), "tqsdk.user"),
        password=_text(_require_key(data, "password", "tqsdk"), "tqsdk.password"),
    )


def _broker(value: object) -> BrokerConfig:
    data = _require_mapping(value, "broker", {"broker_id", "account_id", "password"})
    return BrokerConfig(
        broker_id=_text(_require_key(data, "broker_id", "broker"), "broker.broker_id"),
        account_id=_text(_require_key(data, "account_id", "broker"), "broker.account_id"),
        password=_text(_require_key(data, "password", "broker"), "broker.password"),
    )


def _reject_placeholders(config: Config) -> None:
    fields = {
        "tqsdk.user": config.tqsdk.user,
        "tqsdk.password": config.tqsdk.password,
        "broker.broker_id": config.broker.broker_id,
        "broker.account_id": config.broker.account_id,
        "broker.password": config.broker.password,
    }
    for name, value in fields.items():
        upper = value.upper()
        if any(marker in upper for marker in _PLACEHOLDER_MARKERS):
            raise ConfigError(
                f"{name} still looks like a placeholder; refusing to arm live trading"
            )


def _require_mapping(value: object, path: str, allowed: set[str]) -> dict[str, object]:
    if not isinstance(value, dict):
        raise ConfigError(f"{path} must be a mapping")
    unknown = sorted(str(key) for key in value if key not in allowed)
    if unknown:
        raise ConfigError(f"{path} has unknown keys: {', '.join(unknown)}")
    return value


def _section(mapping: dict[str, object], name: str, allowed: set[str]) -> dict[str, object]:
    if name not in mapping:
        return {}
    value = mapping[name]
    if value is None:
        raise ConfigError(f"{name} must not be null")
    return _require_mapping(value, name, allowed)


def _require_key(mapping: dict[str, object], key: str, parent: str) -> object:
    if key not in mapping:
        prefix = f"{parent}." if parent else ""
        raise ConfigError(f"missing {prefix}{key}")
    value = mapping[key]
    if value is None:
        prefix = f"{parent}." if parent else ""
        raise ConfigError(f"{prefix}{key} must not be null")
    return value


def _optional(mapping: dict[str, object], key: str, default: object, path: str) -> object:
    if key not in mapping:
        return default
    value = mapping[key]
    if value is None:
        raise ConfigError(f"{path} must not be null")
    return value


def _text(value: object, path: str) -> str:
    if not isinstance(value, str) or value.strip() == "":
        raise ConfigError(f"{path} must be a non-empty string")
    return value


def _bool(value: object, path: str) -> bool:
    if not isinstance(value, bool):
        raise ConfigError(f"{path} must be true or false")
    return value


def _choice(value: object, path: str, choices: tuple[str, ...]) -> str:
    if value not in choices:
        allowed = ", ".join(choices)
        raise ConfigError(f"{path} must be one of: {allowed}")
    return str(value)


def _period(value: object, path: str) -> int:
    number = _integer(value, path)
    if number < 1:
        raise ConfigError(f"{path} must be >= 1")
    return number


def _integer(value: object, path: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(f"{path} must be an integer")
    return value


def _number(value: object, path: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigError(f"{path} must be a number")
    number = float(value)
    if not math.isfinite(number):
        raise ConfigError(f"{path} must be finite")
    return number
