"""BluFi Wi-Fi provisioning client for the XGO-Duck (Arduino UNO Q).

The duck runs a BlueZ GATT peripheral (tools/ai-support/blufi.py in
xgoduck_runtime_arduino) that speaks Espressif's plaintext BluFi protocol:

    service  0000ffff-0000-1000-8000-00805f9b34fb
    write    0000ff01-...  (write / write-without-response)
    notify   0000ff02-...  (read / notify)

This tool is the missing phone client, but it runs on a laptop (macOS,
Linux, Windows) through `bleak`. That matters on iPhone: Safari has no Web
Bluetooth, while a laptop can provision the duck over BLE without any app.

Usage:
    python3 ble_provision.py list
    python3 ble_provision.py wifi [--device XGO-Duck]
    python3 ble_provision.py connect "My Wi-Fi" "password" [--device XGO-Duck]
    python3 ble_provision.py status [--device XGO-Duck]

Install:
    python3 -m venv .venv && . .venv/bin/activate
    pip install bleak
"""
from __future__ import annotations

import argparse
import asyncio
import binascii
import sys

SERVICE_UUID = '0000ffff-0000-1000-8000-00805f9b34fb'
WRITE_UUID = '0000ff01-0000-1000-8000-00805f9b34fb'
NOTIFY_UUID = '0000ff02-0000-1000-8000-00805f9b34fb'

CTRL, DATA = 0, 1
ACK, CONNECT, STATUS, SCAN = 0, 3, 5, 9
SSID, PASSWORD, WIFI_STATE, WIFI_LIST, ERROR, CUSTOM = 2, 3, 15, 17, 18, 19

ENCRYPTED, CHECKSUM, DIRECTION, REQUIRE_ACK, FRAGMENT = 1, 2, 4, 8, 16


def crc(payload: bytes) -> bytes:
    """BluFi CRC-CCITT with the init/final xor used by the installed client."""
    return (binascii.crc_hqx(payload, 0xffff) ^ 0xffff).to_bytes(2, 'little')


def frame(kind: int, subtype: int, seq: int, payload: bytes = b'',
          flags: int = DIRECTION | CHECKSUM) -> bytes:
    if len(payload) > 255:
        raise ValueError('BluFi frame too large')
    body = bytes([(subtype << 2) | kind, flags, seq & 255, len(payload)]) + payload
    return body + crc(body[2:]) if flags & CHECKSUM else body


def parse_frame(raw: bytes):
    """Return (kind, subtype, seq, payload, flags) or None when malformed."""
    if len(raw) < 4:
        return None
    type_byte, flags, seq, size = raw[:4]
    expected = 4 + size + (2 if flags & CHECKSUM else 0)
    if flags & ENCRYPTED or len(raw) != expected:
        return None
    if flags & CHECKSUM and crc(raw[2:-2]) != raw[-2:]:
        return None
    return type_byte & 3, type_byte >> 2, seq, raw[4:4 + size], flags


def parse_wifi_list(payload: bytes, fragmented: bool):
    """Parse the board's DATA/WIFI_LIST payload into [(ssid, rssi), ...].

    wifi_frames() puts a two-byte total length in front of the first fragment
    only; a single short frame has no prefix.
    """
    if not payload:
        return []
    if fragmented:
        if len(payload) < 2:
            return []
        total = int.from_bytes(payload[:2], 'little')
        payload = payload[2:2 + total]
    entries = []
    index = 0
    while index + 2 <= len(payload):
        name_len = payload[index]
        if name_len < 1 or index + 1 + name_len > len(payload):
            break
        rssi = payload[index + 1]
        if rssi > 127:
            rssi -= 256
        name = payload[index + 2:index + 1 + name_len].decode('utf-8', 'replace')
        if name:
            entries.append((name, rssi))
        index += 1 + name_len
    return entries


class BluFiSession:
    """Protocol state machine, independent of the BLE stack (testable)."""

    def __init__(self):
        self._seq = 0
        self._fragments = bytearray()
        self._fragmented = False
        self._fragment_type = None
        self.wifi = []
        self.connected = None
        self.identity = None
        self.error = None
        self.event = asyncio.Event()

    def next_seq(self):
        self._seq = (self._seq + 1) & 255
        return self._seq

    def build(self, kind, subtype, payload=b''):
        return frame(kind, subtype, self.next_seq(), payload)

    def feed(self, raw: bytes):
        """Handle one notify packet; returns True when a complete message landed."""
        parsed = parse_frame(raw)
        if parsed is None:
            return False
        kind, subtype, _seq, payload, flags = parsed
        if flags & FRAGMENT:
            if not self._fragmented:
                self._fragmented = True
                self._fragment_type = (kind, subtype)
                self._fragments = bytearray()
            elif self._fragment_type != (kind, subtype):
                self._fragments = bytearray()
                self._fragmented = False
                self._fragment_type = None
                return False
            self._fragments.extend(payload)
            return False
        if self._fragmented:
            self._fragments.extend(payload)
            payload = bytes(self._fragments)
            fragmented = True
        else:
            fragmented = False
        self._fragments = bytearray()
        self._fragmented = False
        self._fragment_type = None
        if kind == DATA and subtype == WIFI_LIST:
            self.wifi = parse_wifi_list(payload, fragmented)
            self.event.set()
            return True
        if kind == DATA and subtype == WIFI_STATE:
            self.connected = len(payload) >= 2 and payload[1] == 0
            self.event.set()
            return True
        if kind == DATA and subtype == CUSTOM:
            self.identity = payload
            return True
        if kind == DATA and subtype == ERROR:
            self.error = payload.decode('utf-8', 'replace')
            self.event.set()
            return True
        return False


