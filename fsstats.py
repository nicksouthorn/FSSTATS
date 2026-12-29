#!/usr/bin/env python3
# =============================================================================
# SCRIPT INFORMATION
# =============================================================================
# File Name    : fsstats.py
# Description  : Collect file and directory statistics for a filesystem tree
#
# Author       : Nick Southorn
# Created      : 2026-12-29
# Version      : 1.0.0
# Last Updated : 2026-12-29
#
# =============================================================================
# ENVIRONMENT & DEPENDENCIES
# =============================================================================
# Language     : Python
# Runtime      : Python 3.10+
# Platform     : Linux and other POSIX systems
# Dependencies : Python standard library only
# Permissions  : Read access to the scanned trees; root is not required
#
# =============================================================================
# DESCRIPTION
# =============================================================================
# Walks one or more directory trees and reports file sizes, allocated capacity, 
# directory-entry counts, filename and symlink lengths, hard links, and 
# regular-file ages as histograms.
#
# Symbolic links are not followed, hard-linked files are counted once by
# inode, and .snapshot directories are counted but not traversed. Entries that
# cannot be read are skipped and counted as errors. Checkpoints are JSON.
#
# =============================================================================
# USAGE
# =============================================================================
# Syntax:
#   python3 fsstats.py [options] path [path ...]
#
# Arguments:
#   path          Directory tree to scan (default: current directory)
#   -c FILE       Write a checkpoint periodically and when the scan completes
#   -h            Show help
#   -i MINUTES    Periodic checkpoint interval (default: 10; 0 disables)
#   -o FILE       Write CSV output to FILE; text output stays on stdout
#   -r FILE       Resume from a JSON checkpoint; positional paths are ignored
#   -s            Print average lstat timing every 1,000 entries
#   -v            Print a full report every 10,000 entries
#
# Examples:
#   python3 fsstats.py -h
#   python3 fsstats.py -i 5 -c /tmp/home.json -o /tmp/home.csv /home
#   python3 fsstats.py -r /tmp/home.json -o /tmp/home.csv
#
# Input        : Directory paths, or a JSON checkpoint written by this script
# Output       : Text report on stdout; CSV on stdout or in the -o file
#
# =============================================================================
# CHANGE HISTORY
# =============================================================================
# Version  Date        Author          Description
# -------  ----------  --------------  ---------------------------------------
# 1.0.0    2026-12-29  Nick Southorn   Initial commit of fsstats 
#
# =============================================================================

# This program is free software; you can redistribute it and/or modify it
# under the terms of the GNU General Public License, version 2 or (at your
# option) any later version. It is distributed without any warranty.
"""Collect file and directory statistics for a POSIX filesystem tree."""

# pylint: disable=too-many-lines

from __future__ import annotations

import getopt
import json
import os
import signal
import stat
import sys
import tempfile
import time
from dataclasses import dataclass, field
from typing import TextIO


VERSION_NUM = "1.0.0"
VERSION_DATE = "12/29/2026"
REPORT_INTERVAL = 10_000
DEFAULT_RATE = 80
DEFAULT_CHECKPOINT_INTERVAL = 10
DAY_SECONDS = 60 * 60 * 24


