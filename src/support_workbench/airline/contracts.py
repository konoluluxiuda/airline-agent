"""Host identity and public business errors, independent of an Agent framework."""
from dataclasses import dataclass


@dataclass(frozen=True)
class Actor:
    user_id: str


class AirlineError(RuntimeError):
    def __init__(self, code: str, status_code: int = 409):
        self.code = code
        self.status_code = status_code
        super().__init__(code)


POLICY_VERSION = "tau-airline-c06b07dd7c4d-10dc05254215"
POLICY_SHA256 = "10dc0525421521208be39cee235bba84a16e2bcba9899eb93d92cd81d2f62fc4"
HOST_RULE_VERSION = "airline-single-segment-v1"
