from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Collection, Literal


@dataclass(frozen=True)
class ComparePlan:
    execution_mode: Literal["sequential"]
    launch_kwargs: dict[str, object]
    read_kwargs: dict[str, object]
    warnings: tuple[str, ...]

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


def build_compare_plan(
    *,
    product_version: str,
    read_case_parameters: Collection[str],
    processor_count: int = 1,
    precision: str = "double",
    prefer_lightweight: bool = False,
) -> ComparePlan:
    if not product_version.strip():
        raise ValueError("product_version must be explicit")
    if processor_count < 1:
        raise ValueError("processor_count must be at least 1")
    parameters = set(read_case_parameters)
    if "file_name" not in parameters:
        raise ValueError("read_case must accept file_name")

    read_kwargs: dict[str, object] = {}
    warnings: list[str] = []
    if prefer_lightweight and "lightweight_setup" in parameters:
        read_kwargs["lightweight_setup"] = True
    elif prefer_lightweight:
        warnings.append("lightweight-setup-unsupported")

    return ComparePlan(
        execution_mode="sequential",
        launch_kwargs={
            "ui_mode": "no_gui",
            "precision": precision,
            "processor_count": processor_count,
            "product_version": product_version,
        },
        read_kwargs=read_kwargs,
        warnings=tuple(warnings),
    )