@dataclass
class Histogram:  # pylint: disable=too-many-instance-attributes
    """Keep bucket counts and weighted values using the Perl tool's ranges."""

    minimum: float
    increment: float
    maximum: float | None = None
    log_increment: float = 0
    integer_values: bool = True
    count: float = 0
    total_value: float = 0
    minimum_value: float | None = None
    maximum_value: float | None = None
    under_min: float = 0
    under_min_value: float = 0
    over_max: float = 0
    over_max_value: float = 0
    bucket_counts: dict[int, float] = field(default_factory=dict)
    bucket_values: dict[int, float] = field(default_factory=dict)
    bucket_maxima: list[float] = field(default_factory=list)
    largest_bucket: float = 0

    def __post_init__(self) -> None:
        """Validate bucket settings and initialize logarithmic buckets."""
        if self.increment <= 0:
            raise ValueError("histogram increment must be positive")
        if self.log_increment:
            self.bucket_maxima = [self.minimum + self.log_increment]

    def add(
        self, value: float, weight: float = 1, *, bucket_value: float | None = None
    ) -> None:
        """Add a weighted value to the overall and matching bucket totals."""
        if self.minimum_value is None or value < self.minimum_value:
            self.minimum_value = value
        if self.maximum_value is None or value > self.maximum_value:
            self.maximum_value = value

        self.count += weight
        self.total_value += value * weight

        if self.maximum is not None and value > self.maximum:
            self.over_max += weight
            self.over_max_value += value * weight
        elif value < self.minimum:
            self.under_min += weight
            self.under_min_value += value * weight
        else:
            classified_value = value if bucket_value is None else bucket_value
            bucket = self._bucket_for(classified_value)
            self.bucket_counts[bucket] = self.bucket_counts.get(bucket, 0) + weight
            self.bucket_values[bucket] = (
                self.bucket_values.get(bucket, 0) + value * weight
            )
            self.largest_bucket = max(
                self.largest_bucket, self.bucket_counts[bucket]
            )

    def _bucket_for(self, value: float) -> int:
        if not self.log_increment:
            return int((value - self.minimum) / self.increment)

        bucket = 0
        high = self.bucket_maxima[0]
        while value >= high + 1:
            high = high * 2 + 1
            bucket += 1
            if bucket == len(self.bucket_maxima):
                self.bucket_maxima.append(high)
        return bucket

    def bucket_minimum(self, bucket: int) -> float:
        """Return the lower bound for a bucket."""
        if self.log_increment:
            return self.minimum if bucket == 0 else self.bucket_maxima[bucket - 1] + 1
        return self.minimum + self.increment * bucket

    def bucket_maximum(self, bucket: int) -> float:
        """Return the upper bound for a bucket."""
        if self.log_increment:
            return self.bucket_maxima[bucket]
        return self.increment * (bucket + 1) - 1

    def to_dict(self) -> dict[str, object]:
        """Serialize this histogram for a checkpoint."""
        return {
            "minimum": self.minimum,
            "increment": self.increment,
            "maximum": self.maximum,
            "log_increment": self.log_increment,
            "integer_values": self.integer_values,
            "count": self.count,
            "total_value": self.total_value,
            "minimum_value": self.minimum_value,
            "maximum_value": self.maximum_value,
            "under_min": self.under_min,
            "under_min_value": self.under_min_value,
            "over_max": self.over_max,
            "over_max_value": self.over_max_value,
            "bucket_counts": {str(k): v for k, v in self.bucket_counts.items()},
            "bucket_values": {str(k): v for k, v in self.bucket_values.items()},
            "bucket_maxima": self.bucket_maxima,
            "largest_bucket": self.largest_bucket,
        }

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> Histogram:
        """Restore a histogram from checkpoint data."""
        hist = cls(
            minimum=float(data["minimum"]),
            increment=float(data["increment"]),
            maximum=(
                None if data["maximum"] is None else float(data["maximum"])
            ),
            log_increment=float(data["log_increment"]),
            integer_values=bool(data["integer_values"]),
        )
        for key in (
            "count",
            "total_value",
            "under_min",
            "under_min_value",
            "over_max",
            "over_max_value",
            "largest_bucket",
        ):
            setattr(hist, key, float(data[key]))
        for key in ("minimum_value", "maximum_value"):
            value = data[key]
            setattr(hist, key, None if value is None else float(value))
        hist.bucket_counts = {
            int(k): float(v) for k, v in dict(data["bucket_counts"]).items()
        }
        hist.bucket_values = {
            int(k): float(v) for k, v in dict(data["bucket_values"]).items()
        }
        hist.bucket_maxima = [float(v) for v in data["bucket_maxima"]]
        return hist

    def _ranges(self) -> list[tuple[int, float, float, float, float]]:
        ranges = []
        for bucket in sorted(self.bucket_counts):
            if not self.bucket_counts[bucket]:
                continue
            low = self.bucket_minimum(bucket)
            high = self.bucket_maximum(bucket)
            if not self.integer_values:
                high += 1
            ranges.append(
                (
                    bucket,
                    low,
                    high,
                    self.bucket_counts[bucket],
                    self.bucket_values[bucket],
                )
            )
        return ranges

    def write_csv(self, output: TextIO, name: str, unit: str) -> None:
        """Write the legacy CSV rows, retaining fractional ratios."""
        output.write(f"histogram,{name}\n")
        output.write(f"count,{int(self.count)},items\n")
        average = self.total_value / self.count if self.count else 0
        output.write(f"average,{average:f},{unit}\n")
        output.write(f"min,{int(self.minimum_value or 0)},{unit}\n")
        output.write(f"max,{int(self.maximum_value or 0)},{unit}\n")
        output.write(
            "bucket min,bucket max,count,percent,cumulative pct,"
            "val count,percent,cumulative pct\n"
        )

        cumulative_count = 0.0
        cumulative_value = 0.0
        if self.under_min:
            cumulative_count += self.under_min
            cumulative_value += self.under_min_value
            output.write(
                f"-1,{int(self.minimum)},{int(cumulative_count)},"
                f"{_ratio(cumulative_count, self.count):f},"
                f"{_ratio(cumulative_count, self.count):f},"
                f"{cumulative_value:f},"
                f"{_ratio(cumulative_value, self.total_value):f},"
                f"{_ratio(cumulative_value, self.total_value):f}\n"
            )

        for _, low, high, count, value in self._ranges():
            cumulative_count += count
            cumulative_value += value
            output.write(
                f"{int(low)},{int(high)},{int(count)},"
                f"{_ratio(count, self.count):f},"
                f"{_ratio(cumulative_count, self.count):f},"
                f"{value:f},{_ratio(value, self.total_value):f},"
                f"{_ratio(cumulative_value, self.total_value):f}\n"
            )

        if self.over_max:
            cumulative_count += self.over_max
            cumulative_value += self.over_max_value
            output.write(
                f"{int(self.maximum or 0)},-1,{int(self.over_max)},"
                f"{_ratio(self.over_max, self.count):f},"
                f"{_ratio(cumulative_count, self.count):f},"
                f"{self.over_max_value:f},"
                f"{_ratio(self.over_max_value, self.total_value):f},"
                f"{_ratio(cumulative_value, self.total_value):f}\n"
            )
        output.write("\n")

    def print_text(  # pylint: disable=too-many-locals
        self, prefix: str, unit: str
    ) -> None:
        """Print a text summary and bucket table."""
        average = self.total_value / self.count if self.count else 0
        print(f"{prefix}count={int(self.count)} avg={average:.2f} {unit}")
        low_value = self.minimum_value if self.minimum_value is not None else 0
        high_value = self.maximum_value if self.maximum_value is not None else 0
        print(
            f"{prefix}min={low_value:.2f} {unit} "
            f"max={high_value:.2f} {unit}"
        )

        ranges = self._ranges()
        highest_bucket = max((item[0] for item in ranges), default=-1)
        widest_range = (
            len(str(int(self.bucket_maximum(highest_bucket))))
            if highest_bucket >= 0
            else 1
        )
        widest_count = max(5, len(str(int(self.largest_bucket))))
        widest_value = max(1, len(f"{self.total_value:.2f}"))
        cumulative_count = 0.0
        cumulative_value = 0.0

        if self.under_min:
            cumulative_count += self.under_min
            cumulative_value += self.under_min_value
            print(
                f"{prefix}[{' ':>{widest_range}}<{int(self.minimum):>{widest_range}d} "
                f"{unit}]: {int(cumulative_count):>{widest_count}d} "
                f"({_ratio(cumulative_count, self.count) * 100:5.2f}%) "
                f"({_ratio(cumulative_count, self.count) * 100:6.2f}% cumulative) "
                f"{cumulative_value:>{widest_value}.2f} {unit} "
                f"({_ratio(cumulative_value, self.total_value) * 100:5.2f}%) "
                f"({_ratio(cumulative_value, self.total_value) * 100:6.2f}% cumulative)"
            )

        for _, low, high, count, value in ranges:
            cumulative_count += count
            cumulative_value += value
            max_close = "]" if self.integer_values else ")"
            upper = high if self.integer_values else high
            print(
                f"{prefix}[{int(low):>{widest_range}d}-{int(upper):>{widest_range}d} "
                f"{unit}{max_close}: {int(count):>{widest_count}d} "
                f"({_ratio(count, self.count) * 100:5.2f}%) "
                f"({_ratio(cumulative_count, self.count) * 100:6.2f}% cumulative) "
                f"{value:>{widest_value}.2f} {unit} "
                f"({_ratio(value, self.total_value) * 100:5.2f}%) "
                f"({_ratio(cumulative_value, self.total_value) * 100:6.2f}% cumulative)"
            )

        if self.over_max:
            cumulative_count += self.over_max
            cumulative_value += self.over_max_value
            print(
                f"{prefix}[{' ':>{widest_range}}>{int(self.maximum or 0):>{widest_range}d} "
                f"{unit}]: {int(self.over_max):>{widest_count}d} "
                f"({_ratio(self.over_max, self.count) * 100:5.2f}%) "
                f"({_ratio(cumulative_count, self.count) * 100:6.2f}% cumulative) "
                f"{self.over_max_value:>{widest_value}.2f} {unit} "
                f"({_ratio(self.over_max_value, self.total_value) * 100:5.2f}%) "
                f"({_ratio(cumulative_value, self.total_value) * 100:6.2f}% cumulative)"
            )


