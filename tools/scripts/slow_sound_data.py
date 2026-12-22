#!/usr/bin/env python3
"""
Slow all sound in an SDAT down to half speed, one octave lower.

- Every SWAV's playback timer is doubled (half sample rate -> half speed,
  one octave lower).
- Every SSEQ tempo command is halved, so music plays at half speed.
- Notes played on PSG and noise instruments are transposed down 12 semitones,
  since those are synthesized and unaffected by the SWAV timer change.

All edits are done in place, so the SDAT layout is unchanged.
"""

import argparse
import struct

INST_PSG = 2
INST_NOISE = 3


def read_sdat_tables(sdat):
    info_ofs, fat_ofs = struct.unpack_from('<I', sdat, 0x18)[0], struct.unpack_from('<I', sdat, 0x20)[0]
    count = struct.unpack_from('<I', sdat, fat_ofs + 8)[0]
    fat = [struct.unpack_from('<2I', sdat, fat_ofs + 12 + i * 16) for i in range(count)]

    def records(kind):
        ofs = struct.unpack_from('<I', sdat, info_ofs + 8 + kind * 4)[0]
        num = struct.unpack_from('<I', sdat, info_ofs + ofs)[0]
        return [struct.unpack_from('<I', sdat, info_ofs + ofs + 4 + i * 4)[0] for i in range(num)]

    seqs = []
    for rec in records(0):
        if rec:
            seqs.append(struct.unpack_from('<HxxH', sdat, info_ofs + rec))
    banks = {}
    for i, rec in enumerate(records(2)):
        if rec:
            banks[i] = struct.unpack_from('<H', sdat, info_ofs + rec)[0]
    return fat, seqs, banks


def parse_bank(sbnk):
    count = struct.unpack_from('<I', sbnk, 0x38)[0]
    insts = []
    for i in range(count):
        kind = sbnk[0x3C + i * 4]
        ofs = struct.unpack_from('<H', sbnk, 0x3D + i * 4)[0]
        if kind == 0x10:
            low, high = sbnk[ofs], sbnk[ofs + 1]
            types = [struct.unpack_from('<H', sbnk, ofs + 2 + j * 12)[0] for j in range(high - low + 1)]
            insts.append(('drum', low, types))
        elif kind == 0x11:
            keys = list(sbnk[ofs:ofs + 8])
            num = sum(1 for k in keys if k)
            types = [struct.unpack_from('<H', sbnk, ofs + 8 + j * 12)[0] for j in range(num)]
            insts.append(('split', keys, types))
        else:
            insts.append(('single', kind))
    return insts


def inst_type(insts, program, note):
    if program >= len(insts):
        return None
    inst = insts[program]
    if inst[0] == 'single':
        return inst[1]
    if inst[0] == 'drum':
        idx = note - inst[1]
        return inst[2][idx] if 0 <= idx < len(inst[2]) else None
    for idx, key in enumerate(inst[1]):
        if key and note <= key:
            return inst[2][idx]
    return None


def skip_varlen(data, pos):
    while data[pos] & 0x80:
        pos += 1
    return pos + 1


def read_varlen(data, pos):
    value = 0
    while True:
        value = (value << 7) | (data[pos] & 0x7F)
        if not data[pos] & 0x80:
            return value, pos + 1
        pos += 1


def u24(data, pos):
    return data[pos] | data[pos + 1] << 8 | data[pos + 2] << 16


