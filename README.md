# fsstats

`fsstats.py` walks one or more directory trees on a Linux/POSIX filesystem and
reports file sizes, allocated capacity, directory-entry counts, filename and
symlink lengths, hard links, and regular-file ages. It does not follow
symbolic links when walking directories. The report includes text output and
a CSV section that can be written to a separate file.

The port uses only the Python standard library. Python 3.10 or later is
required.

## Run

```sh
python3 fsstats.py [options] path [path ...]
```

With no path, the current directory is scanned. To make the script directly
executable:

```sh
chmod +x fsstats.py
./fsstats.py /home
```

Options:

| Option | Meaning |
| --- | --- |
| `-c FILE` | Write a checkpoint at regular intervals and when the scan completes. |
| `-h` | Show help. |
| `-i MINUTES` | Periodic checkpoint interval; default is 10 minutes. Use `0` to disable periodic checkpoints. |
| `-o FILE` | Write CSV output to `FILE`; text output remains on stdout. |
| `-r FILE` | Resume from a checkpoint created by this Python port. Positional paths are ignored. |
| `-s` | Print average `lstat` timing every 1,000 entries. |
| `-v` | Print a full report every 10,000 entries. |

When periodic checkpointing is enabled without `-c`, a temporary checkpoint is
created and removed after a normal run. If interrupted, the current state is
saved to a temporary file and its path is printed so the scan can be resumed.
`SIGINT`, `SIGQUIT` where available, and `SIGTERM` request a checkpointed
shutdown.

Example:

```sh
python3 fsstats.py -i 5 -c /tmp/home.json -o /tmp/home.csv /home
python3 fsstats.py -r /tmp/home.json -o /tmp/home.csv
```

## Plot a report

Install the plotting dependency and generate CSV output:

```sh
python3 -m pip install -r requirements.txt
python3 fsstats.py -o /tmp/home.csv /home
```

By default, the plotter displays the file-size histogram with bucket counts.
Choose another histogram, plot a different metric, or save an image instead:

```sh
python3 plotResults.py /tmp/home.csv --list
python3 plotResults.py /tmp/home.csv --histogram "mtime (files)" --metric percent
python3 plotResults.py /tmp/home.csv --histogram "capacity used" --metric value -o /tmp/capacity.png
```

`--metric` accepts `count`, `percent`, `value`, or `value-percent`. The input
may be the CSV file written with `fsstats.py -o`, or a captured stdout report
containing its delimited CSV section.

## Checkpoint compatibility

Checkpoints are JSON and can be resumed by `fsstats.py`. The original Perl
script stored Perl code in checkpoint files and evaluated that code on reload;
this port deliberately does not execute or import Perl checkpoints. A scan
started here should use its JSON checkpoint when resumed.

As in the Perl implementation, the count of special files encountered before
a checkpoint is not retained when resuming.

`ctime` retains POSIX meaning: it is the time of the last inode metadata change,
not a guaranteed file creation timestamp. File lengths are measured in
filesystem-encoded bytes. Allocated capacity uses `st_blocks` where the
filesystem exposes it, in 512-byte units, as in the Perl implementation.

## Behavior inherited from the Perl version

Hard-linked regular files are counted once by inode number, while each name is
included in the filename-length histogram. `.snapshot` directories are
counted but not traversed. Special files contribute to the overall size and
capacity totals but do not get regular-file histograms. Directory traversal is
depth-first and does not follow symlinked directories.

The original program had a `-q` option parsed but no behavior attached to it;
this port accepts it as a no-op for command-line compatibility.

## License

The original `fsstats` program identifies itself as GPL-2.0-or-later. This
port is derived from that program and retains the same license terms; see the
source file's copyright and license notice and the
[GNU GPL v2 text](https://www.gnu.org/licenses/old-licenses/gpl-2.0.html).