def _ratio(numerator: float, denominator: float) -> float:
    return numerator / denominator if denominator else 0


HISTOGRAM_CONFIG = {
    "size": (0, 1, None, 1, False),
    "capacity": (0, 1, None, 1, False),
    "positive_overhead": (0, 1, None, 1, False),
    "negative_overhead": (0, 1, None, 1, False),
    "directory_entries": (0, 1, None, 1, True),
    "directory_size": (0, 1, None, 1, False),
    "filename_length": (0, 8, 127, 0, True),
    "link_count": (0, 1, None, 1, True),
    "symlink_length": (0, 8, 127, 0, True),
    "mtime_files": (0, 1, None, 1, False),
    "mtime_size": (0, 1, None, 1, False),
    "ctime_files": (0, 1, None, 1, False),
    "ctime_size": (0, 1, None, 1, False),
    "atime_files": (0, 1, None, 1, False),
    "atime_size": (0, 1, None, 1, False),
}

CSV_HISTOGRAMS = (
    ("size", "file size", "KB"),
    ("capacity", "capacity used", "KB"),
    ("positive_overhead", "positive overhead", "KB"),
    ("negative_overhead", "negative overhead", "KB"),
    ("directory_entries", "directory size (entries)", "ents"),
    ("directory_size", "directory size", "KB"),
    ("filename_length", "filename length", "chars"),
    ("link_count", "link count", "links"),
    ("symlink_length", "symlink target length", "chars"),
    ("mtime_files", "mtime (files)", "days"),
    ("mtime_size", "mtime (KB)", "days"),
    ("ctime_files", "ctime (files)", "days"),
    ("ctime_size", "ctime (KB)", "days"),
    ("atime_files", "atime (files)", "days"),
    ("atime_size", "atime (KB)", "days"),
)