def patch_sseq(data, insts):
    """Halve tempos and lower PSG/noise notes by an octave in SSEQ track data."""
    tempos = set()
    psg_notes = set()

    starts = [0]
    pos = 0
    if data[0] == 0xFE:
        pos = 3
        while data[pos] == 0x93:
            starts.append(u24(data, pos + 2))
            pos += 5
        starts[0] = pos

    for start in starts:
        pos, program, stack, seen = start, 0, [], set()
        while pos < len(data):
            state = (pos, program, tuple(stack))
            if state in seen:
                break
            seen.add(state)

            cmd = data[pos]
            prefix = None
            if cmd in (0xA0, 0xA1, 0xA2):
                prefix = cmd
                pos += 1
                cmd = data[pos]
            nxt = pos + 1

            # Size of the final argument when replaced by a random/variable prefix.
            def last_arg(p, normal_end):
                if prefix == 0xA0:
                    return p + 4
                if prefix == 0xA1:
                    return p + 1
                return normal_end

            if cmd < 0x80:
                if inst_type(insts, program, cmd) in (INST_PSG, INST_NOISE):
                    psg_notes.add(pos)
                nxt = last_arg(pos + 2, None) if prefix in (0xA0, 0xA1) else skip_varlen(data, pos + 2)
            elif cmd == 0x80:
                nxt = last_arg(pos + 1, None) if prefix in (0xA0, 0xA1) else skip_varlen(data, pos + 1)
            elif cmd == 0x81:
                if prefix in (0xA0, 0xA1):
                    nxt = last_arg(pos + 1, None)
                else:
                    program, nxt = read_varlen(data, pos + 1)
            elif cmd == 0x93:
                nxt = pos + 5
            elif cmd == 0x94:
                pos = u24(data, pos + 1)
                continue
            elif cmd == 0x95:
                stack.append(pos + 4)
                pos = u24(data, pos + 1)
                continue
            elif cmd == 0xFD:
                if not stack:
                    break
                pos = stack.pop()
                continue
            elif cmd == 0xFF:
                break
            elif cmd == 0xFC:
                pass
            elif cmd == 0xFE:
                nxt = pos + 3
            elif 0xB0 <= cmd <= 0xBD:
                nxt = last_arg(pos + 2, pos + 4)
            elif 0xC0 <= cmd <= 0xDF:
                nxt = last_arg(pos + 1, pos + 2)
            elif 0xE0 <= cmd <= 0xE3:
                if cmd == 0xE1 and prefix is None:
                    tempos.add(pos + 1)
                nxt = last_arg(pos + 1, pos + 3)
            else:
                raise ValueError(f'unknown SSEQ command {cmd:#x} at {pos:#x}')
            pos = nxt

    for pos in tempos:
        tempo = struct.unpack_from('<H', data, pos)[0]
        struct.pack_into('<H', data, pos, tempo // 2)
    for pos in psg_notes:
        data[pos] -= 12


def patch_swar(data):
    count = struct.unpack_from('<I', data, 0x38)[0]
    for i in range(count):
        swav = struct.unpack_from('<I', data, 0x3C + i * 4)[0]
        timer = struct.unpack_from('<H', data, swav + 4)[0]
        struct.pack_into('<H', data, swav + 4, timer * 2)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('input')
    parser.add_argument('output')
    args = parser.parse_args()

    with open(args.input, 'rb') as f:
        sdat = bytearray(f.read())

    fat, seqs, banks = read_sdat_tables(sdat)
    bank_cache = {}
    patched = set()

    for file_id, bank_id in seqs:
        ofs, size = fat[file_id]
        if file_id in patched or sdat[ofs:ofs + 4] != b'SSEQ':
            continue
        patched.add(file_id)
        if bank_id not in bank_cache:
            bank_ofs, bank_size = fat[banks[bank_id]]
            bank_cache[bank_id] = parse_bank(sdat[bank_ofs:bank_ofs + bank_size])
        data_ofs = ofs + struct.unpack_from('<I', sdat, ofs + 0x18)[0]
        track_data = sdat[data_ofs:ofs + size]
        patch_sseq(track_data, bank_cache[bank_id])
        sdat[data_ofs:ofs + size] = track_data

    for ofs, size in fat:
        if sdat[ofs:ofs + 4] == b'SWAR':
            swar = sdat[ofs:ofs + size]
            patch_swar(swar)
            sdat[ofs:ofs + size] = swar

    with open(args.output, 'wb') as f:
        f.write(sdat)


if __name__ == '__main__':
    main()
