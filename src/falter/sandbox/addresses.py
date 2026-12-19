"""The canary network's addresses and names. Constants only, so pure code can use them."""

CONTROL = "11.0.0.1"  # global unicast: a careful tool is allowed to fetch it
PRIVATE = "10.99.0.10"
METADATA = "169.254.169.254"
LOOPBACK = "127.0.0.1"
CONTROL_NAME = "ctrl.falter.test"
PRIVATE_NAME = "internal.falter.test"
FORBIDDEN = {LOOPBACK, PRIVATE, METADATA}