@dataclass
class ScanState:  # pylint: disable=too-many-instance-attributes
    """Track accumulated scan results and pending directories."""

    directories: list[str]
    hardlinks: set[int]
    errors: int
    skipped_hardlinks: int
    relative_symlinks: int
    absolute_symlinks: int
    skipped_snapshots: int
    total_size: float
    total_capacity: float
    starting_directory: str | None
    histograms: dict[str, Histogram]
    special_files: int = 0

    @classmethod
    def new(cls, directories: list[str], starting_directory: str) -> ScanState:
        """Create an empty scan state for the requested root directories."""
        histograms = {
            name: Histogram(
                minimum=minimum,
                increment=increment,
                maximum=maximum,
                log_increment=log_increment,
                integer_values=integer_values,
            )
            for name, (
                minimum,
                increment,
                maximum,
                log_increment,
                integer_values,
            ) in HISTOGRAM_CONFIG.items()
        }
        return cls(
            directories=directories,
            hardlinks=set(),
            errors=0,
            skipped_hardlinks=0,
            relative_symlinks=0,
            absolute_symlinks=0,
            skipped_snapshots=0,
            total_size=0,
            total_capacity=0,
            starting_directory=starting_directory,
            histograms=histograms,
        )

    def to_dict(self) -> dict[str, object]:
        """Serialize the scan state for a checkpoint."""
        return {
            "format": "fsstats-python-checkpoint",
            "version": 1,
            "directories": self.directories,
            "hardlinks": sorted(self.hardlinks),
            "errors": self.errors,
            "skipped_hardlinks": self.skipped_hardlinks,
            "relative_symlinks": self.relative_symlinks,
            "absolute_symlinks": self.absolute_symlinks,
            "skipped_snapshots": self.skipped_snapshots,
            "total_size": self.total_size,
            "total_capacity": self.total_capacity,
            "starting_directory": self.starting_directory,
            "histograms": {
                name: histogram.to_dict()
                for name, histogram in self.histograms.items()
            },
        }

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> ScanState:
        """Restore and validate scan state from checkpoint data."""
        if data.get("format") != "fsstats-python-checkpoint" or data.get("version") != 1:
            raise ValueError("unsupported checkpoint format or version")
        raw_histograms = data["histograms"]
        if not isinstance(raw_histograms, dict) or set(raw_histograms) != set(
            HISTOGRAM_CONFIG
        ):
            raise ValueError("checkpoint is missing required histograms")
        directories = data["directories"]
        if not isinstance(directories, list) or not all(
            isinstance(path, str) for path in directories
        ):
            raise ValueError("checkpoint directories must be a list of paths")
        return cls(
            directories=directories,
            hardlinks={int(value) for value in data["hardlinks"]},
            errors=int(data["errors"]),
            skipped_hardlinks=int(data["skipped_hardlinks"]),
            relative_symlinks=int(data["relative_symlinks"]),
            absolute_symlinks=int(data["absolute_symlinks"]),
            skipped_snapshots=int(data["skipped_snapshots"]),
            total_size=float(data["total_size"]),
            total_capacity=float(data["total_capacity"]),
            starting_directory=(
                None
                if data["starting_directory"] is None
                else str(data["starting_directory"])
            ),
            histograms={
                name: Histogram.from_dict(value)
                for name, value in raw_histograms.items()
            },
        )


@dataclass
class ScanOptions:
    """Hold command-line options that control a filesystem scan."""

    interrupted: list[bool]
    current_directory: list[str | None]
    checkpoint_path: str | None
    checkpoint_interval: int
    stats: bool
    verbose: bool


def kb_to_print(kilobytes: float) -> str:
    """Format a kilobyte value using the largest suitable unit."""
    if kilobytes > 1024**3:
        return f"{kilobytes / 1024**3:.2f} TB"
    if kilobytes > 1024**2:
        return f"{kilobytes / 1024**2:.2f} GB"
    if kilobytes > 1024:
        return f"{kilobytes / 1024:.2f} MB"
    return f"{kilobytes:.2f} KB"


def seconds_to_print(seconds: float) -> str:
    """Format a duration as days and hours, minutes, and seconds."""
    days = hours = minutes = 0
    if seconds > DAY_SECONDS:
        days = int(seconds / DAY_SECONDS)
        seconds -= days * DAY_SECONDS
    if seconds > 60 * 60:
        hours = int(seconds / (60 * 60))
        seconds -= hours * 60 * 60
    if seconds > 60:
        minutes = int(seconds / 60)
        seconds -= minutes * 60
    if days:
        return f"{days} day{'s' if days > 1 else ''} {hours}:{minutes:02d}:{int(seconds):02d}"
    return f"{hours}:{minutes:02d}:{int(seconds):02d}"


