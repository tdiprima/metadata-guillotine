# Metadata Guillotine

A folder watcher that strips every trace of hidden metadata — EXIF GPS tags, document revision history, embedded thumbnails, LSB steganography — from files the moment they land, then destroys the originals.

## Every file you share is a leak

A phone photo carries GPS coordinates, device serial numbers, and timestamps in its EXIF block. An office document carries author names, edit history, and deleted-but-not-really content in its internal XML. A "clean-looking" PNG can carry a payload hidden in the low bits of its pixels that no viewer will ever show you. None of this is visible in the file itself — it just rides along until someone with the right tool reads it back out. Sharing files without checking first means quietly handing over data you never meant to send.

## Drop it in, get back something that tells nothing

Guillotine watches a folder (`dirty/`) and, the moment a file settles, runs it through a pipeline: claim the original by moving it into a private staging folder, validate it is safe to touch, copy it to a private scratch space (never inside `clean/`), scrub it with the strategy that matches its kind, wipe filesystem timestamps, publish it in one step under a randomized name in `clean/`, then securely shred the original with multiple overwrite passes.

Each file kind gets a purpose-built strategy:

- **Images** — turned upright, then re-encoded from raw pixels alone (dropping every EXIF/ICC/XMP tag in the process), with the low bit of every channel flattened on lossless formats to destroy any LSB-steganography payload (16-bit grayscale keeps its depth; other high-bit-depth images are quarantined, because re-encoding would lose pixel data), then run through `mat2` or `exiftool` as a final tag sweep.
- **Documents** (PDF, Office formats, ODF, EPUB, SVG) — rebuilt with `mat2`, which strips revision history and embedded thumbnails that tag-only tools leave behind. PDF pages are redrawn as images, so text in a clean PDF can no longer be selected or searched.
- **Audio/video** — remuxed with `ffmpeg`, copying the streams bit-for-bit into a fresh container with all metadata and chapters dropped — no re-encode, no quality loss.

Anything that can't be verified safe (symlinks, hard-linked files, executables, oversized files, unsupported types) is quarantined instead of processed, so a bad file never blocks the queue or gets silently skipped.

## A concrete run

```
$ cp vacation_photo.jpg dirty/
$ python main.py once
```

```json
{"event": "scrub", "status": "ok", "source": "vacation_photo.jpg",
 "output": "/clean/f7a9c2e1a90b4d13.jpg", "kind": "image",
 "steps": ["reencode", "strip_with_mat2"], "original_shredded": true}
```

`vacation_photo.jpg` is gone — shredded, not just deleted. In its place, `clean/f7a9c2e1a90b4d13.jpg` holds the same picture with no GPS tag, no camera serial number, no hidden payload, and no name tying it back to the original.

## Usage

Requires Python 3.13+ and at least one external stripper on `PATH`: [`mat2`](https://github.com/jvoisin/mat2) (preferred — needed for PDF/Office/ODF/EPUB; see [Installing mat2](#installing-mat2)) or `exiftool` (tags only; also needed for 16-bit images, which `mat2` would reduce to 8-bit). Install `ffmpeg` too if you want audio/video support.

```bash
uv sync
python main.py             # watch dirty/ continuously
python main.py once        # drain dirty/ once and exit
```

### Installing mat2

`uv sync` does not install `mat2`, and `pip install mat2` alone is not enough: it also needs native libraries (Poppler, Cairo, GdkPixbuf, librsvg) and their GObject bindings.

**macOS, with conda** (prebuilt; about a minute):

```bash
conda create -n mat2 --override-channels -c conda-forge python=3.13 pip \
  pygobject pycairo poppler librsvg gdk-pixbuf gobject-introspection mutagen
conda run -n mat2 pip install --no-deps mat2==0.15.0

# Put mat2 on PATH (~/.local/bin must be on it)
mkdir -p ~/.local/bin
ln -s "$(conda run -n mat2 which mat2)" ~/.local/bin/mat2
```

**macOS, with Homebrew:** `brew install mat2`. On Intel Macs this may compile many dependencies from source, which is slow.

**Debian/Ubuntu:** `sudo apt install mat2`

Check it:

```bash
mat2 --check-dependencies
```

`once` and `anonymize.py` exit with status `1` if any file failed or was rejected, and `2` for bad settings. Stopping the watcher (Ctrl-C or SIGTERM) waits for the files being scrubbed right now, which can take minutes for a large video.

Configure via environment variables or a `guillotine.conf` file (`KEY=VALUE`, env wins). A file named with `--config` or `GUILLOTINE_CONFIG_FILE` must exist; only the default `./guillotine.conf` is optional:

| Variable | Default | Meaning |
|---|---|---|
| `GUILLOTINE_DIRTY_DIR` | `./dirty` | Folder watched for incoming files |
| `GUILLOTINE_CLEAN_DIR` | `./clean` | Where scrubbed files are published |
| `GUILLOTINE_QUARANTINE_DIR` | `./quarantine` | Where rejected files are moved |
| `GUILLOTINE_RANDOMIZE_NAMES` | `true` | Replace filenames with random hex |
| `GUILLOTINE_SHRED_ORIGINAL` | `true` | Overwrite-and-delete the original |
| `GUILLOTINE_SHRED_PASSES` | `1` | Overwrite passes (1–8) |
| `GUILLOTINE_REENCODE_IMAGES` | `true` | Re-encode images from raw pixels |
| `GUILLOTINE_JPEG_QUALITY` | `95` | Quality used when re-encoding JPEGs |
| `GUILLOTINE_MAX_FILE_MB` | `2048` | Reject files larger than this |
| `GUILLOTINE_WORKERS` | `2` | Concurrent scrub workers |
| `GUILLOTINE_LOG_LEVEL` / `GUILLOTINE_LOG_FORMAT` | `INFO` / `json` | Logging verbosity and format |

Run the test suite with:

```bash
PYTHONPATH=. uv run pytest
```

<br>
