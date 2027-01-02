"""Common presentation of unit symbols and physical quantities."""


def display_unit(unit):
    return {"degC": "°C", "delta_degC": "K", "m/s": "m/s"}.get(unit, unit)


def quantity_name(ref):
    if ref.kind != "field":
        return "Δ " + quantity_name(ref.lhs)
    name = ref.field_id.replace("_", " ").capitalize()
    if ref.component:
        name += " " + ref.component
    return name