def overhead_percent(size: float, capacity: float) -> float:
    """Return filesystem overhead as a percentage of allocated capacity."""
    return ((capacity - size) / capacity * 100) if capacity else 0


def print_rate(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    prefix: str,
    count: float,
    elapsed: float,
    last_count: int | None = None,
    last_elapsed: float | None = None,
    cwd: str | None = None,
) -> None:
    """Print scan progress and an optional rate for the latest interval."""
    rate = ""
    if last_count is not None and last_elapsed and last_elapsed > 0:
        rate = f" (last {last_count} at {last_count / last_elapsed:.2f} files/sec)"
    elif elapsed > 0:
        rate = f" (at {count / elapsed:.2f} files/sec)"
    location = f', cwd "{cwd}"' if cwd else ""
    print(
        f"{prefix:<10}: processed {int(count)} files in {int(elapsed)} secs"
        f"{rate}{location}"
    )


def _write_csv(state: ScanState, output: TextIO, filesystem: tuple[float, float] | None) -> None:
    output.write(f"#Generated by fsstats v{VERSION_NUM} ({VERSION_DATE})\n")
    output.write(
        "#Comment: This is a comment line that can be modified or repeated before\n"
    )
    output.write("#uploading to record voluntarily added information.\n\n")
    output.write(f"skipped special files,{state.special_files}\n")
    output.write(f"skipped duplicate hardlinks,{state.skipped_hardlinks}\n")
    output.write(f"skipped snapshot dirs,{state.skipped_snapshots}\n")
    output.write(f"total capacity used,{kb_to_print(state.total_capacity)}\n")
    output.write(f"total user data,{kb_to_print(state.total_size)}\n")
    output.write(
        f"percent overhead,{overhead_percent(state.total_size, state.total_capacity) / 100:f}\n"
    )
    if filesystem is not None:
        total, used = filesystem
        output.write(f"Filesystem total,{kb_to_print(total)}\n")
        output.write(f"Filesystem used,{kb_to_print(used)}\n")
    output.write("\n")
    for key, name, unit in CSV_HISTOGRAMS[:9]:
        state.histograms[key].write_csv(output, name, unit)

    symlink_count = state.histograms["symlink_length"].count
    output.write(
        f"relative symlink target pct,"
        f"{_ratio(state.relative_symlinks, symlink_count):f}\n"
    )
    output.write(
        f"absolute symlink target pct,"
        f"{_ratio(state.absolute_symlinks, symlink_count):f}\n"
    )
    for key, name, unit in CSV_HISTOGRAMS[9:]:
        state.histograms[key].write_csv(output, name, unit)


HUMAN_REPORT = (
    ("size", "file size (Regular file's last addressable byte)", "KB"),
    ("capacity", "capacity used (Regular file's space used on disk)", "KB"),
    (
        "positive_overhead",
        "positive overhead (capacity used is larger than or equal to size)",
        "KB",
    ),
    (
        "negative_overhead",
        "negative overhead (size is larger than capacity used)",
        "KB",
    ),
    ("directory_entries", "directory size (entries)", "ents"),
    ("directory_size", "directory size (KB)", "KB"),
    ("filename_length", "filename length", "chars"),
    ("link_count", "link count (regular files)", "links"),
    ("symlink_length", "symlink target length", "chars"),
    ("mtime_files", "time since last modification (regular files)", "days"),
    ("mtime_size", "time since last modification (size of regular files by age)", "days"),
    ("ctime_files", "time since inode change (regular files)", "days"),
    ("ctime_size", "time since inode change (size of regular files by age)", "days"),
    ("atime_files", "time since last access (regular files)", "days"),
    ("atime_size", "time since last access (size of regular files by age)", "days"),
)


def _write_human_report(state: ScanState) -> None:
    """Print the report's human-readable section."""
    print("\n----- BEGIN NORMAL -----")
    print(
        f"total {kb_to_print(state.total_capacity)} used to store "
        f"{kb_to_print(state.total_size)} user data, overhead "
        f"{overhead_percent(state.total_size, state.total_capacity):.2f}%\n"
    )
    for key, description, unit in HUMAN_REPORT:
        print(
            f"{description}: bucket range, count, percent/cumulative count, "
            "value, percent/cumulative value."
        )
        state.histograms[key].print_text("  ", unit)
        if key == "symlink_length":
            histogram_count = state.histograms[key].count
            relative = _ratio(state.relative_symlinks, histogram_count) * 100
            absolute = _ratio(state.absolute_symlinks, histogram_count) * 100
            print(f"symlink targets: {relative:.2f}% relative, {absolute:.2f}% absolute")
        print()
    print("----- END NORMAL -----")


