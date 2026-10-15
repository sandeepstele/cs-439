"""BLE 1M legacy advertising. Byte values use normal hexadecimal notation;
bits within every byte go over the air least significant bit first.

Independent reference: Bluetooth Core 5.4, Vol 6, Part C, 4.2.1 and 4.1:
https://www.bluetooth.com/wp-content/uploads/Files/Specification/HTML/Core-54/out/en/low-energy-controller/sample-data.html
The reference prints bits in temporal order, so reverse each octet when
converting its bit strings to hexadecimal byte values.
"""

CHANNEL_MHZ = {37: 2402, 38: 2426, 39: 2480}
ACCESS_ADDRESS = bytes.fromhex("d6be898e")
DEFAULT_ADDRESS = "C6:05:04:03:02:01"


def bytes_to_bits(data):
    return [(b >> i) & 1 for b in data for i in range(8)]


def bits_to_bytes(bits):
    if len(bits) % 8 or any(b not in (0, 1) for b in bits):
        raise ValueError("expected a whole number of octets of binary bits")
    return bytes(sum(int(bits[j + i]) << i for i in range(8))
                 for j in range(0, len(bits), 8))


def crc24(data, init=0x555555):
    """MSB-first register implementation, independent of scanner/decode.py.

    Input bits arrive LSB first. Serialize register bits 23 down to 0,
    producing three ordinary byte values with temporal LSB-first bit order.
    """
    state = init
    for bit in bytes_to_bits(data):
        feedback = ((state >> 23) ^ bit) & 1
        state = (state << 1) & 0xFFFFFF
        if feedback:
            state ^= 0x00065B
    return bits_to_bytes([(state >> i) & 1 for i in range(23, -1, -1)])


def whiten(data, channel):
    if not 0 <= channel <= 39:
        raise ValueError("BLE whitening channel must be in 0..39")
    state = channel | 0x40
    out = []
    for bit in bytes_to_bits(data):
        feedback = state & 1
        out.append(bit ^ feedback)
        state >>= 1
        if feedback:
            state ^= 0x44
    return bits_to_bytes(out)


def ad_structure(kind, value):
    value = bytes(value)
    if len(value) > 254:
        raise ValueError("AD value is too long")
    return bytes([len(value) + 1, kind]) + value


def address_bytes(address):
    parts = address.split(":")
    if len(parts) != 6 or any(len(p) != 2 for p in parts):
        raise ValueError("address must contain six colon-separated octets")
    raw = bytes(int(p, 16) for p in parts)
    random_part = int.from_bytes(raw, "big") & ((1 << 46) - 1)
    if raw[0] & 0xC0 != 0xC0 or random_part in (0, (1 << 46) - 1):
        raise ValueError("address must be a valid static random address")
    return raw[::-1]


def adv_nonconn_pdu(address, adv_data):
    """Address bytes, if supplied directly, are already in on-air order."""
    addr = address_bytes(address) if isinstance(address, str) else bytes(address)
    if len(addr) != 6 or len(adv_data) > 31:
        raise ValueError("legacy advertisement requires 6-byte address and <=31 AD bytes")
    payload = addr + bytes(adv_data)
    return bytes([0x42, len(payload)]) + payload


def named_pdu(name="CS439", address=DEFAULT_ADDRESS):
    name_bytes = name.encode("utf-8")
    if not 1 <= len(name_bytes) <= 26:
        raise ValueError("name must occupy 1..26 UTF-8 bytes")
    return adv_nonconn_pdu(address, ad_structure(1, b"\x04") +
                           ad_structure(9, name_bytes))


def build_packet(pdu, whiten_channel=37):
    if whiten_channel not in CHANNEL_MHZ:
        raise ValueError("use advertising channel 37, 38, or 39")
    if len(pdu) < 8 or pdu[1] != len(pdu) - 2:
        raise ValueError("PDU length does not match its header")
    # AA starts with bit zero; preamble's first on-air bit is zero (0xAA).
    return b"\xaa" + ACCESS_ADDRESS + whiten(pdu + crc24(pdu), whiten_channel)


def build_packet_bits(pdu, whiten_channel=37):
    return bytes_to_bits(build_packet(pdu, whiten_channel))


def _self_test():
    # SIG Vol 6 Part C 4.2.1, ADV_NONCONN_IND, channel 38.
    pdu = bytes.fromhex("4209a6a5a4a3a2c1010203")
    expected_crc = bytes.fromhex("adb4eb")
    expected_air = bytes.fromhex("94cce285fd7d434e1aa7acefcfa5")
    assert crc24(pdu) == expected_crc
    assert whiten(pdu + expected_crc, 38) == expected_air
    assert build_packet(pdu, 38) == b"\xaa" + ACCESS_ADDRESS + expected_air
    # SIG 4.1 whitening sequence, first 64 temporal bits on channel 37.
    reference = "10110001 01001011 11101010 10000101 10111100 11100101 01100110 00001101"
    assert whiten(bytes(8), 37) == bytes(int(s[::-1], 2) for s in reference.split())
    for ch in CHANNEL_MHZ:
        assert whiten(whiten(pdu, ch), ch) == pdu
    assert len(build_packet(named_pdu())) * 8 == 208
    assert address_bytes(DEFAULT_ADDRESS) == bytes.fromhex("0102030405c6")
    print("ble_phy: SIG CRC, whitening, full packet and channel-37 sequence PASS")


if __name__ == "__main__":
    _self_test()
