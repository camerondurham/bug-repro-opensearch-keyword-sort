"""Render all eight paired elapsed-time differences per case as a standalone SVG."""
import math
from pathlib import Path
from statistics import fmean, median
import sys

if __package__:
    from . import replay
else:
    import replay


def plot(folder):
    replay.report(folder)
    data, _ = replay.measurements(folder)
    labels = ("No skip index", "Source order", "Ordered", "Shuffled", "Exact count", "Forced switch")
    changes = []
    for case in replay.CASES:
        pr, fallback = ([fmean(row[0] for row in fork) for fork in data[arm, case]]
                        for arm in replay.ARMS)
        changes.append([100 * (b / a - 1) for a, b in zip(pr, fallback, strict=True)])
    extent = max(abs(x) for row in changes for x in row)
    step = max(5, 5 * math.ceil(extent / 15))

    def x(value):
        return round(471 + 93 * value / step, 1)

    svg = ['<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 940 486" role="img">',
           '<title>Elapsed change from the Apache patch to the temporary fallback</title>',
           '<rect width="940" height="486" fill="white"/>',
           '<g font-family="DejaVu Sans,sans-serif" font-size="16" fill="#19304a">',
           '<text x="20" y="32" font-size="22" font-weight="bold">Elapsed time relative to Lucene #17069</text>',
           '<text x="20" y="61">Each dot is one pair of fresh JVMs. The diamond marks the median change.</text>',
           '<text x="192" y="99" fill="#00665f">Fallback faster</text>',
           '<text x="750" y="99" text-anchor="end" fill="#953e15">Fallback slower</text>',
           '<text x="907" y="99" text-anchor="end">Median</text>']
    for i in range(-3, 4):
        pos = x(step * i)
        color = "#52647a" if i == 0 else "#d4dce4"
        label = f"{i * step:+d}%" if i else "0%"
        svg.append(f'<path d="M{pos} 138v308" stroke="{color}" stroke-width="1.5"/>')
        svg.append(f'<text x="{pos}" y="125" text-anchor="middle">{label}</text>')
    for j, (label, row) in enumerate(zip(labels, changes, strict=True)):
        y = 160 + 52 * j
        m = median(row)
        svg.extend([f'<text x="20" y="{y+6}">{label}</text>',
                    f'<text x="907" y="{y+6}" text-anchor="end" font-weight="bold">{m:+.1f}%</text>'])
        for i, value in enumerate(row):
            color = "#007c72" if value < 0 else "#ba4c17"
            svg.append(f'<circle cx="{x(value)}" cy="{y + 4*i - 14}" r="4" fill="{color}" opacity=".82">'
                       f'<title>Round {i+1}, {value:+.2f}%</title></circle>')
        svg.append(f'<path d="M{x(m)} {y-8}l8 8 -8 8 -8 -8Z" fill="#14253a" stroke="white"/>')
    svg.extend(['<text x="20" y="474" font-size="15">GeoNames rows use three pages. '
                'The forced switch is a one-page synthetic control. Compare within each row.</text>', '</g></svg>'])
    return "\n".join(svg) + "\n"


if __name__ == "__main__":
    print(plot(Path(sys.argv[1])), end="")
