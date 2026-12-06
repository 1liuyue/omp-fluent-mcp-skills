"""Independently check conservation values and match them to saved tool receipts."""
from collections.abc import Callable
from pathlib import Path
from typing import Any

from gate_table import (
    CONSERVATION_EVIDENCE_ACCURACY, CONSERVATION_PASS_ACCURACY, DENOMINATOR_MODES,
    FLUX_ACCURACY, OPERATORS,
)
from .numbers import _criterion_matches, _is_number, _numbers_close


class ConservationCheck:
    def __init__(
        self, *, add: Callable[[str, str, str], None],
        relative_file: Callable[[Any, str, str], Path | None],
        load_json: Callable[[str], Any], strings: Callable[[Any, str, str], list[str]],
    ) -> None:
        self.add, self._relative_file = add, relative_file
        self._load_json_rel, self._strings = load_json, strings

    @staticmethod
    def _expected_denominator(mode: str, values: list[float]) -> float | None:
        """Recompute a non-reference denominator from signed surface values.

        ``reference`` is an external scale and returns ``None`` here. An empty
        matching set also returns ``None`` so a supplied value cannot stand in
        for a sum the surfaces do not contain.
        """
        if mode == "total-inflow":
            terms = [value for value in values if value > 0.0]
            return sum(terms) if terms else None
        if mode == "total-outflow":
            terms = [abs(value) for value in values if value < 0.0]
            return sum(terms) if terms else None
        if mode == "gross-flow":
            terms = [abs(value) for value in values if value != 0.0]
            return sum(terms) if terms else None
        if mode == "smallest-boundary":
            terms = [abs(value) for value in values if value != 0.0]
            return min(terms) if terms else None
        return None

    def _check_flux_receipts(self, item: str, accuracy: Any, surfaces: Any) -> None:
        """A conservation label is a receipt match, not a handwritten string."""
        if accuracy not in CONSERVATION_EVIDENCE_ACCURACY or not isinstance(surfaces, list):
            return
        for surface in surfaces:
            if not isinstance(surface, dict):
                continue
            name = surface.get("name")
            value = surface.get("value")
            if not isinstance(name, str) or not name.strip() or not _is_number(value):
                continue
            source = surface.get("source")
            if not isinstance(source, str) or not source.strip():
                self.add(
                    "conservation.receipt",
                    item,
                    f"surface {name!r} needs source pointing at the tool receipt",
                )
                continue
            if self._relative_file(source, item, f"flux receipt for {name}") is None:
                continue
            receipt = self._load_json_rel(source)
            if not isinstance(receipt, dict):
                self.add(
                    "conservation.receipt",
                    item,
                    f"flux receipt for {name!r} must be a JSON object",
                )
                continue
            if accuracy == "flux-report":
                self._match_flux_report_receipt(item, name, float(value), receipt)
            elif accuracy == "surface-integral":
                self._match_surface_integral_receipt(item, name, float(value), receipt)
            else:
                self._match_dpf_flux_receipt(item, name, float(value), receipt)

    def _match_flux_report_receipt(
        self, item: str, name: str, value: float, receipt: dict[str, Any]
    ) -> None:
        if receipt.get("status") != "ok":
            self.add(
                "conservation.receipt",
                item,
                f"flux-report receipt for {name!r} must have status ok",
            )
        if receipt.get("accuracy") != "flux-report":
            self.add(
                "conservation.receipt",
                item,
                f"flux-report receipt for {name!r} must record accuracy flux-report",
            )
        allowed_flux_cmds = {
            "results/report/fluxes/mass_flow",
            "results/report/fluxes/heat_transfer",
            "results/report/fluxes/heat_transfer_sensible",
            "results/report/fluxes/radiation_heat_transfer",
            "results/report/fluxes/electric_current",
        }
        if receipt.get("command") not in allowed_flux_cmds:
            self.add(
                "conservation.receipt",
                item,
                f"flux-report receipt for {name!r} must record a supported flux report command",
            )
        rows: list[float] = []
        for entry in receipt.get("values") or []:
            if (
                isinstance(entry, dict)
                and entry.get("surface") == name
                and _is_number(entry.get("value"))
            ):
                rows.append(float(entry["value"]))
        if not rows:
            self.add(
                "conservation.receipt",
                item,
                f"flux-report receipt has no value row for {name!r}",
            )
        elif not any(_numbers_close(row, value) for row in rows):
            self.add(
                "conservation.receipt",
                item,
                f"surface {name!r} value does not match the flux-report receipt",
            )

    def _match_surface_integral_receipt(
        self, item: str, name: str, value: float, receipt: dict[str, Any]
    ) -> None:
        """A surface-integral receipt supports EVIDENCE-COMPLETE only."""
        if receipt.get("status") != "ok" or receipt.get("tool") != "compute_surface_integral":
            self.add(
                "conservation.receipt",
                item,
                f"surface-integral receipt for {name!r} must be a status ok "
                "compute_surface_integral response",
            )
            return
        rows: list[float] = []
        for entry in receipt.get("values") or []:
            if (
                isinstance(entry, dict)
                and entry.get("surface") == name
                and _is_number(entry.get("value"))
            ):
                rows.append(float(entry["value"]))
        if not rows:
            self.add(
                "conservation.receipt",
                item,
                f"surface-integral receipt has no value row for {name!r}",
            )
        elif not any(_numbers_close(row, value) for row in rows):
            self.add(
                "conservation.receipt",
                item,
                f"surface {name!r} value does not match the surface-integral receipt",
            )
    def _match_dpf_flux_receipt(
        self, item: str, name: str, value: float, receipt: dict[str, Any]
    ) -> None:
        flux = receipt.get("flux")
        if (
            receipt.get("status") != "ok"
            or receipt.get("tool") != "dpf_probe_results"
            or receipt.get("quantity") != "surface-flux"
            or not isinstance(flux, dict)
            or flux.get("operator") != "result.mass_flow_rate"
            or flux.get("surface") != name
        ):
            self.add(
                "conservation.receipt",
                item,
                f"dpf receipt for {name!r} must be a dpf_probe_results surface-flux "
                "of that zone via result.mass_flow_rate",
            )
            return
        total = flux.get("total_kg_s")
        if not _is_number(total) or not _numbers_close(float(total), value):
            self.add(
                "conservation.receipt",
                item,
                f"surface {name!r} value does not match flux.total_kg_s",
            )

    def check(
        self, item: str, evidence: list[str], raw_criterion_ids: Any, *, signed: bool,
        criteria: dict[str, Any], hint: str | None, normalize: Callable[[str], str],
    ) -> None:
        """Recompute the signed balance and evaluate its linked run criterion.

        ``signed=False`` is the machine-only EVIDENCE-COMPLETE route: a
        surface-integral receipt with an explicit precision disclosure is
        accepted there, never for PASS.
        """
        target = next(
            (
                raw
                for raw in evidence
                if normalize(raw) == hint
            ),
            None,
        )
        if target is None:
            return
        fluxes = self._load_json_rel(target)
        if not isinstance(fluxes, dict):
            if fluxes is not None:
                self.add("conservation.fluxes", item, "derived/fluxes.json must be an object")
            return
        sign_convention = fluxes.get("sign_convention")
        if " ".join(str(sign_convention or "").lower().split()) != "positive = inflow":
            self.add(
                "conservation.fluxes",
                item,
                "sign_convention must be 'positive = inflow'; positive surface values are inflow",
            )
        flux_set = self._strings(fluxes.get("flux_set"), item, "flux_set")
        if not flux_set:
            self.add(
                "conservation.fluxes",
                item,
                "Conservation PASS needs a non-empty flux_set",
            )

        surface_values: list[float] = []
        surfaces = fluxes.get("surfaces")
        if not isinstance(surfaces, list):
            self.add("conservation.fluxes", item, "fluxes.json 'surfaces' must be a list")
        else:
            for surface in surfaces:
                name = surface.get("name") if isinstance(surface, dict) else None
                value = surface.get("value") if isinstance(surface, dict) else None
                if not isinstance(name, str) or not name.strip() or not _is_number(value):
                    self.add(
                        "conservation.flux",
                        item,
                        "each surface needs a name and a finite signed value",
                    )
                    continue
                surface_values.append(float(value))
        if len(surface_values) < 2:
            self.add(
                "conservation.fluxes",
                item,
                "Conservation PASS needs at least two finite signed surface fluxes",
            )
        has_inflow = any(value > 0.0 for value in surface_values)
        has_outflow = any(value < 0.0 for value in surface_values)
        derived_single_sided = not (has_inflow and has_outflow)
        if fluxes.get("single_sided") is not False:
            self.add(
                "conservation.single-sided",
                item,
                "Conservation PASS requires 'single_sided' explicitly false",
            )
        if derived_single_sided:
            self.add(
                "conservation.single-sided",
                item,
                "surface signs do not contain both inflow and outflow",
            )

        mode = None
        denominator = fluxes.get("denominator")
        denominator_value: float | None = None
        if not isinstance(denominator, dict):
            self.add(
                "conservation.denominator",
                item,
                "Conservation PASS needs an explicit denominator",
            )
        else:
            mode = denominator.get("mode")
            definition = denominator.get("definition")
            raw_value = denominator.get("value")
            if not isinstance(mode, str) or not mode.strip():
                self.add(
                    "conservation.denominator",
                    item,
                    "denominator.mode must name the normalization basis",
                )
            if not isinstance(definition, str) or not definition.strip():
                self.add(
                    "conservation.denominator",
                    item,
                    "denominator.definition must be a non-empty definition",
                )
            if not _is_number(raw_value) or float(raw_value) <= 0.0:
                self.add(
                    "conservation.denominator",
                    item,
                    "denominator.value must be a positive finite number",
                )
            else:
                denominator_value = float(raw_value)
            if isinstance(mode, str) and mode not in DENOMINATOR_MODES:
                self.add(
                    "conservation.denominator",
                    item,
                    "denominator.mode must be one of "
                    + ", ".join(sorted(DENOMINATOR_MODES)),
                )
            elif (
                isinstance(mode, str)
                and mode != "reference"
                and not derived_single_sided
            ):
                expected_denominator = self._expected_denominator(mode, surface_values)
                if expected_denominator is None:
                    self.add(
                        "conservation.denominator",
                        item,
                        f"denominator.mode {mode!r} has no matching signed surfaces",
                    )
                elif (
                    denominator_value is not None
                    and not _numbers_close(denominator_value, expected_denominator)
                ):
                    self.add(
                        "conservation.denominator",
                        item,
                        "denominator.value does not equal the value recomputed "
                        f"from surfaces for mode {mode!r} ({expected_denominator})",
                    )

        accuracy = fluxes.get("accuracy")
        if accuracy not in FLUX_ACCURACY:
            self.add(
                "conservation.accuracy",
                item,
                "accuracy must be one of " + ", ".join(sorted(FLUX_ACCURACY)),
            )
        elif signed and accuracy not in CONSERVATION_PASS_ACCURACY:
            self.add(
                "conservation.accuracy",
                item,
                "Conservation PASS requires accuracy 'flux-report' or "
                "'dpf-reconstruction'; surface-integral is a lower-precision "
                "fallback and cannot support PASS",
            )
        elif accuracy not in CONSERVATION_EVIDENCE_ACCURACY:
            self.add(
                "conservation.accuracy",
                item,
                "accuracy must be one of " + ", ".join(sorted(CONSERVATION_EVIDENCE_ACCURACY)),
            )
        elif accuracy == "surface-integral":
            disclosure = fluxes.get("precision_disclosure")
            if not isinstance(disclosure, str) or not disclosure.strip():
                self.add(
                    "conservation.precision-disclosure",
                    item,
                    "a surface-integral balance needs a non-empty precision_disclosure "
                    "naming the lower-precision fallback",
                )
            self._check_flux_receipts(item, accuracy, surfaces)
        else:
            self._check_flux_receipts(item, accuracy, surfaces)


        reported = fluxes.get("reported_net")
        recomputed = fluxes.get("recomputed_net")
        recomputed_value: float | None = None
        if not _is_number(reported):
            self.add("conservation.net", item, "reported_net must be a finite number")
        if not _is_number(recomputed):
            self.add("conservation.net", item, "recomputed_net must be a finite number")
        else:
            recomputed_value = float(recomputed)
            surface_sum = sum(surface_values)
            if not _numbers_close(recomputed_value, surface_sum):
                self.add(
                    "conservation.net-sum",
                    item,
                    "recomputed_net does not equal the sum of surfaces[].value",
                )
        difference = fluxes.get("net_difference")
        if not _is_number(difference):
            self.add(
                "conservation.net",
                item,
                "net_difference must be a finite number recording "
                "reported_net - recomputed_net",
            )
        elif _is_number(reported) and recomputed_value is not None:
            expected = float(reported) - recomputed_value
            if not _numbers_close(float(difference), expected):
                self.add(
                    "conservation.net",
                    item,
                    "net_difference does not match reported_net - recomputed_net",
                )

        relative = fluxes.get("relative")
        relative_value: float | None = None
        if "relative" not in fluxes or not _is_number(relative):
            self.add(
                "conservation.relative",
                item,
                "Conservation PASS needs a finite relative imbalance",
            )
        else:
            relative_value = float(relative)
            if (
                denominator_value is not None
                and recomputed_value is not None
                and not derived_single_sided
            ):
                expected_relative = abs(recomputed_value) / denominator_value
                if not _numbers_close(relative_value, expected_relative):
                    self.add(
                        "conservation.relative",
                        item,
                        "relative does not match abs(recomputed_net) / denominator.value",
                    )

        criterion_id = fluxes.get("relative_criterion_id")
        criterion_ids = (
            {value for value in raw_criterion_ids if isinstance(value, str)}
            if isinstance(raw_criterion_ids, list)
            else set()
        )
        if not isinstance(criterion_id, str) or not criterion_id.strip():
            self.add(
                "conservation.criterion",
                item,
                "fluxes.json needs a non-empty relative_criterion_id",
            )
            return
        if criterion_id not in criterion_ids:
            self.add(
                "conservation.criterion",
                item,
                "relative_criterion_id must be listed by the Conservation gate",
            )
        criterion = criteria.get(criterion_id)
        if criterion is None:
            self.add(
                "conservation.criterion",
                item,
                f"relative_criterion_id {criterion_id!r} does not resolve in run.json.criteria",
            )
            return
        if criterion.get("metric_id") != fluxes.get("metric_id"):
            self.add(
                "conservation.criterion",
                item,
                "the linked criterion metric_id must match fluxes.json metric_id",
            )
        if relative_value is None:
            return
        operator = criterion.get("operator")
        threshold = criterion.get("threshold")
        if isinstance(operator, str) and operator in OPERATORS:
            try:
                criterion_met = _criterion_matches(relative_value, operator, threshold)
            except (TypeError, ValueError):
                return  # the criteria schema check owns the malformed threshold
            if not criterion_met:
                self.add(
                    "conservation.criterion",
                    item,
                    f"relative value {relative_value} does not satisfy criterion "
                    f"{criterion_id!r}",
                )