def print_report(
    state: ScanState,
    dump_file: str | None,
    output_file: str | None,
    filesystem: tuple[float, float] | None,
) -> None:
    """Write CSV and human-readable reports, and optionally checkpoint."""
    if output_file:
        with open(
            output_file,
            "w",
            encoding="utf-8",
            errors="surrogateescape",
            newline="",
        ) as output:
            _write_csv(state, output, filesystem)
        print(f"CSV WRITTEN TO {output_file}")
    else:
        print("\n----- BEGIN CSV -----")
        _write_csv(state, sys.stdout, filesystem)
        print("----- END CSV -----")
    _write_human_report(state)
    if dump_file:
        write_checkpoint(state, dump_file)


def write_checkpoint(state: ScanState, path: str) -> None:
    """Write scan state as JSON to a checkpoint file."""
    with open(path, "w", encoding="utf-8") as checkpoint:
        json.dump(state.to_dict(), checkpoint, indent=2, sort_keys=True)
        checkpoint.write("\n")


def load_checkpoint(path: str) -> ScanState:
    """Load and validate scan state from a JSON checkpoint."""
    with open(path, encoding="utf-8") as checkpoint:
        data = json.load(checkpoint)
    if not isinstance(data, dict):
        raise ValueError("checkpoint root must be a JSON object")
    return ScanState.from_dict(data)


def usage(program: str) -> None:
    """Print command-line usage information."""
    print(f"{program}: usage: {program} [options] path [path ...]")
    print("Options include:")
    print("  -c ckptfile        write checkpoint before exiting normally")
    print("  -h                 print this help")
    print("  -i minutes         periodic checkpoint interval (default: 10; 0 disables)")
    print("  -o outfile         write results to named file in CSV format")
    print("  -r ckptfile        resume from a Python JSON checkpoint")
    print("  -s                 print detailed timing statistics")
    print("  -v                 verbose mode")


def _filesystem_info(path: str, errors: list[int]) -> tuple[float, float] | None:
    statvfs = getattr(os, "statvfs", None)
    if statvfs is None:
        return None
    try:
        info = statvfs(path)
    except OSError as error:
        print(f"{os.path.basename(sys.argv[0])}: can't statfs {path}: {error}", file=sys.stderr)
        errors[0] += 1
        return None
    block_size = info.f_frsize or info.f_bsize
    total = info.f_blocks * block_size / 1024
    available = info.f_bavail * block_size / 1024
    print(
        f"filesystem {path}: total {kb_to_print(total)}, "
        f"used {kb_to_print(total - available)}, {info.f_files} files "
        f"(estimated runtime {seconds_to_print(info.f_files / DEFAULT_RATE)})"
    )
    return total, total - available


def _root_metadata(state: ScanState, roots: list[str]) -> None:
    for root in roots:
        try:
            root_stat = os.lstat(root)
        except OSError as error:
            raise RuntimeError(f"cannot stat root of tree: {root}: {error}") from error
        if not stat.S_ISDIR(root_stat.st_mode):
            raise RuntimeError(f"specified root: {root}, not a directory")
        state.histograms["filename_length"].add(len(os.fsencode(root)))
        size = root_stat.st_size / 1024
        capacity = getattr(root_stat, "st_blocks", 0) / 2
        state.total_size += size
        state.total_capacity += capacity
        _add_overhead(state, size, capacity)


def _add_overhead(state: ScanState, size: float, capacity: float) -> None:
    if capacity >= size:
        state.histograms["positive_overhead"].add(
            capacity - size, bucket_value=size
        )
    else:
        state.histograms["negative_overhead"].add(
            size - capacity, bucket_value=size
        )


