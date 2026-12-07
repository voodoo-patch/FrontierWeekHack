import hashlib
import json
from typing import Annotated, Literal

from pydantic import Field

from .snapshot import SHA, CheckKind, DemoSnapshot, WireModel


DecisionCode = Annotated[str, Field(pattern=r"^[a-z0-9_-]{1,80}$")]


class Recommendation(WireModel):
    assessed_sha: SHA
    assessed_base: SHA
    evidence_digest: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    policy_outcome: Literal["eligible", "blocked", "needs human review"]
    policy_reason: DecisionCode
    policy_version: DecisionCode
    contract_check: DecisionCode
    check_kind: CheckKind = "npm"
    trace_id: Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
    agent_error: DecisionCode | None
    review_topic: Literal["optional_null_compatibility"] | None = None


def digest(data):
    payload = json.dumps(data, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode()).hexdigest()


def evidence_digest(snap: DemoSnapshot):
    return digest(snap.model_dump(mode="json"))
