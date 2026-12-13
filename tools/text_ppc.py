"""PowerPC hooks for the GameCube 16-bit glyphs and atlas coordinates."""

from struct import pack, pack_into, unpack_from

from popww_disc import disc_files

CODE_ADDRESS = 0x805bca00
STACK_BOTTOM = 0x805bccc0
STACK_SETUP = 0x8008d028
TEXT_OFFSET = 0x2600
TEXT_ADDRESS = 0x8000edc0
GX_LOAD_TEX_OBJ_PRELOADED = 0x800a9c38
GX_FONT_IMAGE0 = (14 << 20) | (767 << 10) | 511  # CMPR, height - 1, width - 1


def branch(source, destination, link=False):
    displacement = destination - source
    if displacement % 4 or not -0x2000000 <= displacement < 0x2000000:
        raise ValueError("PowerPC branch out of range")
    return 0x48000000 | (displacement & 0x3fffffc) | int(link)


def compare(register, value):
    return 0x28000000 | (register << 16) | (value & 0xffff)


def rlwinm(dst, src, shift, low, high):
    return 0x54000000 | (src << 21) | (dst << 16) | (shift << 11) | (low << 6) | (high << 1)


def ori_register(dst, left, right):
    return 0x7c000378 | (left << 21) | (dst << 16) | (right << 11)


