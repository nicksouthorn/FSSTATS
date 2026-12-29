#!/usr/bin/env python3
"""Plot a histogram from fsstats.py CSV output."""

# pylint: disable=invalid-name

from __future__ import annotations

import argparse
import csv
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TextIO


@dataclass(frozen=True)
class Bucket:  # pylint: disable=too-many-instance-attributes
    """Represent one histogram bucket and its aggregate values."""

    lower: float
    upper: float
    count: float
    percent: float
    cumulative_percent: float
    value: float
    value_percent: float
    cumulative_value_percent: float

    @property
    def label(self) -> str:
        """Return a display label for this bucket's range."""
        if self.lower == -1:
            return f"< {self.upper:g}"
        if self.upper == -1:
            return f"> {self.lower:g}"
        return f"{self.lower:g}–{self.upper:g}"


@dataclass(frozen=True)
class Histogram:
    """Represent a named histogram and its ordered buckets."""

    name: str
    buckets: tuple[Bucket, ...]


def read_histograms(source: TextIO) -> dict[str, Histogram]:
    """Read histogram blocks from CSV files or the CSV section in stdout."""
    rows = csv.reader(source)
    histograms: dict[str, Histogram] = {}
    current_name: str | None = None
    reading_buckets = False
    buckets: list[Bucket] = []

    def save_current() -> None:
        if current_name is not None:
            histograms[current_name] = Histogram(current_name, tuple(buckets))

    for row in rows:
        if not row:
            if reading_buckets:
                save_current()
                current_name = None
                reading_buckets = False
                buckets = []
            continue

        if row[0] == "histogram" and len(row) > 1:
            save_current()
            current_name = row[1]
            reading_buckets = False
            buckets = []
            continue

        if row[:2] == ["bucket min", "bucket max"]:
            reading_buckets = True
            continue

        if not reading_buckets or len(row) != 8:
            continue
        try:
            buckets.append(
                Bucket(
                    lower=float(row[0]),
                    upper=float(row[1]),
                    count=float(row[2]),
                    percent=float(row[3]),
                    cumulative_percent=float(row[4]),
                    value=float(row[5]),
                    value_percent=float(row[6]),
                    cumulative_value_percent=float(row[7]),
                )
            )
        except ValueError:
            # Ignore non-bucket lines from the human-readable stdout report.
            continue

    save_current()
    return histograms


METRICS = {
    "count": ("count", "Items"),
    "percent": ("percent", "Share of items (%)"),
    "value": ("value", "Sum of values"),
    "value-percent": ("value_percent", "Share of summed values (%)"),
}


def plot_histogram(
    histogram: Histogram,
    metric: str,
    output: str | None,
) -> None:
    """Render a histogram using the selected metric."""
    try:
        from matplotlib import pyplot as plt  # pylint: disable=import-outside-toplevel
    except ImportError as error:
        raise RuntimeError(
            "plotting requires matplotlib; install it with "
            "'python3 -m pip install -r requirements.txt'"
        ) from error

    attribute, ylabel = METRICS[metric]
    labels = [bucket.label for bucket in histogram.buckets]
    values = [
        getattr(bucket, attribute) * (100 if metric in ("percent", "value-percent") else 1)
        for bucket in histogram.buckets
    ]

    figure_width = max(9, min(18, len(labels) * 0.45))
    _, axes = plt.subplots(figsize=(figure_width, 5))
    axes.bar(labels, values, color="steelblue")
    axes.set_title(histogram.name)
    axes.set_xlabel("Bucket range")
    axes.set_ylabel(ylabel)
    axes.tick_params(axis="x", labelrotation=60)
    axes.grid(axis="y", alpha=0.25)
    plt.tight_layout()

    if output:
        plt.savefig(output, dpi=150)
        print(f"Plot written to {output}")
    else:
        plt.show()

    plt.close()


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse command-line options for the plotting utility."""
    parser = argparse.ArgumentParser(
        description="Plot a histogram from fsstats.py CSV output."
    )
    parser.add_argument(
        "input",
        nargs="?",
        default="fsstats.csv",
        help="fsstats.py CSV output (default: fsstats.csv)",
    )
    parser.add_argument(
        "--histogram",
        default="file size",
        help="histogram name to plot (default: file size)",
    )
    parser.add_argument(
        "--metric",
        choices=METRICS,
        default="count",
        help="bucket value to plot (default: count)",
    )
    parser.add_argument(
        "--output",
        "-o",
        help="save the chart to an image file instead of opening a window",
    )
    parser.add_argument(
        "--list",
        action="store_true",
        help="list available histogram names and exit",
    )
    return parser.parse_args(argv)


def main(  # pylint: disable=too-many-return-statements
    argv: list[str] | None = None,
) -> int:
    """Read the input report, handle listing, and render the requested plot."""
    args = parse_args(argv)
    try:
        with open(args.input, encoding="utf-8", newline="") as source:
            histograms = read_histograms(source)
    except OSError as error:
        print(f"{Path(sys.argv[0]).name}: cannot read {args.input}: {error}", file=sys.stderr)
        return 1

    if not histograms:
        print(
            f"{Path(sys.argv[0]).name}: no fsstats histogram sections found in {args.input}",
            file=sys.stderr,
        )
        return 1

    if args.list:
        for name in histograms:
            print(name)
        return 0

    histogram = histograms.get(args.histogram)
    if histogram is None:
        available = ", ".join(histograms)
        print(
            f"{Path(sys.argv[0]).name}: histogram {args.histogram!r} not found. "
            f"Choose from: {available}",
            file=sys.stderr,
        )
        return 2
    if not histogram.buckets:
        print(
            f"{Path(sys.argv[0]).name}: histogram {args.histogram!r} has no populated buckets",
            file=sys.stderr,
        )
        return 1

    try:
        plot_histogram(histogram, args.metric, args.output)
    except (OSError, RuntimeError, ValueError) as error:
        print(f"{Path(sys.argv[0]).name}: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
