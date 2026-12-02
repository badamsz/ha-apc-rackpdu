"""Constants for the APC Rack PDU integration."""

from datetime import timedelta

DOMAIN = "apc_rackpdu"

CONF_PROTOCOL = "protocol"
CONF_SCAN_INTERVAL = "scan_interval"
CONF_TIMEOUT = "timeout"
CONF_KEEP_SESSION = "keep_session"

DEFAULT_USERNAME = "device"
DEFAULT_SCAN_INTERVAL = 60  # seconds; each poll is a full SSH login on a 2009-era card
MIN_SCAN_INTERVAL = 15
# A 2009-era AP7901 takes ~17 s for the SSH key exchange alone.
DEFAULT_TIMEOUT = 45

# Re-read load thresholds every N polls (they rarely change).
THRESHOLD_EVERY_N_POLLS = 30
# After a reboot command, check back once the outlet should be on again.
REBOOT_REFRESH_DELAY = timedelta(seconds=15)

SERVICE_RENAME_OUTLET = "rename_outlet"
ATTR_OUTLET_NAME = "outlet_name"
# Consecutive failed polls to ride out (keeping last state) before going unavailable.
MAX_TOLERATED_FAILURES = 2

# A successful config-flow login is handed to setup if it is this recent, so
# adding a PDU logs in once instead of twice (the card is slow and single-session).
VALIDATED_CLIENT_MAX_AGE = 120

# "Release console session" hands the PDU's console back for this long.
RELEASE_CONSOLE_SECONDS = 600
