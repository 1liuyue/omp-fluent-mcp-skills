"""SI chart preview for a complete, independently replayed regional study."""
from __future__ import annotations

import io

from .mpl_helpers import print_style


def _plot(curve, width_mm):
    from matplotlib.figure import Figure

    series = curve['series']
    colors = ('#006995', '#bc4b1f', '#238264', '#885598', '#566577', '#966b09')
    symbols = ('o', 's', '^', 'D', 'v', 'P')
    height_mm = 81 + 5 * ((len(series) - 1) // 4)
    fig = Figure(figsize=(width_mm/25.4, height_mm/25.4), layout='constrained')
    axes = fig.subplots(1, 2)
    for index, group in enumerate(series):
        points = group['points']
        q = [p['volume_flow_m3_s'] for p in points]
        for axis, key in zip(axes, ('pressure_rise_pa', 'torque_n_m'), strict=True):
            axis.plot(q, [p[key] for p in points], color=colors[index % len(colors)],
                      marker=symbols[index % len(symbols)], markerfacecolor='white',
                      linestyle=('-', '--', '-.', ':')[(index // len(colors)) % 4],
                      label=f"{group['omega_rad_s']:g} rad/s")
    for axis, title, label in zip(axes, ('(a)  Total-to-static pressure rise', '(b)  Rotor torque'),
                                  ('Pressure rise (Pa)', 'Signed moment (N m)'), strict=True):
        axis.set_title(title, loc='left', weight='bold')
        axis.set_xlabel('Inlet volume flow rate (m³/s)')
        axis.set_ylabel(label)
        axis.grid(axis='y', alpha=.65)
        axis.set_axisbelow(True)
        axis.spines[['top', 'right']].set_visible(False)
        axis.margins(x=.08, y=.12)
    handles, labels = axes[0].get_legend_handles_labels()
    fig.legend(handles, labels, ncols=min(4, len(series)), loc='outside lower center')
    return fig


def curve_svg(curve):
    if not curve or not curve['complete'] or not curve['series']:
        raise ValueError('SVG requires a complete verified performance_curve')
    with print_style('sci-double-col') as style:
        fig = _plot(curve, style['width_mm'])
        stream = io.StringIO()
        fig.savefig(stream, format='svg', metadata={'Date': None, 'Description':
                    f"Study SHA256 {curve['plan_sha256']}, baseline SHA256 {curve['baseline_sha256']}"})
        return stream.getvalue()
