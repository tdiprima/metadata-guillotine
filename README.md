# 🪓 Metadata Guillotine

Your files are snitching on you. Let's fix that.

Metadata Guillotine scrubs hidden data from your files before you share them. Drop files into a watched folder or sanitize individual files on demand.

## 🕵️ What Gets Wiped?

- EXIF data — GPS, timestamps, camera details
- Document revision history and author information
- Embedded thumbnails
- LSB steganography in lossless images
- Audio/video metadata and chapters
- Identifying filenames and filesystem timestamps

## ⚡ How It Works

- 📥 **dirty/** — Drop your files here.
- 🧹 **Scrub** — Strip hidden data using format-specific tools.
- ✨ **clean/** — Get sanitized files with randomized names.
- 🚧 **quarantine/** — Unsafe or unsupported files go here.

**⚠️ Originals are overwritten and deleted by default.** Keep backups if you need them.

## 📂 Supported Files

| Type | Strategy |
|---|---|
| Images | Pixel re-encoding, LSB clearing, metadata removal |
| Documents | Rebuilt with `mat2` |
| Audio/Video | Remuxed with `ffmpeg` without re-encoding |

PDFs are rasterized, so searchable and selectable text is lost.

## 🚀 Quick Start

Requires Python 3.13+, `uv`, and the appropriate external tools.

**Ubuntu/Debian:**

```bash
sudo apt install mat2 libimage-exiftool-perl ffmpeg
```

**macOS:**

```bash
brew install mat2 exiftool ffmpeg
```

**Install and run:**

```bash
uv sync

# Watch continuously
uv run python main.py

# Process the queue once
uv run python main.py once
```

## ⚙️ Configuration

Customize directories, shredding, image quality, worker count, and logging. To start, copy `.env.example` to `.env`. The first place that sets a value wins: environment variables, then `guillotine.conf` (or the file named with `--config`), then `.env`.

Environment variables take precedence.

## 🧪 Testing

```bash
PYTHONPATH=. uv run pytest
```

## 🔒 Privacy First

No unnecessary data. No silent failures. No metadata drama.

Metadata removal reduces information leakage but doesn't guarantee anonymity or forensic-proof deletion.

**Share the file, not your life.**

<br>
