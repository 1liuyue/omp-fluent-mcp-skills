"""Environment, adapter inventory, and Environment gate evidence checkers."""
from __future__ import annotations

import re
from collections.abc import Callable
from datetime import datetime
from typing import Any

from gate_table import (
    ADAPTER_CAPABILITIES,
    ADAPTER_KEYS,
    ENVIRONMENT_KEYS,
    INVENTORY_KINDS,
    PROFILE_KEYS,
)
from .numbers import _is_int

_IMPORT_NAME = re.compile(r"[a-z_][a-z0-9_]*(\.[a-z_][a-z0-9_]*)+")


def _is_import_name(value: str) -> bool:
    """True when a string names an import or module instead of a probed capability."""
    token = value.strip()
    return bool(
        re.match(r"(?i)^(import|from)\b", token)
        or re.search(r"(?i)\bimport\b", token)
        or _IMPORT_NAME.fullmatch(token)
    )


class EnvironmentCheck:
    """Validate run.json.environment, run.json.adapters, and Environment PASS rules."""

    def __init__(
        self,
        *,
        add: Callable[[str, str, str], None],
        need_keys: Callable[[dict[str, Any], tuple[str, ...], str], None],
        need_str: Callable[..., str | None],
        need_utc: Callable[[dict[str, Any], str, str], datetime | None],
        nullable_str: Callable[[dict[str, Any], str, str], str | None],
        strings: Callable[[Any, str, str], list[str]],
        relative_file: Callable[[Any, str, str], Any],
    ) -> None:
        self.add = add
        self._need_keys = need_keys
        self._need_str = need_str
        self._need_utc = need_utc
        self._nullable_str = nullable_str
        self._strings = strings
        self._relative_file = relative_file

    def validate_environment(self, value: Any) -> None:
        location = "run.json.environment"
        if not isinstance(value, dict):
            self.add("schema.type", location, "'environment' must be an object")
            return
        self._need_keys(value, ENVIRONMENT_KEYS, location)
        solver = value.get("solver")
        if isinstance(solver, dict):
            for key in ("product_version", "service_pack", "build_id"):
                self._nullable_str(solver, key, f"{location}.solver")
        else:
            self.add("schema.type", f"{location}.solver", "solver must be an object")
        client = value.get("client")
        if isinstance(client, dict):
            self._nullable_str(client, "name", f"{location}.client")
            self._nullable_str(client, "version", f"{location}.client")
        else:
            self.add("schema.type", f"{location}.client", "client must be an object")
        compatibility = value.get("compatibility")
        if isinstance(compatibility, dict):
            for key in ("verdict", "official_support", "runtime_compatibility", "runtime_line"):
                self._nullable_str(compatibility, key, f"{location}.compatibility")
            mutations = compatibility.get("mutations_allowed")
            if "mutations_allowed" not in compatibility:
                self.add(
                    "schema.missing-key",
                    f"{location}.compatibility",
                    "missing required key 'mutations_allowed'",
                )
            elif mutations is not None and not isinstance(mutations, bool):
                self.add(
                    "schema.type",
                    f"{location}.compatibility",
                    "mutations_allowed must be a boolean or null",
                )
        else:
            self.add("schema.type", f"{location}.compatibility", "compatibility must be an object")
        profile = value.get("profile")
        if isinstance(profile, dict):
            self._need_keys(profile, PROFILE_KEYS, f"{location}.profile")
            profile_id = self._nullable_str(profile, "id", f"{location}.profile")
            fingerprint = self._nullable_str(profile, "fingerprint", f"{location}.profile")
            if fingerprint is not None and not re.fullmatch(r"[0-9a-fA-F]{64}", fingerprint):
                self.add(
                    "schema.type",
                    f"{location}.profile",
                    "'fingerprint' must be 64 hex characters or null "
                    "(the pinned profile's fingerprint.profile value)",
                )
            if (profile_id is None) != (fingerprint is None):
                self.add(
                    "profile.fingerprint",
                    f"{location}.profile",
                    "record profile.id and the profile fingerprint together for a "
                    "pinned profile route, or leave both null",
                )
            runtime_line = (
                compatibility.get("runtime_line") if isinstance(compatibility, dict) else None
            )
            if isinstance(runtime_line, str) and "profile" in runtime_line.lower():
                if profile_id is None or fingerprint is None:
                    self.add(
                        "profile.fingerprint",
                        f"{location}.profile",
                        "a profile route must record profile.id and the profile fingerprint",
                    )
        else:
            self.add("schema.type", f"{location}.profile", "profile must be an object")

        schema_version = value.get("schema_version")
        if "schema_version" in value and schema_version is not None and not isinstance(schema_version, str):
            self.add(
                "schema.type",
                location,
                "environment schema_version must be a string or null (null = UNKNOWN)",
            )
        service_pack = value.get("schema_service_pack")
        if "schema_service_pack" in value and service_pack is not None and (
            not _is_int(service_pack) or service_pack < 0
        ):
            self.add(
                "schema.type",
                location,
                "schema_service_pack must be a non-negative integer or null (null = UNKNOWN)",
            )
        for key in ("schema_service_pack_source", "schema_service_pack_evidence"):
            self._nullable_str(value, key, location)
        if service_pack is not None:
            for key in ("schema_service_pack_source", "schema_service_pack_evidence"):
                provenance = value.get(key)
                if not isinstance(provenance, str) or not provenance.strip():
                    self.add(
                        "environment.provenance",
                        location,
                        f"a known schema_service_pack requires non-empty {key}",
                    )

        for key in ("session_evidence", "license_evidence"):
            raw = value.get(key)
            if raw is not None:
                self._relative_file(raw, location, key)

    def validate_adapters(self, value: Any, *, created: datetime | None) -> tuple[bool, bool]:
        location = "run.json.adapters"
        if not isinstance(value, list) or not value:
            self.add("schema.type", location, "'adapters' must be a non-empty list")
            return False, False
        seen: set[str] = set()
        adapter_inventory = False
        has_live_adapter = False
        for index, entry in enumerate(value):
            item = f"{location}[{index}]"
            if not isinstance(entry, dict):
                self.add("schema.type", item, "adapter must be an object")
                continue
            self._need_keys(entry, ADAPTER_KEYS, item)
            adapter_id = self._need_str(entry, "id", item)
            if adapter_id is not None:
                if adapter_id in seen:
                    self.add("schema.duplicate", item, f"duplicate adapter id {adapter_id!r}")
                seen.add(adapter_id)
            capability = entry.get("capability")
            if capability not in ADAPTER_CAPABILITIES:
                self.add(
                    "schema.enum",
                    item,
                    f"capability must be one of {sorted(ADAPTER_CAPABILITIES)}",
                )
            route = self._need_str(entry, "route", item)
            inventory_kind = entry.get("inventory_kind")
            if inventory_kind not in INVENTORY_KINDS:
                self.add(
                    "schema.enum",
                    item,
                    f"inventory_kind must be one of {sorted(INVENTORY_KINDS)}",
                )
            elif inventory_kind != "offline-reader":
                has_live_adapter = True
            if (
                isinstance(route, str)
                and "mcp" in route.lower()
                and inventory_kind != "mcp-tools-list"
            ):
                self.add(
                    "environment.inventory",
                    item,
                    "an MCP route must record inventory_kind 'mcp-tools-list' "
                    "taken from the live tools/list",
                )
            inventory_stamp = self._need_utc(entry, "inventory_utc", item)
            if (
                inventory_stamp is not None
                and created is not None
                and inventory_stamp < created
            ):
                self.add(
                    "time.order",
                    item,
                    "inventory_utc predates run.json created_utc; stale inventory",
                )
            names_value = entry.get("inventory_names")
            names = self._strings(names_value, item, "inventory_names")
            if isinstance(names_value, list) and not names:
                self.add("environment.inventory", item, "inventory_names must be non-empty")
            if names and all(_is_import_name(name) for name in names):
                self.add(
                    "environment.inventory",
                    item,
                    "an import name is not an inventory; record the tools or "
                    "capabilities actually probed",
                )
            if names:
                adapter_inventory = True
            self._relative_file(entry.get("probe_evidence"), item, "probe_evidence")
            if "inventory_sha256" in entry:
                digest = entry["inventory_sha256"]
                if digest is not None and (
                    not isinstance(digest, str)
                    or not re.fullmatch(r"[0-9a-fA-F]{64}", digest)
                ):
                    self.add(
                        "schema.type",
                        item,
                        "inventory_sha256 must be 64 hex characters or null",
                    )
            self._nullable_str(entry, "server_id", item)
            self._nullable_str(entry, "server_version", item)
        return adapter_inventory, has_live_adapter

    def check_environment_pass(
        self,
        item: str,
        *,
        run: dict[str, Any],
        adapter_inventory: bool,
        has_live_adapter: bool,
        is_live_mode: bool,
    ) -> None:
        environment = run.get("environment")
        compatibility = environment.get("compatibility") if isinstance(environment, dict) else None
        if not isinstance(compatibility, dict):
            self.add("gate.environment", item, "Environment PASS needs a compatibility block")
            return
        for key in ("verdict", "official_support", "runtime_compatibility", "runtime_line"):
            if not isinstance(compatibility.get(key), str) or not compatibility[key].strip():
                self.add(
                    "gate.environment",
                    item,
                    f"Environment PASS leaves compatibility.{key} unknown",
                )
        if not adapter_inventory:
            self.add(
                "gate.environment",
                item,
                "Environment PASS needs an adapter with a non-empty inventory record",
            )
        if isinstance(environment, dict):
            if has_live_adapter or is_live_mode:
                for key in ("session_evidence", "license_evidence"):
                    value = environment.get(key)
                    if not isinstance(value, str) or not value.strip():
                        self.add(
                            "gate.environment",
                            item,
                            f"a live adapter route or solving mode needs recorded "
                            f"session and license evidence; {key} is missing",
                        )
            else:
                for key in ("session_evidence", "license_evidence"):
                    if environment.get(key) is not None:
                        self.add(
                            "environment.evidence",
                            item,
                            f"only an all-offline, non-solving route has no session or "
                            f"license checkout to prove; {key} must stay null, "
                            f"never fabricated",
                        )
