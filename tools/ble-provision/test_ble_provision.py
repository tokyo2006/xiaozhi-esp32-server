import binascii
import unittest

import ble_provision as bp


def expected_frame(kind, subtype, seq, payload=b''):
    flags = bp.DIRECTION | bp.CHECKSUM
    body = bytes([(subtype << 2) | kind, flags, seq & 255, len(payload)]) + payload
    crc = (binascii.crc_hqx(body[2:], 0xffff) ^ 0xffff).to_bytes(2, 'little')
    return body + crc


class FrameTest(unittest.TestCase):
    def test_scan_frame_matches_blufi_encoding(self):
        self.assertEqual(bp.frame(bp.CTRL, bp.SCAN, 0), expected_frame(bp.CTRL, bp.SCAN, 0))

    def test_parse_round_trip(self):
        raw = bp.frame(bp.DATA, bp.SSID, 7, b'My Wi-Fi')
        kind, subtype, seq, payload, flags = bp.parse_frame(raw)
        self.assertEqual((kind, subtype, seq, payload), (bp.DATA, bp.SSID, 7, b'My Wi-Fi'))
        self.assertTrue(flags & bp.CHECKSUM)

    def test_bad_checksum_is_rejected(self):
        raw = bytearray(bp.frame(bp.CTRL, bp.SCAN, 0))
        raw[-1] ^= 0xFF
        self.assertIsNone(bp.parse_frame(bytes(raw)))

    def test_notify_frame_without_checksum_is_accepted(self):
        body = bytes([(bp.WIFI_STATE << 2) | bp.DATA, bp.DIRECTION, 0, 3, 1, 0, 0])
        parsed = bp.parse_frame(body)
        self.assertEqual(parsed[1], bp.WIFI_STATE)
        self.assertEqual(parsed[3], bytes([1, 0, 0]))

    def test_sequence_wraps(self):
        session = bp.BluFiSession()
        session._seq = 255
        self.assertEqual(session.next_seq(), 0)


class WifiListTest(unittest.TestCase):
    def test_single_short_frame_has_no_length_prefix(self):
        payload = bytes([5, 216]) + b'Home'   # len=4+1, rssi=-40
        self.assertEqual(bp.parse_wifi_list(payload, fragmented=False), [('Home', -40)])

    def test_fragmented_payload_strips_total_length(self):
        entries = bytes([5, 216]) + b'Home' + bytes([5, 200]) + b'Duck'
        payload = len(entries).to_bytes(2, 'little') + entries
        self.assertEqual(bp.parse_wifi_list(payload, fragmented=True),
                         [('Home', -40), ('Duck', -56)])

    def test_empty_payload_is_an_empty_scan(self):
        self.assertEqual(bp.parse_wifi_list(b'', fragmented=False), [])

    def test_session_reassembles_fragmented_scan(self):
        entries = bytes([5, 216]) + b'Home' + bytes([5, 200]) + b'Duck'
        whole = len(entries).to_bytes(2, 'little') + entries
        session = bp.BluFiSession()
        first = bp.frame(bp.DATA, bp.WIFI_LIST, 0, whole[:14],
                         bp.DIRECTION | bp.FRAGMENT)
        last = bp.frame(bp.DATA, bp.WIFI_LIST, 1, whole[14:], bp.DIRECTION)
        self.assertFalse(session.feed(first))
        self.assertTrue(session.feed(last))
        self.assertEqual(session.wifi, [('Home', -40), ('Duck', -56)])

    def test_utf8_ssid(self):
        name = '小鸭热点'
        raw = name.encode('utf-8')
        payload = bytes([len(raw) + 1, 180]) + raw
        self.assertEqual(bp.parse_wifi_list(payload, fragmented=False), [(name, -76)])


class StateTest(unittest.TestCase):
    def test_wifi_state_success(self):
        session = bp.BluFiSession()
        self.assertTrue(session.feed(bp.frame(bp.DATA, bp.WIFI_STATE, 0, bytes([1, 0, 0]))))
        self.assertIs(session.connected, True)

    def test_wifi_state_failure(self):
        session = bp.BluFiSession()
        session.feed(bp.frame(bp.DATA, bp.WIFI_STATE, 0, bytes([1, 1, 0])))
        self.assertIs(session.connected, False)


if __name__ == '__main__':
    unittest.main()
