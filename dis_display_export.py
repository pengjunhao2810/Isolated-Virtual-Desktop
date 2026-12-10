# -*- coding: utf-8 -*-
"""反汇编 pip_sdk.dll 导出函数前若干条指令，判断 x64 参数用法（rcx/rdx/r8/r9）。"""
import struct
import sys

import capstone


def parse(path):
    with open(path, 'rb') as f:
        data = f.read()
    e_lfanew = struct.unpack_from('<I', data, 0x3c)[0]
    assert data[e_lfanew:e_lfanew + 4] == b'PE\x00\x00'
    coff = e_lfanew + 4
    nsec = struct.unpack_from('<H', data, coff + 2)[0]
    optsz = struct.unpack_from('<H', data, coff + 16)[0]
    opt = coff + 20
    magic = struct.unpack_from('<H', data, opt)[0]
    pe32plus = magic == 0x20b
    exp_rva = struct.unpack_from('<I', data, opt + (112 if pe32plus else 96))[0]
    secs = []
    so = opt + optsz
    for i in range(nsec):
        o = so + 40 * i
        name = data[o:o + 8].rstrip(b'\x00').decode()
        vsize, va, rsize, roff = struct.unpack_from('<IIII', data, o + 8)
        secs.append((va, vsize, roff, rsize))

    def rva2off(rva):
        for va, vsize, roff, rsize in secs:
            if va <= rva < va + max(vsize, rsize):
                return roff + (rva - va)
        return None

    eo = rva2off(exp_rva)
    nfunc = struct.unpack_from('<I', data, eo + 20)[0]
    addr_funcs = struct.unpack_from('<I', data, eo + 28)[0]
    addr_names = struct.unpack_from('<I', data, eo + 32)[0]
    afo = rva2off(addr_funcs)
    ano = rva2off(addr_names)
    exs = []
    for i in range(nfunc):
        nrva = struct.unpack_from('<I', data, ano + 4 * i)[0]
        n_off = rva2off(nrva)
        nname = data[n_off:data.index(b'\x00', n_off)].decode()
        frva = struct.unpack_from('<I', data, afo + 4 * i)[0]
        exs.append((nname, frva))
    return data, exs, rva2off


def disasm(data, off, n=50):
    md = capstone.Cs(capstone.CS_ARCH_X86, capstone.CS_MODE_64)
    lines = []
    for ins in md.disasm(data[off:off + 400], 0):
        lines.append('%04x  %-8s %s' % (ins.address, ins.mnemonic, ins.op_str))
        if len(lines) >= n:
            break
    return '\n'.join(lines)


def main():
    sdk = r'F:\宿主应用\the host application\app\pip_sdk.dll'
    data, exs, rva2off = parse(sdk)
    want = sys.argv[1:]
    for name, rva in exs:
        if name in want:
            print('==== %s rva=0x%x off=0x%x ====' % (name, rva, rva2off(rva)))
            print(disasm(data, rva2off(rva)))
            print()


if __name__ == '__main__':
    main()
