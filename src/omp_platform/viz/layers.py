"""Draw annotations in the same local metric basis as a scalar surface."""
from __future__ import annotations

import numpy as np

from .diagnostics import centroids
from .planes import project


def vector_maxima(plan):
    """Compare projected velocities on one scale across a color group."""
    fields = {f.panel_id: f.data for f in plan.fields}
    maxima, styles = {}, {}
    for panel, box in zip(plan.spec.panels, plan.boxes):
        s = panel.style
        if not s.vectors:
            continue
        if styles.setdefault(box.group, (s.spacing_pt, s.reference_speed)) != (s.spacing_pt, s.reference_speed):
            raise ValueError("VIZ_VECTOR_GROUP_MISMATCH")
        data = fields[panel.panel_id]
        _, vel = project(data.points_m, data.vectors, data.normal)
        maxima[box.group] = max(maxima.get(box.group, 0.), float(np.linalg.norm(vel, axis=1).max()))
    return maxima


def spatial_layers(ax, data, panel, font, *, maximum=None):
    from matplotlib import patheffects
    from matplotlib.patches import Rectangle
    s = panel.style
    stats = {}
    if not (s.vectors or s.mark_peak or s.profile_m or s.locator_m or s.scale_bar_m or s.threshold is not None):
        return stats
    xy, vel = project(data.points_m, data.vectors, data.normal)
    if data.association == "cell":
        xy, areas = centroids([xy[list(face)] for face in data.faces])
    elif s.threshold is not None:
        raise ValueError("VIZ_AREA_REQUIRED")
    if s.threshold is not None:
        area = float(areas[np.asarray(data.values) >= s.threshold].sum())
        stats["threshold"] = dict(operator=">=", value=s.threshold, unit=data.unit, area_m2=area,
                                  support_m2=float(areas.sum()), area_fraction=area/float(areas.sum()))
    xlim, ylim = ax.get_xlim(), ax.get_ylim()
    ax.set_autoscale_on(False)
    if s.scale_bar_m:
        length = s.scale_bar_m
        if length > .65 * np.ptp(xlim):
            raise ValueError("VIZ_INVALID_SCALE_BAR")
        candidates = [(xlim[0]+u*(np.ptp(xlim)-length), ylim[0]+v*np.ptp(ylim))
                      for v in (.07, .82) for u in (.08, .50, .92)]
        # Prefer unoccupied space, and keep out of the locator and transect.
        def cost(pos):
            xx, yy = pos
            left, right = xx-.035*np.ptp(xlim), xx+length+.035*np.ptp(xlim)
            low, high = yy-.03*np.ptp(ylim), yy+.11*np.ptp(ylim)
            score = np.count_nonzero((xy[:, 0] > left) & (xy[:, 0] < right)
                                     & (xy[:, 1] > low) & (xy[:, 1] < high))
            if s.locator_m:
                a, b, c, d = s.locator_m
                score += len(xy)*int(a < right and b > left and c < high and d > low)
            if s.profile_m:
                a, b, c, d = s.profile_m
                score += len(xy)*int(min(a,c) < right and max(a,c) > left
                                     and min(b,d) < high and max(b,d) > low)
            return score
        x, y = min(candidates, key=cost)
        stats["scale_endpoints_m"] = [[float(x), float(y)], [float(x+length), float(y)]]
        ax.plot([x, x+length], [y, y], lw=1.3, color="#10263c", zorder=6, solid_capstyle="butt",
                path_effects=[patheffects.withStroke(linewidth=2.5, foreground="white")])
        ax.annotate(f"{length*1000:g} mm", (x+length*.5, y), xytext=(0, 3), ha="center",
                    textcoords="offset points", fontsize=font, zorder=7,
                    bbox=dict(fc="white", alpha=.88, ec="none", pad=1))
        stats["scale_bar_m"] = length
    if s.locator_m:
        a, b, c, d = s.locator_m
        box = Rectangle((a, c), b-a, d-c, fill=False, lw=.8, ec="#0b283a", zorder=5,
                        path_effects=[patheffects.withStroke(linewidth=2, foreground="white")])
        ax.add_patch(box)
        stats["locator_m"] = s.locator_m
    if s.profile_m:
        a, b, c, d = s.profile_m
        ax.plot([a, c], [b, d], "--", lw=.65, color="#10263c", zorder=4,
                path_effects=[patheffects.withStroke(linewidth=1.6, foreground="white")])
        stats["profile_m"] = s.profile_m
        for letter, x, y in (("S1", a, b), ("S2", c, d)):
            side = x <= sum(xlim)/2
            ax.annotate(letter, (x, y), xytext=(3 if side else -3, 3 if y < sum(ylim)/2 else -3),
                        va="bottom" if y < sum(ylim)/2 else "top", ha="left" if side else "right",
                        textcoords="offset points", fontsize=font, color="#132735", zorder=7,
                        bbox=dict(fc="white", alpha=.88, pad=.8, ec="none"))
    peak = int(np.argmax(data.values))
    if s.mark_peak:
        if not (xlim[0] <= xy[peak, 0] <= xlim[1] and ylim[0] <= xy[peak, 1] <= ylim[1]):
            raise ValueError("VIZ_PEAK_OUTSIDE_WINDOW")
        ax.plot(*xy[peak], "o", mfc="none", mec="#b32c10", mew=1, ms=5, zorder=6,
                path_effects=[patheffects.withStroke(linewidth=2.5, foreground="white")])
        stats["peak"] = dict(index=peak, position_m=xy[peak].tolist(), value=data.values[peak], unit=data.unit)
    if s.profile_m and s.mark_peak and data.association == "cell":
        from .diagnostics import profile
        segments = profile(data, s.profile_m)
        selected = max(segments, key=lambda r: r["original"])
        anchor = np.array(s.profile_m[:2])
        direction = np.array(s.profile_m[2:])-anchor
        on_line = anchor+direction/np.linalg.norm(direction)*(selected["start_m"]+selected["end_m"])/2
        offset = float(np.linalg.norm(xy[peak]-on_line))
        stats["line_peak"] = dict(position_m=on_line.tolist(), value=selected["original"],
                                  cell=selected["cell"], separation_m=offset)
        stats["line_peak"]["marked"] = bool(offset > np.ptp(xlim)*1e-9)
        if stats["line_peak"]["marked"]:
            ax.plot(*on_line, marker="D", ms=3.6, mfc="white", mec="#122737", mew=.8, zorder=7)
    if s.vectors:
        speed = np.linalg.norm(vel, axis=1)
        top = maximum or float(speed.max())
        if not top:
            raise ValueError("VIZ_NO_IN_PLANE_VELOCITY")
        # One arrow per physical display bin. Never populate empty cells by interpolation.
        ax.apply_aspect()
        pt = min(ax.bbox.width / np.ptp(xlim), ax.bbox.height / np.ptp(ylim))*72/ax.figure.dpi
        step = s.spacing_pt / pt
        ref = s.reference_speed or top
        scale = max(ref, top) / (.78 * step)
        mask = ((xy[:, 0] > xlim[0]) & (xy[:, 0] < xlim[1])
                & (xy[:, 1] > ylim[0]) & (xy[:, 1] < ylim[1]))
        visible = np.flatnonzero(mask)
        mask &= speed / scale * pt >= 2.5
        if s.mark_peak:
            mask &= np.linalg.norm(xy - xy[peak], axis=1) > .65 * step
        ids = np.flatnonzero(mask)[::s.stride]
        bins = (xy[ids] - [xlim[0], ylim[0]]) / step
        order = np.lexsort((xy[ids, 1], xy[ids, 0], np.linalg.norm(bins % 1 - .5, axis=1)))
        _, selected = np.unique(np.floor(bins[order]), axis=0, return_index=True)
        pick = ids[order[selected]]
        if not len(pick):
            raise ValueError("VIZ_NO_VISIBLE_ARROWS")
        q = ax.quiver(*xy[pick].T, *vel[pick].T, angles="xy", scale_units="xy", scale=scale,
                      pivot="middle", units="inches", width=.014, color="white", zorder=3,
                      edgecolors="#162c37", linewidths=.5)
        # Reserve the least occupied corner for a legible reference on a neutral key.
        fractions = (xy[visible] - [xlim[0], ylim[0]]) / [np.ptp(xlim), np.ptp(ylim)]
        corners = [(x, y) for x in (.12, .62) for y in (.09, .91)]
        x, y = min(corners, key=lambda c: np.count_nonzero(
            (abs(fractions[:, 0]-c[0]-.10) < .23) & (abs(fractions[:, 1]-c[1]) < .1)))
        ax.quiverkey(q, x, y, ref, f"{ref:.3g} {data.unit}", coordinates="axes", labelpos="E",
                     color="#162c37", labelcolor="#162c37", fontproperties={"size": font},
                     labelsep=.06, zorder=7).text.set_bbox(dict(fc="white", alpha=.9, ec="none", pad=1))
        stats["arrows"] = dict(available=len(visible), shown=len(pick), minimum_length_pt=2.5,
                               reference=ref, scale=scale, unit=data.unit, components="in_plane")
    return stats