class Code:
    def __init__(self, address):
        self.address = address
        self.instructions = []
        self.labels = {}
        self.jumps = []

    @property
    def pc(self):
        return self.address + 4 * len(self.instructions)

    def emit(self, *words):
        self.instructions.extend(words)

    def mark(self, label):
        self.labels[label] = self.pc

    def jump(self, target, opcode=0x48000000):
        if isinstance(target, int) and opcode in (0x48000000, 0x48000001):
            self.emit(branch(self.pc, target, link=bool(opcode & 1)))
        else:
            self.jumps.append((self.pc, target, opcode))
            self.emit(0)

    def finish(self):
        for address, label, opcode in self.jumps:
            distance = self.labels[label] - address
            if opcode == 0x48000000:
                word = branch(address, self.labels[label])
            else:
                if not -32768 <= distance < 32768:
                    raise ValueError("Conditional branch out of range")
                word = opcode | (distance & 0xfffc)
            self.instructions[(address - self.address) // 4] = word
        return pack(f">{len(self.instructions)}I", *self.instructions)


def decode_ascii_glyph(code, maximum):
    """Read the three decimal digits without consuming non-glyph braces."""
    code.mark("decode_glyph")
    for i in range(1, 4):
        code.emit(0x88830000 | i)                    # lbz r4, i(r3)
        code.emit(0x3884ffd0, compare(4, 9))        # addi r4, r4, -48
        code.jump("invalid_glyph", 0x41810000)       # bgt
        if i == 1:
            code.emit(0x7c852378)                  # mr r5, r4
        else:
            code.emit(0x1ca5000a, 0x7ca52214)       # mulli r5, r5, 10 / add r5, r5, r4
    code.emit(0x88830004, compare(4, 0x7d))
    code.jump("invalid_glyph", 0x40820000)
    code.emit(compare(5, 0x100))
    code.jump("invalid_glyph", 0x41800000)
    code.emit(compare(5, maximum))
    code.jump("invalid_glyph", 0x41810000)
    code.emit(0x7ca32b78, 0x4e800020)                # mr r3, r5 / blr
    code.mark("invalid_glyph")
    code.emit(0x38600000, 0x4e800020)


def install_text_hooks(disc, maximum, vertical_scale=4, cinematic=False):
    """Decode Hangul in text renderers and correct the enlarged atlas geometry."""
    dol = unpack_from(">I", disc, 0x420)[0]
    fst, fst_size = unpack_from(">II", disc, 0x424)
    patch_file = (fst + fst_size + 0x1ff) & ~0x1ff
    code = Code(CODE_ADDRESS)
    hooks = {}

    def hook(address, original):
        hooks[address] = (original, code.pc)

    if vertical_scale not in (4, 5, 6):
        raise ValueError("Unsupported atlas scale")
    for address, displaced, fpr, font in (
        (0x80026ac0, 0xef6f8028, 27, 31), (0x80027448, 0xec529828, 2, 31),
        (0x801d9918, 0xec810028, 4, 4),
    ):
        hook(address, displaced)
        double = 0xec00002a | (fpr << 21) | (fpr << 16) | (fpr << 11)
        scaling = (double, double)
        if vertical_scale in (5, 6):
            save = 0xfc000090 | (fpr << 11)           # fmr f0, glyph height
            add = 0xec00002a | (fpr << 21) | (fpr << 16)
            scaling = (save, double, double, add) if vertical_scale == 5 else (double, save, double, add)
        code.emit(
            displaced,
            0x80000000 | (font << 16),             # lwz r0, 0(font)
            0x3d802f00, 0x618c8574,                # texture resource 0x2f008574
            0x7c006000, 0x40820000 | (4 * (len(scaling) + 1)),
            *scaling,
        )
        code.jump(address + 4)

    decode_ascii_glyph(code, maximum)
    decoder_address = code.labels["decode_glyph"]
    if cinematic:
        # Replace the movie renderer's byte-to-wide-character copy.
        # r3 holds the capped byte length, r28 is input and r29 is output.
        hook(0x801a9ffc, 0x38800000)
        code.emit(0x7c661b78)                      # mr r6, r3
        code.mark("movie_next")
        code.emit(compare(6, 0))
        code.jump("movie_end", 0x41820000)
        code.emit(0x881c0000, compare(0, 0x7b))   # lbz r0, 0(r28)
        code.jump("movie_write", 0x40820000)
        code.emit(compare(6, 5))
        code.jump("movie_write", 0x41800000)
        code.emit(0x7f83e378)                      # mr r3, r28
        code.jump(decoder_address, 0x48000001)
        code.emit(compare(3, 0))
        code.jump("movie_write", 0x41820000)
        code.emit(0x7c601b78, 0x3b9c0004, 0x38c6fffc)
        code.mark("movie_write")
        code.emit(0xb01d0000, 0x3bbd0002, 0x3b9c0001, 0x38c6ffff)
        code.jump("movie_next")
        code.mark("movie_end")
        code.jump(0x801aa0e8)

    hook(0x801d83a8, 0x2c00005c)
    code.emit(compare(0, 0x7b))
    code.jump("original_parse", 0x40820000)
    code.emit(0x7e639b78)                           # mr r3, r19
    code.jump(decoder_address, 0x48000001)
    code.emit(compare(3, 0))
    code.jump("original_parse", 0x41820000)
    # The page actually uses only the low part of its byte. Keep its six
    # low bits and use its two high bits for the extra glyph index.
    code.emit(rlwinm(29, 3, 0, 24, 31), rlwinm(3, 3, 6, 16, 17),
              ori_register(29, 29, 3), 0x3b800001, 0x3a730005)
    code.jump(0x801d8534)
    code.mark("original_parse")
    code.emit(0x2c00005c)
    code.jump(0x801d83ac)

    hook(0x801d87b4, 0x2c00000d)
    code.emit(compare(0, 0x7b))
    code.jump("original_count", 0x40820000)
    code.emit(0x7f83e378)                           # mr r3, r28
    code.jump(decoder_address, 0x48000001)
    code.emit(compare(3, 0))
    code.jump("original_count", 0x41820000)
    code.emit(0x3b9c0004)
    code.jump(0x801d87e4)
    code.mark("original_count")
    code.emit(0x2c00000d)
    code.jump(0x801d87b8)

    # The \d command draws a controller label from a separate byte string.
    hook(0x801d8584, 0x88180000)
    code.emit(0x88180000, compare(0, 0x7b))         # lbz r0, 0(r24)
    code.jump("label_byte", 0x40820000)
    code.emit(0x7f03c378)                           # mr r3, r24
    code.jump(decoder_address, 0x48000001)
    code.emit(compare(3, 0))
    code.jump("label_byte", 0x41820000)
    code.emit(
        rlwinm(0, 3, 0, 24, 31), rlwinm(3, 3, 6, 16, 17),
        ori_register(0, 0, 3), ori_register(0, 25, 0),
        0x90120000, 0x3b180005,                     # stw r0, 0(r18) / addi r24, r24, 5
    )
    code.jump(0x801d8594)
    code.mark("label_byte")
    code.jump(0x801d8588)

    # Count rendered glyphs in the label using the same rules as the draw path.
    hook(0x801d8750, 0x4bfe3679)
    code.jump(0x801bbda0, 0x48000001)               # Get the label pointer by index.
    code.emit(0x38e00000, compare(3, 0))            # li r7, 0
    code.jump("label_count_done", 0x41820000)
    code.emit(0x7c661b78)                           # mr r6, r3
    code.mark("label_count_next")
    code.emit(0x88060000, compare(0, 0))            # lbz r0, 0(r6)
    code.jump("label_count_done", 0x41820000)
    code.emit(compare(0, 0x7b))
    code.jump("label_count_byte", 0x40820000)
    code.emit(0x7cc33378)                           # mr r3, r6
    code.jump(decoder_address, 0x48000001)
    code.emit(compare(3, 0))
    code.jump("label_count_byte", 0x41820000)
    code.emit(0x38c60004)                           # addi r6, r6, 4
    code.mark("label_count_byte")
    code.emit(0x38e70001, 0x38c60001)              # addi r7, r7, 1 / addi r6, r6, 1
    code.jump("label_count_next")
    code.mark("label_count_done")
    code.emit(0x7ce33b78)                           # mr r3, r7
    code.jump(0x801d8754)

    for address in (0x801d5f88, 0x801d60ac, 0x801d97b8, 0x801d98e8, 0x801dfb10):
        hook(address, 0x5403063e)
        code.emit(rlwinm(3, 0, 0, 24, 31), rlwinm(12, 0, 26, 22, 23), ori_register(3, 3, 12))
        code.jump(address + 4)

    # Jade can reapply wrap flags after texture creation. Clamp T immediately
    # before GX sends the non-power-of-two font texture's sampler to the GPU.
    hook(GX_LOAD_TEX_OBJ_PRELOADED, 0x7c0802a6)
    code.emit(
        0x80e30008,                                # lwz r7, image0(r3)
        rlwinm(7, 7, 0, 8, 31),                   # strip the BP register index
        0x3d000000 | (GX_FONT_IMAGE0 >> 16),        # lis r8, hi(image0)
        0x61080000 | (GX_FONT_IMAGE0 & 0xffff),     # ori r8, r8, lo(image0)
        0x7f874040,                                # cmplw cr7, r7, r8
    )
    code.jump("texture_load", 0x409e0000)          # bne cr7
    code.emit(
        0x80e30000,                                # lwz r7, mode0(r3)
        rlwinm(7, 7, 0, 30, 27),                  # clear wrap_t bits 2 and 3
        0x90e30000,                                # stw r7, mode0(r3)
    )
    code.mark("texture_load")
    code.emit(0x7c0802a6)  # displaced mflr r0
    code.jump(GX_LOAD_TEX_OBJ_PRELOADED + 4)

    payload = code.finish()
    first_file = min(offset for _, offset, _, _ in disc_files(disc))
    bss_address, bss_length = unpack_from(">II", disc, dol + 0xd8)
    stack_setup = dol + TEXT_OFFSET + STACK_SETUP - TEXT_ADDRESS
    if (bss_address + bss_length != 0x805bc9e4
            or unpack_from(">I", disc, stack_setup)[0] != 0x3803c9e4):
        raise ValueError("Unexpected game stack layout")
    if patch_file + len(payload) > first_file or CODE_ADDRESS + len(payload) > STACK_BOTTOM:
        raise ValueError("No space for extra DOL section")
    for field, value in ((0x08, patch_file - dol), (0x50, CODE_ADDRESS), (0x98, len(payload))):
        if unpack_from(">I", disc, dol + field)[0] != 0:
            raise ValueError("DOL text section slot is occupied")
        pack_into(">I", disc, dol + field, value)
    disc[patch_file:patch_file + len(payload)] = payload
    # Reserve the space between BSS and the main thread stack for the text hooks.
    # Swiss uses the low-memory area where these hooks used to live.
    pack_into(">I", disc, stack_setup, 0x38030000 | (STACK_BOTTOM & 0xffff))
    for address, (expected, target) in {
        **hooks, 0x801d8548: (0x57a0063e, None),
    }.items():
        offset = dol + TEXT_OFFSET + address - TEXT_ADDRESS
        if unpack_from(">I", disc, offset)[0] != expected:
            raise ValueError(f"Unexpected text instruction at {address:08x}")
        replacement = 0x7fa0eb78 if target is None else branch(address, target)
        pack_into(">I", disc, offset, replacement)
    page_readers = {
        0x54a5042e: (0x801d5938, 0x801d5990, 0x801d59b8, 0x801d59e0, 0x801d5a08, 0x801d5a48),
        0x5400042e: (0x801d5f54, 0x801d6080, 0x801d974c, 0x801dfad4),
        0x5480042e: (0x801d9dd8, 0x801d9e30),
    }
    for expected, addresses in page_readers.items():
        for address in addresses:
            offset = dol + TEXT_OFFSET + address - TEXT_ADDRESS
            if unpack_from(">I", disc, offset)[0] != expected:
                raise ValueError(f"Unexpected page instruction at {address:08x}")
            pack_into(">I", disc, offset, expected + 0x80)  # rlwinm mask starts at bit 18
