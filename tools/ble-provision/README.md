# XGO-Duck BLE Wi-Fi provisioning (BluFi client)

The duck's Arduino UNO Q runs a BlueZ GATT peripheral
(`tools/ai-support/blufi.py` in `xgoduck_runtime_arduino`) that speaks
Espressif's plaintext **BluFi** protocol. This directory is the missing
client, so you can provision Wi-Fi without the vendor phone app, without an
AP, and without touching the board's network from the app container.

```
laptop (bleak) ──BLE──▶ duck GATT (BluFi) ──▶ host nmcli ──▶ Wi-Fi
```

## Why a laptop and not a web page?

`navigator.bluetooth` (Web Bluetooth) only exists in a secure context
(HTTPS/localhost) and **Safari on iPhone does not implement it at all**.
Since the user's phone is an iPhone, a plain website cannot reach the BLE
service. This CLI runs on macOS/Windows/Linux instead.

If you later want a browser UI:

- Android Chrome/Edge: a static Web Bluetooth page works (must be HTTPS).
- iPhone: install a Web Bluetooth capable browser (e.g. Bluefy) or use this CLI.

## Install

```bash
python3 -m venv .venv
. .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install bleak
```

macOS may ask for Bluetooth permission the first time; allow it for the
terminal app you use.

## Usage

```bash
# 1. see nearby BLE devices (the duck advertises as XGO-Duck + 4 hex digits)
python3 ble_provision.py list

# 2. ask the duck for nearby Wi-Fi networks
python3 ble_provision.py wifi

# 3. join a network (the duck keeps the old profile until the new one works)
python3 ble_provision.py connect "My Wi-Fi" "password"

# 4. read the current Wi-Fi state
python3 ble_provision.py status
```

Use `--device <name-or-address>` when more than one duck is nearby, e.g.
`--device XGO-Duck00A1`.

The Wi-Fi password is sent over the BLE link and is never printed or stored
by this tool. The board's host service stores the NetworkManager profile
(root-only).

## What the duck does on the other side

The board's `provisioning.Wifi` class:

1. snapshots the current connection (for rollback);
2. creates a **new** NetworkManager profile with a unique UUID,
   `xgoduck-<sha256(ssid)[:12]>`, `autoconnect yes`, priority 20 and a stable
   MAC;
3. brings it up with `nmcli --wait 20 connection up`;
4. verifies `GENERAL.STATE=100`, the IPv4 address and the active UUID;
5. on failure deletes the candidate and restores the previous profile; on
   success deletes only the old profile with the same generated name.

Old networks are kept, so the duck still auto-connects at home.

## Protocol reference

| Item | Value |
|---|---|
| Service | `0000ffff-0000-1000-8000-00805f9b34fb` |
| Write characteristic | `0000ff01-...` (`write` / `write-without-response`) |
| Notify characteristic | `0000ff02-...` (`read` / `notify`) |
| Frame | `type, flags, seq, len, payload[, crc16-le]` |
| Type | `(subtype << 2) | kind`; CTRL=0, DATA=1 |
| Commands | SCAN=CTRL/9, CONNECT=CTRL/3, STATUS=CTRL/5 |
| Data | SSID=DATA/2, PASSWORD=DATA/3 |
| Replies | WIFI_LIST=DATA/17 (fragmented), WIFI_STATE=DATA/15, CUSTOM=DATA/19 |
| CRC | CCITT, init/final `0xffff` |
| Fragments | first fragment carries a 2-byte total length; 30 ms between frames |

## Troubleshooting

- **Duck not found**: the host service `xgoduck-ai-hardware.service` must be
  running and advertising `XGO-DuckXXXX`; check with a BLE scanner such as
  nRF Connect. Reinstall the support service if it is missing.
- **Scan returns nothing**: the board's `nmcli device wifi rescan` can take a
  few seconds; retry with `--timeout 20`.
- **Connect fails**: wrong password, or the target is 5 GHz-only while the
  board's connection profile cannot see it; retry with 2.4 GHz.
- **iPhone**: use this CLI or a Web Bluetooth browser such as Bluefy.
