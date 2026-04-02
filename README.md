# dymo-640cb

**Open-source BLE printing for the DYMO LabelManager Executive 640CB**

![Python 3.10+](https://img.shields.io/badge/python-3.10+-blue.svg)
![License MIT](https://img.shields.io/badge/license-MIT-green.svg)
![PRs Welcome](https://img.shields.io/badge/PRs-welcome-brightgreen.svg)

---

The first public reverse-engineering of the DYMO LabelManager Executive 640CB's Bluetooth Low Energy print protocol. Print text, QR codes, barcodes, and arbitrary images directly from Python -- no DYMO software required.

The 640CB is a professional-grade thermal transfer label printer using D1 tapes (6--24mm). Despite sharing a BLE service structure with the LetraTag 200B, its print protocol is substantially different and was previously undocumented. This project changes that.

## Table of Contents

- [Quick Start](#quick-start)
- [Protocol Documentation](#protocol-documentation)
  - [BLE Service](#ble-service)
  - [Transport Layer](#transport-layer)
  - [Print Command Sequence](#print-command-sequence)
  - [ESC Command Reference](#esc-command-reference)
  - [Image Encoding](#image-encoding)
  - [Response Codes](#response-codes)
- [Key Discovery: bpp=0x81](#key-discovery-bpp0x81)
- [640CB vs LetraTag 200B](#640cb-vs-letratag-200b)
- [Examples](#examples)
  - [Print Text](#print-text)
  - [Print QR Code](#print-qr-code)
  - [Print Barcode (Code 128B)](#print-barcode-code-128b)
- [Tape Sizes](#tape-sizes)
- [Troubleshooting](#troubleshooting)
- [How This Was Reverse-Engineered](#how-this-was-reverse-engineered)
- [Contributing](#contributing)
- [Credits](#credits)
- [License](#license)

## Quick Start

```bash
pip install bleak
```

Print "Hello World" in 10 lines:

```python
import asyncio
from dymo640cb import scan_and_connect, print_text

async def main():
    async with scan_and_connect() as printer:
        await print_text(printer, "Hello World")

asyncio.run(main())
```

Or use the raw protocol directly:

```python
import asyncio
import struct
from bleak import BleakClient, BleakScanner

async def main():
    # Scan for the 640CB
    devices = await BleakScanner.discover(timeout=5.0)
    target = next(d for d in devices if "640" in (d.name or "").lower())

    async with BleakClient(target.address, timeout=15.0) as client:
        # Find DYMO characteristics
        write_char = notify_char = None
        for service in client.services:
            for char in service.characteristics:
                uuid = str(char.uuid)
                if uuid.startswith("be3dd651"):
                    write_char = char
                elif uuid.startswith("be3dd652"):
                    notify_char = char

        # Subscribe to responses
        responses = []
        await client.start_notify(notify_char, lambda s, d: responses.append(d))

        # Build a simple 20-column black bar image
        width = 20
        image = bytearray(width * 16)
        for col in range(width):
            for py in range(50, 78):  # centered band on 12mm tape
                byte_idx = col * 16 + (15 - py // 8)
                bit_idx = 7 - (py % 8)
                image[byte_idx] |= (1 << bit_idx)

        # Assemble the ESC command payload
        payload = bytearray()
        payload += bytes([0x1B, 0x73, 0x9A, 0x02, 0x00, 0x00])  # START
        payload += bytes([0x1B, 0x23, 0x01])                      # COPIES = 1
        payload += bytes([0x1B, 0x44, 0x81, 0x02])                # ESC D, bpp=0x81, align=2
        payload += struct.pack('<I', width)                        # width (LE)
        payload += struct.pack('<I', 128)                          # height = 128 (always)
        payload += image                                           # image data
        payload += bytes([0x1B, 0x70, 0x30])                      # CUT
        payload += bytes([0x1B, 0x41])                             # STATUS
        payload += bytes([0x1B, 0x51])                             # END

        # Wrap in BLE transport header + chunk
        header = bytearray([0xFF, 0xF0, 0x12, 0x34])
        header += struct.pack('<I', len(payload))
        header.append(sum(header) & 0xFF)

        chunk = bytearray([0x00]) + payload + bytes([0x12, 0x34])

        # Send
        await client.write_gatt_char(write_char, bytes(header))
        await asyncio.sleep(0.3)
        await client.write_gatt_char(write_char, bytes(chunk))
        await asyncio.sleep(5)

        print(f"Responses: {[r.hex() for r in responses]}")
        await client.stop_notify(notify_char)

asyncio.run(main())
```

## Protocol Documentation

### BLE Service

The 640CB advertises as `LME640CB F0F5BD52527E` (the suffix is the device MAC address).

| Characteristic | UUID Prefix | Properties | Purpose |
|---|---|---|---|
| Service | `be3dd650-2b3e-...` | -- | Main DYMO service |
| Write | `be3dd651-2b3e-...` | write | Send commands to printer |
| Notify | `be3dd652-2b3e-...` | notify | Receive responses |
| Status | `be3dd653-2b3e-...` | read, write, notify | Status counter |

Full UUID format: `be3dd65X-2b3e-42f1-99c1-f0f749dd0678`

The middle segment `2b3e` identifies the 640CB. The LetraTag 200B uses `2b3d`. Match devices by the prefix `be3dd650` to support both.

**Device information** (standard GATT characteristics):

| Characteristic | UUID | Value |
|---|---|---|
| Manufacturer | `0x2A29` | Newell |
| Model | `0x2A24` | LME640CB |
| Serial | `0x2A25` | *(per device)* |
| Hardware Rev | `0x2A27` | SA15 |
| Firmware | `0x2A26` | 0000.0002 |

### Transport Layer

All print data is wrapped in a transport layer shared with the LetraTag 200B:

```
Header (9 bytes):
  FF F0 12 34 [payload_length: 4 bytes, little-endian] [checksum: 1 byte]

  checksum = (sum of first 8 header bytes) & 0xFF
```

The payload is split into chunks:

```
Chunk format:
  [chunk_index: 1 byte] [chunk_data: up to 494 bytes]

Rules:
  - Last chunk appends trailer bytes: 12 34
  - Chunk index skips value 27 (0x1B) to avoid ESC collisions
    (if index >= 27, send index + 1)
  - Maximum chunk data size: 494 bytes
```

For small payloads (under 494 bytes), this simplifies to:

```
Header:   FF F0 12 34 [len 4B LE] [checksum]
Chunk 0:  00 [payload] 12 34
```

### Print Command Sequence

A complete print job requires these ESC commands in order:

```
1. ESC s [jobId: 4 bytes]        -- Start job
2. ESC # [count: 1 byte]         -- Number of copies (REQUIRED!)
3. ESC D [bpp] [align] [w: 4B LE] [h: 4B LE] [image_data]
                                  -- Print bitmap data
4. ESC p [mode: 1 byte]          -- Cut tape
5. ESC A                         -- Request status
6. ESC Q                         -- End job
```

**Critical parameters for ESC D:**

| Parameter | Value | Notes |
|---|---|---|
| bpp | `0x81` (129) | **NOT 1!** This is the key discovery. See below. |
| align | `0x02` | Only value that works. 0x00 and 0x01 produce no output. |
| width | variable | Number of columns, 4 bytes little-endian |
| height | `0x80` (128) | Always 128, regardless of physical tape width |
| image_data | width x 16 bytes | Column-major bitmap |

**Cut modes for ESC p:**

| Value | Behavior |
|---|---|
| `0x30` | Auto-cut (single copy) |
| `0x31` | No cut (for multi-copy jobs) |

### ESC Command Reference

| Command | Char | Hex | Format | Description |
|---|---|---|---|---|
| START | `s` | `0x73` | `ESC s [jobId: 4B]` | Start print job |
| MEDIA_TYPE | `M` | `0x4D` | `ESC M [mediaId: 1B] [pad: 3B]` | Set media type |
| PRINT_DENSITY | `C` | `0x43` | `ESC C [density]` | Set print density |
| NUMBER_OF_COPIES | `#` | `0x23` | `ESC # [count: 1B]` | Set copy count |
| PRINT_DATA | `D` | `0x44` | `ESC D [bpp] [align] [w: 4B] [h: 4B] [data]` | Send bitmap |
| FORM_FEED | `E` | `0x45` | `ESC E` | Advance tape (less reliable than CUT) |
| CUT | `p` | `0x70` | `ESC p [mode: 1B]` | Cut tape |
| STATUS | `A` | `0x41` | `ESC A` | Request printer status |
| END | `Q` | `0x51` | `ESC Q` | End print job |

### Image Encoding

Images are encoded as **column-major bitmaps**. Each column is 16 bytes (128 bits), representing the full print head height.

**Key details:**

- **Column-major**: the image is transmitted one vertical column at a time, left to right
- **Reversed byte order**: byte 0 = bottom 8 pixels, byte 15 = top 8 pixels (opposite of what you might expect)
- **MSB first**: within each byte, bit 7 is the topmost pixel of that 8-pixel group
- **1 = black, 0 = white**
- **Total image size**: `width * 16` bytes

**Python encoding function:**

```python
def encode_image(pixels, width, height=128):
    """
    Encode a 2D pixel array into 640CB image format.

    Args:
        pixels: 2D array where pixels[col][row] is True/1 for black
        width: number of columns
        height: always 128 for the 640CB

    Returns:
        bytearray of width * 16 bytes
    """
    image = bytearray(width * 16)

    for col in range(width):
        for py in range(height):
            if pixels[col][py]:
                byte_idx = col * 16 + (15 - py // 8)  # reversed: 15=top, 0=bottom
                bit_idx = 7 - (py % 8)                  # MSB first
                image[byte_idx] |= (1 << bit_idx)

    return image
```

**Visual explanation of the byte layout for one column:**

```
Byte 15: pixels  0- 7   (top of print head)
Byte 14: pixels  8-15
Byte 13: pixels 16-23
...
Byte  1: pixels 112-119
Byte  0: pixels 120-127  (bottom of print head)

Within each byte:
  bit 7 = topmost pixel of that group
  bit 0 = bottommost pixel of that group
```

### Response Codes

The printer responds via the notify characteristic:

| Response | Meaning |
|---|---|
| `1B 52 00` | Success |
| `1B 52 01` | Success (variant) |
| `1B 52 05` | Error -- invalid format or data |

The printer sends `1B 52 00` after the START command, and again after a successful print.

## Key Discovery: bpp=0x81

The single most important finding in this reverse-engineering effort is the `bpp` (bits-per-pixel) parameter value.

The LetraTag 200B uses `bpp=1`. The 640CB requires `bpp=0x81` (decimal 129). This is not a bits-per-pixel count -- it is a mode flag that tells the printer to use the full 128-pixel print head with reversed byte ordering.

**What happens with wrong bpp values:**

| bpp value | Result |
|---|---|
| `0x01` | Only prints bottom half of tape |
| `0x02` | Accepted but nothing prints |
| `0x08` | Accepted but nothing prints |
| `0x81` | Correct full-height output |

This value was found by decompiling the DYMO LabelManager Connect APK, where it appears as a constant in the NativeScript JavaScript bundle.

## 640CB vs LetraTag 200B

Both printers share the same BLE service structure and transport layer, but differ in critical protocol parameters:

| Feature | LetraTag 200B | LabelManager 640CB |
|---|---|---|
| BLE UUID segment | `2b3d` | `2b3e` |
| bpp parameter | `0x01` | **`0x81` (129)** |
| Print head height | 32 pixels | **128 pixels** |
| Bytes per column | 4 | **16** |
| Byte order | Natural (byte 0 = top) | **Reversed (byte 0 = bottom)** |
| ESC # (copies) | Not required | **Required -- print fails without it** |
| Cut command | `ESC E` (form feed) | **`ESC p 0x30` (cut)** |
| Usable print pixels | ~30 of 32 | **~75 of 128** |
| BLE write mode | Without response | **With response** |
| Tape type | LetraTag plastic | **D1 (6--24mm)** |

## Examples

### Print Text

A minimal built-in 5x7 pixel font for text rendering without external dependencies:

```python
#!/usr/bin/env python3
"""Print text on a DYMO 640CB using a built-in 5x7 pixel font."""
import asyncio
import struct
from bleak import BleakClient, BleakScanner

# Minimal 5x7 font (uppercase + digits + common punctuation)
FONT_5X7 = {
    'A': [0x7E,0x09,0x09,0x09,0x7E], 'B': [0x7F,0x49,0x49,0x49,0x36],
    'C': [0x3E,0x41,0x41,0x41,0x22], 'D': [0x7F,0x41,0x41,0x41,0x3E],
    'E': [0x7F,0x49,0x49,0x49,0x41], 'F': [0x7F,0x09,0x09,0x09,0x01],
    'G': [0x3E,0x41,0x49,0x49,0x3A], 'H': [0x7F,0x08,0x08,0x08,0x7F],
    'I': [0x41,0x7F,0x41],            'J': [0x20,0x40,0x40,0x3F],
    'K': [0x7F,0x08,0x14,0x22,0x41], 'L': [0x7F,0x40,0x40,0x40,0x40],
    'M': [0x7F,0x02,0x04,0x02,0x7F], 'N': [0x7F,0x04,0x08,0x10,0x7F],
    'O': [0x3E,0x41,0x41,0x41,0x3E], 'P': [0x7F,0x09,0x09,0x09,0x06],
    'Q': [0x3E,0x41,0x51,0x21,0x5E], 'R': [0x7F,0x09,0x19,0x29,0x46],
    'S': [0x26,0x49,0x49,0x49,0x32], 'T': [0x01,0x01,0x7F,0x01,0x01],
    'U': [0x3F,0x40,0x40,0x40,0x3F], 'V': [0x1F,0x20,0x40,0x20,0x1F],
    'W': [0x3F,0x40,0x30,0x40,0x3F], 'X': [0x63,0x14,0x08,0x14,0x63],
    'Y': [0x03,0x04,0x78,0x04,0x03], 'Z': [0x61,0x51,0x49,0x45,0x43],
    '0': [0x3E,0x51,0x49,0x45,0x3E], '1': [0x00,0x42,0x7F,0x40,0x00],
    '2': [0x62,0x51,0x49,0x49,0x46], '3': [0x22,0x41,0x49,0x49,0x36],
    '4': [0x18,0x14,0x12,0x7F,0x10], '5': [0x27,0x45,0x45,0x45,0x39],
    '6': [0x3C,0x4A,0x49,0x49,0x30], '7': [0x01,0x71,0x09,0x05,0x03],
    '8': [0x36,0x49,0x49,0x49,0x36], '9': [0x06,0x49,0x49,0x29,0x1E],
    ' ': [0x00,0x00,0x00],            '!': [0x5F],
    '.': [0x60],                       ',': [0xE0,0x60],
    '-': [0x08,0x08,0x08],            ':': [0x36],
    '?': [0x02,0x01,0x59,0x05,0x02], '/': [0x20,0x10,0x08,0x04,0x02],
}


def text_to_image(text, scale=2):
    """Render text string to column-major pixel array."""
    text = text.upper()
    columns = []

    for i, ch in enumerate(text):
        glyph = FONT_5X7.get(ch, FONT_5X7['?'])
        for col_byte in glyph:
            col_pixels = []
            for bit in range(7):
                col_pixels.append(bool(col_byte & (1 << bit)))
            columns.append(col_pixels)
        if i < len(text) - 1:
            columns.append([False] * 7)  # 1px spacing between chars

    # Scale up
    if scale > 1:
        scaled = []
        for col in columns:
            expanded = []
            for pixel in col:
                expanded.extend([pixel] * scale)
            for _ in range(scale):
                scaled.append(expanded)
        columns = scaled

    return columns


def encode_for_640cb(columns, v_offset=None):
    """Encode pixel columns into 640CB image format (128px height, reversed bytes)."""
    width = len(columns)
    content_height = len(columns[0]) if columns else 0

    if v_offset is None:
        v_offset = (128 - content_height) // 2  # center vertically

    image = bytearray(width * 16)
    for col in range(width):
        for py_local in range(content_height):
            if columns[col][py_local]:
                py = v_offset + py_local
                byte_idx = col * 16 + (15 - py // 8)
                bit_idx = 7 - (py % 8)
                image[byte_idx] |= (1 << bit_idx)
    return image, width


def build_print_payload(image_data, width):
    """Build complete ESC command sequence for printing."""
    payload = bytearray()
    payload += bytes([0x1B, 0x73, 0x9A, 0x02, 0x00, 0x00])  # START
    payload += bytes([0x1B, 0x23, 0x01])                      # COPIES = 1
    payload += bytes([0x1B, 0x44, 0x81, 0x02])                # ESC D bpp=0x81 align=2
    payload += struct.pack('<I', width)                        # width
    payload += struct.pack('<I', 128)                          # height = 128
    payload += image_data
    payload += bytes([0x1B, 0x70, 0x30])                      # CUT
    payload += bytes([0x1B, 0x41])                             # STATUS
    payload += bytes([0x1B, 0x51])                             # END
    return payload


def wrap_ble_transport(payload):
    """Wrap payload in BLE transport header + single chunk."""
    header = bytearray([0xFF, 0xF0, 0x12, 0x34])
    header += struct.pack('<I', len(payload))
    header.append(sum(header) & 0xFF)

    chunk = bytearray([0x00]) + payload + bytes([0x12, 0x34])
    return bytes(header), bytes(chunk)


async def main():
    # Scan
    devices = await BleakScanner.discover(timeout=5.0)
    target = next((d for d in devices
                   if any(x in (d.name or "").lower() for x in ["640", "lme"])), None)
    if not target:
        print("No 640CB found. Is it powered on?")
        return
    print(f"Found: {target.name}")

    async with BleakClient(target.address, timeout=15.0) as client:
        write_char = notify_char = None
        for service in client.services:
            for char in service.characteristics:
                uuid = str(char.uuid)
                if uuid.startswith("be3dd651"):
                    write_char = char
                elif uuid.startswith("be3dd652"):
                    notify_char = char

        await client.start_notify(notify_char, lambda s, d: None)

        # Render and print
        columns = text_to_image("Hello World", scale=2)
        image_data, width = encode_for_640cb(columns)
        payload = build_print_payload(image_data, width)
        header, chunk = wrap_ble_transport(payload)

        await client.write_gatt_char(write_char, header)
        await asyncio.sleep(0.3)
        await client.write_gatt_char(write_char, chunk)
        await asyncio.sleep(5)

        await client.stop_notify(notify_char)
        print("Done! Check your label.")

if __name__ == "__main__":
    asyncio.run(main())
```

### Print QR Code

```python
#!/usr/bin/env python3
"""Print a QR code on the DYMO 640CB."""
import asyncio
import struct
import qrcode  # pip install qrcode
from bleak import BleakClient, BleakScanner


def qr_to_640cb_image(data, box_size=2, max_height=75):
    """Generate a QR code and encode it for the 640CB."""
    qr = qrcode.QRCode(border=1, box_size=1)
    qr.add_data(data)
    qr.make(fit=True)
    matrix = qr.get_matrix()

    qr_h = len(matrix)
    qr_w = len(matrix[0])

    # Scale to fit within max_height
    scale = min(box_size, max_height // qr_h)
    scaled_w = qr_w * scale
    scaled_h = qr_h * scale

    v_offset = (128 - scaled_h) // 2  # center on tape

    image = bytearray(scaled_w * 16)
    for qr_col in range(qr_w):
        for qr_row in range(qr_h):
            if matrix[qr_row][qr_col]:
                for sx in range(scale):
                    for sy in range(scale):
                        col = qr_col * scale + sx
                        py = v_offset + qr_row * scale + sy
                        byte_idx = col * 16 + (15 - py // 8)
                        bit_idx = 7 - (py % 8)
                        image[byte_idx] |= (1 << bit_idx)

    return image, scaled_w


async def main():
    devices = await BleakScanner.discover(timeout=5.0)
    target = next((d for d in devices
                   if any(x in (d.name or "").lower() for x in ["640", "lme"])), None)
    if not target:
        print("No 640CB found.")
        return

    async with BleakClient(target.address, timeout=15.0) as client:
        write_char = notify_char = None
        for service in client.services:
            for char in service.characteristics:
                uuid = str(char.uuid)
                if uuid.startswith("be3dd651"):
                    write_char = char
                elif uuid.startswith("be3dd652"):
                    notify_char = char

        await client.start_notify(notify_char, lambda s, d: None)

        image_data, width = qr_to_640cb_image("https://github.com/your-repo", box_size=3)

        payload = bytearray()
        payload += bytes([0x1B, 0x73, 0x9A, 0x02, 0x00, 0x00])
        payload += bytes([0x1B, 0x23, 0x01])
        payload += bytes([0x1B, 0x44, 0x81, 0x02])
        payload += struct.pack('<I', width)
        payload += struct.pack('<I', 128)
        payload += image_data
        payload += bytes([0x1B, 0x70, 0x30])
        payload += bytes([0x1B, 0x41])
        payload += bytes([0x1B, 0x51])

        header = bytearray([0xFF, 0xF0, 0x12, 0x34])
        header += struct.pack('<I', len(payload))
        header.append(sum(header) & 0xFF)
        chunk = bytearray([0x00]) + payload + bytes([0x12, 0x34])

        await client.write_gatt_char(write_char, bytes(header))
        await asyncio.sleep(0.3)
        await client.write_gatt_char(write_char, bytes(chunk))
        await asyncio.sleep(5)

        await client.stop_notify(notify_char)
        print("QR code printed!")

if __name__ == "__main__":
    asyncio.run(main())
```

### Print Barcode (Code 128B)

```python
#!/usr/bin/env python3
"""Print a Code 128B barcode on the DYMO 640CB."""
import asyncio
import struct
from bleak import BleakClient, BleakScanner

# Code 128B encoding tables
CODE128B_START = 104
CODE128B_STOP = [2, 3, 2, 1, 1]  # stop pattern

CODE128B_PATTERNS = {
    # value: bar/space widths (bars at even indices, spaces at odd)
    0:  [2,1,2,2,2,2], 1:  [2,2,2,1,2,2], 2:  [2,2,2,2,2,1],
    3:  [1,2,1,2,2,3], 4:  [1,2,1,3,2,2], 5:  [1,3,1,2,2,2],
    6:  [1,2,2,2,1,3], 7:  [1,2,2,3,1,2], 8:  [1,3,2,2,1,2],
    9:  [2,2,1,2,1,3], 10: [2,2,1,3,1,2], 11: [2,3,1,2,1,2],
    12: [1,1,2,2,3,2], 13: [1,2,2,1,3,2], 14: [1,2,2,2,3,1],
    15: [1,1,3,2,2,2], 16: [1,2,3,1,2,2], 17: [1,2,3,2,2,1],
    18: [2,2,3,2,1,1], 19: [2,2,1,1,3,2], 20: [2,2,1,2,3,1],
    21: [2,1,3,2,1,2], 22: [2,2,3,1,1,2], 23: [3,1,2,1,3,1],
    24: [3,1,1,2,2,2], 25: [3,2,1,1,2,2], 26: [3,2,1,2,2,1],
    27: [3,1,2,2,1,2], 28: [3,2,2,1,1,2], 29: [3,2,2,2,1,1],
    30: [2,1,2,1,2,3], 31: [2,1,2,3,2,1], 32: [2,3,2,1,2,1],
    # space (32) = value 0, ! (33) = value 1, etc.
    # Full table at https://en.wikipedia.org/wiki/Code_128
}
# For brevity, only partial table shown. Full implementation would include all 107 patterns.

def encode_code128b(text):
    """Encode text as Code 128B bar widths. Returns list of bool columns."""
    values = [CODE128B_START]
    for ch in text:
        values.append(ord(ch) - 32)

    # Checksum
    checksum = values[0]
    for i, v in enumerate(values[1:], 1):
        checksum += i * v
    checksum %= 103
    values.append(checksum)

    # Convert to bar widths
    bars = []
    for v in values:
        if v in CODE128B_PATTERNS:
            bars.extend(CODE128B_PATTERNS[v])
    bars.extend(CODE128B_STOP)

    # Convert widths to pixel columns
    columns = []
    is_bar = True
    for width in bars:
        columns.extend([is_bar] * width)
        is_bar = not is_bar

    return columns


def barcode_to_640cb(text, bar_height=60):
    """Encode a Code 128B barcode for the 640CB."""
    bar_columns = encode_code128b(text)
    width = len(bar_columns)
    v_offset = (128 - bar_height) // 2

    image = bytearray(width * 16)
    for col in range(width):
        if bar_columns[col]:
            for py in range(v_offset, v_offset + bar_height):
                byte_idx = col * 16 + (15 - py // 8)
                bit_idx = 7 - (py % 8)
                image[byte_idx] |= (1 << bit_idx)

    return image, width


async def main():
    devices = await BleakScanner.discover(timeout=5.0)
    target = next((d for d in devices
                   if any(x in (d.name or "").lower() for x in ["640", "lme"])), None)
    if not target:
        print("No 640CB found.")
        return

    async with BleakClient(target.address, timeout=15.0) as client:
        write_char = notify_char = None
        for service in client.services:
            for char in service.characteristics:
                uuid = str(char.uuid)
                if uuid.startswith("be3dd651"):
                    write_char = char
                elif uuid.startswith("be3dd652"):
                    notify_char = char

        await client.start_notify(notify_char, lambda s, d: None)

        image_data, width = barcode_to_640cb("HELLO-123")

        payload = bytearray()
        payload += bytes([0x1B, 0x73, 0x9A, 0x02, 0x00, 0x00])
        payload += bytes([0x1B, 0x23, 0x01])
        payload += bytes([0x1B, 0x44, 0x81, 0x02])
        payload += struct.pack('<I', width)
        payload += struct.pack('<I', 128)
        payload += image_data
        payload += bytes([0x1B, 0x70, 0x30])
        payload += bytes([0x1B, 0x41])
        payload += bytes([0x1B, 0x51])

        header = bytearray([0xFF, 0xF0, 0x12, 0x34])
        header += struct.pack('<I', len(payload))
        header.append(sum(header) & 0xFF)
        chunk = bytearray([0x00]) + payload + bytes([0x12, 0x34])

        await client.write_gatt_char(write_char, bytes(header))
        await asyncio.sleep(0.3)
        await client.write_gatt_char(write_char, bytes(chunk))
        await asyncio.sleep(5)

        await client.stop_notify(notify_char)
        print("Barcode printed!")

if __name__ == "__main__":
    asyncio.run(main())
```

## Tape Sizes

The 640CB uses DYMO D1 tapes. The print head is 128 dots regardless of tape width, but the physical tape constrains the usable area:

| Tape Width | Usable Pixels (approx) | Notes |
|---|---|---|
| 6mm | ~30 | Centered in 128px frame |
| 9mm | ~50 | Centered in 128px frame |
| 12mm | ~75 | Most common; best for QR codes |
| 19mm | ~110 | Wide labels |
| 24mm | ~125 | Nearly full print head |

The `height` parameter in ESC D is always 128 regardless of tape width. Content is physically centered on the tape. To center content within the 128-pixel frame:

```python
v_offset = (128 - content_height) // 2
```

Content exceeding the usable pixel height for a given tape width will be cropped by the tape edges.

## Troubleshooting

| Problem | Solution |
|---|---|
| **Printer not found in BLE scan** | Power cycle the printer. The 640CB's BLE stack gets stuck after a session ends. |
| **Connection fails** | Only one BLE connection at a time. Close DYMO Connect app or any other connected device. |
| **Print job accepted but nothing prints** | Check `bpp` is `0x81`, `align` is `0x02`, and `ESC #` (copies) is included. All three are required. |
| **Only bottom half of tape prints** | You are using `bpp=0x01` (LetraTag value). Change to `bpp=0x81`. |
| **Error response `1B 52 05`** | Invalid command format. Check byte order, payload length, and transport layer checksum. |
| **Blank label feeds out** | Raw ESC commands without the BLE transport wrapper produce blank labels. Always wrap in the `FF F0 12 34` header. |
| **Printer crashes/reboots** | Do not send SYN-based LabelManager protocol commands (`0x16`). The 640CB does not support the legacy row-major format. |
| **Large images truncated** | For payloads exceeding 494 bytes, split into multiple chunks. Increment chunk index (skipping value 27). |
| **Printer disconnects after printing** | Normal behavior. The 640CB disconnects after completing a print job. Reconnect for the next job. |

## How This Was Reverse-Engineered

### Phase 1: APK Decompilation

The DYMO LabelManager Connect Android app (`us.newellbrands.dymolabelmanagerconnect`) is a NativeScript application. The JavaScript bundle at `assets/app/bundle.js` contains the entire print protocol implementation in readable form.

Key classes found:
- `CommunicationProtocolStream` -- BLE transport layer (header, chunking, checksums)
- `PrintDataRequest` -- ESC D command construction with `bpp`, alignment, dimensions
- `StartJobRequest` -- ESC s command with job ID

Key constants:
- `LABEL_HEIGHT_FIXED = 128`
- `LABEL_HEIGHT_HEX = [128, 0, 0, 0]`
- `BODY_CHUNK_SIZE = 500`
- `swapBits()` -- the function that reverses 8-bit groups within column rasterlines
- `getBytesFromBitmapRaster()` -- MSB-first bit packing

### Phase 2: Protocol Testing

Python scripts using the [bleak](https://github.com/hbldh/bleak) BLE library were used to test the protocol directly from a Mac to the 640CB, bypassing any phone or DYMO software.

The testing progression:
1. **BLE discovery** -- identified service UUIDs, characteristics, and device info
2. **LetraTag format** -- tried the known 200B protocol (failed with error 5)
3. **Raw ESC commands** -- sent without transport wrapper (blank labels)
4. **Transport-wrapped ESC with bpp=1** -- half-height output
5. **bpp=0x81 discovery** -- full-height, correct output
6. **Byte order investigation** -- confirmed reversed byte order vs LetraTag
7. **ESC # discovery** -- prints fail silently without the copies command

### Phase 3: Validation

Every parameter combination was systematically tested:
- `bpp` values: 0x01, 0x02, 0x08, 0x80, 0x81, 0xFF (only 0x81 works)
- `align` values: 0x00, 0x01, 0x02 (only 0x02 works)
- `height` values: 32, 64, 128 (128 required)
- Cut vs form feed (ESC p 0x30 is reliable; ESC E is not)

## Contributing

### Adding Support for Other LabelManager Models

The DYMO LabelManager family likely shares this protocol with model-specific parameters. If you have another LabelManager model:

1. **Identify the BLE service UUID** -- look for the `be3dd650-XXXX-42f1-99c1-f0f749dd0678` pattern. The `XXXX` segment identifies the model.

2. **Read device info** -- query GATT characteristics `0x2A24` (model) and `0x2A27` (hardware rev).

3. **Test bpp values** -- start with `0x81`. If that doesn't work, try `0x01` and other values. The DYMO Connect APK may have model-specific constants.

4. **Test print head height** -- try `128` first. Check if `64` or `32` produces different results.

5. **Submit a PR** with your findings, including:
   - Model name and BLE UUID segment
   - Working `bpp`, `align`, and `height` values
   - Print head width in pixels
   - Any model-specific ESC commands

### General Contributions

- Bug fixes and improvements to examples
- Support for additional image formats (PNG, BMP input)
- A proper Python package with pip installability
- Multi-chunk support for large images
- Documentation of additional ESC commands (density, media type)

## Credits

This project builds on the work of the open-source label printer community:

- **[ysfchn/dymo-bluetooth](https://github.com/ysfchn/dymo-bluetooth)** -- Early DYMO BLE research
- **[alexhorn/lt200b](https://github.com/alexhorn/lt200b)** -- LetraTag 200B protocol documentation, which shares the transport layer
- **[labelle-org/labelle](https://github.com/labelle-org/labelle)** -- DYMO label printing toolkit
- **[matthiasbock/dymo-cups-drivers](https://github.com/matthiasbock/dymo-cups-drivers)** -- DYMO CUPS driver reverse-engineering
- **[bleak](https://github.com/hbldh/bleak)** -- Python BLE library used for all protocol testing

## License

MIT License

Copyright (c) 2026

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
