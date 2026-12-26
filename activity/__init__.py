"""Activity tracking — per-kid per-category screen time, hardware-agnostic.

The public surface:
    classify(hostname) -> str | None     # domain -> category
    ActivityObservation                  # dataclass a connector emits
    ActivityConnector                    # Protocol any data source implements
    NullConnector                        # no-op for tests / no-hardware envs
    aggregate_minutes(...)               # sum seconds from category_activity
    divided_attention_now(...)           # is a kid using 2+ categories at once?
    evaluate_thresholds(...)             # decide nudge / hard-stop

Everything here is pure Python + SQLite. No Firewalla, no network, no async.
Specific data sources (Firewalla Purple/Gold/Gold Pro, MSP, DNS tail, SNI
sniff) live in *_connector.py siblings and plug into the same protocol.
"""

from .category_map import (  # noqa: F401
    CATEGORY_GROUPS,
    CATEGORY_MAP,
    classify,
)
from .connectors import (  # noqa: F401
    ActivityConnector,
    ActivityObservation,
    NullConnector,
)
from .aggregator import (  # noqa: F401
    aggregate_minutes,
    current_session_minutes,
    divided_attention_now,
    member_total_minutes,
    record_batch,
    record_observation,
)
from .thresholds import (  # noqa: F401
    DividedAttentionEpisode,
    DividedAttentionStep,
    ThresholdAction,
    ThresholdDecision,
    cap_minutes,
    divided_attention_decision,
    divided_attention_step,
    evaluate_thresholds,
)
from .dispatcher import (  # noqa: F401
    ActionCallable,
    dispatch_decisions,
)

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS category_activity (
    minute_bucket INTEGER NOT NULL,
    mac TEXT NOT NULL,
    category TEXT NOT NULL,
    seconds INTEGER NOT NULL DEFAULT 60,
    bytes_in INTEGER DEFAULT 0,
    bytes_out INTEGER DEFAULT 0,
    source TEXT,
    PRIMARY KEY (minute_bucket, mac, category)
);
CREATE INDEX IF NOT EXISTS idx_catact_mac_bucket ON category_activity(mac, minute_bucket);
CREATE INDEX IF NOT EXISTS idx_catact_cat_bucket ON category_activity(category, minute_bucket);
"""
