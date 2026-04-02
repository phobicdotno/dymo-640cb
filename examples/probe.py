#!/usr/bin/env python3
"""
Direct BLE probe for DYMO LabelManager Executive 640CB.
Connects from Mac via bleak, reads characteristics, sends commands.
"""
import asyncio
import sys
from bleak import BleakClient, BleakScanner

# DYMO service and characteristic UUIDs (640CB variant)
SERVICE_PREFIX = "be3dd650"
WRITE_PREFIX = "be3dd651"
NOTIFY_PREFIX = "be3dd652"
CHAR3_PREFIX = "be3dd653"


async def scan():
    print("Scanning for DYMO devices...")
    devices = await BleakScanner.discover(timeout=8.0)
    dymo = []
    for d in devices:
        name = d.name or ""
        if any(x in name.lower() for x in ["dymo", "letratag", "lme", "640", "lt200"]):
            print(f"  FOUND: {name} ({d.address})")
            dymo.append(d)
        # Also show devices with DYMO service
    if not dymo:
        print("  No DYMO devices found. Is the 640CB on and not connected to another device?")
    return dymo


async def probe(address):
    print(f"\nConnecting to {address}...")

    responses = []

    def notification_handler(sender, data):
        hex_str = ' '.join(f'{b:02X}' for b in data)
        ascii_str = ''.join(chr(b) if 32 <= b < 127 else '.' for b in data)
        print(f"  << NOTIFY: {hex_str}  ({ascii_str})")
        responses.append(data)

    async with BleakClient(address, timeout=15.0) as client:
        print(f"Connected! MTU={client.mtu_size}")

        # Discover services
        write_char = None
        notify_char = None
        char3 = None

        for service in client.services:
            print(f"\n  SERVICE: {service.uuid}")
            for char in service.characteristics:
                props = ', '.join(char.properties)
                print(f"    CHAR: {char.uuid}  [{props}]")

                if str(char.uuid).startswith(WRITE_PREFIX):
                    write_char = char
                elif str(char.uuid).startswith(NOTIFY_PREFIX):
                    notify_char = char
                elif str(char.uuid).startswith(CHAR3_PREFIX):
                    char3 = char

                # Try reading if readable
                if "read" in char.properties:
                    try:
                        val = await client.read_gatt_char(char.uuid)
                        hex_str = ' '.join(f'{b:02X}' for b in val)
                        ascii_str = ''.join(chr(b) if 32 <= b < 127 else '.' for b in val)
                        print(f"      VALUE: {hex_str}  ({ascii_str})")
                    except Exception as e:
                        print(f"      READ ERROR: {e}")

                # Read descriptors
                for desc in char.descriptors:
                    try:
                        val = await client.read_gatt_descriptor(desc.handle)
                        print(f"      DESC {desc.uuid}: {val}")
                    except:
                        pass

        if not write_char or not notify_char:
            print("\nERROR: DYMO service not found!")
            return

        print(f"\n  Write char: {write_char.uuid}")
        print(f"  Notify char: {notify_char.uuid}")
        if char3:
            print(f"  Char 3: {char3.uuid}")

        # Subscribe to notifications
        await client.start_notify(notify_char.uuid, notification_handler)
        print("\n  Notifications enabled. Sending probes...\n")

        # Probe 1: ESC A (status request)
        print("--- PROBE 1: ESC A (status) ---")
        await client.write_gatt_char(write_char.uuid, bytes([0x1B, 0x41]))
        await asyncio.sleep(2)

        # Probe 2: Read char3 if exists
        if char3 and "read" in char3.properties:
            print("\n--- PROBE 2: Read characteristic 3 ---")
            val = await client.read_gatt_char(char3.uuid)
            hex_str = ' '.join(f'{b:02X}' for b in val)
            ascii_str = ''.join(chr(b) if 32 <= b < 127 else '.' for b in val)
            print(f"  Value: {hex_str}  ({ascii_str})")

        # Probe 3: Just the LetraTag header (no payload) to see response
        print("\n--- PROBE 3: LetraTag header only (FF F0 12 34 00 00 00 00 checksum) ---")
        header = bytes([0xFF, 0xF0, 0x12, 0x34, 0x00, 0x00, 0x00, 0x00])
        checksum = sum(header) & 0xFF
        header_full = header + bytes([checksum])
        await client.write_gatt_char(write_char.uuid, header_full)
        await asyncio.sleep(2)

        # Probe 4: Write to char3 if writable
        if char3 and "write" in char3.properties:
            print("\n--- PROBE 4: Write ESC A to char3 ---")
            try:
                await client.write_gatt_char(char3.uuid, bytes([0x1B, 0x41]))
                await asyncio.sleep(2)
            except Exception as e:
                print(f"  Error: {e}")

        # Probe 5: Tiny LetraTag print (1px wide, h=32)
        print("\n--- PROBE 5: Tiny LetraTag print (1px, h=32) ---")
        import struct
        payload = bytearray()
        payload += bytes([0x1B, 0x73, 0x9A, 0x02, 0x00, 0x00])  # START
        payload += bytes([0x1B, 0x44])  # ESC D
        payload += bytes([0x01])  # bitsPerPixel
        payload += bytes([0x02])  # alignment
        payload += struct.pack('<I', 1)  # width=1
        payload += struct.pack('<I', 32)  # height=32
        payload += bytes([0xFF, 0xFF, 0xFF, 0xFF])  # 1 column, all black
        payload += bytes([0x1B, 0x45])  # FORM FEED
        payload += bytes([0x1B, 0x41])  # STATUS
        payload += bytes([0x1B, 0x51])  # END

        # Wrap in header + chunk
        payload_len = len(payload)
        header = bytearray([0xFF, 0xF0, 0x12, 0x34])
        header += struct.pack('<I', payload_len)
        header.append(sum(header) & 0xFF)

        chunk0 = bytearray([0x00]) + payload + bytes([0x12, 0x34])

        print(f"  Header: {' '.join(f'{b:02X}' for b in header)}")
        print(f"  Chunk: {' '.join(f'{b:02X}' for b in chunk0[:40])}...")

        await client.write_gatt_char(write_char.uuid, bytes(header))
        await asyncio.sleep(0.5)
        await client.write_gatt_char(write_char.uuid, bytes(chunk0))
        await asyncio.sleep(5)

        print(f"\n=== Total responses received: {len(responses)} ===")

        await client.stop_notify(notify_char.uuid)


async def main():
    devices = await scan()
    if not devices:
        return

    # Use first found device
    target = devices[0]
    print(f"\nUsing: {target.name} ({target.address})")

    await probe(target.address)


if __name__ == "__main__":
    asyncio.run(main())
