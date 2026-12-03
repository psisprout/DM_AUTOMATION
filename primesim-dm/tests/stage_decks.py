"""Small made-up decks in the shapes the stage analysis has to handle.

Not real interfaces, just their topology: a chain of big blocks with many
lanes through them, split, merged or branching.
"""


def _chain(names, sigs):
    """Hub lines passing each signal through: in-port, out-port per signal."""
    lines = []
    for i, name in enumerate(names):
        ports = []
        for s in sigs:
            ports += ["%s_s%d" % (s, i), "%s_s%d" % (s, i + 1)]
        lines.append("%s %s blk_%s" % (name, " ".join(ports), name.lower()))
    return lines


def _ends(sigs, first, last, sources=True):
    lines = []
    for s in sigs:
        if sources:
            lines.append("V_%s in_%s 0 pulse" % (s, s))
            lines.append("XTX_%s in_%s %s_s%d vdd 0 io_tx" % (s, s, s, first))
        else:
            lines.append("XTX_%s in_%s %s_s%d vdd 0 io_tx" % (s, s, s, first))
        lines.append("XRX_%s %s_s%d vdd 0 io_rx" % (s, s, last))
        lines.append("C_%s %s_s%d 0 1p" % (s, s, last))
    return lines


def lpddr_split():
    """RDL-PKG-board-PKG-RDL, the board in three pieces (two bytes, CA)."""
    groups = [["dq%d" % i for i in range(8)],
              ["dq%d" % i for i in range(8, 16)],
              ["ca%d" % i for i in range(6)]]
    sigs = [s for g in groups for s in g]
    lines = _chain(["X_RDL_TX", "X_PKG_TX"], sigs)
    for k, g in enumerate(groups):
        ports = []
        for s in g:
            ports += ["%s_s2" % s, "%s_s3" % s]
        lines.append("X_BRD_G%d %s brd_g%d" % (k, " ".join(ports), k))
    for i, name in enumerate(["X_PKG_RX", "X_RDL_RX"], 3):
        ports = []
        for s in sigs:
            ports += ["%s_s%d" % (s, i), "%s_s%d" % (s, i + 1)]
        lines.append("%s %s blk" % (name, " ".join(ports)))
    return "\n".join(lines + _ends(sigs, 0, 5)) + "\n"


def lpddr_merged():
    """The whole channel as one model."""
    sigs = ["dq%d" % i for i in range(16)]
    return "\n".join(_chain(["X_CH"], sigs) + _ends(sigs, 0, 1)) + "\n"


def lpddr_odd_lane():
    """lpddr_split with one lane's receiver missing its termination cap and
    wired through a series resistor instead - the one that differs."""
    text = lpddr_split()
    text = text.replace("XRX_dq3 dq3_s5 vdd 0 io_rx",
                        "R_dq3 dq3_s5 dq3_x 10\nXRX_dq3 dq3_x vdd 0 io_rx")
    return text


def nand_1p4p():
    """Controller - package - board - NAND package fanning out to 4 dies."""
    sigs = ["io%d" % i for i in range(8)]
    lines = _chain(["X_CPKG", "X_BRD"], sigs)
    ports = ["%s_s2" % s for s in sigs]
    for k in range(4):
        ports += ["%s_d%d" % (s, k) for s in sigs]
    lines.append("X_NPKG %s nand_pkg" % " ".join(ports))
    for k in range(4):
        lines.append("X_DIE%d %s vcc 0 nand_die"
                     % (k, " ".join("%s_d%d" % (s, k) for s in sigs)))
    for s in sigs:
        lines.append("V_%s in_%s 0 pulse" % (s, s))
        lines.append("XTX_%s in_%s %s_s0 vcc 0 io_tx" % (s, s, s))
    return "\n".join(lines) + "\n"


def hbm():
    """PHY bits - interposer - HBM base die, many lanes, no split."""
    sigs = ["dq%d" % i for i in range(64)]
    lines = _chain(["X_INTERPOSER"], sigs)
    lines.append("X_BASE %s hbm_base" % " ".join("%s_s1" % s for s in sigs))
    for s in sigs:
        lines.append("V_%s in_%s 0 pulse" % (s, s))
        lines.append("XPHY_%s in_%s %s_s0 vdd 0 phy_tx" % (s, s, s))
    return "\n".join(lines) + "\n"


