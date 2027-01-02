"""Bounded single-volume sizing and cost estimates, in metres."""
import math

from ..geometry.domain_io import require


def route(binding, recipe, limits):
    cad = binding["cad"]
    mode = recipe["mode"]
    keys = {"mode", "min_size_m", "max_size_m", "max_cells", "max_total_cells", "timeout_s"}
    if mode == "explicit":
        keys.add("size_m")
    require(mode in ("auto", "explicit") and recipe.keys() <= keys, "unsupported_mesh_recipe")
    for key, value in recipe.items():
        if key != "mode":
            require(type(value) in (float, int) and 0 < value < math.inf, "invalid_mesh_limit")
    for key, cap in (("max_cells", 200000), ("max_total_cells", 350000)):
        value = recipe.get(key, cap)
        require(type(value) is int and value <= cap, "invalid_cell_limit")
    timeout = recipe.get("timeout_s", 180)
    require(timeout <= 180, "invalid_mesh_timeout")
    volume = cad["volume_m3"]
    diag = math.dist(*cad["bbox_m"])
    lower = recipe.get("min_size_m", diag/10000)
    upper = recipe.get("max_size_m", diag/2)
    require(0 < lower <= upper <= diag, "size_out_of_bounds")
    ports = {}
    radii = []
    walls = 0.
    for f in cad["faces"]:
        if f["kind"] == "opening":
            ports[f["id"]] = 4*f["area_m2"]/sum(e["length_m"] for e in f["edges"])
        else:
            walls += f["area_m2"]
        if not f["planar"]:
            radii.append(f["radius_m"])
    base = min(volume**(1/3)/12, 2*volume/walls, upper,
               *(d/8 for d in ports.values()), *(2*math.pi*r/36 for r in radii))
    size = recipe.get("size_m") if mode == "explicit" else base
    require(size is not None and lower <= size <= upper, "size_out_of_bounds")
    cap = min(recipe.get("max_cells", 200000), limits.get("max_cells", 200000))
    total = min(recipe.get("max_total_cells", 350000), limits.get("max_total_cells", 350000))
    return dict(method="gmsh-occ-tet", applicable="single_signed_solid_first_order",
                excluded={"fluent": "offline", "prism": "no_layer_specification",
                          "gmsh-general": "requires_planar_linear_geometry"},
                mode=mode, volume_m3=volume, wall_area_m2=walls, area_m2=cad["area_m2"],
                hydraulic_diameters_m=ports, radii_m=radii,
                auto_formula="min(V^(1/3)/12,2V/Awall,Dh/8,2*pi*R/36,max_size_m)",
                auto_m=base, size_m=size, min_size_m=lower, max_size_m=upper,
                max_cells=cap, max_total_cells=total, threads=1, timeout_s=timeout)


def estimate(plan, size, used):
    require(plan["min_size_m"] <= size <= plan["max_size_m"], "size_out_of_bounds")
    surface = math.ceil(2.4*plan["area_m2"]/size**2)
    cells = math.ceil(7*plan["volume_m3"]/size**3 + surface)
    remaining = min(plan["max_cells"], plan["max_total_cells"]-used)
    require(cells <= remaining, "estimated_cell_budget")
    return dict(size_m=size, estimated_triangles=surface, estimated_cells=cells, remaining=remaining)
