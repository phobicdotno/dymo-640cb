#!/usr/bin/env python3
"""
640CB raw print probe — send ESC commands directly, no LetraTag wrapper.
"""
import asyncio
import struct
from bleak import BleakClient, BleakScanner

SERVICE_PREFIX = "be3dd650"
WRITE_PREFIX = "be3dd651"
NOTIFY_PREFIX = "be3dd652"


async def main():
    print("Scanning...")
    devices = await BleakScanner.discover(timeout=5.0)
    target = None
    for d in devices:
        name = d.name or ""
        if "640" in name.lower() or "lme" in name.lower():
            target = d
            print(f"Found: {name} ({d.address})")
            break
    if not target:
        print("No 640CB found!")
        return

    responses = []

    def on_notify(sender, data):
        hex_str = ' '.join(f'{b:02X}' for b in data)
        ascii_str = ''.join(chr(b) if 32 <= b < 127 else '.' for b in data)
        print(f"  << {hex_str}  ({ascii_str})")
        responses.append(bytes(data))

    async with BleakClient(target.address, timeout=15.0) as client:
        print(f"Connected! MTU={client.mtu_size}")

        # Find characteristics
        write_char = None
        notify_char = None
        for service in client.services:
            for char in service.characteristics:
                if str(char.uuid).startswith(WRITE_PREFIX):
                    write_char = char
                elif str(char.uuid).startswith(NOTIFY_PREFIX):
                    notify_char = char

        if not write_char or not notify_char:
            print("DYMO service not found!")
            return

        await client.start_notify(notify_char, on_notify)

        async def send(data, label=""):
            hex_str = ' '.join(f'{b:02X}' for b in data)
            print(f"  >> {label}: {hex_str}")
            await client.write_gatt_char(write_char, data)

        async def wait(secs=2):
            await asyncio.sleep(secs)

        # =====================================================================
        # TEST 1: Raw ESC D print (LetraTag format, no wrapper)
        # =====================================================================
        print("\n=== TEST 1: Raw ESC D (LetraTag inner, no wrapper) ===")

        # START
        await send(bytes([0x1B, 0x73, 0x9A, 0x02, 0x00, 0x00]), "START")
        await wait(0.5)

        # ESC D: 1 bpp, alignment=2, width=5, height=32
        payload = bytearray()
        payload += bytes([0x1B, 0x44])
        payload += bytes([0x01])  # bitsPerPixel
        payload += bytes([0x02])  # alignment
        payload += struct.pack('<I', 5)   # width = 5 columns
        payload += struct.pack('<I', 32)  # height = 32 pixels
        # Image: 5 columns x 4 bytes = 20 bytes, all black
        payload += bytes([0xFF] * 20)

        await send(bytes(payload), "ESC D")
        await wait(0.5)

        # FORM FEED
        await send(bytes([0x1B, 0x45]), "FORM FEED")
        await wait(0.5)

        # STATUS
        await send(bytes([0x1B, 0x41]), "STATUS")
        await wait(3)

        # END
        await send(bytes([0x1B, 0x51]), "END")
        await wait(2)

        print(f"\nTest 1 responses: {len(responses)}")

        # =====================================================================
        # TEST 2: Try different heights
        # =====================================================================
        if responses and responses[-1] == bytes([0x1B, 0x52, 0x05]):
            print("\n=== TEST 2: Same but height=64 ===")
            responses.clear()

            await send(bytes([0x1B, 0x73, 0x9A, 0x02, 0x00, 0x00]), "START")
            await wait(0.3)

            payload = bytearray()
            payload += bytes([0x1B, 0x44])
            payload += bytes([0x01, 0x02])
            payload += struct.pack('<I', 5)
            payload += struct.pack('<I', 64)
            payload += bytes([0xFF] * 40)  # 5 columns x 8 bytes

            await send(bytes(payload), "ESC D h=64")
            await wait(0.3)
            await send(bytes([0x1B, 0x45]), "FORM FEED")
            await wait(0.3)
            await send(bytes([0x1B, 0x41]), "STATUS")
            await wait(3)
            await send(bytes([0x1B, 0x51]), "END")
            await wait(2)

            print(f"\nTest 2 responses: {len(responses)}")

        # =====================================================================
        # TEST 3: Try without START command
        # =====================================================================
        print("\n=== TEST 3: ESC D without START, height=32 ===")
        responses.clear()

        payload = bytearray()
        payload += bytes([0x1B, 0x44])
        payload += bytes([0x01, 0x02])
        payload += struct.pack('<I', 5)
        payload += struct.pack('<I', 32)
        payload += bytes([0xFF] * 20)

        await send(bytes(payload), "ESC D (no start)")
        await wait(0.3)
        await send(bytes([0x1B, 0x45]), "FORM FEED")
        await wait(0.3)
        await send(bytes([0x1B, 0x41]), "STATUS")
        await wait(3)

        print(f"\nTest 3 responses: {len(responses)}")

        # =====================================================================
        # TEST 4: SYN-based LabelManager format (row-major)
        # =====================================================================
        print("\n=== TEST 4: SYN rows (LabelManager format) ===")
        responses.clear()

        # ESC C (color)
        await send(bytes([0x1B, 0x43, 0x00]), "ESC C color=0")
        await wait(0.2)

        # ESC D (bytes per line) = 8 for 12mm tape
        await send(bytes([0x1B, 0x44, 0x08]), "ESC D bpl=8")
        await wait(0.2)

        # 5 lines of all-black (SYN + 8 bytes each)
        for i in range(5):
            line = bytes([0x16] + [0xFF] * 8)
            await send(line, f"SYN line {i}")
            await wait(0.05)

        await send(bytes([0x1B, 0x45]), "FORM FEED")
        await wait(0.3)
        await send(bytes([0x1B, 0x41]), "STATUS")
        await wait(3)

        print(f"\nTest 4 responses: {len(responses)}")

        await client.stop_notify(notify_char)
        print("\nDone!")


if __name__ == "__main__":
    asyncio.run(main())
