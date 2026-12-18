"""The README's chart: answer quality against the context budget, as SVG.

Reads the eval suite's CSV (one line per model, pass rate at each budget) and,
if present, the milestone 6 budget sweep (gpt-oss on its six questions, five
budgets). Plain SVG, no plotting library.

    uv run python evals/chart.py docs/eval-report.csv docs/m6-budget-sweep.csv \
        --out docs/quality-vs-budget.svg
"""

from __future__ import annotations

import argparse
import csv
from collections import defaultdict
from pathlib import Path

W, H = 820, 360
LEFT, RIGHT, TOP, BOTTOM = 60, 290, 40, 50
COLOURS = ["#1f5fbf", "#c2541a", "#2a7d3c", "#7a3fa0"]


def series_from_suite(path: Path) -> dict[str, dict[int, tuple[int, int]]]:
    out: dict[str, dict[int, list[int]]] = defaultdict(lambda: defaultdict(lambda: [0, 0]))
    for r in csv.DictReader(path.open()):
        cell = out[f"{r['model']} (suite)"][int(r["budget"])]
        cell[0] += r["ok"] == "True"
        cell[1] += 1
    return {k: {b: tuple(v) for b, v in d.items()} for k, d in out.items()}


def series_from_sweep(path: Path) -> dict[str, dict[int, tuple[int, int]]]:
    cells: dict[int, list[int]] = defaultdict(lambda: [0, 0])
    for r in csv.DictReader(path.open()):
        cells[int(r["budget"])][0] += r["ok"] == "True"
        cells[int(r["budget"])][1] += 1
    return {"gpt-oss-20b-16k (m6 sweep)": {b: tuple(v) for b, v in cells.items()}}


def svg(series: dict[str, dict[int, tuple[int, int]]], title: str) -> str:
    budgets = sorted({b for s in series.values() for b in s})
    lo, hi = min(budgets), max(budgets)
    pw, ph = W - LEFT - RIGHT, H - TOP - BOTTOM

    def x(b: int) -> float:
        return LEFT + (pw * (b - lo) / (hi - lo) if hi > lo else pw / 2)

    def y(rate: float) -> float:
        return TOP + ph * (1 - rate)

    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" '
             f'font-family="system-ui, sans-serif" font-size="12">',
             f'<rect width="{W}" height="{H}" fill="white"/>',
             f'<text x="{LEFT}" y="22" font-size="14" font-weight="600">{title}</text>']
    for rate in (0, .25, .5, .75, 1):
        parts.append(f'<line x1="{LEFT}" x2="{LEFT + pw}" y1="{y(rate):.1f}" '
                     f'y2="{y(rate):.1f}" stroke="#e5e5e5"/>')
        parts.append(f'<text x="{LEFT - 8}" y="{y(rate) + 4:.1f}" text-anchor="end" '
                     f'fill="#555">{rate:.0%}</text>')
    for b in budgets:
        parts.append(f'<text x="{x(b):.1f}" y="{TOP + ph + 18}" text-anchor="middle" '
                     f'fill="#555">{b:,}</text>')
    parts.append(f'<text x="{LEFT + pw / 2}" y="{H - 10}" text-anchor="middle" fill="#333">'
                 'context budget (estimated prompt tokens per model call)</text>')
    parts.append(f'<text x="16" y="{TOP + ph / 2}" text-anchor="middle" fill="#333" '
                 f'transform="rotate(-90 16 {TOP + ph / 2})">runs passed</text>')
    for i, (name, cells) in enumerate(sorted(series.items())):
        colour = COLOURS[i % len(COLOURS)]
        pts = [(x(b), y(ok / n), ok, n) for b, (ok, n) in sorted(cells.items())]
        dash = ' stroke-dasharray="5 4"' if "sweep" in name else ""
        parts.append('<polyline fill="none" stroke-width="2" stroke="' + colour + '"' + dash
                     + ' points="' + " ".join(f"{px:.1f},{py:.1f}" for px, py, _, _ in pts)
                     + '"/>')
        for px, py, ok, n in pts:
            parts.append(f'<circle cx="{px:.1f}" cy="{py:.1f}" r="4" fill="{colour}">'
                         f'<title>{name}: {ok}/{n}</title></circle>')
        ly = TOP + 10 + i * 22
        parts.append(f'<line x1="{W - RIGHT + 16}" x2="{W - RIGHT + 36}" y1="{ly}" y2="{ly}" '
                     f'stroke="{colour}" stroke-width="2"{dash}/>')
        parts.append(f'<text x="{W - RIGHT + 42}" y="{ly + 4}">{name}</text>')
    parts.append("</svg>")
    return "\n".join(parts) + "\n"


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("suite_csv")
    ap.add_argument("sweep_csv", nargs="?")
    ap.add_argument("--out", default="docs/quality-vs-budget.svg")
    args = ap.parse_args()
    series = series_from_suite(Path(args.suite_csv))
    if args.sweep_csv and Path(args.sweep_csv).exists():
        series |= series_from_sweep(Path(args.sweep_csv))
    Path(args.out).write_text(svg(series, "Answer quality against context budget"))
    print(f"chart: {args.out} ({len(series)} series)")


if __name__ == "__main__":
    main()