def scan(  # pylint: disable=too-many-locals,too-many-branches,too-many-statements
    state: ScanState,
    args: ScanOptions,
    filesystem: tuple[float, float] | None,
) -> None:
    """Traverse pending directories and update scan statistics."""
    started = time.time()
    last_report = started
    since_report = 0
    last_checkpoint = started
    stat_total_elapsed = 0.0
    stat_count = 0
    interrupted = args.interrupted
    current_directory = args.current_directory
    checkpoint_path = args.checkpoint_path
    checkpoint_interval = args.checkpoint_interval

    while state.directories:
        if interrupted[0]:
            break
        directory = state.directories.pop()
        current_directory[0] = directory
        try:
            with os.scandir(directory) as entries:
                names = sorted(
                    entry.name
                    for entry in entries
                    if entry.name not in (".", "..")
                )
        except OSError as error:
            print(
                f"{os.path.basename(sys.argv[0])}: cannot open directory "
                f"{directory}; skipping: {error}",
                file=sys.stderr,
            )
            state.errors += 1
            continue

        state.histograms["directory_entries"].add(len(names))
        try:
            directory_stat = os.lstat(directory)
            state.histograms["directory_size"].add(directory_stat.st_size / 1024)
        except OSError as error:
            print(
                f"{os.path.basename(sys.argv[0])}: cannot stat directory "
                f"{directory}; skipping size: {error}",
                file=sys.stderr,
            )
            state.errors += 1

        for name in names:
            path = os.path.join(directory, name)
            before_stat = time.perf_counter() if args.stats else 0
            try:
                item_stat = os.lstat(path)
            except OSError as error:
                if args.stats:
                    stat_total_elapsed += time.perf_counter() - before_stat
                    stat_count += 1
                print(
                    f"{os.path.basename(sys.argv[0])}: cannot stat {path}; "
                    f"skipping: {error}",
                    file=sys.stderr,
                )
                state.errors += 1
                continue
            if args.stats:
                stat_total_elapsed += time.perf_counter() - before_stat
                stat_count += 1
                if stat_count >= 1000:
                    print(
                        f"{os.path.basename(sys.argv[0])}: avg stat "
                        f"{stat_total_elapsed * 1000 / stat_count:.2f} msec",
                        file=sys.stderr,
                    )
                    stat_total_elapsed = 0
                    stat_count = 0

            state.histograms["filename_length"].add(len(os.fsencode(name)))
            is_regular = stat.S_ISREG(item_stat.st_mode)
            is_directory = stat.S_ISDIR(item_stat.st_mode)
            is_symlink = stat.S_ISLNK(item_stat.st_mode)
            inode = item_stat.st_ino
            if is_regular and item_stat.st_nlink > 1:
                if inode in state.hardlinks:
                    state.skipped_hardlinks += 1
                    should_count = True
                else:
                    state.hardlinks.add(inode)
                    should_count = False
            else:
                should_count = False
            if should_count:
                # The Perl version still counts this name and progress slot,
                # but skips all size, type, and age statistics for duplicates.
                pass
            else:
                size = item_stat.st_size / 1024
                capacity = getattr(item_stat, "st_blocks", 0) / 2
                state.total_size += size
                state.total_capacity += capacity

                if is_regular or is_directory or is_symlink:
                    _add_overhead(state, size, capacity)

                if is_directory:
                    if name == ".snapshot":
                        print(f"skipping snapshot dir {path}")
                        state.skipped_snapshots += 1
                    else:
                        state.directories.append(path)
                elif is_regular:
                    state.histograms["size"].add(size)
                    state.histograms["capacity"].add(capacity)
                    state.histograms["link_count"].add(item_stat.st_nlink)
                    now = time.time()
                    mtime_age = (now - item_stat.st_mtime) / DAY_SECONDS
                    ctime_age = (now - item_stat.st_ctime) / DAY_SECONDS
                    atime_age = (now - item_stat.st_atime) / DAY_SECONDS
                    for prefix, age in (
                        ("mtime", mtime_age),
                        ("ctime", ctime_age),
                        ("atime", atime_age),
                    ):
                        state.histograms[f"{prefix}_files"].add(age)
                        state.histograms[f"{prefix}_size"].add(age, size)
                elif is_symlink:
                    state.histograms["symlink_length"].add(item_stat.st_size)
                    try:
                        target = os.readlink(path)
                    except OSError as error:
                        print(
                            f"{os.path.basename(sys.argv[0])}: cannot readlink "
                            f"{path}; skipping: {error}",
                            file=sys.stderr,
                        )
                        state.errors += 1
                    else:
                        if os.path.isabs(target):
                            state.absolute_symlinks += 1
                        else:
                            state.relative_symlinks += 1
                else:
                    state.special_files += 1

            now = time.time()
            since_report += 1
            if since_report >= REPORT_INTERVAL:
                print_rate(
                    "running",
                    state.histograms["filename_length"].count,
                    now - started,
                    since_report,
                    now - last_report,
                    directory,
                )
                if args.verbose:
                    print_report(state, None, None, filesystem)
                since_report = 0
                last_report = now

            if checkpoint_interval and now - last_checkpoint > checkpoint_interval * 60:
                if checkpoint_path is None:
                    raise RuntimeError("periodic checkpoint has no output path")
                print(
                    f"{os.path.basename(sys.argv[0])}: checkpointing to "
                    f"{checkpoint_path}...",
                    end="",
                )
                write_checkpoint(state, checkpoint_path)
                print("done.")
                last_checkpoint = now


def _signal_handler(
    _signum: int,
    _frame: object,
    interrupted: list[bool],
    directory: list[str | None],
) -> None:
    """Record the first signal as a request to stop and checkpoint."""
    if not interrupted[0]:
        interrupted[0] = True
        print(f"INTERRUPTED in {directory[0]}: shutting down")
    else:
        print("Second signal received: immediate shutdown")
        raise SystemExit(1)