def draw_isolines(ax, levels, reconstruction, font):
    """Use each masked triangulation separately, with no extrapolation between regions."""
    from matplotlib import patheffects
    if reconstruction is None or reconstruction.sigma:
        raise ValueError("VIZ_ISOLINES_REQUIRE_LINEAR_FIELD")
    bounds = ax.get_xlim(), ax.get_ylim()
    result = []
    for part in getattr(reconstruction, "parts", [reconstruction]):
        valid = [v for v in levels if np.min(part.nodes) < v < np.max(part.nodes)]
        if not valid:
            continue
        cs = ax.tricontour(part.mesh, part.nodes, levels=valid, linewidths=.65, colors="#102735")
        cs.set_path_effects([patheffects.withStroke(linewidth=1.4, foreground="white")])
        labels = ax.clabel(cs, fontsize=font, fmt="%.4g", inline=True)
        for label in labels:
            x, y = label.get_position()
            if bounds[0][0] < x < bounds[0][1] and bounds[1][0] < y < bounds[1][1]:
                label.set_bbox(dict(fc="white", ec="none", alpha=.9, pad=.5))
            else:
                label.remove()
        result.extend(valid)
    if set(result) != set(levels):
        raise ValueError("VIZ_ISOLINE_NOT_RESOLVED")
    return sorted(set(result))