def no_sources():
    """lpddr_merged with no stimulus: direction from deck order."""
    return "\n".join(l for l in lpddr_merged().splitlines()
                     if not l.startswith("V_")) + "\n"


def flyby_4rank():
    """CA fly-by: package, then board segments and four rank packages in a
    row, each rank with its die hanging off it; terminated at the end."""
    sigs = ["ca%d" % i for i in range(6)]
    lines = []
    chain = ["X_PKG", "X_SEG0", "X_RANK0", "X_SEG1", "X_RANK1", "X_SEG2",
             "X_RANK2", "X_SEG3", "X_RANK3"]
    for i, name in enumerate(chain):
        ports = []
        for s in sigs:
            ports += ["%s_s%d" % (s, i), "%s_s%d" % (s, i + 1)]
        if name.startswith("X_RANK"):
            ports += ["%s_%s" % (s, name[-1]) for s in sigs]
        lines.append("%s %s blk" % (name, " ".join(ports)))
    for r in range(4):
        lines.append("X_DIE_R%d %s vdd 0 dram_die"
                     % (r, " ".join("%s_%d" % (s, r) for s in sigs)))
    for s in sigs:
        lines.append("V_%s in_%s 0 pulse" % (s, s))
        lines.append("XTX_%s in_%s %s_s0 vdd 0 io_tx" % (s, s, s))
        lines.append("R_%s %s_s%d vtt 40" % (s, s, len(chain)))
    return "\n".join(lines) + "\n"


def nand_read_pdn(pwl_at_memory=False, pad_power_held=True):
    """NAND 1P1P read with PDN models, shaped like a real deck.

    Signal chain: per-bit IO (x_io_*) - SoC RDL - SoC package - board -
    memory package (the NAND driver is inside it in a read).  Beside it the
    power: a PDN model for the IO pads and one for the memory package, DC
    sources on the RDL bumps, the board planes (PMIC) and the IO control
    pins.  No PWL at the top unless ``pwl_at_memory``.
    """
    sigs = ["dq%d" % i for i in range(8)] + ["dqs0"]
    lines = []
    for s in sigs:
        # IO: pad, core out, control pin, pad supply
        lines.append("x_io_%s die_%s out_%s cnt_%s pad_vccq io_rcv"
                     % (s, s, s, s))
        lines.append("vin_cnt_%s cnt_%s 0 DC 0" % (s, s))
    lines.append("x_io_pdn pad_vccq bump_vccq0 io_pdn")
    if pad_power_held:
        lines.append("vpad_ip pad_vccq 0 DC 1.2")
    rdl = []
    for s in sigs:
        rdl += ["die_%s" % s, "bump_%s" % s]
    rdl += ["bump_vccq%d" % k for k in range(3)]
    lines.append("x_socrdl %s soc_rdl" % " ".join(rdl))
    for k in range(3):
        lines.append("vbump_e%d bump_vccq%d 0 DC 1.2" % (k, k))
    pkg = []
    for s in sigs:
        pkg += ["bump_%s" % s, "ball_%s" % s]
    lines.append("x_soc_pkg_signal %s soc_pkg" % " ".join(pkg))
    brd = []
    for s in sigs:
        brd += ["ball_%s" % s, "mball_%s" % s]
    brd += ["brd_vcc%d" % k for k in range(4)]
    lines.append("x_brd_model %s brd" % " ".join(brd))
    for k in range(4):
        lines.append("v_pmic_e%d brd_vcc%d 0 DC 3.3" % (k, k))
    mem = []
    for s in sigs:
        mem += ["mball_%s" % s, "mdie_%s" % s]
    lines.append("x_mempkg_sig %s mem_vccq mem_sig" % " ".join(mem))
    lines.append("x_mempkg_pdn brd_vcc0 brd_vcc1 brd_vcc2 brd_vcc3 mem_vccq "
                 "mem_pdn")
    if pwl_at_memory:
        for s in sigs:
            lines.append("x_drv_%s nd_%s mdie_%s nand_drv" % (s, s, s))
            lines.append("vstim_%s nd_%s 0 PWL(0 0 1n 1.2)" % (s, s))
    return "\n".join(lines) + "\n"


def nand_read_pdn_open_pads():
    """nand_read_pdn whose IO pad supply has no DC source on it."""
    return nand_read_pdn(pad_power_held=False)


def nand_read_pdn_pwl():
    """nand_read_pdn with the NAND drivers and their PWL at the top."""
    return nand_read_pdn(pwl_at_memory=True)