class BleTransport:
    """Thin asyncio wrapper around bleak. Imported lazily so tests need no BLE."""

    def __init__(self, device=None, name_prefix='XGO-Duck', timeout=15.0):
        self.device = device
        self.name_prefix = name_prefix
        self.timeout = timeout
        self.client = None
        self.session = BluFiSession()

    async def discover(self, timeout=8.0):
        from bleak import BleakScanner
        found = await BleakScanner.discover(timeout=timeout)
        return [(d.name or '', d.address, getattr(d, 'details', None)) for d in found]

    async def connect(self):
        from bleak import BleakClient, BleakScanner
        target = None
        devices = await BleakScanner.discover(timeout=8.0)
        for item in devices:
            name = item.name or ''
            if self.device:
                if self.device.lower() in name.lower() or self.device.lower() == item.address.lower():
                    target = item
                    break
            elif name.startswith(self.name_prefix):
                target = item
                break
        if target is None:
            names = ', '.join(sorted({(d.name or d.address) for d in devices})) or 'none'
            raise RuntimeError(f'Duck not found over BLE. Nearby: {names}')
        self.client = BleakClient(target, timeout=self.timeout)
        await self.client.connect()
        await self.client.start_notify(NOTIFY_UUID, self._on_notify)
        return target.name or target.address

    def _on_notify(self, _characteristic, data):
        self.session.feed(bytes(data))

    async def write(self, kind, subtype, payload=b''):
        await self.client.write_gatt_char(
            WRITE_UUID, self.session.build(kind, subtype, payload), response=True)
        await asyncio.sleep(0.05)

    async def scan_wifi(self, timeout=15.0):
        self.session.wifi = []
        self.session.event.clear()
        await self.write(CTRL, SCAN)
        try:
            await asyncio.wait_for(self.session.event.wait(), timeout)
        except asyncio.TimeoutError:
            return []
        return list(self.session.wifi)

    async def connect_wifi(self, ssid, password, timeout=32.0):
        self.session.connected = None
        self.session.error = None
        self.session.event.clear()
        await self.write(DATA, SSID, ssid.encode('utf-8'))
        await self.write(DATA, PASSWORD, password.encode('utf-8'))
        await self.write(CTRL, CONNECT)
        try:
            await asyncio.wait_for(self.session.event.wait(), timeout)
        except asyncio.TimeoutError:
            return False, 'timeout'
        return bool(self.session.connected), self.session.error or ''

    async def status(self, timeout=6.0):
        self.session.connected = None
        self.session.event.clear()
        await self.write(CTRL, STATUS)
        try:
            await asyncio.wait_for(self.session.event.wait(), timeout)
        except asyncio.TimeoutError:
            return None
        return self.session.connected

    async def close(self):
        if self.client is not None and self.client.is_connected:
            await self.client.disconnect()


def _print_networks(networks):
    if not networks:
        print('No Wi-Fi networks returned (or the scan timed out).')
        return
    for ssid, rssi in sorted(networks, key=lambda item: -item[1]):
        print(f'{rssi:4d} dBm  {ssid}')


async def run(args):
    transport = BleTransport(device=getattr(args, 'device', None))
    if args.command == 'list':
        for name, address, details in await transport.discover(args.timeout):
            print(f'{name or "(no name)":24} {address}')
        return 0
    name = await transport.connect()
    print(f'Connected to {name}')
    try:
        if args.command == 'wifi':
            networks = await transport.scan_wifi(timeout=args.timeout)
            _print_networks(networks)
            return 0 if networks else 2
        if args.command == 'connect':
            ok, reason = await transport.connect_wifi(args.ssid, args.password)
            print('Wi-Fi connected.' if ok else f'Wi-Fi connect failed: {reason or "unknown"}')
            return 0 if ok else 1
        if args.command == 'status':
            connected = await transport.status()
            if connected is None:
                print('No status reply.')
                return 2
            print('Wi-Fi connected.' if connected else 'Wi-Fi not connected.')
            return 0 if connected else 1
    finally:
        await transport.close()
    return 2


def main(argv=None):
    parser = argparse.ArgumentParser(description='Provision XGO-Duck Wi-Fi over BLE (BluFi).')
    sub = parser.add_subparsers(dest='command', required=True)
    sub.add_parser('list', help='list nearby BLE devices')
    for command, help_text in (('wifi', 'scan Wi-Fi networks through the duck'),
                               ('status', 'read the duck Wi-Fi status')):
        item = sub.add_parser(command, help=help_text)
        item.add_argument('--device', default=None, help='BLE name or address (default: first XGO-Duck)')
        item.add_argument('--timeout', type=float, default=15.0)
    connect = sub.add_parser('connect', help='join a Wi-Fi network')
    connect.add_argument('ssid')
    connect.add_argument('password')
    connect.add_argument('--device', default=None)
    parser.add_argument('--timeout', type=float, default=8.0)
    args = parser.parse_args(argv)
    args.timeout = getattr(args, 'timeout', 8.0)
    try:
        return asyncio.run(run(args))
    except KeyboardInterrupt:
        return 130


if __name__ == '__main__':
    sys.exit(main())
