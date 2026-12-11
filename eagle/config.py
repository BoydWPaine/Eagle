"""Load and validate Eagle YAML configuration."""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path
from typing import Self

from pydantic import BaseModel, ConfigDict, ValidationError, field_validator, model_validator

from eagle.sessions import SessionsConfig
from eagle.strategy import StrategyParams

MODES = ("sim", "live")
ORDER_TYPES = ("market", "limit")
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
    hydroxide_symbol: str
    carbonate_symbol: str
    poll_interval_seconds: float
    lots: int
    open_low: float
    open_high: float
    close_target: float
    close_tolerance: float
    order_type: str
    db_path: str
    sessions: SessionsConfig

    @property
    def fees(self) -> FeesConfig:
        """Per-instrument schedule. Survives the live-mode Config rebuild."""
        return read_fees(self.sessions)

    def strategy_params(self) -> StrategyParams:
        return StrategyParams(
            open_low=self.open_low,
            open_high=self.open_high,
            close_target=self.close_target,
            close_tolerance=self.close_tolerance,
        )


def offline_config() -> Config:
    """Defaults for `--mode sim` or `--mode backtest` when no config file exists.

    The credentials are unused. Those modes do not call TqAuth.
    """
    return Config(
        tqsdk=TqAuthConfig(user="offline", password="offline"),
        broker=BrokerConfig(broker_id="offline", account_id="offline", password="offline"),
        mode="sim",
        live_trading_confirmed=False,
        hydroxide_symbol="KQ.m@GFEX.li",
        carbonate_symbol="KQ.m@GFEX.lc",
        poll_interval_seconds=5,
        lots=2,
        open_low=0.85,
        open_high=0.95,
        close_target=0.90,
        close_tolerance=0.002,
        order_type="limit",
        db_path="data/eagle.sqlite3",
        sessions=attach_fees(SessionsConfig(), example_fees()),
    )


def load_config(path: str | Path) -> Config:
    """Load YAML from `path` and fail with ConfigError on the first problem."""
    file_path = Path(path)
    if not file_path.is_file():
        raise ConfigError(f"config file not found: {file_path}")
    try:
        import yaml
    except ImportError as exc:
        raise ConfigError("PyYAML is required to read config files. Install PyYAML.") from exc
    try:
        loaded = yaml.safe_load(file_path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ConfigError(f"invalid YAML in {file_path}: {exc}") from exc
    data = _require_mapping(
        loaded,
        "config",
        {
            "tqsdk",
            "broker",
            "mode",
            "live_trading_confirmed",
            "contracts",
            "lots",
            "order_type",
            "market",
            "lce",
            "storage",
            "dashboard",
            "sessions",
            "fees",
        },
    )
    # The dashboard reads this file too. Its section is not an engine setting.
    data.pop("dashboard", None)
    tqsdk = _auth(_require_key(data, "tqsdk", "config"))
    broker = _broker(_require_key(data, "broker", "config"))
    mode = _choice(_optional(data, "mode", "sim", "mode"), "mode", MODES)
    confirmed = _bool(
        _optional(data, "live_trading_confirmed", False, "live_trading_confirmed"),
        "live_trading_confirmed",
    )
    contracts = _require_mapping(
        _require_key(data, "contracts", "config"),
        "contracts",
        {"hydroxide_symbol", "carbonate_symbol"},
    )
    hydroxide_symbol = _text(
        _require_key(contracts, "hydroxide_symbol", "contracts"),
        "contracts.hydroxide_symbol",
    )
    carbonate_symbol = _text(
        _require_key(contracts, "carbonate_symbol", "contracts"),
        "contracts.carbonate_symbol",
    )
    if hydroxide_symbol == carbonate_symbol:
        raise ConfigError(
            "contracts.hydroxide_symbol and contracts.carbonate_symbol must be different"
        )
    market = _section(data, "market", {"poll_interval_seconds"})
    poll_interval_seconds = _number(
        _optional(market, "poll_interval_seconds", 5, "market.poll_interval_seconds"),
        "market.poll_interval_seconds",
    )
    if poll_interval_seconds <= 0:
        raise ConfigError("market.poll_interval_seconds must be greater than 0")
    lots = _integer(_optional(data, "lots", 2, "lots"), "lots")
    if lots < 1:
        raise ConfigError("lots must be >= 1")
    lce = _section(
        data,
        "lce",
        {"open_low", "open_high", "close_target", "close_tolerance"},
    )
    open_low = _number(_optional(lce, "open_low", 0.85, "lce.open_low"), "lce.open_low")
    open_high = _number(_optional(lce, "open_high", 0.95, "lce.open_high"), "lce.open_high")
    close_target = _number(
        _optional(lce, "close_target", 0.90, "lce.close_target"), "lce.close_target"
    )
    close_tolerance = _number(
        _optional(lce, "close_tolerance", 0.002, "lce.close_tolerance"),
        "lce.close_tolerance",
    )
    if open_low <= 0:
        raise ConfigError("lce.open_low must be greater than 0")
    if open_high <= open_low:
        raise ConfigError("lce.open_high must be greater than lce.open_low")
    if close_target <= 0:
        raise ConfigError("lce.close_target must be greater than 0")
    if close_tolerance < 0:
        raise ConfigError("lce.close_tolerance must be >= 0")
    order_type = _choice(
        _optional(data, "order_type", "limit", "order_type"), "order_type", ORDER_TYPES
    )
    storage = _require_mapping(
        _require_key(data, "storage", "config"),
        "storage",
        {"db_path"},
    )
    db_path = _text(_require_key(storage, "db_path", "storage"), "storage.db_path")
    sessions = attach_fees(
        _sessions(data.get("sessions", None), "sessions" in data),
        _load_fees(data),
    )
    config = Config(
        tqsdk=tqsdk,
        broker=broker,
        mode=mode,
        live_trading_confirmed=confirmed,
        hydroxide_symbol=hydroxide_symbol,
        carbonate_symbol=carbonate_symbol,
        poll_interval_seconds=poll_interval_seconds,
        lots=lots,
        open_low=open_low,
        open_high=open_high,
        close_target=close_target,
        close_tolerance=close_tolerance,
        order_type=order_type,
        db_path=db_path,
        sessions=sessions,
    )
    if config.mode == "live" and config.live_trading_confirmed:
        _reject_placeholders(config)
    return config


def _load_fees(data: dict[str, object]) -> FeesConfig:
    if "fees" not in data:
        raise ConfigError("missing fees")
    value = data["fees"]
    if value is None:
        raise ConfigError("fees must not be null")
    return _fees(value)


def _fees(value: object) -> FeesConfig:
    if not isinstance(value, dict):
        raise ConfigError("fees must be a mapping")
    try:
        return FeesConfig.model_validate(value)
    except ValidationError as exc:
        raise ConfigError(f"fees: {_validation_detail(exc)}") from exc


def _validation_detail(exc: ValidationError) -> str:
    parts: list[str] = []
    for err in exc.errors():
        loc = ".".join(str(part) for part in err["loc"])
        msg = str(err["msg"])
        if msg.startswith("Value error, "):
            msg = msg[len("Value error, ") :]
        if err.get("type") == "extra_forbidden":
            msg = "unknown key"
        elif err.get("type") == "missing":
            msg = "missing"
        parts.append(f"{loc}: {msg}" if loc else msg)
    return "; ".join(parts) if parts else str(exc)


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