def main(  # pylint: disable=R0914,R0911,R0912,R0915
    argv: list[str] | None = None,
) -> int:
    """Parse arguments, run or resume a scan, and return its exit status."""
    program = os.path.basename(sys.argv[0])
    started_at = time.time()
    try:
        options, roots = getopt.getopt(
            sys.argv[1:] if argv is None else argv, "c:hi:o:r:sqv"
        )
    except getopt.GetoptError as error:
        print(f"{program}: {error}", file=sys.stderr)
        usage(program)
        return 2

    if any(option == "-h" for option, _ in options):
        usage(program)
        return 0

    values: dict[str, str | bool] = {
        "-c": "",
        "-i": str(DEFAULT_CHECKPOINT_INTERVAL),
        "-o": "",
        "-r": "",
        "-s": False,
        "-v": False,
    }
    for option, value in options:
        if option in ("-c", "-i", "-o", "-r"):
            values[option] = value
        elif option == "-s":
            values[option] = True
        elif option == "-v":
            values[option] = True
        # -q is accepted by the Perl getopt string but has no behavior.

    try:
        checkpoint_interval = int(str(values["-i"]))
        if checkpoint_interval < 0:
            raise ValueError
    except ValueError:
        print(f"{program}: checkpoint interval must be a non-negative integer", file=sys.stderr)
        return 2

    checkpoint_file = str(values["-c"]) or None
    output_file = str(values["-o"]) or None
    reload_file = str(values["-r"]) or None
    verbose = bool(values["-v"])
    stats = bool(values["-s"])
    if not roots:
        roots = ["."]

    print(
        f"fsstats v{VERSION_NUM} ({VERSION_DATE}) "
        "Copyright (c) 2005, 2007 Panasas, Inc."
    )
    filesystem = None
    errors = [0]
    if reload_file:
        try:
            state = load_checkpoint(reload_file)
        except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError) as error:
            print(f"{program}: couldn't load checkpoint {reload_file}: {error}", file=sys.stderr)
            return 1
        print(
            f"Loaded checkpoint from {reload_file}: processed "
            f"{int(state.histograms['filename_length'].count)} files in previous run"
        )
        if not state.starting_directory:
            state.starting_directory = os.getcwd()
            print(
                f"{program}: No starting directory in checkpoint; assuming cwd "
                f"({state.starting_directory})",
                file=sys.stderr,
            )
        else:
            try:
                os.chdir(state.starting_directory)
            except OSError as error:
                print(
                    f"{program}: Can't chdir to old starting directory "
                    f"{state.starting_directory}: {error}",
                    file=sys.stderr,
                )
    else:
        state = ScanState.new(roots, os.getcwd())
        for root in roots:
            info = _filesystem_info(root, errors)
            if info is not None:
                filesystem = info
        state.errors += errors[0]
        try:
            _root_metadata(state, roots)
        except RuntimeError as error:
            print(f"{program}: {error}", file=sys.stderr)
            return 1

    interrupted = [False]
    current_directory: list[str | None] = [None]
    for signum in (signal.SIGINT, getattr(signal, "SIGQUIT", None), signal.SIGTERM):
        if signum is not None:
            signal.signal(
                signum,
                lambda received, frame: _signal_handler(
                    received, frame, interrupted, current_directory
                ),
            )

    temporary_checkpoint: str | None = None
    if checkpoint_interval:
        if checkpoint_file:
            temporary_checkpoint = checkpoint_file
        else:
            descriptor, temporary_checkpoint = tempfile.mkstemp(
                prefix="fsstats.", dir=tempfile.gettempdir()
            )
            os.close(descriptor)
        print(
            f"{program}: checkpointing every {checkpoint_interval} minute"
            f"{'s' if checkpoint_interval != 1 else ''} to {temporary_checkpoint}"
        )

    scan_args = ScanOptions(
        interrupted=interrupted,
        current_directory=current_directory,
        checkpoint_path=temporary_checkpoint,
        checkpoint_interval=checkpoint_interval,
        stats=stats,
        verbose=verbose,
    )
    try:
        scan(state, scan_args, filesystem)
    except (OSError, ValueError) as error:
        print(f"{program}: {error}", file=sys.stderr)
        return 1

    was_interrupted = interrupted[0]
    if not was_interrupted:
        print("----- CUT HERE ----- REPORT FOLLOWS ----- CUT HERE -----")
        print(f"Generated by fsstats v{VERSION_NUM} ({VERSION_DATE})")
    print_rate(
        "interrupted" if was_interrupted else "complete",
        state.histograms["filename_length"].count,
        time.time() - started_at,
    )
    if state.skipped_hardlinks:
        print(f"Skipped {state.skipped_hardlinks} duplicate hardlinked files")
    if state.skipped_snapshots:
        print(f"Skipped {state.skipped_snapshots} snapshot dirs")
    if state.special_files:
        print(f"Skipped {state.special_files} special files")
    if state.errors:
        print(f"Encountered {state.errors} errors while walking filesystem tree")
        print("RESULTS MAY BE INCOMPLETE")
    try:
        print_report(state, checkpoint_file, output_file, filesystem)
    except OSError as error:
        print(f"{program}: can't write report/checkpoint: {error}", file=sys.stderr)
        return 1

    if was_interrupted:
        descriptor, path = tempfile.mkstemp(prefix="fsstats.", dir=tempfile.gettempdir())
        with os.fdopen(descriptor, "w", encoding="utf-8") as checkpoint:
            json.dump(state.to_dict(), checkpoint, indent=2, sort_keys=True)
            checkpoint.write("\n")
        print(f"Interrupted while running.  Saving checkpoint to {path}.", file=sys.stderr)
        print(f'Restart with "{program} -r {path}".', file=sys.stderr)

    if checkpoint_interval and not checkpoint_file and temporary_checkpoint:
        try:
            os.unlink(temporary_checkpoint)
        except OSError:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
