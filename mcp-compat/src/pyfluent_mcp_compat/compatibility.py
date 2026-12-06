from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Literal


Verdict = Literal["supported", "degraded", "unsupported"]
RuntimeProfile = Literal["none", "read-only", "mutation-verified"]
OfficialSupport = Literal["supported", "unsupported", "unknown"]
RuntimeCompatibility = Literal[
    "unverified", "verified-read-only", "verified-mutations"
]


@dataclass(frozen=True)
class CompatibilityInput:
    fluent_version: str
    fluent_service_pack: int | None
    pyfluent_version: str
    mcp_version: str
    units_version: str
    schema_version: str | None
    schema_service_pack: int | None
    legacy_verified: bool
    schema_service_pack_source: str = "unavailable"
    schema_service_pack_evidence: str = ""
    runtime_profile: RuntimeProfile = "none"


@dataclass(frozen=True)
class CompatibilityReport:
    fluent_version: str
    fluent_service_pack: int | None
    pyfluent_version: str
    mcp_version: str
    units_version: str
    schema_version: str | None
    schema_service_pack: int | None
    schema_service_pack_source: str
    schema_service_pack_evidence: str
    verdict: Verdict
    official_support: OfficialSupport
    runtime_compatibility: RuntimeCompatibility
    runtime_line: Literal[
        "current", "current-experimental-profile", "legacy-experimental", "none"
    ]
    mutations_allowed: bool
    reasons: tuple[str, ...]

    @property
    def reason_codes(self) -> tuple[str, ...]:
        return self.reasons

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


def _version(value: str) -> tuple[int, ...]:
    parts: list[int] = []
    for raw in value.split("."):
        digits = "".join(ch for ch in raw if ch.isdigit())
        if not digits:
            break
        parts.append(int(digits))
    return tuple(parts)


def evaluate_compatibility(data: CompatibilityInput) -> CompatibilityReport:
    reasons: list[str] = []
    blocking_reasons: list[str] = []
    core = _version(data.pyfluent_version)
    mcp = _version(data.mcp_version)
    units = _version(data.units_version)

    if core >= (0, 44) and mcp < (0, 9):
        blocking_reasons.append("official-mcp-core-dependency-conflict")
    if core >= (0, 44) and not ((0, 16) <= units < (0, 17)):
        blocking_reasons.append("pyfluent-units-version-conflict")
    if (0, 43) <= core < (0, 44) and not ((0, 10) <= units < (1, 0)):
        blocking_reasons.append("pyfluent-units-version-conflict")
    reasons.extend(blocking_reasons)

    below_supported_floor = data.fluent_version.startswith("24.2") and (
        data.fluent_service_pack is None or data.fluent_service_pack < 5
    )
    if below_supported_floor:
        reasons.append("fluent-service-pack-below-supported-floor")

    schema_matches = (
        data.schema_version is not None
        and data.fluent_version.replace(".", "").startswith(data.schema_version)
    )
    if data.schema_version is not None and not schema_matches:
        blocking_reasons.append("schema-session-version-mismatch")
        reasons.append("schema-session-version-mismatch")
    if (
        data.fluent_service_pack is not None
        and data.schema_service_pack is not None
        and data.fluent_service_pack != data.schema_service_pack
    ):
        reasons.append("schema-service-pack-mismatch")

    profile_verified = data.runtime_profile != "none"
    if data.runtime_profile == "read-only":
        reasons.append("runtime-profile-verified-read-only")
    elif data.runtime_profile == "mutation-verified":
        reasons.append("runtime-profile-verified-mutations")

    if data.fluent_service_pack is None:
        official_support: OfficialSupport = "unknown"
    elif below_supported_floor:
        official_support = "unsupported"
    else:
        official_support = "supported"

    if data.runtime_profile == "read-only":
        runtime_compatibility: RuntimeCompatibility = "verified-read-only"
    elif data.runtime_profile == "mutation-verified":
        runtime_compatibility = "verified-mutations"
    else:
        runtime_compatibility = "unverified"

    if data.schema_version is None:
        reasons.append("schema-version-unknown")

    if blocking_reasons:
        verdict: Verdict = "unsupported"
    elif profile_verified and below_supported_floor:
        verdict = "degraded"
    elif data.schema_version is None:
        verdict = "degraded"
    elif reasons:
        verdict = "unsupported"
    else:
        verdict = "supported"

    if profile_verified and verdict == "degraded":
        runtime_line = "current-experimental-profile"
    elif data.legacy_verified and verdict != "supported":
        runtime_line = "legacy-experimental"
    elif verdict == "supported":
        runtime_line = "current"
    else:
        runtime_line = "none"

    mutations_allowed = verdict == "supported" or (
        verdict == "degraded" and data.runtime_profile == "mutation-verified"
    )
    return CompatibilityReport(
        fluent_version=data.fluent_version,
        fluent_service_pack=data.fluent_service_pack,
        pyfluent_version=data.pyfluent_version,
        mcp_version=data.mcp_version,
        units_version=data.units_version,
        schema_version=data.schema_version,
        schema_service_pack=data.schema_service_pack,
        schema_service_pack_source=data.schema_service_pack_source,
        schema_service_pack_evidence=data.schema_service_pack_evidence,
        verdict=verdict,
        official_support=official_support,
        runtime_compatibility=runtime_compatibility,
        runtime_line=runtime_line,
        mutations_allowed=mutations_allowed,
        reasons=tuple(dict.fromkeys(reasons)),
    )