def lpddr_with_clock():
    """lpddr_split plus a clock lane into the same RDL, driven by a model
    of its own - like CK beside the CA drivers."""
    text = lpddr_split().replace("X_RDL_TX ", "X_RDL_TX ck_s0 ck_s1 ", 1)
    return text + ("V_ck in_ck 0 pulse\n"
                   "XTX_ck in_ck ck_s0 vdd 0 io_ck\n")


def lp5x_4rank_read():
    """LP5X 4-rank read: the controller drives CA, the memory drives DQ.

    Controller drivers (PWL) - SoC RDL - SoC package - board - memory
    package, which fans out to four ranks of two byte RDLs each.  Only
    rank 1 has the DRAM driver model behind it (and its PWL); ranks 2-4
    are loads, capped.
    """
    ca = ["ca%d" % i for i in range(4)]
    dq = ["dq%d" % i for i in range(8)]
    sigs = ca + dq
    lines = []
    for s in ca:
        lines.append("v_ca_%s in_%s 0 PWL(0 0 1n 1.1)" % (s, s))
        lines.append("x_drv_%s in_%s die_%s vdd 0 drv_ca" % (s, s, s))
    for s in dq:
        lines.append("x_rcv_%s die_%s vdd 0 rcv_dq" % (s, s))
    for name, a, b in (("x_rdl_ch0", "die", "bump"),
                       ("x_soc_pkg_sig", "bump", "ball"),
                       ("x_brd", "ball", "mball"),
                       ("x_mempkg_cha", "mball", "mdie")):
        ports = []
        for s in sigs:
            ports += ["%s_%s" % (a, s), "%s_%s" % (b, s)]
        lines.append("%s %s blk_%s" % (name, " ".join(ports), name))
    # the memory package fans out to the ranks, a byte RDL per rank and byte
    for r in range(1, 5):
        for b in range(2):
            ports = []
            for s in ca + dq[b * 4:(b + 1) * 4]:
                ports += ["mdie_%s" % s, "r%d_b%d_%s" % (r, b, s)]
            lines.append("x_rdl_rank%d_byte%d %s rdl_byte" % (r, b,
                                                             " ".join(ports)))
            if r > 1:
                for s in ca + dq[b * 4:(b + 1) * 4]:
                    lines.append("c_r%d_b%d_%s r%d_b%d_%s 0 1p"
                                 % (r, b, s, r, b, s))
    # rank 1: the DRAM model that drives DQ in a read
    ports = []
    for b in range(2):
        ports += ["r1_b%d_%s" % (b, s) for s in ca + dq[b * 4:(b + 1) * 4]]
    lines.append("x_dram1 %s vddq 0 dram_o" % " ".join(ports))
    for s in dq:
        lines.append("v_dq_%s dq_in_%s 0 PWL(0 0 1n 0.5)" % (s, s))
        lines.append("x_tx1_%s dq_in_%s r1_b%d_%s vddq 0 tx_dq"
                     % (s, s, dq.index(s) // 4, s))
    return "\n".join(lines) + "\n"


def lp5x_write_pi():
    """LP5X write with the PDN in the deck (SI + PI).

    The die supply of every driver, padep, reaches the SoC RDL and through
    it the package power model and the board PDN - no DC source sits on it,
    only on the VRM end.  The drivers share padep and nothing else: a
    supply, not a wire between them.
    """
    sigs = ["ca%d" % i for i in range(4)] + ["cs0", "cs1"]
    lines = ["vpadip padip 0 DC 1.1", "vpadeg padeg 0 DC 0"]
    for s in sigs:
        lines.append("v_%s in_%s 0 PWL(0 0 1n 1.1)" % (s, s))
        lines.append("x_drv_%s in_%s die_%s padep padip padeg drv_ca"
                     % (s, s, s))
    lines.append("vincntclk a_ck 0 PULSE(0 1.1 0 10p 10p 0.5n 1n)")
    lines.append("x_drv_clk0 a_ck die_ckn0 die_ckp0 padep padip padeg drv_ck")
    sigs += ["ckn0", "ckp0"]
    for name, a, b in (("x_rdl_ch0", "die", "bump"),
                       ("x_soc_pkg_sig", "bump", "ball"),
                       ("x_brd", "ball", "mball"),
                       ("x_mempkg_cha", "mball", "mdie")):
        ports = []
        for s in sigs:
            ports += ["%s_%s" % (a, s), "%s_%s" % (b, s)]
        if name == "x_rdl_ch0":
            ports += ["padep"] + ["bumpep%d" % i for i in range(4)]
        lines.append("%s %s blk_%s" % (name, " ".join(ports), name))
    lines.append("x_pkgpower %s btmballep bgavddq 0 pkg_pwr"
                 % " ".join("bumpep%d" % i for i in range(4)))
    lines.append("c_bga bgavddq 0 10u")
    lines.append("x_boardpdn btmballep vrm 0 brd_pdn")
    lines.append("vvrm vrm 0 DC 1.1")
    for s in sigs:
        lines.append("x_rcv_%s mdie_%s vddq 0 rcv" % (s, s))
    return "\n".join(lines) + "\n"


def nand_1p2p_read():
    """NAND 1P2P read: two package models on the same balls.

    The board model and the package models of die 1 and die 2 all sit on
    the ball nets; die 1's package goes on to its IO, die 2's ends in caps.
    The board has as many pins as a package model, but it is the trunk.
    """
    sigs = ["dq%d" % i for i in range(8)] + ["dqsn0", "dqsp0"]
    j = lambda pre: " ".join(pre + s for s in sigs)
    lines = ["x_io_%s rcv1pad_%s vccq 0 io_rcv" % (s, s) for s in sigs]
    lines.append("x_mempkg_rcv1 %s %s mempkg_rcv" % (j("rcv1ball_"),
                                                     j("rcv1pad_")))
    lines.append("x_mempkg_rcv2 %s %s mempkg_rcv" % (j("rcv1ball_"),
                                                     j("rcv2pad_")))
    lines += ["crcv2pad_%s rcv2pad_%s 0 1p" % (s, s) for s in sigs]
    lines.append("x_brd_model %s %s brd" % (j("rcv1ball_"), j("bga_")))
    lines.append("x_pkg_sig %s %s pkg" % (j("bga_"), j("bump_")))
    lines.append("x_socrdl %s %s rdl" % (j("bump_"), j("soc_")))
    lines += ["x_soc_%s soc_%s vccq 0 soc_rx" % (s, s) for s in sigs]
    lines.append("vccq vccq 0 DC 1.2")
    return "\n".join(lines) + "\n"


def nand_1p2p_read_pdn():
    """nand_1p2p_read with the IO PDN of each die and the IO driving.

    Die 1's IO drivers share their supply, which the die 1 PDN model also
    sits on; die 2 is idle, so nothing on its PDN's die side says supply -
    but it is the same model, on the same port.
    """
    sigs = ["dq%d" % i for i in range(8)] + ["dqsn0", "dqsp0"]
    lines = [l for l in nand_1p2p_read().splitlines()
             if not l.startswith("x_io_")]
    for s in sigs:
        lines.append("v_%s in_%s 0 PWL(0 0 1n 1.2)" % (s, s))
        lines.append("x_io_%s in_%s rcv1pad_%s padvq_die1 0 io_drv"
                     % (s, s, s))
    for d in (1, 2):
        lines.append("x_memiopdn_die%d padvq_die%d %s pkgvcc%d 0 io_pdn"
                     % (d, d, " ".join("vq%d_%d" % (d, k) for k in range(4)),
                        d))
        lines += ["cvq%d_%d vq%d_%d 0 1n" % (d, k, d, k) for k in range(4)]
    return "\n".join(lines) + "\n"


def both_ends_tie(middle=1):
    """As many PWL drivers at each end of a chain of hubs."""
    sig = ["s%d" % i for i in range(4)]
    j = lambda pre: " ".join(pre + s for s in sig)
    lines = []
    for s in sig:
        lines.append("va_%s ia_%s 0 PWL(0 0 1n 1)" % (s, s))
        lines.append("xa_%s ia_%s n0_%s 0 drv" % (s, s, s))
        lines.append("vb_%s ib_%s 0 PWL(0 0 1n 1)" % (s, s))
        lines.append("xb_%s ib_%s n%d_%s 0 drv" % (s, s, middle + 1, s))
    for k in range(middle + 1):
        lines.append("x_hub%d %s %s blk" % (k, j("n%d_" % k), j("n%d_" % (k + 1))))
    return "\n".join(lines) + "\n"


def both_ends_tie_3():
    return both_ends_tie(middle=2)
